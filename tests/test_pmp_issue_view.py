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
    assert lots["123", "00000001"] == {"L1": Decimal(8)}


def test_counts_by_code_partial_and_excess():
    context = {"cliente": "A", "descricao": "P", "faturamento": "01/12/2026",
               "carregamento": "NI", "patio": "1"}
    plan = {"123": context, "456": context, "789": context}
    def item(code, needed, attended, conf, lot):
        return {"op": "123", "codigo": code, "necessaria": Decimal(needed),
                "atendida": Decimal(attended), "conferencia": conf, "reporte": conf, "lote": lot}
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
    assert "Baixa sem conferência" not in row["Resultado"]
    assert len(detail[detail["OP"] == "123"]) == 3
    assert "Sem referência no Geral" in summary.set_index("OP").loc["456", "Resultado"]
    assert "Sem referência no OPS" in summary.set_index("OP").loc["789", "Resultado"]


def test_difference_keeps_confirmed_shortage_and_distinguishes_partial_check():
    context = {"cliente": "A", "descricao": "P", "faturamento": "NI",
               "carregamento": "NI", "patio": "0"}
    plan = {"123": context, "456": context}
    general = [
        {"op": "123", "codigo": "00000001", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "reporte": "2026-12-02", "lote": "A"},
        {"op": "123", "codigo": "00000002", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "reporte": "2026-12-02", "lote": "B"},
        {"op": "456", "codigo": "00000003", "necessaria": Decimal(10),
         "atendida": Decimal(10), "conferencia": "2026-12-01", "reporte": "2026-12-02", "lote": "C"},
    ]
    amounts = {("123", "00000001"): Decimal(5), ("123", "00000002"): Decimal(7)}
    summary, details = calculate(plan, set(), general, amounts, {"123"}, {})
    by_code = details.set_index("Código")
    assert by_code.loc["00000001", "Diferença"] == 0
    assert by_code.loc["00000001", "Inconsistência"] == ""
    assert not by_code.loc["00000002", "Inconsistência"]
    assert "2 sem conferência registrada" in by_code.loc["00000002", "Baixa sem etapa"]
    assert by_code.loc["00000003", "Diferença"] == 10
    assert "sem referência no OPS" in by_code.loc["00000003", "Inconsistência"]
    assert summary.set_index("OP").loc["123", "Baixas sem etapa"] == 1
    assert summary.set_index("OP").loc["123", "Inconsistências"] == 0


class TestPmpIssueView(unittest.TestCase):
    def test_plan(self):
        test_plan_duplicates_and_dates()

    def test_tes(self):
        test_tes_excludes_only_three_codes()

    def test_counts(self):
        test_counts_by_code_partial_and_excess()

    def test_difference(self):
        test_difference_keeps_confirmed_shortage_and_distinguishes_partial_check()


class TestPmpCards(unittest.TestCase):
    def test_status_and_pagination(self):
        from pmp_issue_view import card_status, filter_orders, paged_orders
        import pandas as pd
        normal = {"Cliente": "Cliente A", "Descrição": "Painel", "Prioridade": "",
                  "Inconsistências": 0, "Demanda em aberto": False, "Sem referência Geral": False,
                  "Sem referência OPS": False}
        rows = [{**normal, "OP": f"{i:03d}"} for i in range(26)]
        rows[-1].update({"Prioridade": "ALTA", "Inconsistências": 2, "Baixas a maior": 2})
        rows[-2].update({"Sem referência OPS": True, "Inconsistências": 1})
        view = filter_orders(pd.DataFrame(rows), "cliente a", "Todas")
        self.assertEqual(view.iloc[0]["OP"], "025")
        cards1, page, total = paged_orders(view, 1)
        cards3, last, _ = paged_orders(view, 500)
        self.assertEqual((len(cards1), page, total, len(cards3), last), (12, 1, 3, 2, 3))
        self.assertEqual(card_status(rows[-1]), ("danger", "Baixa a maior: 2"))
        self.assertEqual(card_status(rows[-2]), ("warning", "Sem referência"))
        self.assertEqual(card_status(rows[0]), ("ok", "Sem divergência"))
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
         "Inconsistências":1,"Sem referência Geral":False,"Sem referência OPS":False,
         "Pend. baixa":int(op=="123"),"Baixas a maior":int(op=="456")}
    p.render_card(row, details, positions)
