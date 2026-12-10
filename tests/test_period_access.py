from datetime import date
from unittest import TestCase

from streamlit.testing.v1 import AppTest

from period_access import (ADMIN_KEY, ADMIN_SECONDS, authenticate_admin,
                           is_admin, month_bounds, public_month_rows, reset_access_state)


class PeriodAccessTests(TestCase):
    def test_authority_comes_only_from_admin_response(self):
        session = {"admin": True, "role": "admin"}
        self.assertFalse(is_admin(session))
        self.assertFalse(authenticate_admin(session, lambda *_, **kw: [{"id":"1","role":"user"}],
                                            "test", "fixture", now=0))
        self.assertFalse(authenticate_admin(session, lambda *_, **kw: [],
                                            "test", "fixture", now=0))
        self.assertTrue(authenticate_admin(session, lambda *_, **kw: [{"id":"1","role":"admin"}],
                                           "test", "fixture", now=0))
        self.assertEqual(session[ADMIN_KEY], ("1", ADMIN_SECONDS))
        self.assertTrue(is_admin(session, now=ADMIN_SECONDS-1))
        self.assertFalse(is_admin(session, now=ADMIN_SECONDS))

    def test_month_rollover_and_public_selection(self):
        self.assertEqual(month_bounds(date(2028, 2, 20)),
                         (date(2028, 2, 1), date(2028, 2, 29)))
        self.assertEqual(month_bounds(date(2027, 1, 1)),
                         (date(2027, 1, 1), date(2027, 1, 31)))
        self.assertEqual(public_month_rows([{"competencia":"2026-11-01"}, {"competencia":"2026-12-01"},
                                            {"competencia":"2027-01-01"}, {}], date(2026,12,10)),
                         [{"competencia":"2026-12-01"}])

    def test_leaving_admin_clears_exports_and_previous_filters(self):
        session = {"fm_mov_history": b"private", "fm_reports_ready": b"private",
                   "cb_month": date(2026, 1, 1), "unrelated": 42}
        reset_access_state(session)
        self.assertEqual(session, {"unrelated": 42})

    def test_report_period_is_fixed_until_admin_login_and_after_logout(self):
        app = AppTest.from_string("""
import streamlit as st
from datetime import date
from period_access import render_access
import reports_ui
render_access(st, lambda *a, **k: [{"id":"test","role":"admin"}])
start,end,key = reports_ui._date_controls(date(2001,1,1))
st.write(str(start))
""").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.radio)
        self.assertFalse(any(m.value == "2001-01-01" for m in app.markdown))
        app.text_input[0].set_value("test")
        app.text_input[1].set_value("fixture")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("Histórico completo", app.radio[0].options)
        self.assertTrue(any(m.value == "2001-01-01" for m in app.markdown))
        app.button(key="fm_admin_logout").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.radio)
        self.assertFalse(any(m.value == "2001-01-01" for m in app.markdown))

    def test_guest_kardex_scope_ignores_history_in_url_and_session(self):
        app = AppTest.from_string("""
from datetime import date
from unittest.mock import patch
import streamlit as st
import pandas as pd
import movement_analysis_ui as ui
st.query_params["mes"] = "2026-11"
st.session_state.fm_mov_period = "TODO O HISTÓRICO"
frame=pd.DataFrame({"competencia":["2026-11","2026-12","2027-01"],"armazem":["S2","S2","S2"]})
with patch.object(ui, "business_today", return_value=date(2026,12,10)):
    st.write(ui._context(frame, [], [])["competencia"].tolist())
""").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.selectbox)
        self.assertEqual(app.json[0].value, '["2026-12"]')

    def test_guest_ops_cards_hide_other_months_even_with_old_filter_in_session(self):
        app = AppTest.from_string("""
from datetime import date
from unittest.mock import patch
import pandas as pd
import streamlit as st
import pmp_issue_view as ui
st.session_state.fm_pmp_period = (date(2026,11,1), date(2026,11,30))
frame = pd.DataFrame({"OP":["100","200","300","400"],
    "DT FAT.":["30/11/2026","10/12/2026","01/01/2027",""],
    "Data de reporte":["2026-12-03","", "2027-01-02", ""],
    "Valor real":[1,2,3,4],
    **{col:[0,0,0,0] for _,col in ui.METRICS}})
def print_ops(view, *args, **kwargs):
    st.write("OPs: " + ", ".join(view["OP"]))
with patch.object(ui, "month_bounds", return_value=(date(2026,12,1), date(2026,12,31))), \
     patch.object(ui, "states", return_value=()), patch.object(ui, "catalog_prices", return_value=(None,{})), \
     patch.object(ui, "load", return_value=(frame,pd.DataFrame(),{})), \
     patch.object(ui, "render_order_mode", return_value="Todas"), patch.object(ui, "filter_orders", side_effect=lambda frame,*a:frame), \
     patch.object(ui, "render_cards", side_effect=print_ops), patch.object(ui, "exports", side_effect=print_ops):
    ui.render_view()
""").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.date_input)
        self.assertEqual([m.value for m in app.markdown if m.value.startswith("OPs:")],
                         ["OPs: 100, 200", "OPs: 100, 200"])

    def test_guest_exact_order_shows_only_one_historical_card_without_export(self):
        app = AppTest.from_string("""
from datetime import date
from unittest.mock import patch
import pmp_issue_view as ui
ctx = {"cliente":"Fixture","descricao":"Painel","faturamento":"19/11/2026",
       "carregamento":"NI","patio":"0"}
orders = {"99000000001":ctx, "99000000002":ctx,
          "99000000003":{**ctx, "faturamento":"10/12/2026"}}
snap = ui.prepare_view(ui.calculate(orders,set(),[],{},set(),{}))
with patch.object(ui,"month_bounds",return_value=(date(2026,12,1),date(2026,12,31))), patch.object(ui,"states",return_value=()), patch.object(ui,"load",return_value=snap), patch.object(ui,"catalog_prices",return_value=(None,{})):
    ui.render_view()
""").run()
        def cards():
            return [b.key for b in app.button if b.key and b.key.startswith("fm_pmp_expand_")]

        def lookup(number):
            app.text_input(key="fm_pmp_exact_op_number").set_value(number)
            next(b for b in app.button if b.label == "Consultar OP").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.metric)
            self.assertFalse(app.get("download_button"))
            self.assertNotIn("Exportar relatório", [e.label for e in app.get("expander")])

        self.assertEqual(cards(), ["fm_pmp_expand_99000000003"])
        lookup("99000000001")
        self.assertEqual(cards(), ["fm_pmp_expand_99000000001"])
        app.button(key="fm_pmp_expand_99000000001").click().run()
        self.assertTrue(any("19/11/2026" in c.value for c in app.caption))
        self.assertEqual(cards(), ["fm_pmp_expand_99000000001"])
        app.button(key="fm_pmp_exact_op_back").click().run()
        self.assertEqual(cards(), ["fm_pmp_expand_99000000003"])
        for value in ("990000", "99000000001, 99000000002", "99000000099", ""):
            lookup(value)
            self.assertEqual(cards(), [])
            app.button(key="fm_pmp_exact_op_back").click().run()

    def test_public_ops_workbook_filters_both_sheets_and_masks_prior_billing(self):
        from io import BytesIO
        from openpyxl import load_workbook
        import ops_conferencia_export as export
        from test_ops_conferencia_export import fixtures, sheet_rows

        summary, details = fixtures()
        summary.loc[:, "Data de reporte"] = "2026-11-30"
        summary.loc[summary["OP"].eq("00123401"), "DT FAT."] = "21/11/2026"
        summary.loc[summary["OP"].eq("00123402"), "DT FAT."] = "22/11/2026"
        summary.loc[summary["OP"].eq("00123402"), "Data de reporte"] = "2026-12-04"
        month = date(2026, 12, 1), date(2026, 12, 31)
        payload = export.export_workbook(summary, details, public_period=month,
                                         context="histórico reservado")
        with BytesIO(payload) as file:
            book = load_workbook(file)
            rows = {r["OP"]: r for r in sheet_rows(book["OPs Geral"])}
            material_ops = {r["OP"] for r in sheet_rows(book["Materiais"])}
            self.assertNotIn("00123401", rows)
            self.assertNotIn("00123401", material_ops)
            self.assertIn("00123402", material_ops)
            self.assertIsNone(rows["00123402"]["Faturamento"])
            self.assertNotIn("histórico reservado", book["OPs Geral"]["A2"].value)
            book.close()
        book = load_workbook(BytesIO(export.export_workbook(summary, details)))
        self.assertIn("00123401", {r["OP"] for r in sheet_rows(book["OPs Geral"])})
        book.close()

    def test_classic_public_issue_excel_never_exports_old_invoice_or_period(self):
        from io import BytesIO
        from openpyxl import load_workbook
        import pandas as pd
        import reports

        model = {
            "ops": pd.DataFrame([
                {"op":"100", "data_faturamento":"10/11/2026", "nota_fiscal":"NF-ANTIGA-100"},
                {"op":"200", "data_faturamento":"09/12/2026", "nota_fiscal":"NF-ATUAL-200"},
                {"op":"300", "data_faturamento":"18/11/2026", "nota_fiscal":"NF-ANTIGA-300"},
            ]),
            "items": pd.DataFrame([{"op":op, "codigo":"1"} for op in ("100","200","300")]),
            "general": [{"op":"100","separacao":"2026-12-02"}],
            "movements": [],
            "history_meta": [{"periodo_inicio":"2026-01-01", "periodo_fim":"2026-12-10"}],
        }
        with self.assertRaisesRegex(ValueError, "única competência"):
            reports.export_issues(model, None, None, public_month=True)
        start, end = date(2026,12,1), date(2026,12,31)
        book = load_workbook(BytesIO(reports.export_issues(
            model, start, end, include_activity=True, public_month=True,
            trace=[("Período", "12/2026")],
        )))
        selected = {r[0]: r for r in list(book.worksheets[0].values)[4:]}
        self.assertEqual(set(selected), {"100", "200"})
        self.assertIsNone(selected["100"][reports.OP_COLUMNS.index("Nota fiscal")])
        self.assertIsNone(selected["100"][reports.OP_COLUMNS.index("Faturamento")])
        self.assertEqual(selected["200"][reports.OP_COLUMNS.index("Nota fiscal")], "NF-ATUAL-200")
        self.assertFalse(any("Cobertura de movimentos" in str(r) for r in book.worksheets[1].values))
        book.close()

    def test_public_opening_uses_only_confirmed_prior_close_in_workbook(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from closing_dashboard import opening_stock_rows
        from reports import export_stock

        previous, current = "2026-12-01", "2027-01-01"
        def summary(month, amount):
            return {"competencia":month,"dimensao":"TOTAL","chave":"TOTAL","valor_total":amount,
                    "private_metadata":"not included"}
        old_base = {"competencia":previous,"importado_em":"confirmed-version",
                    "status":"VALIDO","linhas_validas":2,"linhas_invalidas":0}
        records = {previous:{"importado_em":"confirmed-version","modo":"MANUAL"}}
        raw = [summary("2026-11-01", 99), summary(previous, 100),
               {"competencia":previous,"dimensao":"PRODUTO","chave":"not included","valor_total":77},
               summary(current, 130)]
        month = date(2027,1,1)
        self.assertFalse(opening_stock_rows(month, [old_base], raw, {}))
        opening = opening_stock_rows(month, [old_base], raw, records)
        self.assertEqual(len(opening), 1)
        self.assertEqual(opening[0]["valor_total"], 100)
        self.assertNotIn("private_metadata", opening[0])
        book = load_workbook(BytesIO(export_stock(
            [raw[-1]], [{"competencia":current}], month, date(2027,1,31), opening=opening)))
        rows = list(book["Evolução Mensal"].values)[4:]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:4], ("01/2027", 100, 130, 30))
        self.assertFalse(any("not included" in str(row) for ws in book for row in ws.values))
        book.close()
