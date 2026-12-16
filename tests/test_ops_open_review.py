from datetime import date
from unittest import TestCase
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest
import central_movement_auto as auto
import issue_check_ui as ui
from test_central_movement_auto import _parsed, _oprow, allow

TODAY = date(2026, 12, 16)
ENTRY = dict(token="v23|2026-12-16T09:00:00Z", current=True, applied=False, meta={"version": 23})
CLOSED = lambda: ["2026-11"]
PROGRAM = """
import streamlit as st
from issue_check_ui import render_ops_feeder
from period_access import ADMIN_KEY
st.session_state[ADMIN_KEY] = ("adm", float("inf"))
render_ops_feeder(read_closed_months=lambda: ["2026-11"])
"""


class OpsOpenReview(TestCase):
    def test_contingency_896_identical_records_produces_receipt_without_resave(self):
        december = [_oprow("2026-12-04" if i < 448 else "2026-12-15", op=str(i))
                    for i in range(896)]
        vig = _parsed([_oprow("2026-11-30"), *december], ops=True)
        annual = _parsed([_oprow("2026-01-03"), _oprow("2026-11-30", q="999"),
                          *[{**row, "quantidade": "1.00", "linha_origem": 9999} for row in december]],
                         ops=True)
        with patch.object(auto.feeds, "parse_current_source", return_value=annual), \
             patch.object(auto.ops, "load", return_value=vig), \
             patch.object(auto.ops, "read_meta", return_value=vig["meta"]), \
             patch.object(auto.ops, "save") as save, \
             patch.object(auto.feeds, "verify_current"), \
             patch.object(auto.feeds, "mark_applied") as receipt:
            self.assertIn("0 movimentos novos", auto._sync_ops(ENTRY, TODAY, CLOSED, allow))
            save.assert_not_called()
            receipt.assert_called_once_with("ops", ENTRY, 896)

    def test_manual_import_by_op_refuses_to_erase_november_of_same_op(self):
        previous = _parsed([_oprow("2026-11-30"), _oprow("2026-12-04")], ops=True)
        new = _parsed([_oprow("2026-12-04", q="2")], ops=True)
        with self.assertRaisesRegex(auto.ReviewRequired, "competência encerrada"):
            auto.assert_ops_periods_open(new, previous, "op", CLOSED)
        auto.assert_ops_periods_open(new, previous, "period", CLOSED)

    def test_central_review_entry_excludes_november_and_requires_confirmation(self):
        closed, old, new = _oprow("2026-11-30"), _oprow("2026-12-04"), _oprow("2026-12-04", q="2")
        previous = _parsed([closed, old], ops=True)
        raw = _parsed([_oprow("2026-01-12"), {**closed, "quantidade": "50"}, new], ops=True)
        raw["meta"].update(movimentos_sem_lote=0, outros_movimentos_ignorados=0)

        def save(parsed, *, expected_previous_sha):
            self.assertEqual(expected_previous_sha, previous["meta"]["sha256"])
            self.assertEqual(parsed["rows"], [new])
            candidate = auto.ops.plan_period_replace(parsed, previous)
            self.assertIn(closed, candidate["candidate"]["rows"])
            return {"saved": True, "meta": candidate["candidate"]["meta"], "impact": candidate["impact"]}

        with patch("period_access.business_today", return_value=TODAY), \
             patch.object(auto.feeds, "state_or_empty", return_value={"ops": ENTRY}), \
             patch.object(auto.feeds, "load_parsed", return_value=raw), \
             patch.object(auto.feeds, "verify_current"), \
             patch.object(auto.feeds, "mark_applied") as receipt, \
             patch.object(ui, "_ops_meta", MagicMock(return_value=previous["meta"])), \
             patch.object(ui, "_ops_snapshot", MagicMock(return_value=previous)), \
             patch.object(auto.ops, "load", return_value=previous), \
             patch.object(auto.ops, "save", side_effect=save) as writer:
            new_scoped = auto.load_open_ops(ENTRY, TODAY, CLOSED)
            with self.assertRaisesRegex(auto.ReviewRequired, "Revise em Configurações"):
                auto.apply_open_ops(new_scoped, ENTRY, TODAY, CLOSED, allow)
            writer.assert_not_called()
            receipt.assert_not_called()

            app = AppTest.from_string(PROGRAM, default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertIn("vigentes ausentes ou alterados", " ".join(x.value for x in app.caption))
            self.assertTrue(app.button(key="fm_issue_ops_save").disabled)
            self.assertEqual(app.dataframe[0].value["Data"].tolist(), ["2026-12-04"] * 2)
            next(box for box in app.checkbox if box.label.startswith("CONFIRMO A SUBSTITUIÇÃO")).check().run()
            self.assertFalse(app.button(key="fm_issue_ops_save").disabled)
            app.button(key="fm_issue_ops_save").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            writer.assert_called_once()
            receipt.assert_called_once_with("ops", ENTRY, 1)
