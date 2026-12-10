
from decimal import Decimal as D
from unittest import TestCase

from pmp_issue_view import calculate, card_status, filter_orders, order_issue_table, parse_ops


class TestOpsReview(TestCase):
    def setUp(self):
        header = {"B": "Ord Producao", "C": "Tipo RE/DE", "D": "Produto", "E": "Descricao",
                  "F": "Quantidade", "G": "UM", "I": "Custo", "J": "Documento",
                  "K": "DT Emissao", "N": "Lote", "O": "TP Movimento"}
        data = [
            ("123", "00000001", "RE0", "520", 2, "2026-10-31", "062887", "0001"),
            ("123", "00000001", "RE1", "999", 2, "2026-11-06", "000000000", "0002"),
            ("456", "00000003", "RE0", "520", 2, "2026-11-01", "0003", "0003"),
            ("456", "00000004", "RE1", "999", 7, "2026-11-01", "0004", "0004"),
            ("789", "00000005", "RE1", "999", 750, "2026-11-10", "062069", "0005"),
            ("789", "00000005", "RE0", "520", 150, "2026-11-30", "064083", "0006"),
            ("999", "00000006", "RE0", "520", 5, "2026-11-30", "0007", "0007"),
        ]
        rows = [("OPS", 1, header, False)]
        for i, (op, code, kind, tes, qty, day, lot, doc) in enumerate(data, 2):
            rows.append(("OPS", i, {"B": op, "C": kind, "D": code, "E": "PEÇA",
                                    "F": qty, "G": "UN", "I": "1.00", "J": doc, "K": day,
                                    "N": lot, "O": tes}, False))
        def general(op, code, need, sep, lot, verified=True):
            return {"op": op, "codigo": code, "necessaria": D(need), "atendida": D(sep),
                    "conferencia": "2026-11-30" if verified else "",
                    "reportado": "SIM" if verified else "NÃO", "lote": lot}
        raw = [general("123", "00000001", 2, 2, "000000000"),
               general("123", "00000002", 5, 0, "ABC", False),
               general("456", "00000003", 2, 2, "0003"),
               general("789", "00000005", 900, 750, "064083"),
               general("999", "00000006", 5, 5, "0008")]
        ctx = dict(cliente="Teste", descricao="Teste", faturamento="NI", carregamento="NI", patio="NI")
        self.summary, self.details = calculate(
            {op: ctx for op in ("123", "456", "789", "999")}, set(), raw,
            *parse_ops(rows, with_cost=True, with_movements=True),
        )

    def test_outside_material_is_not_missing_order_reference_or_quantity_error(self):
        s = self.summary.set_index("OP").loc["456"]
        self.assertEqual(s["Inconsistências"], 0)
        self.assertEqual(card_status(s), ("outside", "Baixa fora da OP: 1"))
        self.assertTrue(filter_orders(self.summary, "", "Sem referência nas bases").empty)
        self.assertEqual(filter_orders(self.summary, "", "Baixa fora da OP").OP.tolist(), ["456"])
        self.assertNotIn("456", filter_orders(self.summary, "", "Sem divergência").OP.tolist())
        only = self.details[self.details["Código"] == "00000004"].iloc[0]
        self.assertEqual((only["Material"], only["Unidade"], only["Baixado"]), ("PEÇA", "UN", 7.0))

    def test_documented_two_movements_and_other_pending_lines_are_retained(self):
        d = self.details[self.details.OP == "123"].set_index("Código")
        borne = d.loc["00000001"]
        self.assertEqual(borne["Baixado"], 4)
        self.assertIn("31/10/2026 · 0001 · RE0/TES 520 · lote 062887: 2", borne["Movimentos OPS"])
        self.assertIn("06/11/2026 · 0002 · RE1/TES 999 · lote 000000000: 2", borne["Movimentos OPS"])
        self.assertIn("Possível duplicidade", borne["Observação OPS"])
        t = order_issue_table(self.details[self.details.OP == "123"], True).set_index("Código")
        self.assertIn("Excesso líquido: 2", t.loc["00000001", "Conclusão"])
        self.assertIn("062887 (2 a mais)", t.loc["00000001", "Conclusão"])
        self.assertEqual(t.loc["00000002", "Conclusão"], "Separar 5")

    def test_partial_completion_not_described_as_above_request(self):
        t = order_issue_table(self.details[self.details.OP == "789"], True).iloc[0]
        self.assertEqual((t["Solicitado"], t["Conferido"], t["Baixado"]), (900, 750, 900))
        self.assertIn("150 sem conferência registrada", t["Conclusão"])
        self.assertNotIn("Excesso", t["Conclusão"])
        self.assertNotIn("Separar 150", t["Conclusão"])
        self.assertNotIn("duplicidade", t["Conclusão"])

    def test_outside_issue_and_open_demand_share_card_and_filters(self):
        from pmp_issue_view import card_statuses, issue_count_label

        ctx = dict(cliente="Teste", descricao="Painel", faturamento="NI",
                   carregamento="NI", patio="NI")
        op = "26007201001"
        general = [dict(op=op, codigo="00000583", necessaria=D(3), atendida=D(1),
                        conferencia="2026-12-04", reporte="2026-12-04",
                        reportado="SIM", lote="065387")]
        summary, details = calculate({op: ctx}, set(), general,
                                     {(op, "00000583"): D(1), (op, "00100628"): D(4)},
                                     {op}, {})
        self.assertEqual(card_statuses(summary.iloc[0]), [
            ("outside", "Baixa fora da OP: 1"), ("warning", "Demanda em aberto"),
        ])
        self.assertEqual(issue_count_label(details), "1 baixa fora da OP · 1 material a separar")
        for mode in ("Baixa fora da OP", "Demanda em aberto"):
            self.assertEqual(filter_orders(summary, "", mode)["OP"].tolist(), [op])
        self.assertTrue(filter_orders(summary, "", "Pendência de baixa").empty)
        self.assertTrue(filter_orders(summary, "", "Sem referência nas bases").empty)

        # Com uma OP inteira ausente do Geral, a falta de referência é real,
        # mesmo se houver movimentos no relatório de OPs.
        missing, _ = calculate({op: ctx}, set(), [],
                               {(op, "00100628"): D(4)}, {op}, {})
        self.assertEqual(filter_orders(missing, "", "Sem referência nas bases")["OP"].tolist(), [op])

    def test_same_quantity_different_lot_is_an_observation(self):
        t = order_issue_table(self.details[self.details.OP == "999"], True).iloc[0]
        self.assertEqual(self.summary.set_index("OP").loc["999", "Inconsistências"], 0)
        self.assertIn("Lote divergente", t["Conclusão"])



    def test_mixed_statuses_are_independent_and_only_shortfall_is_pending(self):
        from pmp_issue_view import card_statuses, issue_count_label

        ctx = dict(cliente="Teste", descricao="Painel", faturamento="NI",
                   carregamento="NI", patio="NI")
        # 123: todos os três casos; 456: somente excesso; 789: somente fora da OP.
        general = [dict(op=op, codigo=code, necessaria=D(5), atendida=D(5),
                        conferencia="2026-12-01", reporte="2026-12-01",
                        reportado="SIM", lote="001")
                   for op, code in (("123", "A"), ("123", "B"), ("456", "A"), ("789", "A"))]
        amounts = {("123", "A"): D(3), ("123", "B"): D(7), ("123", "C"): D(2),
                   ("456", "A"): D(6), ("789", "A"): D(5), ("789", "C"): D(1)}
        plan = {op: ctx for op in ("123", "456", "789")}
        summary, details = calculate(plan, set(), general, amounts, set(plan), {})
        op = summary.set_index("OP").loc["123"]
        self.assertEqual(card_statuses(op), [
            ("warning", "Pendência de baixa: 1"),
            ("danger", "Baixa a maior: 1"),
            ("outside", "Baixa fora da OP: 1"),
        ])
        expected = {"Pendência de baixa": {"123"}, "Baixa a maior": {"123", "456"},
                    "Baixa fora da OP": {"123", "789"}}
        for mode, orders in expected.items():
            self.assertEqual(set(filter_orders(summary, "", mode)["OP"]), orders)
        self.assertEqual(issue_count_label(details[details["OP"].eq("123")]),
                         "1 pendência de baixa · 1 baixa a maior · 1 baixa fora da OP")


