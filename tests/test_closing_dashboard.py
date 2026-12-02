import unittest
from datetime import date
from unittest.mock import Mock

from closing_dashboard import close_selected_month, closing_status, official_closing_keys, read_quality_rows


class ClosingDashboardTests(unittest.TestCase):
    def test_live_preview_reads_actual_analitico_errors_not_historical_import(self):
        historical = Mock(return_value=[{"codigo": "nao-usar"}])
        nov = date(2026, 11, 1)
        out = read_quality_rows({"preview": True}, nov, nov, {}, {"errors": [{"codigo": "0001"}]}, historical)
        self.assertEqual(out, [{"codigo": "0001"}])
        historical.assert_not_called()

    def test_manual_and_history_use_their_own_sources(self):
        oct_, nov = date(2026, 10, 1), date(2026, 11, 1)
        historical = Mock(return_value=["arquivo"])
        out = read_quality_rows({"manual_snapshot": True, "preview": True}, oct_, nov,
                                {"errors": ["manual"]}, {"errors": ["preview"]}, historical)
        self.assertEqual(out, ["manual"])
        historical.assert_not_called()
        self.assertEqual(read_quality_rows({}, oct_, nov, {}, {}, historical), ["arquivo"])
        historical.assert_called_once_with(oct_)

    def test_saved_closing_does_not_inherit_current_analitico_errors(self):
        self.assertEqual(closing_status(saved=True, available=True, errors=True), "Já encerrada")
        self.assertEqual(closing_status(saved=True, available=False, errors=False), "Já encerrada")
        self.assertEqual(closing_status(saved=False, available=True, errors=True), "Bloqueada por pendências")
        self.assertEqual(closing_status(saved=False, available=True, errors=False), "Pronta para conferência")


class OfficialClosingTests(unittest.TestCase):
    def setUp(self):
        self.nov = date(2026, 11, 1)
        self.dec = date(2026, 12, 1)
        self.key = self.nov.isoformat()
        self.stamp = "2026-12-01T12:20:14+00:00"
        self.base = {
            "competencia": self.key,
            "status": "VALIDO",
            "linhas_validas": 4536,
            "linhas_invalidas": 0,
            "importado_em": self.stamp,
        }
        self.record = {"modo": "MANUAL", "importado_em": self.stamp}
        self.read_imports = Mock(return_value=[self.base])
        self.read_records = Mock(return_value={})
        self.write = Mock()

    def test_analitico_import_and_change_of_month_do_not_close(self):
        self.assertEqual(official_closing_keys([self.base], {}), set())
        self.assertEqual(official_closing_keys([self.base], {self.key: {"status": "FECHADO"}}), set())
        self.write.assert_not_called()

    def test_close_is_manual_and_does_not_reimport(self):
        close_selected_month(self.nov, self.dec, self.stamp, True,
                             self.read_imports, self.read_records, self.write)
        self.write.assert_called_once_with(self.key, self.record)
        self.assertEqual(official_closing_keys([self.base], {self.key: self.record}), {self.key})

    def test_newer_load_or_preview_cannot_use_previous_confirmation(self):
        for conflict in (dict(self.base, importado_em="other"), dict(self.base, preview=True),
                         dict(self.base, linhas_invalidas=1)):
            self.read_imports.return_value = [conflict]
            with self.assertRaises(ValueError):
                close_selected_month(self.nov, self.dec, self.stamp, True,
                                     self.read_imports, self.read_records, self.write)
            self.assertEqual(official_closing_keys([conflict], {self.key: self.record}), set())
        self.write.assert_not_called()

    def test_no_write_without_confirmation_or_for_current_month(self):
        for selected, confirmed in ((self.nov, False), (self.dec, True)):
            with self.assertRaises(ValueError):
                close_selected_month(selected, self.dec, self.stamp, confirmed,
                                     self.read_imports, self.read_records, self.write)
        self.read_imports.assert_not_called()
        self.write.assert_not_called()

    def test_duplicate_confirmation_is_idempotent(self):
        self.read_records.return_value = {self.key: self.record}
        close_selected_month(self.nov, self.dec, self.stamp, True,
                             self.read_imports, self.read_records, self.write)
        self.write.assert_not_called()
