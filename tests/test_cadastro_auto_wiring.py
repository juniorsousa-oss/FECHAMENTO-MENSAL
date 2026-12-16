from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
import ast

MODULE = ast.parse((Path(__file__).parents[1] / "streamlit_app.py").read_text())


class CadastroAutoWiringTest(TestCase):
    def setUp(self):
        self.session = {}
        self.central = SimpleNamespace(
            source_state_for=Mock(return_value={"version": 49}),
            source_token=lambda row: f"v{row['version']}",
            sync_state_for=Mock(return_value={"version_token": "v46", "status": "ATUALIZADO"}),
            commit_source_sync=Mock(),
        )
        self.db = SimpleNamespace(has_cb_catalog=Mock(return_value=True), sync_cb_catalog=Mock())
        self.load = Mock(return_value=({"candidates": [{"codigo": "X"}], "total_candidates": 1}, {}))
        self.admin = Mock(return_value=True)
        target = next(x for x in MODULE.body if getattr(x, "name", "") == "central_cadastros_context")
        scope = dict(st=SimpleNamespace(session_state=self.session), central_data=self.central,
                     db=self.db, is_admin=self.admin, load_central_cadastros=self.load)
        exec(compile(ast.Module(body=[target], type_ignores=[]), "streamlit_app.py", "exec"), scope)
        self.context = scope["central_cadastros_context"]

    def test_admin_sync_only_when_stale(self):
        self.assertTrue(self.context(include_parsed=False)["synchronized"])
        self.assertFalse(self.context(include_parsed=False)["synchronized"])
        self.load.assert_called_once_with("v49")
        self.db.sync_cb_catalog.assert_called_once_with([{"codigo": "X"}])

    def test_current_receipt_skips_download(self):
        self.central.sync_state_for.return_value["version_token"] = "v49"
        self.assertFalse(self.context(include_parsed=False)["synchronized"])
        self.load.assert_not_called()

    def test_public_cannot_trigger_write(self):
        self.admin.return_value = False
        self.context(include_parsed=False)
        self.context(force=True)
        self.load.assert_not_called()
        self.db.sync_cb_catalog.assert_not_called()
        self.central.commit_source_sync.assert_not_called()

    def test_expired_admin_before_write(self):
        self.admin.side_effect = [True, False, False]
        self.assertFalse(self.context(include_parsed=False)["available"])
        self.db.sync_cb_catalog.assert_not_called()
        self.central.commit_source_sync.assert_not_called()
