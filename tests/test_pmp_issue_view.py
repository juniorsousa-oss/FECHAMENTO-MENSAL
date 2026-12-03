from decimal import Decimal
import unittest

from pmp_issue_view import calculate, parse_ops, parse_plan


def plan_row(op, billing=None, loading=None, client="CLIENTE"):
    row = [None] * 20
    row[0], row[2], row[3] = op, client, "PRODUTO"
    row[17], row[18], row[19] = billing, loading, 5
    return row


def test_plan_duplicates_and_dates():
    h = plan_row("ORDEM PRODUÇÃO", "DT FAT.", "DT CARREGAMENTO", "CLIENTE")
    plan, conflicts = parse_plan([h, plan_row("123", "01/11/2026", client="A"),
                                  plan_row("123", "02/11/2026", "03/11/2026", "B")])
    assert len(plan) == 1
    assert plan["123"]["cliente"] == "B"
    assert plan["123"]["carregamento"] == "03/11/2026"
    assert conflicts == {"123"}


def test_tes_excludes_only_three_codes():
    header = {"B": "Ord Producao", "C": "Tipo RE/DE", "D": "Produto",
              "F": "Quantidade", "K": "DT Emissao", "N": "Lote", "O": "TP Movimento"}
    rows = [("OPS", 2, header, None)]
    for i, tes in enumerate(("010", "020", "040", "520", "550", "999", "777"), 3):
        rows.append(("OPS", i, {"B": "123", "C": "RE0", "D": "00000001",
                                "F": 2, "K": "2026-12-01", "N": "L1", "O": tes}, None))
    quantities, seen, lots = parse_ops(rows)
    assert quantities["123", "00000001"] == Decimal(8)
    assert seen == {"123"}
    assert lots["123", "00000001"] == {"L1"}


def test_counts_by_code_partial_and_excess():
    context = {"cliente": "A", "descricao": "P", "faturamento": "01/12/2026",
               "carregamento": "NI", "patio": "1"}
    plan = {"123": context, "456": context, "789": context}
    def item(code, needed, attended, conf, lot):
        return {"op": "123", "codigo": code, "necessaria": Decimal(needed),
                "atendida": Decimal(attended), "conferencia": conf, "lote": lot}
    general = [item("00000001", 5, 5, "2026-12-01", "A"),
               item("00000001", 5, 5, "2026-12-01", "B"),
               item("00000002", 4, 4, "2026-12-01", "C"),
               item("00000003", 3, 3, "", "D")]
    amounts = {("123", "00000001"): Decimal(11),
               ("123", "00000002"): Decimal(2),
               ("123", "00000003"): Decimal(3),
               ("456", "00000004"): Decimal(1)}
    summary, detail = calculate(plan, set(), general, amounts, {"123", "456"}, {})
    row = summary.set_index("OP").loc["123"]
    assert row["Itens totais"] == 3
    assert row["Separados"] == 3
    assert row["Conferidos"] == 2
    assert row["Baixados"] == 2
    assert row["Pend. baixa"] == 1
    assert row["Prioridade"] == "ALTA"
    assert "Baixa parcial" in row["Resultado"]
    assert "Baixa excedente" in row["Resultado"]
    assert "Baixa sem conferência" in row["Resultado"]
    assert len(detail[detail["OP"] == "123"]) == 3
    assert "Sem referência no Geral" in summary.set_index("OP").loc["456", "Resultado"]
    assert "Sem referência no OPS" in summary.set_index("OP").loc["789", "Resultado"]


def test_difference_is_against_confirmed_not_requested():
    context = {"cliente": "A", "descricao": "P", "faturamento": "NI",
               "carregamento": "NI", "patio": "0"}
    plan = {"123": context, "456": context}
    general = [
        {"op": "123", "codigo": "00000001", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "lote": "A"},
        {"op": "123", "codigo": "00000002", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "lote": "B"},
        {"op": "456", "codigo": "00000003", "necessaria": Decimal(10),
         "atendida": Decimal(10), "conferencia": "2026-12-01", "lote": "C"},
    ]
    amounts = {("123", "00000001"): Decimal(5), ("123", "00000002"): Decimal(7)}
    summary, details = calculate(plan, set(), general, amounts, {"123"}, {})
    by_code = details.set_index("Código")
    assert by_code.loc["00000001", "Diferença"] == 0
    assert by_code.loc["00000001", "Inconsistência"] == ""
    assert by_code.loc["00000002", "Diferença"] == -2
    assert by_code.loc["00000003", "Diferença"] == 10
    assert "sem referência no OPS" in by_code.loc["00000003", "Inconsistência"]
    assert summary.set_index("OP").loc["123", "Inconsistências"] == 1