'''
        app = AppTest.from_string(source).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("html")), 0)
        self.assertIn("&lt;teste&gt;", app.markdown[0].value)
        self.assertIn("Pendência de baixa: 1", app.markdown[0].value)
        self.assertNotIn("Baixa a maior:", app.markdown[0].value)
        self.assertIn("Baixa a maior: 1", app.markdown[2].value)
        self.assertNotIn("Pendência de baixa:", app.markdown[2].value)
        self.assertEqual(app.button(key="fm_pmp_expand_123").label, "▾ Ver inconsistências")
        app.button(key="fm_pmp_expand_123").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.button(key="fm_pmp_expand_123").label, "▴ Recolher")
        self.assertEqual(len(app.get("html")), 1)
        html = app.get("html")[0].value
        self.assertIn("ITEM-DIVERGENTE", html)
        self.assertNotIn("ITEM-REGULAR", html)
        self.assertNotIn("OUTRA-OP", html)
        app.button(key="fm_pmp_expand_456").click().run()
        self.assertEqual(len(app.get("html")), 1)
        self.assertIn("OUTRA-OP", app.get("html")[0].value)
        self.assertNotIn("ITEM-DIVERGENTE", app.get("html")[0].value)
        app.button(key="fm_pmp_expand_456").click().run()
        self.assertEqual(len(app.get("html")), 0)


class TestReportAndLots(unittest.TestCase):
    def test_reporte_and_only_known_per_lot_differences(self):
        from datetime import date
        from pmp_issue_view import filter_orders, order_issue_table
        ctx = {"cliente": "A", "descricao": "Projeto", "faturamento": "NI",
               "carregamento": "NI", "patio": "0"}
        plan = {op: ctx for op in ("123", "456", "789", "999")}
        plan["123"] = {**ctx, "faturamento": "18/11/2026"}
        plan["456"] = {**ctx, "faturamento": "20/11/2026"}
        def row(op, sku, lot, qty, day=None):
            return {"op": op, "codigo": sku, "necessaria": Decimal(qty),
                    "atendida": Decimal(qty), "conferencia": "2026-11-28",
                    "reporte": day, "lote": lot}
        general = [row("123", "00000001", "0001", 6, "2026-11-29T10:40"),
                   row("123", "00000001", "0002", 10, "2026-11-30"),
                   row("456", "00000002", "0003", 4, "2026-11-30"),
                   {**row("789", "00000003", "0004", 6), "reportado": "SIM"},
                   {**row("999", "00000004", "0005", 6), "reportado": "SIM"}]
        own = {("123", "00000001"): {"0001": Decimal(4), "0002": Decimal(7)},
               ("456", "00000002"): {"0001": Decimal(4)},
               ("789", "00000003"): {"": Decimal(4)}}
        totals = {k: sum(v.values(), Decimal()) for k, v in own.items()}
        summary, details = calculate(plan, set(), general, totals, {"123","456","789"}, own,
                                     ops_first_dates={"123": "2026-11-29", "456": "2026-11-30"})
        main = summary.set_index("OP")
        self.assertEqual(main.at["123", "Data de reporte"], "2026-11-29")
        self.assertEqual(main.at["789", "Data de reporte"], "")
        self.assertEqual(main.at["456", "Inconsistências"], 0)  # troca sem diferença total
        search = filter_orders(summary, "", "Todas", (date(2026,11,18),))
        self.assertEqual(search["OP"].tolist(), ["123"])
        search = filter_orders(summary, "456", "Todas", (date(2026,11,18),date(2026,11,20)))
        self.assertEqual(search["OP"].tolist(), ["456"])
        self.assertTrue(filter_orders(summary, "", "Todas", (date(2026,11,30),)).empty)
        self.assertEqual(len(filter_orders(summary, "", "Todas")), 4)
        # A data do Geral em 30/11 não muda a primeira data do OPS em 29/11.
        self.assertEqual(filter_orders(summary, "", "Todas",
                                      report_range=(date(2026,11,29),))["OP"].tolist(), ["123"])
        self.assertEqual(set(filter_orders(summary, "", "Todas",
                                           report_range=(date(2026,11,30),))["OP"]), {"456"})
        self.assertEqual(filter_orders(summary, "", "Todas", (date(2026,11,18),),
                                      report_range=(date(2026,11,29),date(2026,11,30)))["OP"].tolist(), ["123"])
        self.assertTrue(filter_orders(summary, "", "Todas", (date(2026,11,20),),
                                     report_range=(date(2026,11,29),)).empty)
        by_op = details.set_index("OP")
        self.assertEqual(by_op.at["123", "Diferença"], 5)
        table = order_issue_table(details[details["OP"] == "123"], True)
        self.assertEqual(len(table), 1)
        self.assertEqual(table[["Solicitado", "Separado", "Conferido", "Baixado"]].iloc[0].tolist(),
                         [16.0, 16.0, 16.0, 11.0])
        conclusion = table.iloc[0]["Conclusão"]
        self.assertIn("0001 (falta 2)", conclusion)
        self.assertIn("0002 (falta 3)", conclusion)
        unknown = order_issue_table(details[details["OP"] == "999"], False)
        self.assertIsNone(unknown.iloc[0]["Baixado"])
        self.assertIn("não apurada", unknown.iloc[0]["Conclusão"])
        self.assertEqual(by_op.at["789", "Detalhes por lote"][0],
                         ("0004", 6.0, 0.0, None, None))
        self.assertIn("sem lote", by_op.at["789", "Nota de lote"])
        self.assertIn("sem referência", by_op.at["999", "Nota de lote"])

    def test_single_and_cross_lot_excess(self):
        from pmp_issue_view import lot_evidence
        rows, _ = lot_evidence({"0022": Decimal(10)}, {"0022": Decimal(7)}, True)
        self.assertEqual(rows, (("0022", 10.0, 7.0, 3.0, 0.0),))
        rows, _ = lot_evidence({"0022": Decimal(10)}, {"0033": Decimal(7)}, True)
        self.assertEqual(rows, (("0022", 10.0, 0.0, 10.0, 0.0),
                                ("0033", 0.0, 7.0, 0.0, 7.0)))

    def test_filter_and_lot_panel_through_streamlit(self):
        from datetime import date
        from streamlit.testing.v1 import AppTest
        program = '''
from unittest.mock import patch
from decimal import Decimal as D
import streamlit as st
from period_access import authenticate_admin
authenticate_admin(st.session_state, lambda *a, **k: [{"id": "test-admin", "role": "admin"}], "test", "fixture")
import pmp_issue_view as p
ctx={"cliente":"Teste","descricao":"Painel","faturamento":"NI",
     "carregamento":"NI","patio":"1"}
plan={"123":{**ctx,"faturamento":"18/11/2026"},"456":{**ctx,"faturamento":"20/11/2026"}}
general=[
 {"op":op,"codigo":"00000001","necessaria":D(5),"atendida":D(5),
  "conferencia":day,"reporte":day,"lote":lot}
 for op,day,lot in [("123","2026-11-29","0011"),("456","2026-11-30","0022")]
]
amounts={("123","00000001"):D(3),("456","00000001"):D(3)}
lots={("123","00000001"):{"0011":D(3)},("456","00000001"):{"0022":D(3)}}
snap=p.prepare_view(p.calculate(plan,set(),general,amounts,set(plan),lots,{"123":D("21.20"),"456":D("31.60")},
    ops_first_dates={"123":"2026-11-29","456":"2026-11-30"}))
