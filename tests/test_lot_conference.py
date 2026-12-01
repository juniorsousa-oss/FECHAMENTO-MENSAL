"""Regressões da conferência por OP + produto + lote (MES + OPS).

Nenhuma base de produção é modificada. Os três testes de falta diferenciam
ausência real de quantidade e diferença somente no vínculo do lote.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO
import unittest
from unittest.mock import patch

import pandas as pd
from openpyxl import load_workbook

import issue_check
import lot_conference
import operational_status as stages
import reports
import setta_excel as brand


OP = "26015901001"
CODE = "00041468"
LOT_A = "062285"
LOT_B = "062984"
LOT_C = "062985"
META = {
    "arquivo_nome": "OPS.xlsx",
    "periodo_inicio": "2026-01-01",
    "periodo_fim": "2026-11-04",
    "movimentos_validos": 3,
}


def mes(lot: str, quantity: int, *, confirmed=True):
    return {
        "Projeto": OP, "Código": CODE,
        "Descrição": "LONGARINA",
        "Lote": lot,
        "Qtd. necessária": quantity,
        "Qtd. atendida": quantity,
        "Data de separação": "03/10/2026",
        "Resp. Conferencia": "MOISÉS" if confirmed else "",
        "Data de conferência": "03/10/2026" if confirmed else "",
    }


def move(lot: str, qty: int, day="2026-10-04"):
    return {
        "op": OP, "codigo": CODE, "lote": lot,
        "tipo_movimento": "RE0", "tes": "550",
        "data": day, "quantidade": str(qty),
        "documento": "DOC",
    }


def model(lines, ops, *, with_prices=True, stocks=None, master=None):
    parsed = issue_check.parse_general(pd.DataFrame(lines))
    stock_rows = (
        issue_check.parse_stock(pd.DataFrame(stocks))
        if stocks else []
    )
    reconciled = issue_check.reconcile_ops(
        parsed, stock_rows, ops, ops_meta=META, as_of="2026-11-04"
    )
    result = stages.apply(reconciled, {OP: master} if master else {})
    if with_prices:
        result["catalog_prices"] = {CODE: 20.0}
    return result


class LotReportTests(unittest.TestCase):
    def test_exact_checkered_sheet_consumable_without_alert_or_kardex_override(self):
        sheet = {**mes("060743", 300, confirmed=False), "Código": "06000055",
                 "Descrição": "CHAPA XADREZ 3000 MM X 1200 MM X 3,175 MM", "Qtd. necessária": 450}
        neighbor = {**sheet, "Código": "06000056"}
        unexpected = {**move(LOT_B, 20), "codigo": "06000055"}
        result = model([sheet, neighbor], [unexpected], master={
            "condicao": "FINALIZADO", "nota_fiscal": "10349", "data_faturamento": "11/11/2026",
        })
        scope = result["lot_items"]
        material = scope.loc[scope["codigo"].eq("06000055")]
        self.assertEqual(set(material["resultado_lote"]), {stages.MATERIAL_CONSUMO})
        self.assertFalse(material["divergente"].any())
        qty = material.loc[material["lote"].eq("060743")].iloc[0]
        self.assertEqual((qty["necessaria"], qty["separada"], qty["conferida"]), (450, 300, 0))
        other = scope.loc[scope["codigo"].eq("06000056")]
        self.assertFalse(other["resultado_lote"].eq(stages.MATERIAL_CONSUMO).any())
        self.assertTrue(other["divergente"].any())

    def test_reviewed_duplicate_is_amber_and_changes_restore_alert(self):
        seed = [move(LOT_A, 5), {**move(LOT_A, 5, "2026-10-08"),
                                "tipo_movimento": "RE1", "tes": "999"}]
        evidence = [lot_conference._movement_evidence(row, Decimal(row["quantidade"]))
                    for row in seed]
        signature = lot_conference._review_signature(OP, CODE, Decimal(5), evidence)

        def load(items, ops):
            result = model(items, ops)
            return result, result["lot_items"].iloc[0]

        with patch.object(lot_conference, "_REVIEWED_OPS", {OP}), patch.object(
            lot_conference, "_REVIEWED_DUPLICATES", {signature}
        ):
            result, line = load([mes(LOT_A, 5)], list(reversed(seed)))
            self.assertEqual(line.resultado_lote, lot_conference.CONFIRMED_DUPLICATE)
            self.assertEqual((line.baixada, line.necessaria, line.pendente), (10, 5, 0))
            self.assertFalse(line.divergente)
            self.assertEqual(line.alertas, [])
            self.assertEqual(result["lot_ops"].iloc[0].divergencias, 0)
            output = load_workbook(BytesIO(reports.export_issues(result))).active
            self.assertEqual(output.cell(5, 30).value, lot_conference.CONFIRMED_DUPLICATE)
            self.assertTrue(output.cell(5, 30).fill.fgColor.rgb.endswith("FFF3D6"))

            for items, ops in (
                ([mes(LOT_A, 5)], [seed[0], {**seed[1], "documento": "NOVO"}]),
                ([mes(LOT_A, 5)], [seed[0], {**seed[1], "quantidade": "6"}]),
                ([mes(LOT_A, 6)], seed),
            ):
                _, alert = load(items, ops)
                self.assertEqual(alert.resultado_lote, lot_conference.TOTAL_EXCESS)
                self.assertTrue(alert.divergente)

    def test_conference_with_stock_at_g9_waits_without_false_alert(self):
        row = mes(LOT_A, 5)
        stock = [{
            "Produto": CODE, "Lote": LOT_A, "Armazem": "S2",
            "Endereco": "G9-PROD", "Quantidade": 5,
        }]
        result = model([row], [], stocks=stock)
        product = result["items"].iloc[0]
        lot = result["lot_items"].iloc[0]
        self.assertEqual(result["ops"].iloc[0].status_op, stages.EM_CONFERENCIA)
        self.assertEqual(product.status, stages.CONFERIDO_AGUARDANDO_REPORTE)
        self.assertFalse(product.divergente)
        self.assertEqual(lot["resultado_lote"], stages.CONFERIDO_AGUARDANDO_REPORTE)
        self.assertEqual(lot["pendente"], 5)
        self.assertFalse(lot["divergente"])
        self.assertEqual(result["lot_ops"].iloc[0].divergencias, 0)
        self.assertEqual(reports.issue_rows(result, alerts_only=True), [])

    def test_conference_confirmed_without_g9_stock_is_real_alert(self):
        result = model([mes(LOT_A, 5)], [])
        product = result["items"].iloc[0]
        lot = result["lot_items"].iloc[0]
        self.assertEqual(product.status, stages.NAO_CONSUMIDO_SEM)
        self.assertTrue(product.divergente)
        self.assertEqual(lot["resultado_lote"], stages.NAO_CONSUMIDO_SEM)
        self.assertTrue(lot["divergente"])
        self.assertEqual(result["lot_ops"].iloc[0].divergencias, 1)

    def test_after_report_missing_consumption_alert_even_with_g9_stock(self):
        stock = [{
            "Produto": CODE, "Lote": LOT_A, "Armazem": "S2",
            "Endereco": "G9-PROD", "Quantidade": 5,
        }]
        result = model(
            [mes(LOT_A, 5)], [], stocks=stock,
            master={"condicao": "FINALIZADO"},
        )
        lot = result["lot_items"].iloc[0]
        self.assertEqual(result["ops"].iloc[0].status_op, stages.FINALIZADO)
        self.assertEqual(lot["resultado_lote"], stages.NAO_CONSUMIDO_G9)
        self.assertTrue(lot["divergente"])
        self.assertEqual(result["lot_ops"].iloc[0].divergencias, 1)

    def test_separated_not_conferred_does_not_trigger_error_before_report(self):
        result = model([mes(LOT_A, 5, confirmed=False)], [])
        lot = result["lot_items"].iloc[0]
        self.assertEqual(result["ops"].iloc[0].status_op, stages.EM_SEPARACAO)
        self.assertEqual(lot["resultado_lote"], stages.SEPARADO_SEM_CONFERENCIA)
        self.assertFalse(lot["divergente"])
        self.assertEqual(result["lot_ops"].iloc[0].divergencias, 0)

    def test_large_ops_history_uses_indexed_lookup_per_product(self):
        """Carga sintética: muitos materiais e baixas sem multiplicar varreduras."""
        import time

        n = 2500
        general, items, ops, moves = [], [], [], []
        for k in range(n):
            op = f"{26000000000+k}"
            code = f"{k:08d}"
            product_id = f"{op}:{code}"
            general.append({
                "op": op, "codigo": code, "lote": "000000001",
                "necessaria": Decimal("1"), "atendida": Decimal("1"),
                "responsavel_conferencia": "CONFERENTE",
                "descricao": "MATERIAL",
            })
            items.append({
                "op": op, "codigo": code, "item_id": product_id,
                "descricao": "MATERIAL", "tipo_material": "MP",
                "status": stages.PRODUTO_CONSUMIDO,
                "enderecos_alternativos": [],
            })
            ops.append({
                "op": op, "itens": 1, "produtos": 1, "separados": 1,
                "conferidos": 1, "baixados": 1, "divergencias": 0,
            })
            moves.append({
                "op": op, "codigo": code, "lote": "000000001",
                "natureza": "BAIXA / DEVOLUÇÃO",
                "qtd_saida": "1", "qtd_entrada": "0",
            })
        # Movimentações adicionais do histórico, sem OP correspondente
        # à base Geral atual, não podem disparar nova busca para cada item.
        for k in range(8000):
            moves.append({
                "op": f"{30000000000+k}", "codigo": f"{k:08d}",
                "lote": "000000002", "natureza": "BAIXA / DEVOLUÇÃO",
                "qtd_saida": "1", "qtd_entrada": "0",
            })
        source = {
            "general": general,
            "items": pd.DataFrame(items),
            "ops": pd.DataFrame(ops),
            "lots": pd.DataFrame(),
            "movements": moves,
            "history_available": True,
        }
        beginning = time.perf_counter()
        lines, headers = lot_conference.build(source)
        elapsed = time.perf_counter() - beginning
        self.assertEqual(len(lines), n)
        self.assertEqual(len(headers), n)
        self.assertTrue((lines["pendente"] == Decimal("0")).all())
        self.assertTrue((lines["baixada"] == Decimal("1")).all())
        self.assertFalse(lines["divergente"].any())
        # Limite generoso de CI, mas evita regressão quadrática
        # (>25 milhões de verificações desnecessárias).
        self.assertLess(elapsed, 18.0)

    def test_zero_quantity_lot_not_inherit_mismatch_from_same_product(self):
        # Caso real relatado: OP/produto contém um lote '9' sem demanda,
        # nem separação/conferência/baixa, e outro lote 060919 todo baixado.
        # Um lote vazio não é um erro de saldo ou consumo.
        result = model(
            [mes("9", 0, confirmed=False), mes("060919", 9)],
            [move("060919", 9)],
        )
        view = result["lot_items"].set_index("lote")
        self.assertEqual(len(view), 2)
        empty = view.loc["9"]
        self.assertEqual(
            (empty["necessaria"], empty["separada"], empty["conferida"],
             empty["baixada"], empty["pendente"]),
            (0, 0, 0, 0, 0),
        )
        self.assertEqual(
            empty["resultado_lote"], "SEM DEMANDA OU MOVIMENTAÇÃO NO LOTE"
        )
        self.assertFalse(empty["divergente"])
        self.assertFalse(empty["divergencia_lote_informativa"])
        complete = view.loc["060919"]
        self.assertEqual(complete["resultado_lote"], stages.PRODUTO_CONSUMIDO)
        self.assertEqual(complete["baixada"], Decimal("9"))
        self.assertEqual(result["lot_ops"].iloc[0]["divergencias"], 0)
        excel = reports.issue_rows(result)
        self.assertEqual(len(excel), 2)
        self.assertEqual({row[-1] for row in excel}, {
            "SEM DEMANDA OU MOVIMENTAÇÃO NO LOTE", stages.PRODUTO_CONSUMIDO
        })
        wb = load_workbook(BytesIO(reports.export_issues(result)))
        try:
            self.assertIsNone(wb.active["AD5"].fill.patternType)
            self.assertIsNone(wb.active["AD6"].fill.patternType)
        finally:
            wb.close()

    def test_empty_lot_is_neutral_even_when_another_lot_has_mismatch(self):
        result = model(
            [mes("9", 0, confirmed=False), mes("060919", 9)],
            [move("060919", 8), move("099999", 1)],
        )
        empty = result["lot_items"].set_index("lote").loc["9"]
        self.assertEqual(empty["resultado_lote"],
                         "SEM DEMANDA OU MOVIMENTAÇÃO NO LOTE")
        self.assertFalse(empty["divergente"])
        self.assertEqual(empty["pendente"], 0)
        active = result["lot_items"].set_index("lote").loc["060919"]
        self.assertEqual(active["resultado_lote"], lot_conference.LOT_SWAP_OK)
        self.assertFalse(active["divergente"])

    def test_swapped_lots_3_2_vs_2_3_are_informative_with_zero_pending(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 2), move(LOT_B, 3)],
        )
        lot_items = result["lot_items"]
        self.assertEqual(len(lot_items), 2)
        lots = lot_items.set_index("lote")
        self.assertEqual(
            (lots.loc[LOT_A, "necessaria"], lots.loc[LOT_A, "conferida"],
             lots.loc[LOT_A, "baixada"], lots.loc[LOT_A, "pendente"]),
            (3, 3, 2, 0),
        )
        self.assertEqual(
            (lots.loc[LOT_B, "necessaria"], lots.loc[LOT_B, "conferida"],
             lots.loc[LOT_B, "baixada"], lots.loc[LOT_B, "pendente"]),
            (2, 2, 3, 0),
        )
        self.assertEqual(result["items"].iloc[0]["pendente"], 0)
        self.assertFalse(lot_items["divergente"].any())
        self.assertTrue(lot_items["divergencia_lote_informativa"].all())
        self.assertTrue((lot_items["pendente_demanda_produto"] == Decimal("0")).all())
        self.assertEqual(lots.loc[LOT_A, "resultado_lote"], lot_conference.LOT_SWAP_OK)
        self.assertEqual(lots.loc[LOT_B, "resultado_lote"], lot_conference.LOT_SWAP_OK)
        self.assertIn("COMPENSADA EM OUTRO LOTE",
                      lots.loc[LOT_A, "detalhe_resultado_lote"])
        self.assertIn("BAIXA A MAIOR NESTE LOTE (1)",
                      lots.loc[LOT_B, "detalhe_resultado_lote"])
        head = result["lot_ops"].iloc[0]
        self.assertEqual((head["itens"], head["separados"], head["conferidos"],
                          head["divergencias"]), (2, 2, 2, 0))
        rows = reports.issue_rows(result)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r[14] for r in rows}, {LOT_A, LOT_B})
        self.assertEqual(sum(r[17] for r in rows), 5)
        self.assertEqual(sum(r[18] for r in rows), 5)
        self.assertEqual(sum(r[19] for r in rows), 0)
        self.assertTrue(all(r[-1] == lot_conference.LOT_SWAP_OK for r in rows))
        book = load_workbook(
            BytesIO(reports.export_issues(result)),
            read_only=False, data_only=True,
        )
        try:
            sheet = book.active
            self.assertEqual(sheet.max_column, 30)
            self.assertEqual(sheet.max_row, 6)
            self.assertEqual({sheet["O5"].value, sheet["O6"].value},
                             {LOT_A, LOT_B})
            self.assertEqual(sheet["T5"].value, 0)
            self.assertEqual(sheet["T6"].value, 0)
            self.assertEqual(sheet["AD5"].fill.patternType, "solid")
            self.assertEqual(sheet["AD6"].fill.patternType, "solid")
            self.assertTrue(sheet["AD5"].fill.fgColor.rgb.endswith("FFF3D6"))
            self.assertTrue(sheet["AD6"].fill.fgColor.rgb.endswith("FFF3D6"))
            self.assertEqual(sheet["F5"].value, 0)
            self.assertEqual(sheet["F6"].value, 0)
        finally:
            book.close()

    def test_unfulfilled_demand_makes_lot_mismatch_an_active_alert(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 1), move(LOT_B, 3)],
        )
        lots = result["lot_items"]
        self.assertTrue(lots["divergente"].all())
        self.assertFalse(lots["divergencia_lote_informativa"].any())
        self.assertTrue((lots["pendente_demanda_produto"] == Decimal("1")).all())
        self.assertEqual(result["lot_ops"].iloc[0]["divergencias"], 2)
        self.assertEqual(result["items"].iloc[0]["pendente"], 1)
        self.assertEqual(
            {r[-1] for r in reports.issue_rows(result)},
            {"BAIXA A MENOR NESTE LOTE", "BAIXA A MAIOR NESTE LOTE"},
        )
        # O alerta ativo é vermelho mesmo quando a causa é troca de lote.
        wb = load_workbook(BytesIO(reports.export_issues(result)), data_only=True)
        try:
            self.assertTrue(wb.active["AD5"].fill.fgColor.rgb.endswith("FDE8E8"))
            self.assertTrue(wb.active["AD6"].fill.fgColor.rgb.endswith("FDE8E8"))
            self.assertEqual(wb.active["F5"].value, 2)
        finally:
            wb.close()

    def test_total_required_includes_not_yet_conferred_lot(self):
        # 4 unidades conferidas/baixadas não atendem a necessidade de 5.
        # O sistema não pode quitar o alerta só porque conferidas=baixadas.
        lines = [
            mes(LOT_A, 3),
            mes(LOT_B, 2, confirmed=False),
        ]
        result = model(lines, [move(LOT_A, 4)])
        lot_a = result["lot_items"].set_index("lote").loc[LOT_A]
        self.assertEqual(lot_a["conferida"], 3)
        self.assertEqual(lot_a["baixada"], 4)
        self.assertEqual(lot_a["pendente_total_produto"], 0)
        self.assertEqual(lot_a["pendente_demanda_produto"], 1)
        self.assertTrue(lot_a["divergente"])
        self.assertEqual(lot_a["resultado_lote"], "BAIXA A MAIOR NESTE LOTE")

    def test_attention_states_are_fixed_colors_without_creating_lot_errors(self):
        for state in (
            stages.AGUARDANDO_SEPARACAO,
            stages.SEPARADO_SEM_CONFERENCIA,
            "BAIXA A MAIOR NESTE LOTE",
            "BAIXA A MENOR NESTE LOTE",
            "DIVERGÊNCIA DE LOTE",
        ):
            with self.subTest(state=state):
                self.assertTrue(lot_conference.is_attention_result(state))
        self.assertFalse(
            lot_conference.is_attention_result(stages.NAO_CONSUMIDO_SEM)
        )
        waiting = model([mes(LOT_A, 2, confirmed=False)], [])
        item = waiting["lot_items"].iloc[0]
        self.assertEqual(item["resultado_lote"],
                         stages.SEPARADO_SEM_CONFERENCIA)
        wb = load_workbook(BytesIO(reports.export_issues(waiting)), data_only=True)
        try:
            self.assertTrue(wb.active["AD5"].fill.fgColor.rgb.endswith("FFF3D6"))
        finally:
            wb.close()

    def test_lot_mismatch_resolved_is_excluded_from_alerts_only_export(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 2), move(LOT_B, 3)],
        )
        self.assertEqual(result["lot_ops"].iloc[0]["divergencias"], 0)
        # Exibir normalmente no relatório completo, mas NÃO no relatório
        # filtrado por OPs com alertas.
        self.assertEqual(len(reports.issue_rows(result)), 2)
        self.assertEqual(
            reports.issue_rows(result, alerts_only=True), []
        )

    def test_one_real_missing_baixa_is_attributed_to_correct_lot(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 2), move(LOT_B, 2)],
        )
        rows = result["lot_items"].set_index("lote")
        self.assertEqual(rows.loc[LOT_A, "pendente"], 1)
        self.assertEqual(rows.loc[LOT_B, "pendente"], 0)
        self.assertEqual(rows.loc[LOT_A, "resultado_lote"],
                         stages.NAO_CONSUMIDO_SEM)
        self.assertIn("FALTAM 1 NESTE LOTE",
                      rows.loc[LOT_A, "detalhe_resultado_lote"])
        self.assertEqual(rows.loc[LOT_B, "status"], stages.PRODUTO_CONSUMIDO)
        self.assertFalse(rows.loc[LOT_B, "divergente"])
        excel = reports.issue_rows(result)
        a = next(r for r in excel if r[14] == LOT_A)
        b = next(r for r in excel if r[14] == LOT_B)
        self.assertEqual((a[19], b[19]), (1, 0))
        self.assertEqual((a[20], b[20]), (20, None))
        self.assertEqual(result["items"].iloc[0]["pendente"], 1)

    def test_partial_cross_lot_credit_still_identifies_remainder(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 1), move(LOT_B, 3)],
        )
        lots = result["lot_items"].set_index("lote")
        self.assertEqual(lots.loc[LOT_A, "falta_bruta_lote"], 2)
        self.assertEqual(lots.loc[LOT_A, "pendente"], 1)
        self.assertEqual(lots.loc[LOT_B, "excesso_lote"], 1)
        self.assertEqual(lots.loc[LOT_B, "pendente"], 0)
        self.assertEqual(lots.loc[LOT_A, "resultado_lote"],
                         "BAIXA A MENOR NESTE LOTE")
        self.assertIn("PENDÊNCIA REAL 1",
                      lots.loc[LOT_A, "detalhe_resultado_lote"])
        self.assertEqual(result["items"].iloc[0]["pendente"], 1)
        self.assertEqual(
            sum(r[19] or 0 for r in reports.issue_rows(result)), 1
        )

    def test_same_op_product_lot_multiple_general_lines_are_summed_once(self):
        result = model(
            [mes(LOT_A, 1), mes(LOT_A, 2), mes(LOT_B, 2)],
            [move(LOT_A, 3), move(LOT_B, 2)],
        )
        lot_view = result["lot_items"]
        self.assertEqual(len(lot_view), 2)
        self.assertEqual(result["lot_ops"].iloc[0]["itens"], 2)
        lot_a = lot_view.set_index("lote").loc[LOT_A]
        self.assertEqual((lot_a["necessaria"], lot_a["separada"],
                          lot_a["conferida"], lot_a["baixada"],
                          lot_a["pendente"]), (3, 3, 3, 3, 0))

    def test_multiple_candidate_lots_partial_credit_is_marked_ambiguous(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 4), mes(LOT_C, 2)],
            [move(LOT_A, 1), move(LOT_B, 3), move(LOT_C, 3)],
        )
        # Total confirmado 9, total baixa 7. Falta real 2, mas um excesso
        # em C pode ser de A ou B; nenhum lote pode ser escolhido arbitrariamente.
        view = result["lot_items"].set_index("lote")
        self.assertEqual(result["items"].iloc[0]["pendente"], 2)
        self.assertIsNone(view.loc[LOT_A, "pendente"])
        self.assertIsNone(view.loc[LOT_B, "pendente"])
        self.assertTrue(view.loc[LOT_A, "pendencia_indeterminada"])
        self.assertTrue(view.loc[LOT_B, "pendencia_indeterminada"])
        self.assertEqual(view.loc[LOT_A, "resultado_lote"],
                         "DIVERGÊNCIA DE LOTES — PENDÊNCIA A APURAR")
        self.assertIn("NÃO PODE SER COMPROVADA",
                      view.loc[LOT_A, "detalhe_resultado_lote"])
        self.assertEqual(view.loc[LOT_C, "pendente"], 0)
        self.assertIsNone(
            next(r for r in reports.issue_rows(result) if r[14] == LOT_A)[20]
        )

    def test_baixa_in_unexpected_lot_does_not_create_fake_shortage(self):
        result = model(
            [mes(LOT_A, 3)],
            [move(LOT_C, 3)],
        )
        row = result["lot_items"].iloc[0]
        self.assertEqual(row["pendente"], 0)
        self.assertEqual(row["baixada"], 0)
        self.assertFalse(row["divergente"])
        self.assertTrue(row["divergencia_lote_informativa"])
        self.assertEqual(row["pendente_demanda_produto"], Decimal("0"))
        self.assertEqual(row["resultado_lote"], lot_conference.LOT_SWAP_OK)
        self.assertIn(LOT_C, row["detalhe_resultado_lote"])
        evidence = result["lot_items"].set_index("lote").loc[LOT_C]
        self.assertTrue(evidence["lote_somente_ops"])
        self.assertEqual((evidence["necessaria"], evidence["conferida"],
                          evidence["baixada"], evidence["pendente"]), (0, 0, 3, 0))
        self.assertEqual(evidence["resultado_lote"], lot_conference.LOT_SWAP_OK)
        self.assertFalse(evidence["divergente"])
        self.assertEqual(sum(r[18] for r in reports.issue_rows(result)), 3)
        self.assertIn("COMPENSADA", row["detalhe_resultado_lote"])

    def test_real_00010285_shows_the_posted_lot_and_retains_unmet_demand(self):
        expected = mes("064083", 750)
        separate = mes("", 150, confirmed=False)
        separate["Qtd. atendida"] = 0
        result = model([expected, separate], [move("062069", 750)])
        lots = result["lot_items"].set_index("lote")
        self.assertEqual(lots.loc["064083", "pendente"], 0)
        self.assertEqual(lots.loc["064083", "pendente_demanda_produto"], 150)
        self.assertFalse(lots.loc["064083", "divergente"])
        self.assertTrue(lots.loc["064083", "divergencia_lote_informativa"])
        self.assertEqual(lots.loc["062069", "baixada"], 750)
        self.assertTrue(lots.loc["062069", "lote_somente_ops"])
        self.assertEqual(lots.loc["062069", "resultado_lote"], lot_conference.LOT_SWAP_CONFIRMED)
        self.assertEqual(lots.loc["", "resultado_lote"], stages.AGUARDANDO_SEPARACAO)
        self.assertIn("Demanda ainda não atendida na OP/produto: 150", lots.loc["064083", "detalhe_resultado_lote"])

    def test_partial_conference_of_900_and_separate_unseparated_item(self):
        item = mes("064083", 900)
        item["Código"] = "00010285"
        item["Qtd. atendida"] = 750
        actual_issue = {**move("062069", 750), "codigo": "00010285"}
        other = mes("", 300, confirmed=False)
        other["Código"] = "06000056"
        other["Qtd. atendida"] = 0
        result = model([item, other], [actual_issue])
        relevant = result["lot_items"].set_index(["codigo", "lote"])
        correct = relevant.loc[("00010285", "064083")]
        actual = relevant.loc[("00010285", "062069")]
        unseparated = relevant.loc[("06000056", "")]
        self.assertEqual((correct.necessaria, correct.separada, correct.conferida, correct.baixada, correct.pendente),
                         (900, 750, 750, 0, 0))
        self.assertEqual((correct.pendente_demanda_produto, actual.baixada), (150, 750))
        for row in (correct, actual):
            self.assertEqual(row.resultado_lote, lot_conference.LOT_SWAP_CONFIRMED)
            self.assertTrue(row.divergencia_lote_informativa)
            self.assertFalse(row.divergente)
        self.assertEqual(unseparated.resultado_lote, stages.AGUARDANDO_SEPARACAO)
        self.assertEqual(unseparated.pendente_demanda_produto, 300)
        self.assertEqual(reports.issue_rows(result, alerts_only=True), [])
        with BytesIO(reports.export_issues(result)) as data:
            wb = load_workbook(data, data_only=True)
            try:
                for row in wb.active.iter_rows(min_row=2):
                    if row[-1].value == lot_conference.LOT_SWAP_CONFIRMED:
                        self.assertTrue(row[-1].fill.fgColor.rgb.endswith("FFF3D6"))
            finally:
                wb.close()

    def test_unidentified_lot_still_requires_verification(self):
        item = mes("064083", 900)
        item["Qtd. atendida"] = 750
        result = model([item], [move("", 750)])
        relevant = result["lot_items"].set_index("lote")
        self.assertNotEqual(relevant.loc["064083", "resultado_lote"], lot_conference.LOT_SWAP_CONFIRMED)
        self.assertTrue(relevant.loc["064083", "divergente"])

    def test_real_00702282_shows_all_57_and_does_not_flag_exact_lot(self):
        result = model(
            [mes("061312", 4), mes("061306", 8)],
            [move("061312", 4), move("061306", 15),
             move("000000000", 31), move("065023", 7)]
        )
        rows = result["lot_items"].set_index("lote")
        self.assertEqual(rows["baixada"].sum(), 57)
        self.assertEqual(rows.loc["061312", "resultado_lote"], stages.PRODUTO_CONSUMIDO)
        self.assertFalse(rows.loc["061312", "divergente"])
        self.assertEqual(set(rows.loc[["061306", "000000000", "065023"], "resultado_lote"]),
                         {lot_conference.TOTAL_EXCESS})
        self.assertTrue(rows.loc[["061306", "000000000", "065023"], "divergente"].all())
        excel = load_workbook(BytesIO(reports.export_issues(result, trace=[("Relatório", "Baixas")])))
        try:
            ws = excel.active
            self.assertEqual(ws.freeze_panes, "B5")
            self.assertEqual(ws.auto_filter.ref, "A4:AD8")
            self.assertEqual(ws["A4"].font.name, "Calibri")
            self.assertTrue(ws["A4"].fill.fgColor.rgb.endswith(brand.HEADER))
            self.assertTrue(ws["A2"].fill.fgColor.rgb.endswith(brand.YELLOW))
            self.assertEqual(ws["A5"].alignment.indent, 1)
            self.assertTrue(ws["AD6"].fill.fgColor.rgb.endswith("FDE8E8"))
            self.assertIsNone(ws["AD5"].fill.patternType)
            self.assertIn(reports.TRACE_SHEET, excel.sheetnames)
        finally:
            excel.close()

    def test_quantity_matches_on_same_lot_without_full_conference(self):
        request = mes(LOT_A, 5)
        request["Qtd. atendida"] = 3
        result = model([request], [move(LOT_A, 5)], master={"condicao": "FINALIZADO"})
        row = result["lot_items"].iloc[0]
        self.assertEqual(row["resultado_lote"], lot_conference.CONFERENCE_NOTE)
        self.assertFalse(row["divergente"])

    def test_ops_only_net_return_remains_visible_without_fake_conference(self):
        result = model([mes(LOT_A, 5)], [move(LOT_A, 5), move(LOT_C, -2)])
        rows = result["lot_items"].set_index("lote")
        self.assertEqual(rows.loc[LOT_C, "baixada"], -2)
        self.assertEqual(rows.loc[LOT_C, "conferida"], 0)
        self.assertEqual(rows.loc[LOT_C, "resultado_lote"], lot_conference.NET_RETURN)
        self.assertTrue(rows.loc[LOT_C, "divergente"])
        self.assertEqual(rows.loc[LOT_A, "pendente_total_produto"], 2)

    def test_fixed_result_labels_group_different_error_quantities_in_excel(self):
        """A categoria é estável, mesmo com quantidades de excesso distintas."""
        cases = [
            (Decimal("1"), "BAIXA A MAIOR NESTE LOTE"),
            (Decimal("2"), "BAIXA A MAIOR NESTE LOTE"),
            (Decimal("11"), "BAIXA A MAIOR NESTE LOTE"),
            (Decimal("54"), "BAIXA A MAIOR NESTE LOTE"),
        ]
        for excess, expected in cases:
            with self.subTest(excesso=excess):
                label = lot_conference._result_category(
                    stages.BAIXA_LOTE_DIVERGENTE,
                    f"BAIXA A MAIOR NESTE LOTE ({excess}); DIVERGÊNCIA DE LOTE",
                    gross_missing=Decimal("0"), gross_excess=excess,
                    wrong_lots="DIVERGÊNCIA DE LOTE", ambiguity=False,
                )
                self.assertEqual(label, expected)
                self.assertNotIn("(", label)

        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 2), move(LOT_B, 3)],
        )
        table_labels = set(result["lot_items"]["resultado_lote"])
        excel_labels = {r[-1] for r in reports.issue_rows(result)}
        self.assertEqual(table_labels, excel_labels)
        self.assertEqual(table_labels, {lot_conference.LOT_SWAP_OK})
        wb = load_workbook(BytesIO(reports.export_issues(result)), data_only=True)
        try:
            worksheet = wb.active
            self.assertEqual(
                {worksheet["AD5"].value, worksheet["AD6"].value},
                table_labels,
            )
        finally:
            wb.close()

    def test_header_and_report_filter_count_each_lot_as_separate_product(self):
        result = model(
            [mes(LOT_A, 3), mes(LOT_B, 2)],
            [move(LOT_A, 2), move(LOT_B, 3)],
        )
        start, end = date(2026, 10, 1), date(2026, 10, 31)
        # Os dados da OP oriundos do FOR001 são ausentes na amostra:
        # o período de faturamento só pode incluir OP com data real.
        result["lot_ops"]["data_faturamento"] = "16/10/2026"
        result["ops"]["data_faturamento"] = "16/10/2026"
        filtered = reports.issue_rows(result, start, end)
        self.assertEqual(len(filtered), 2)
        self.assertEqual(
            {r[14] for r in filtered}, {LOT_A, LOT_B}
        )
        selected = reports.issue_rows(
            result, start, end, material_types={"MP"}
        )
        # Sem tipo cadastrado, não inventar que os materiais são MP.
        self.assertEqual(selected, [])


if __name__ == "__main__":
    unittest.main()