class TestPmpIssueView(unittest.TestCase):
    def test_plan(self):
        test_plan_duplicates_and_dates()

    def test_tes(self):
        test_tes_excludes_only_three_codes()

    def test_counts(self):
        test_counts_by_code_partial_and_excess()

    def test_difference(self):
        test_difference_is_against_confirmed_not_requested()


class TestPmpCards(unittest.TestCase):
    def test_status_and_pagination(self):
        from pmp_issue_view import card_status, filter_orders, paged_orders
        import pandas as pd
        normal = {"Cliente": "Cliente A", "Descrição": "Painel", "Prioridade": "",
                  "Inconsistências": 0, "Sem referência Geral": False,
                  "Sem referência OPS": False}
        rows = [{**normal, "OP": f"{i:03d}"} for i in range(26)]
        rows[-1].update({"Prioridade": "ALTA", "Inconsistências": 2})
        rows[-2].update({"Sem referência OPS": True, "Inconsistências": 1})
        view = filter_orders(pd.DataFrame(rows), "cliente a", "Todas")
        self.assertEqual(view.iloc[0]["OP"], "025")
        cards1, page, total = paged_orders(view, 1)
        cards3, last, _ = paged_orders(view, 500)
        self.assertEqual((len(cards1), page, total, len(cards3), last), (12, 1, 3, 2, 3))
        self.assertEqual(card_status(rows[-1], False), ("danger", "2 divergências"))
        self.assertEqual(card_status(rows[-2], True), ("warning", "Sem referência"))
        self.assertEqual(card_status(rows[0], False), ("ok", "Sem divergência"))
        self.assertEqual(len(filter_orders(view, "", "Sem divergência")), 24)

    def test_card_shows_only_own_differences_after_opening(self):
        from streamlit.testing.v1 import AppTest
        source = '''
import pandas as pd
import streamlit as st
import pmp_issue_view as p
details = pd.DataFrame([
    {"OP":"123","Código":"ITEM-DIVERGENTE","Material":"A","Conferido (inferido)":5,
     "Baixado":3,"Diferença":2,"Inconsistência":"Falta de baixa"},
    {"OP":"123","Código":"ITEM-REGULAR","Material":"B","Conferido (inferido)":4,
     "Baixado":4,"Diferença":0,"Inconsistência":""},
    {"OP":"456","Código":"OUTRA-OP","Material":"C","Conferido (inferido)":4,
     "Baixado":6,"Diferença":-2,"Inconsistência":"Baixa acima da conferência"},
])
positions = details.groupby("OP",sort=False).indices
for op in ("123","456"):
    row={"OP":op, "Cliente":"Empresa <teste>", "Descrição":"Painel","DT FAT.":"NI",
         "DT CARREGAMENTO":"01/12/2026","Dias parado pátio":1,"Itens totais":2,
         "Separados":2,"Conferidos":2,"Baixados":1,
         "Inconsistências":1,"Sem referência Geral":False,"Sem referência OPS":False}
    p.render_card(row, details, positions, False)
'''
        app = AppTest.from_string(source).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe), 0)
        self.assertIn("&lt;teste&gt;", app.markdown[0].value)
        app.button(key="fm_pmp_expand_123").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe), 1)
        self.assertEqual(app.dataframe[0].value["Código"].tolist(), ["ITEM-DIVERGENTE"])
        app.button(key="fm_pmp_expand_456").click().run()
        self.assertEqual(len(app.dataframe), 1)
        self.assertEqual(app.dataframe[0].value["Código"].tolist(), ["OUTRA-OP"])
        app.button(key="fm_pmp_expand_456").click().run()
        self.assertEqual(len(app.dataframe), 0)