class TestPeriodStatusOptions(TestCase):
    def test_streamlit_options_follow_date_type_and_reset_unavailable_status(self):
        from datetime import date

        from streamlit.testing.v1 import AppTest

        app = AppTest.from_string("""
from datetime import date
import pandas as pd
import streamlit as st
from pmp_issue_view import order_period_scope, render_order_mode

base = {
    'Inconsistências': 1, 'Sem referência Geral': False, 'Sem referência OPS': False,
    'Demanda em aberto': False,
}
summary = pd.DataFrame([
    {**base, 'DT FAT.': '01/12/2026', 'Data de reporte': '2026-11-01',
     'Pend. baixa': 0, 'Baixas a maior': 1},
    {**base, 'DT FAT.': '03/12/2026', 'Data de reporte': '2026-12-01',
     'Pend. baixa': 1, 'Baixas a maior': 0},
])
kind = st.radio("Datas", ("Faturamento", "Reporte", "Ambos"))
period = st.date_input("Período", value=())
scoped = order_period_scope(
    summary, billing_range=period if kind != "Reporte" else (),
    report_range=period if kind != "Faturamento" else (), either_date=kind == "Ambos",
)
render_order_mode(st, scoped, period_selected=bool(period))
""").run()
        self.assertFalse(app.exception)
        self.assertIn("Baixa fora da OP", app.selectbox[0].options)
        self.assertNotIn("Com divergência de quantidade", app.selectbox[0].options)
        app.date_input[0].set_value((date(2026, 12, 1), date(2026, 12, 1))).run()
        self.assertEqual(app.selectbox[0].options,
                         ["Todas", "Baixa a maior"])
        app.selectbox[0].select("Baixa a maior").run()
        app.radio[0].set_value("Ambos").run()
        self.assertFalse(app.exception)
        self.assertIn("Pendência de baixa", app.selectbox[0].options)
        self.assertEqual(app.selectbox[0].value, "Baixa a maior")
        app.radio[0].set_value("Reporte").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox[0].options,
                         ["Todas", "Pendência de baixa"])
        self.assertEqual(app.selectbox[0].value, "Todas")
        app.date_input[0].set_value((date(2026, 12, 5), date(2026, 12, 7))).run()
        self.assertEqual(app.selectbox[0].options, ["Todas"])
        app.date_input[0].set_value(()).run()
        self.assertIn("Baixa fora da OP", app.selectbox[0].options)
        self.assertNotIn("Com divergência de quantidade", app.selectbox[0].options)
