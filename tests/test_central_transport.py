import unittest
from unittest.mock import patch

import requests
from streamlit.testing.v1 import AppTest

import central_fechamento_data as central


class CentralTransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(central.db, "supabase_url", return_value="https://example.test"))
        self.enterContext(patch.object(central, "_headers", return_value={}))

    @staticmethod
    def response(status, content):
        response = requests.Response()
        response.status_code = status
        response._content = content
        return response

    def test_522_does_not_expose_proxy_html(self):
        with patch.object(central.SESSION, "post", return_value=self.response(522, b"<html>raw proxy page</html>")):
            with self.assertRaises(central.CentralUnavailable) as caught:
                central.api_call("bundle_state")
        self.assertEqual(caught.exception.status_code, 522)
        self.assertNotIn("raw proxy page", str(caught.exception))

    def test_transport_timeout_and_non_json(self):
        with patch.object(central.SESSION, "post", side_effect=requests.Timeout("private URL")):
            with self.assertRaisesRegex(central.CentralUnavailable, "temporariamente indisponível"):
                central.api_call("bundle_state")
        with patch.object(central.SESSION, "post", return_value=self.response(200, b"<html>not JSON</html>")):
            with self.assertRaises(central.CentralUnavailable):
                central.api_call("bundle_state")

    def test_valid_and_business_error_responses(self):
        with patch.object(central.SESSION, "post", return_value=self.response(200, b'{"ok":true,"data":{"sources":[]}}')):
            self.assertEqual(central.api_call("bundle_state")["data"], {"sources": []})
        with patch.object(central.SESSION, "post", return_value=self.response(400, b'{"ok":false,"error":"Fonte invalida"}')):
            with self.assertRaisesRegex(RuntimeError, "Fonte invalida"):
                central.api_call("bundle_state")

    def test_signed_storage_error_has_no_url(self):
        response = self.response(503, b"not available")
        response.url = "https://example.test/report?token=private"
        with patch.object(central.SESSION, "get", return_value=response):
            with self.assertRaises(central.CentralUnavailable) as caught:
                central._download_signed(response.url)
        self.assertNotIn("private", str(caught.exception))

    def test_conference_shows_safe_warning_and_no_export(self):
        app = AppTest.from_string("""
from unittest.mock import patch
import requests
import streamlit as st
import central_fechamento_data as central
import pmp_issue_view as view
st.session_state[view.BROWSER_READY] = True
response = requests.Response()
response.status_code = 522
response._content = b'<html>raw proxy page</html>'
with patch.object(view, 'sync_browser_storage'), patch.object(central.db, 'supabase_url', return_value='https://example.test'), patch.object(central, '_headers', return_value={}), patch.object(central.SESSION, 'post', return_value=response):
    view.render_view()
""").run()
        self.assertFalse(app.exception)
        self.assertIn("HTTP 522", app.warning[0].value)
        self.assertIn("não foi calculada", app.warning[0].value)
        self.assertNotIn("raw proxy page", app.warning[0].value)
        self.assertFalse(app.get("download_button"))
        self.assertIn("RELER BASES DA CENTRAL", [button.label for button in app.button])
