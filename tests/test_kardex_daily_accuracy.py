from datetime import date
from unittest import TestCase, mock

import pandas as pd

import stock_accuracy_daily as daily


TODAY = date(2026, 12, 2)
TOKEN = "v4|2026-12-02T11:00:00+00:00"


def analyst(*rows):
    return pd.DataFrame([
        ["CODIGO", "", "", "", "", "", "ARMZ", "SALDO EM ESTOQUE"],
        *([code, "", "", "", "", "", warehouse, saldo] for code, warehouse, saldo in rows),
    ])


def model(*motions, start="2026-12-01", end="2026-12-02", token=TOKEN):
    return {"frame": pd.DataFrame(
        [{**dict(data="2026-12-02", armazem="S2", tes="020", codigo="00000001", documento="DOC"),
          "subgrupo_usuario": subclass, **diff} for subclass, diff in motions]
    ), "coverage_metas": [{"armazem": "S2", "competencia": "2026-12", "periodo_inicio": start,
                            "periodo_fim": end, "import_id": "abc"}],
        "imports": [{"import_id": "abc", "fontes_central": {"kardex_s2": {"token": token}}}]}


def valid_sources():
    raw = {key: {"version": 4, "available": True, "status": "ATUALIZADO",
                 "last_received_at": "2026-12-02T11:00:00+00:00", "last_update_at": "2026-12-02T11:00:00+00:00"}
           for key in ("analitico", "kardex_s2")}
    norm = {key: {"source_version": 4, "available": True, "status": "ATUALIZADO"} for key in raw}
    sync = {key: {"version_token": TOKEN, "status": "ATUALIZADO"} for key in raw}
    return raw, norm, sync