with patch.object(p.browser, "mount", side_effect=lambda job: {"id": job["id"], "ok": True, "files": {}} if job else None), patch.object(p,"states",return_value=(("ops",7,"2026-11-30T11:00:00Z"),)), patch.object(p,"load",return_value=snap), patch.object(p,"catalog_prices",return_value=(None,{})):
 p.render()
'''
        app = AppTest.from_string(program).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe), 0)
        self.assertEqual(len(app.radio), 1)
        self.assertEqual([x.label for x in app.get("expander")],
                         ["Filtros", "Atualizar bases", "Exportar relatório"])
        self.assertTrue(any("Relatório de OPs V7" in x.value
                            for x in app.get("expander")[1].caption))
        self.assertFalse(any("TES" in x.value for x in app.caption))
        filters = app.get("expander")[0]
        self.assertFalse(filters.proto.expanded)
        self.assertEqual(filters.text_input(key="fm_pmp_query").label,
                         "Pesquisar OP, cliente ou descrição")
        self.assertEqual(filters.selectbox(key="fm_pmp_mode_v2").label, "Exibir OPs")
        self.assertEqual(len(filters.radio), 1)
        self.assertEqual(len(filters.date_input), 1)
        date_filter = app.date_input(key="fm_pmp_period")
        date_mode = app.radio(key="fm_pmp_period_mode")
        self.assertEqual(len(app.date_input), 1)
        self.assertEqual(date_filter.label, "Período")
        self.assertEqual(date_mode.options, ["Reporte", "Faturamento", "Ambos"])
        self.assertEqual(date_mode.value, "Faturamento")
        period = (date(2026,11,19),date(2026,11,30))
        date_filter.set_value(period).run()
        self.assertEqual([b.key for b in app.button if b.key.startswith("fm_pmp_expand_")],
                         ["fm_pmp_expand_456"])
        date_mode.set_value("Reporte").run()
        self.assertEqual(set(b.key for b in app.button if b.key.startswith("fm_pmp_expand_")),
                         {"fm_pmp_expand_123", "fm_pmp_expand_456"})
        date_mode.set_value("Ambos").run()
        self.assertEqual(app.date_input(key="fm_pmp_period").value, period)
        self.assertEqual(set(b.key for b in app.button if b.key.startswith("fm_pmp_expand_")),
                         {"fm_pmp_expand_123", "fm_pmp_expand_456"})
        date_filter.set_value((date(2026,11,29),date(2026,11,30))).run()
        self.assertEqual(set(b.key for b in app.button if b.key.startswith("fm_pmp_expand_")),
                         {"fm_pmp_expand_123", "fm_pmp_expand_456"})
        date_filter.set_value(()).run()
        date_mode.set_value("Faturamento").run()
        self.assertEqual([m.value for m in app.metric if m.label == "Baixa efetiva total"],
                         ["R$ 52,80"])
        # The summary must have six separate native Streamlit columns.
        columns = [column for column in app.get("column") if column.get("metric")]
        self.assertEqual(len(columns), 6)
        self.assertEqual([len(c.get("metric")) for c in columns], [1] * 6)
        self.assertEqual(columns[-2].get("metric")[0].label, "Baixa efetiva total")
        self.assertTrue(columns[-1].get("metric")[0].label.startswith("Baixa real "))
        date_filter.set_value((date(2026,11,18),date(2026,11,18))).run()
        self.assertFalse(app.exception)
        self.assertEqual([b.key for b in app.button if b.key.startswith("fm_pmp_expand_")],
                         ["fm_pmp_expand_123"])
        self.assertTrue(any("29/11/2026" in block.value for block in app.markdown))
        self.assertEqual([m.value for m in app.metric if m.label == "Baixa efetiva total"],
                         ["R$ 21,20"])
        app.button(key="fm_pmp_expand_123").click().run()
        self.assertFalse(app.exception)
        from bs4 import BeautifulSoup
        markup = next(node.value for node in app.get("html") if 'class="fm-prod"' in node.value)
        table = BeautifulSoup(markup, "html.parser").find("table")
        self.assertEqual([h.get_text() for h in table.select("thead th")], [
            "Código", "Material", "Solicitado", "Separado", "Conferido", "Baixado", "Conclusão",
        ])
        self.assertIn("Falta baixar: 2", table.select_one(".fm-prod-badge").get_text())
        self.assertEqual("Lote: 0011", table.select_one(".fm-prod-note").get_text())
        self.assertFalse(app.checkbox)

        app.button(key="fm_pmp_prepare_export").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("download_button")), 1)
        app.text_input(key="fm_pmp_query").set_value("inexistente").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Nenhuma OP" in x.value for x in app.info))
        self.assertEqual([x.label for x in app.get("expander")],
                         ["Filtros", "Atualizar bases", "Exportar relatório"])


    def test_footer_arrows_page_forward_and_back(self):
        from streamlit.testing.v1 import AppTest
        program = """
from decimal import Decimal as D
from pmp_issue_view import calculate, prepare_view, render_cards
ctx={"cliente":"Teste","descricao":"Painel","faturamento":"NI","carregamento":"NI","patio":"0"}
orders={str(i).zfill(3):ctx for i in range(13)}
summary, details, positions=prepare_view(calculate(orders,set(),[],{},set(),{}))
render_cards(summary, details, positions)
"""
        app = AppTest.from_string(program).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key="fm_pmp_previous").disabled)
        self.assertFalse(app.button(key="fm_pmp_next").disabled)
        self.assertEqual([b.key for b in app.button[-2:]], ["fm_pmp_previous", "fm_pmp_next"])
        app.button(key="fm_pmp_next").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key="fm_pmp_next").disabled)
        self.assertEqual([b.key for b in app.button if b.key.startswith("fm_pmp_expand_")],
                         ["fm_pmp_expand_012"])
        app.button(key="fm_pmp_previous").click().run()
        self.assertEqual(len([b for b in app.button if b.key.startswith("fm_pmp_expand_")]), 12)
        self.assertTrue(app.button(key="fm_pmp_previous").disabled)


    def test_only_open_items_with_a_code_are_displayed(self):
        import pandas as pd
        from pmp_issue_view import order_issue_table
        rows = pd.DataFrame([
            {"Código": "00000001", "Diferença": 2.0, "Baixado": 3, "Inconsistência": "Falta de baixa"},
            {"Código": "00000002", "Diferença": 0.0, "Baixado": 5, "Inconsistência": ""},
            {"Código": "  ", "Diferença": 3.0, "Baixado": 0, "Inconsistência": "Falta de baixa"},
            {"Código": None, "Diferença": None, "Baixado": None, "Inconsistência": ""},
            {"Código": "00000003", "Diferença": None, "Baixado": 4,
             "Inconsistência": "Baixa sem referência no Geral"},
        ])
        table = order_issue_table(rows, True)
        self.assertEqual(table["Código"].tolist(), ["00000001", "00000003"])


    def test_cost_uses_signed_total_not_unit_cost_or_duplicate(self):
        from pmp_issue_view import cost_column
        header = {"B":"Ord Producao", "C":"Tipo RE/DE", "D":"Produto", "F":"Quantidade",
                  "H":"Custo Unitario", "I":"Custo", "J":"Documento", "K":"DT Emissao",
                  "L":"Custo Stand.", "M":"TotalSTD", "N":"Lote", "O":"TP Movimento",
                  "P":"Custo"}
        self.assertEqual(cost_column(header), "I")
        self.assertIsNone(cost_column({"I":"Custo","P":"Custo"}))
        def row(op, tes, qty, actual, duplicate):
            return {"B":op,"C":"RE0","D":"00000001","F":qty,"H":"99",
                    "I":actual,"K":"2026-11-30","N":"0001","O":tes,"P":duplicate}
        rows = [("OPS", 1, header, False)] + [
            ("OPS", i, r, False) for i, r in enumerate([
                row("123","520","3","9,97","9,97"),
                row("123","550","-1","-2,25","2,25"),
                row("123","010","1","6000","6000"),
                row("456","550","2",None,"2000"),
                row("789","520","1","0","0"),
            ], 2)
        ]
        _, seen, _, real, missing = parse_ops(rows, with_cost=True)
        self.assertEqual(seen, {"123","456","789"})
        self.assertEqual(real, {"123":Decimal("7.72"),"789":Decimal("0")})
        self.assertEqual(missing, {"456":1})

    def test_predicted_cost_partial_and_actual_money_format(self):
        from pmp_issue_view import cost_summary, money_text
        context = {"cliente":"A","descricao":"P","faturamento":"NI","carregamento":"NI","patio":"0"}
        plan = {op:context for op in ("123","456","789")}
        def material(op, code, qty):
            return {"op":op, "codigo":code, "necessaria":Decimal(qty),
                    "atendida":Decimal(qty), "conferencia":"2026-11-30", "lote":"0001"}
        summary, _ = calculate(plan, set(), [
            material("123","00000001","4"), material("123","00000001","2.5"),
            material("123","00000002","10"), material("456","00000001","1")
        ], {}, {"123","456"}, {}, {"123":Decimal("675.17")}, {"123":1,"456":2},
            prices={"00000001":120.4})
        main = summary.set_index("OP")
        self.assertEqual(main.at["123","Valor previsto"], Decimal("782.60"))
        self.assertEqual(main.at["123","Materiais sem preço"], 1)
        self.assertEqual(main.at["123","Valor real"], Decimal("675.17"))
        self.assertEqual(main.at["123","Movimentos sem custo"], 1)
        self.assertIsNone(main.at["456","Valor real"])
        self.assertIsNone(main.at["789","Valor real"])
        box = cost_summary(main.loc["123"])
        self.assertIn("R$ 782,60", box)
        self.assertIn("R$ 675,17", box)
        self.assertNotIn("sem preço", box)
        self.assertNotIn("sem custo", box)
        self.assertEqual(money_text(Decimal("1000.005")), "R$ 1.000,01")

    def test_separation_estimate_uses_only_material_level_separation_gap(self):
        from pmp_issue_view import cost_summary, money_text
        D = Decimal
        context = {"cliente":"A","descricao":"P","faturamento":"NI","carregamento":"NI","patio":"0"}
        plan = {op: context for op in ["101", "102", "103", "104"]}
        def material(op, code, needed, separated, checked=False):
            return dict(op=op,codigo=code,necessaria=D(needed),atendida=D(separated),
                        conferencia="2026-11-30" if checked else "",lote="0012")
        summary, details = calculate(
            plan, set(), [
                material("101", "A", "7", "4", True),
                material("101", "A", "5", "4", True),
                material("101", "B", "2", "3"),
                material("101", "C", "3", "3"),
                material("101", "D", "2.75", "1.50", True),
                material("101", "E", "2", "0"),
                material("102", "E", "3", "1", True),
                material("103", "A", "4", "4", True),
            ], {("101", "A"): D(4), ("101", "F"): D(50)}, {"101", "103"}, {},
            {"101": D("48.90")}, prices={"A": D("10"), "B": D("10"),
            "C": D("100"), "D": D("2.004"), "F": D("1000")})
        box = summary.set_index("OP")
        self.assertEqual(box.at["101","Valor previsto a separar"], D("42.505"))
        self.assertEqual(money_text(box.at["101","Valor previsto a separar"]), "R$ 42,51")
        self.assertEqual(box.at["101","Valor real"], D("48.90"))
        self.assertEqual(box.at["101","Pend. separação"], 3)
        self.assertIn("<small>Pendente separar</small>", cost_summary(box.loc["101"]))
        self.assertIn("R$ 42,51", cost_summary(box.loc["101"]))
        self.assertIn("<small>Pendente separar</small>", cost_summary(box.loc["102"]))
        self.assertIn("<strong>—</strong>", cost_summary(box.loc["102"]))
        self.assertNotIn("<small>Pendente separar</small>", cost_summary(box.loc["103"]))
        self.assertNotIn("<small>Pendente separar</small>", cost_summary(box.loc["104"]))
        self.assertEqual(details[details["Código"].eq("C")].iloc[0]["Pendência da demanda"], "Conferir 3")


    def test_open_demand_separate_from_real_issue_or_missing_reference(self):
        from pmp_issue_view import card_status, effective_total, filter_orders, order_issue_table
        ctx = {"cliente":"A","descricao":"Painel","faturamento":"18/11/2026",
               "carregamento":"NI","patio":"0"}
        def row(op, code, req, sep, checked=True):
            return {"op":op, "codigo":code, "necessaria":Decimal(req), "atendida":Decimal(sep),
                    "conferencia":"2026-11-18" if checked else "",
                    "reporte":"2026-11-19" if checked else "", "lote":"000000002"}
        plan = {op:ctx for op in ("123","456","789","999","888")}
        items = [row("123","00000001",10,7), row("123","00000001",1,1,False),
                 row("123","00000002",2,2), row("456","00000001",10,7),
                 row("789","00000001",10,0,False), row("999","00000001",4,4),
                 row("888","00000001",5,5), row("888","00000002",2,2,False)]
        amount = {("123","00000001"):Decimal(7), ("123","00000002"):Decimal(2),
                  ("456","00000001"):Decimal(4), ("999","00000001"):Decimal(4),
                  ("888","00000001"):Decimal(5)}
        real = {"123":Decimal("71.10"), "456":Decimal("42.20"),
                "999":Decimal("44.05"), "888":Decimal("18.25")}
        summary, details = calculate(plan, set(), items, amount, {"123","456","999","888"}, {}, real)
        indexed = summary.set_index("OP")
        self.assertEqual(card_status(indexed.loc["123"]), ("warning", "Demanda em aberto"))
        self.assertEqual(card_status(indexed.loc["888"]), ("warning", "Demanda em aberto"))
        self.assertEqual(card_status(indexed.loc["456"]), ("warning", "Pendência de baixa: 1"))
        self.assertEqual(card_status(indexed.loc["789"]), ("warning", "Demanda em aberto"))
        self.assertEqual(card_status(indexed.loc["999"]), ("ok", "Sem divergência"))
        open_view = filter_orders(summary, "", "Demanda em aberto")
        self.assertEqual(set(open_view["OP"]), {"123","456","789","888"})
        self.assertEqual(effective_total(open_view["Valor real"]), Decimal("131.55"))
        table = order_issue_table(details[details["OP"] == "123"], True, demand_open=True)
        self.assertEqual(table["Código"].tolist(), ["00000001"])
        self.assertEqual(table["Conclusão"].tolist(), ["Separar 3 · Conferir 1"])
        self.assertEqual(filter_orders(summary, "", "Sem divergência")["OP"].tolist(), ["999"])
        self.assertIsNone(effective_total([None, float("nan")]))


from bs4 import BeautifulSoup
import pandas as pd

from op_products_table import COLUMNS, render_products_table


class ProductTableTest(unittest.TestCase):
    def test_preserves_four_quantities_and_wraps_all_lot_notes(self):
        df = pd.DataFrame([
            ("001", "Barramento", Decimal("1234.010002"), 10, 10, 3,
             "Falta de baixa: 7 · Lote(s): 01 (falta 1); 02 (falta 6) · Outro lote já baixado"),
            ("002", "Borne", 2, 2, 2, 4, "Baixado acima do conferido: 2 · Lote(s): 062887"),
            ("003", "Módulo", 20, 12, 12, 12, "Separar 8"),
            ("004", "Referência", 4, 0, pd.NA, None, "Baixa não apurada"),
        ], columns=COLUMNS)
        original = df.copy(deep=True)
        s = BeautifulSoup(render_products_table(df), "html.parser")
        self.assertEqual([x.get_text() for x in s.select("thead th")], list(COLUMNS))
        self.assertEqual([x["class"][0] for x in s.select("tbody tr")],
                         ["fm-prod-missing", "fm-prod-excess", "fm-prod-open", "fm-prod-neutral"])
        self.assertEqual(s.select_one("tbody th").get_text(), "001")
        self.assertIn("1.234,010002", s.select_one(".fm-prod-q0").get_text())
        self.assertIn("—", s.select("tbody tr")[-1].select_one(".fm-prod-q3").get_text())
        self.assertEqual([x.get_text() for x in s.select("tbody tr")[0].select(".fm-prod-note")],
                         ["Lote: 01 (falta 1)", "Lote: 02 (falta 6)", "Outro lote já baixado"])
        self.assertEqual(s.select_one(".fm-prod-open .fm-prod-badge").get_text(), "Separar 8")
        pd.testing.assert_frame_equal(df, original)

    def test_orientation_prioritizes_actions_without_repeating_card_status(self):
        df = pd.DataFrame([
            ("001", "Material", 12, 9, 8, 7, "Separar 3 · Conferir 1"),
            ("002", "Material", 4, 3, 2, 1,
             "Falta de baixa: 1 · Lote(s) OPS: L001; L002 · Pendência apontada no Geral: Separar 1"),
        ], columns=COLUMNS)
        soup = BeautifulSoup(render_products_table(df), "html.parser")
        a, b = soup.select(".fm-prod-orientation")
        self.assertEqual([n.get_text() for n in a.select(".fm-prod-badge")], ["Separar 3", "Conferir 1"])
        self.assertNotIn("Demanda em aberto", a.get_text())
        self.assertEqual([n.get_text() for n in b.select(".fm-prod-lot")], ["Lote OPS: L001", "Lote OPS: L002"])
        self.assertEqual(b.select_one(".fm-prod-next").get_text(), "Também pendente: Separar 1")

    def test_source_data_is_text_not_markup(self):
        df = pd.DataFrame([("<img src=x>", "<em>Descrição</em>", 5, 5, 5, 3,
                            "Lote <b>001</b>: falta 2")], columns=COLUMNS)
        s = BeautifulSoup(render_products_table(df), "html.parser")
        self.assertIsNone(s.find(["img", "em", "b"]))
        self.assertIn("<img src=x>", s.get_text())
        self.assertEqual(s.select_one(".fm-prod-note").get_text(), "Lote: <b>001</b>")
        self.assertEqual(render_products_table(df.iloc[:0]), "")


class TestMaterialReportGate(unittest.TestCase):
    def test_unreported_and_partially_reported_materials_are_separate(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from ops_conferencia_export import export_workbook
        from pmp_issue_view import card_status, order_issue_table

        op = "123"
        context = dict(cliente="A", descricao="P", faturamento="NI",
                       carregamento="NI", patio="0")
        def row(code, lot, need, attended, report="", flag="NÃO"):
            return dict(op=op, codigo=code, lote=lot, necessaria=Decimal(need),
                        atendida=Decimal(attended), conferencia="2026-12-01",
                        reporte=report, reportado=flag)

        first, second, third = "00000001", "00000002", "00000003"
        general = [row(first, "A", 52, 50), row(second, "B", 20, 20, "2026-12-02"),
                   row(second, "C", 30, 30), row(third, "D", 1, 1)]
        amounts = {(op, second): Decimal(17)}
        lots = {(op, second): {"B": Decimal(17)}}
        summary, details = calculate({op: context}, set(), general, amounts, {op}, lots)
        items = details.set_index("Código")
        self.assertTrue(pd.isna(items.at[first, "Diferença"]))
        self.assertEqual(items.at[first, "Pendência da demanda"], "Separar 2")
        self.assertEqual(items.at[second, "Conferido (inferido)"], 50)
        self.assertEqual(items.at[second, "Reportado (inferido)"], 20)
        self.assertEqual(items.at[second, "Diferença"], 3)
        self.assertEqual(items.at[second, "Detalhes por lote"], (("B", 20.0, 17.0, 3.0, 0.0),))
        table = order_issue_table(details, True).set_index("Código")
        self.assertEqual(table.index.tolist(), [first, second])
        self.assertEqual(table.at[first, "Conclusão"], "Separar 2")
        self.assertEqual(summary.at[0, "Inconsistências"], 1)
        from pmp_issue_view import issue_count_label
        self.assertEqual(issue_count_label(details), "1 pendência de baixa · 1 material a separar")
        wb = load_workbook(BytesIO(export_workbook(summary, details)))
        items_xlsx = list(wb["Materiais"].values)[4:]
        self.assertEqual(len(items_xlsx), 2)
        missing = [r for r in items_xlsx if r[3] == "Falta baixar"]
        self.assertEqual([(r[1], r[4], r[6]) for r in missing], [(second, "B", 3)])
        without_ops, detail = calculate({op: context}, set(), general[:1], {}, set(), {})
        self.assertEqual(card_status(without_ops.iloc[0]), ("warning", "Demanda em aberto"))
        self.assertEqual(order_issue_table(detail, False).iloc[0]["Conclusão"], "Separar 2")


class FirstOpsReportDateTest(unittest.TestCase):
    def test_first_date_is_from_earliest_valid_ops_row_without_changing_issue_gate(self):
        from datetime import date
        from pmp_issue_view import filter_orders

        head = {"B": "Ord Producao", "C": "Tipo RE/DE", "D": "Produto", "F": "Quantidade",
                "I": "Custo", "K": "DT Emissao", "N": "Lote", "O": "TP Movimento"}
        rows = [("OPS", 1, head, False)]
        for line, (op, day, tes, qty) in enumerate([
            ("123", "2026-12-08", "520", 5), ("123", "inválida", "520", 2),
            ("123", "02/12/2026", "010", 99), ("123", "2026-12-05", "520", 2),
            ("456", None, "520", 1), ("456", "0", "020", 1),
        ], 2):
            rows.append(("OPS", line, {"B": op, "C": "RE0", "D": "00000001", "F": qty,
                                        "I": "1", "K": day, "N": "01", "O": tes}, False))
        ops = parse_ops(rows, with_cost=True, with_movements=True)
        self.assertEqual(ops[-1], {"123": "2026-12-02"})
        self.assertEqual(ops[0]["123", "00000001"], Decimal(9))
        ctx = dict(cliente="A", descricao="P", faturamento="NI", carregamento="NI", patio="0")
        general = [
            {"op": op, "codigo": "00000001", "necessaria": Decimal(10), "atendida": Decimal(9),
             "conferencia": "2026-12-01", "reporte": "2026-12-09" if op == "456" else "",
             "lote": "01"} for op in ("123", "456")
        ]
        summary, details = calculate({"123": ctx, "456": ctx}, set(), general, *ops)
        self.assertEqual(summary.set_index("OP").loc["456", "Data de reporte"], "")
        self.assertTrue(pd.isna(details.set_index("OP").loc["123", "Diferença"]))
        self.assertEqual(details.set_index("OP").loc["456", "Diferença"], 8)
        self.assertEqual(filter_orders(summary, "", "Todas",
                                       report_range=(date(2026,12,2),))["OP"].tolist(), ["123"])
        self.assertTrue(filter_orders(summary, "", "Todas",
                                      report_range=(date(2026,12,5),date(2026,12,9))).empty)


class BrowserOpsUpdateRegression(unittest.TestCase):
    def test_ops_union_date_filter_and_guarded_report_review(self):
        from datetime import date
        from io import BytesIO
        from openpyxl import load_workbook
        from ops_conferencia_export import export_workbook
        from pmp_issue_view import card_status, filter_orders, merge_ops, order_issue_table

        d = Decimal
        hdr = {"B":"Ord Producao", "C":"Tipo RE/DE", "D":"Produto", "F":"Quantidade",
               "I":"Custo", "J":"Documento", "K":"DT Emissao", "N":"Lote", "O":"TP Movimento"}
        def source(specs):
            lines = [("OPS", 1, hdr, False)]
            for n,(op,code,doc,day,qty) in enumerate(specs, 2):
                lines.append(("OPS", n, {"B":op, "C":"RE1", "D":code, "F":qty, "I":qty,
                                          "J":doc, "K":day, "N":"01", "O":"999"}, False))
            return parse_ops(lines, with_cost=True, with_movements=True, with_ledger=True)
        op, old, bill, uninformed = "010", "020", "030", "040"
        code, other, review = "00000001", "00000002", "00000003"
        central = source([(op,code,"DOC0","2026-12-04",2),(old,code,"OLD","2026-11-25",4)])
        manual = source([(op,code,"DOC0","2026-12-04",2),(op,code,"DOC1","2026-12-04",3)])
        ops = merge_ops(central, manual)
        self.assertEqual(ops[0][op, code], d(5))
        self.assertEqual(ops[3][op], d(5))
        self.assertEqual(ops[0][old, code], d(4))
        self.assertEqual(len(merge_ops(ops,manual)[-1]), 3)
        corrected = source([(op,code,"DOC0","2026-12-04",1),
                            (op,code,"DOC0","2026-12-04",2)])
        self.assertEqual(merge_ops(ops,corrected)[0][op,code],d(6))


        def plan_row(day="NI"):
            return dict(cliente="X", descricao="Y", faturamento=day, carregamento="NI", patio="0")
        plan = {op:plan_row(), old:plan_row("04/12/2026"), bill:plan_row("04/12/2026"), uninformed:plan_row()}
        def item(order, sku, qty, reported=False):
            return dict(op=order, codigo=sku, lote="01", necessaria=d(qty), atendida=d(qty),
                        conferencia="2026-12-01", reportado="SIM" if reported else "")
        general = [item(op, code, 6), item(op, other, 1, True), item(op, review, 2), item(old, code, 4),
                   item(uninformed, code, 2)]
        summary, details = calculate(plan, set(), general, *ops)
        q = (date(2026,12,4),)
        self.assertEqual(set(filter_orders(summary,"","Todas",q,report_range=q,either_date=True).OP), {op,old,bill})
        self.assertEqual(filter_orders(summary,"","Todas",report_range=q).OP.tolist(),[op])
        self.assertEqual(set(filter_orders(summary,"","Todas",q).OP),{old,bill})
        self.assertEqual(summary.set_index("OP").loc[op,"Validações de reporte"],2)
        self.assertEqual(summary.set_index("OP").loc[op,"Inconsistências"],1)
        table = order_issue_table(details.loc[details.OP.eq(op)],True).set_index("Código")
        self.assertIn("Possível falta: 1",table.at[code,"Conclusão"])
        self.assertIn("Possível falta: 2",table.at[review,"Conclusão"])
        self.assertNotIn("Validar reporte",card_status(summary.set_index("OP").loc[uninformed])[1])
        book = load_workbook(BytesIO(export_workbook(summary.loc[summary.OP.eq(op)],details)))
        rows=list(book["Materiais"].values)[4:]
        self.assertEqual({(r[1],r[3],r[6],r[8]) for r in rows},
                         {(other,"Falta baixar",1,None),(code,"Validar antes",None,1),(review,"Validar antes",None,2)})

    def test_excesso_conferido_sem_reporte_explicito(self):
        from decimal import Decimal as D
        from pmp_issue_view import calculate, filter_orders, order_issue_table
        from ops_conferencia_export import export_workbook
        from openpyxl import load_workbook
        from io import BytesIO

        op, unreleased = "26031201001", "26031201002"
        code, outside, short = "00702404", "00701201", "00701202"
        context = dict(cliente="X", descricao="Y", faturamento="NI", carregamento="NI", patio="0")
        def item(order, sku, qty):
            return dict(op=order, codigo=sku, lote="064123", necessaria=D(qty),
                        atendida=D(qty), conferencia="2026-12-09", reporte="")
        amounts = {(op, code):D(2), (op, outside):D(1), (op, short):D(1), (unreleased,code):D(2)}
        moves = {(op,code):(("2026-12-09", "DOC", "RE1", "999", "064123", D(2)),)}
        summary, details = calculate(
            {op: context, unreleased: context}, set(),
            [item(op,code,1), item(op,short,2), item(unreleased,code,1)],
            amounts, {op,unreleased}, {(op,code):{"064123":D(2)}}, ops_movements=moves,
        )
        self.assertEqual(filter_orders(summary, "", "Baixa a maior").OP.tolist(), [op])
        self.assertEqual(filter_orders(summary, "", "Baixa fora da OP").OP.tolist(), [op])
        self.assertTrue(filter_orders(summary, "", "Pendência de baixa").empty)
        self.assertEqual(summary.set_index("OP").at[op, "Validações de reporte"], 1)
        detail = details[details.OP.eq(op)].set_index("Código")
        self.assertEqual(detail.at[code,"Diferença"], -1)
        self.assertFalse(detail.at[code,"Revisão de reporte"])
        self.assertIn("Excesso líquido: 1", order_issue_table(details[details.OP.eq(op)],True)
                      .set_index("Código").at[code,"Conclusão"])
        book = load_workbook(BytesIO(export_workbook(summary[summary.OP.eq(op)], details)))
        self.assertIn((code, "Baixa a maior", "064123", 1),
                      {(r[1], r[3], r[4], r[7]) for r in list(book["Materiais"].values)[4:]})

    def test_registered_issue_without_separation_or_check_is_process_only(self):
        from decimal import Decimal as D
        from io import BytesIO
        from openpyxl import load_workbook
        from pmp_issue_view import calculate, card_statuses, filter_orders, order_issue_table
        from ops_conferencia_export import export_workbook

        op, a, b = "12345678001", "00000011", "00000022"
        ctx = dict(cliente="Teste", descricao="Conjunto", faturamento="NI", carregamento="NI", patio="0")
        general = [
            dict(op=op, codigo=sku, lote="01", necessaria=D(3), atendida=D(separated),
                 conferencia="", reporte="")
            for sku, separated in [(a, 0), (b, 3)]
        ]
        amounts = {(op,a):D(2),(op,b):D(3)}
        lots = {(op,a):{"01":D(2)},(op,b):{"01":D(3)}}
        summary, details = calculate({op:ctx}, set(), general, amounts, {op}, lots)
        row = summary.iloc[0]
        self.assertEqual(row["Baixas sem etapa"], 2)
        self.assertEqual(row["Validações de reporte"], 0)
        self.assertEqual(row["Pend. baixa"], 0)
        self.assertEqual(row["Baixas a maior"], 0)
        self.assertEqual(card_statuses(row), [("warning", "Baixa sem separação/conferência: 2")])
        self.assertEqual(filter_orders(summary,"","Baixa sem separação/conferência").OP.tolist(), [op])
        self.assertTrue(filter_orders(summary,"","Validar reporte/baixa").empty)
        table = order_issue_table(details, True).set_index("Código")
        self.assertIn("sem separação e conferência", table.loc[a,"Conclusão"])
        self.assertIn("sem conferência", table.loc[b,"Conclusão"])
        out = load_workbook(BytesIO(export_workbook(summary,details)), read_only=True)
        materials = list(out["Materiais"].values)[4:]
        self.assertEqual({r[3] for r in materials}, {"Revisar fluxo"})
        self.assertTrue(all(r[6:9] == (None,None,None) for r in materials))
        out.close()

    def test_full_issue_with_partial_check_is_not_excess(self):
        from decimal import Decimal as D
        from io import BytesIO
        from openpyxl import load_workbook
        from pmp_issue_view import calculate, filter_orders, order_issue_table
        from ops_conferencia_export import export_workbook

        op, normal, explicit, excess = "12345678002", "00000001", "00000002", "00000003"
        ctx = dict(cliente="Teste", descricao="Painel", faturamento="NI", carregamento="NI", patio="0")
        rows = [
            dict(op=op, codigo=sku, lote="L1", necessaria=D(100), atendida=D(checked),
                 conferencia="2026-12-09", reporte="2026-12-09" if reported else "")
            for sku, checked, reported in [(normal, 80, False), (explicit, 80, True), (excess, 100, True)]
        ]
        amounts = {(op,normal):D(100), (op,explicit):D(100), (op,excess):D(110)}
        lots = {key:{"L1":qty} for key,qty in amounts.items()}
        positive_report = {(op,normal):(("2026-12-09","A","RE1","999","L1",D(100)),)}
        summary, detail = calculate({op:ctx},set(),rows,amounts,{op},lots,ops_movements=positive_report)
        self.assertEqual(summary.iloc[0]["Baixas sem etapa"], 2)
        self.assertEqual(summary.iloc[0]["Baixas a maior"], 1)
        self.assertTrue(filter_orders(summary,"","Pendência de baixa").empty)
        table=order_issue_table(detail,True).set_index("Código")
        for sku in (normal,explicit):
            self.assertIn("20 sem conferência registrada", table.at[sku,"Conclusão"])
            self.assertNotIn("a maior", table.at[sku,"Conclusão"])
        self.assertIn("Excesso líquido: 10", table.at[excess,"Conclusão"])
        book=load_workbook(BytesIO(export_workbook(summary,detail)),read_only=True)
        material={r[1]:r for r in list(book["Materiais"].values)[4:]}
        self.assertEqual(material[normal][3], "Revisar fluxo")
        self.assertEqual(material[normal][6:9], (None,None,None))
        self.assertEqual(material[excess][3], "Baixa a maior")
        self.assertEqual(material[excess][7], 10)
        book.close()

class TestMonthlyIssue(unittest.TestCase):
    def test_monthly_actual_uses_emission_not_first_report_and_preserves_accumulated(self):
        from datetime import date
        from pmp_issue_view import summarize_ops, select_issue_month, monthly_total, issue_month, cost_summary
        D = Decimal
        op = "26030801001"
        ctx = {"cliente":"A","descricao":"P","faturamento":"23/12/2026","carregamento":"NI","patio":"0"}
        def entry(code, day, qty, cost, tes="999", kind="RE1", doc="d"):
            return ((op, code, doc, day, kind, tes, "000001"),
                    (D(qty), None if cost is None else D(cost), cost is None, code, "UN"))
        ledger = [
            entry("00000001","2026-10-29","98","16654.62"),
            entry("00000002","2026-12-28","2","9500.82","550","RE0"),
            entry("00000002","2026-12-31","-1","-100","550","DE0"),
            entry("00000003","2027-01-01","1","10"),
            entry("00000004","2026-12-01","1","99999","010","PR0"),
        ]
        parsed = summarize_ops(ledger)
        summary, detail = calculate({op:ctx},set(),[],*parsed)
        self.assertEqual(summary.iloc[0]["Valor real"], D("26065.44"))
        december = select_issue_month(summary,date(2026,12,1))
        self.assertEqual(monthly_total(december),D("9400.82"))
        self.assertEqual(december.iloc[0]["Materiais baixados mês"],1)
        self.assertEqual(december.iloc[0]["Itens baixa mês"][0]["Quantidade líquida"],D(1))
        self.assertEqual(december.iloc[0]["Valor real"],D("26065.44"))
        self.assertEqual(monthly_total(select_issue_month(summary,date(2026,10,1))),D("16654.62"))
        self.assertEqual(monthly_total(select_issue_month(summary,date(2026,11,1))),D(0))
        self.assertEqual(issue_month((date(2026,10,29),date(2026,10,30))),date(2026,10,1))
        self.assertIn("Baixa real 12/2026",cost_summary(december.iloc[0]))
        self.assertIn("R$ 9.400,82",cost_summary(december.iloc[0]))
        self.assertNotIn("materiais movimentados", cost_summary(december.iloc[0]))
        for bad in (entry("00000005","","1","20"),entry("00000005","2026-12-02","1",None)):
            s,_ = calculate({op:ctx},set(),[],*summarize_ops(ledger+[bad]))
            bad_view = select_issue_month(s,date(2026,12,1))
            self.assertIsNone(monthly_total(bad_view))
            self.assertIn("não apurado",bad_view.iloc[0]["Aviso baixa mês"])
