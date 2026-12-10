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
