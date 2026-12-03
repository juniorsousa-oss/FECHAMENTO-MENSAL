import unittest
from unittest.mock import patch

import pmp_browser_sources as browser
import pmp_issue_view as view


class Uploaded:
    def __init__(self, name, content):
        self.name, self.content = name, content

    def getvalue(self):
        return self.content


def parse(key, payload):
    if not payload["raw"].startswith(b"PK"):
        raise ValueError("Incompatível")
    return key, payload["raw"]


class BrowserSourceTests(unittest.TestCase):
    def test_payload_round_trip_retains_exact_files_on_new_session(self):
        files, parsed = browser.pack_uploaded(
            {"ops": Uploaded("relatório.xltx", b"PK ops"), "for001": None}, parse
        )
        self.assertEqual(browser.restore_files(files, parse), parsed)
        files["ops"]["sha256"] = "incorrect"
        with self.assertRaisesRegex(ValueError, "integridade"):
            browser.restore_files(files, parse)

    def test_invalid_batch_does_not_create_a_partial_replacement(self):
        with self.assertRaisesRegex(ValueError, "Incompatível"):
            browser.pack_uploaded({"ops": Uploaded("ops.xlsx", b"PK data"),
                                   "for001": Uploaded("plano.xlsx", b"invalid")}, parse)
        with patch.object(browser, "MAX_RAW", 5), self.assertRaisesRegex(ValueError, "48 MB"):
            browser.pack_uploaded({"ops": Uploaded("ops.xlsx", b"PK data")}, parse)

    def test_commit_only_on_matching_storage_ack_and_restore_in_independent_session(self):
        uploaded, parsed = browser.pack_uploaded({"ops": Uploaded("ops.xlsx", b"PK ops")}, parse)
        for operation, receipt, expected in [
            ("restore", {"ok": True, "files": uploaded}, parsed),
            ("save", {"ok": True}, parsed),
            ("save", {"ok": False}, {}),
            ("clear", {"ok": True}, {}),
        ]:
            with self.subTest(operation=operation, receipt=receipt):
                session = {}
                with patch.object(view.st, "session_state", session), patch.object(view, "parse_payload", side_effect=parse):
                    view.request_browser_action(operation, files=uploaded, staged=parsed)
                    job_id = session[view.BROWSER_JOB]["command"]["id"]
                    with patch.object(browser, "mount", return_value={"id": "old", "ok": True}):
                        view.sync_browser_storage()
                        self.assertNotIn(view.MANUAL_KEY, session)
                    with patch.object(browser, "mount", return_value={"id": job_id, **receipt}):
                        view.sync_browser_storage()
                    self.assertEqual(session.get(view.MANUAL_KEY, {}), expected)
                    self.assertNotIn(view.BROWSER_JOB, session)