class DailyAccuracyTests(TestCase):
    def test_signed_balance_and_scope(self):
        self.assertEqual(daily.stock_codes_positive(analyst(
            (1, "S2", "5,50"), ("00000001", "S2", "-6,00"),
            (2, "S2", 2), (3, "EP", 10), (4, "S2", 0)
        )), 1)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "saldo inválido"):
            daily.stock_codes_positive(analyst((1, "S2", "inválido")))

    def test_matching_current_receipts(self):
        raw, norm, sync = valid_sources()
        receipts = daily.checked_receipts(raw, norm, sync, TODAY)
        self.assertEqual(receipts["analitico"]["received"].hour, 8)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "recebimento válido"):
            daily.checked_receipts(raw, norm, sync, date(2026, 12, 3))
        with self.assertRaisesRegex(daily.PreviewUnavailable, "não aplicada"):
            daily.checked_receipts(raw, norm, {}, TODAY)
        norm["analitico"]["source_version"] = 3
        with self.assertRaisesRegex(daily.PreviewUnavailable, "normalização"):
            daily.checked_receipts(raw, norm, sync, TODAY)

    @mock.patch("stock_accuracy_daily.conditions.classify", side_effect=lambda rows, _: rows)
    def test_rules_scope_uniqueness_and_coverage(self, classify):
        cfg = {"planilha_setta": {"inicio": "2026-11-01"}}
        stock = analyst((1, "S2", 1), (2, "S2", 7))
        receipts = daily.checked_receipts(*valid_sources(), TODAY)
        motions = [("AJUSTE DE ESTOQUE", {}), ("CONSUMO", {"documento": "OTHER"}),
                   ("AJUSTE DE ESTOQUE", {"armazem": "EP"}),
                   ("AJUSTE DE ESTOQUE", {"data": "2026-11-30"})]
        result = daily.compute(model(*motions), cfg, stock, receipts, TODAY)
        self.assertEqual((result["valor"], result["movimentos_ajuste"], result["codigos_saldo_positivo"]), (50, 1, 2))
        self.assertNotIn("status", result)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "duplicada"):
            daily.compute(model(*motions, ("CONSUMO", {})), cfg, stock, receipts, TODAY)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "lacunas"):
            daily.compute(model(*motions, start="2026-12-02"), cfg, stock, receipts, TODAY)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "recibo aplicado"):
            daily.compute(model(*motions, token="ANTERIOR"), cfg, stock, receipts, TODAY)
        with self.assertRaisesRegex(daily.PreviewUnavailable, "regras vigentes"):
            daily.compute(model(*motions), {}, stock, receipts, TODAY)

    def test_analitico_attention_only_proved_for_cost(self):
        f = pd.DataFrame([
            ["CODIGO", "TP", "", "", "", "", "ARMZ", "SALDO EM ESTOQUE", "", "", "VALOR EM ESTOQUE"],
            [101158, "MP", "", "", "", "", "S2", 275, "", "", 0],
            [3000124, "MP", "", "", "", "", "S2", 6, "", "", 0],
            [50302463, "MP", "", "", "", "", "E2", 4, "", "", 0],
            [101, "MP", "", "", "", "", "S2", 1, "", "", 100],
        ])
        raw, norm, sync = valid_sources()
        sync["analitico"].update(status="ATENÇÃO", rows_count=1, error_message="3 inconsistência(s)")
        receipts = daily.checked_receipts(raw, norm, sync, TODAY)
        daily._check_analitico_warning(f, receipts["analitico"])
        self.assertEqual(daily.stock_codes_positive(f), 3)
        for column, value in [(7, "inválido"), (6, ""), (7, -2), (10, "inválido")]:
            invalid = f.copy()
            invalid.iloc[1, column] = value
            with self.assertRaisesRegex(daily.PreviewUnavailable, "somente de custo"):
                daily._check_analitico_warning(invalid, receipts["analitico"])
        with self.assertRaisesRegex(daily.PreviewUnavailable, "somente de custo"):
            daily._check_analitico_warning(f, {**receipts["analitico"], "sync_warning": "2 inconsistência(s)"})
        sync["kardex_s2"]["status"] = "ATENÇÃO"
        with self.assertRaisesRegex(daily.PreviewUnavailable, "não aplicada"):
            daily.checked_receipts(raw, norm, sync, TODAY)

    @mock.patch("stock_accuracy_daily.conditions.classify", side_effect=lambda rows, _: rows)
    def test_outside_s2_errors_do_not_block_preview(self, classify):
        f = pd.DataFrame([
            ["CODIGO", "TP", "", "", "", "", "ARMZ", "SALDO EM ESTOQUE", "", "", "VALOR EM ESTOQUE"],
            [1, "MP", "", "", "", "", "S2", 1, "", "", 100],
            [2, "MP", "", "", "", "", "S2", 7, "", "", 100],
            [5, "PA", "", "", "", "", "E2", 0, "", "", -100],
            [3, "MP", "", "", "", "", "EP", -2, "", "", -10],
            [4, "MP", "", "", "", "", "20", "inválido", "", "", "inválido"],
        ])
        raw, norm, sync = valid_sources()
        sync["analitico"].update(status="ATENÇÃO", rows_count=2, error_message="3 inconsistência(s)")
        receipts = daily.checked_receipts(raw, norm, sync, TODAY)
        motions = [("AJUSTE DE ESTOQUE", {}), ("AJUSTE DE ESTOQUE", {"armazem": "E2"})]
        result = daily.compute(model(*motions), {"planilha_setta": {"inicio": "2026-11-01"}}, f, receipts, TODAY)
        self.assertEqual((result["valor"], result["movimentos_ajuste"], result["codigos_saldo_positivo"]), (50, 1, 2))
        # A missing/unknown warehouse cannot prove exclusion from S2.
        for value in ("", "S?", "S2"):
            invalid = f.copy()
            invalid.iloc[3, 6] = value
            with self.assertRaisesRegex(daily.PreviewUnavailable, "somente de custo"):
                daily._check_analitico_warning(invalid, receipts["analitico"])
        # All warning counts, including ignored warehouse issues, must match exactly.
        for change in ({"sync_rows": 1}, {"sync_warning": "1 inconsistência(s)"}):
            with self.assertRaisesRegex(daily.PreviewUnavailable, "somente de custo"):
                daily._check_analitico_warning(f, {**receipts["analitico"], **change})
