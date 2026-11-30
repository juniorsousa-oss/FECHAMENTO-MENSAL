from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import pandas as pd
import stock_accuracy as sa


class StockAccuracyIntegrationTest(unittest.TestCase):
    k = "2026-11-26|S2|520|00000001|DOC"

    def model(self, last="2026-11-30", copies=1):
        return {
            "coverage_metas": [{"competencia": "2026-11", "armazem": "S2",
                                "periodo_inicio": "2026-11-01", "periodo_fim": last}],
            "frame": pd.DataFrame(
                [{"data": "2026-11-26", "armazem": "S2", "tes": "520", "codigo": "00000001", "documento": "DOC"}] * copies
            ),
        }

    def test_requires_whole_period_and_unique_confirmation(self):
        with patch.object(sa, "datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 30, 21, tzinfo=timezone.utc)
            with self.assertRaisesRegex(ValueError, "sem dias faltantes"):
                sa._comprovante_kardex("2026-11", [self.k], self.model("2026-11-26"))
            with self.assertRaisesRegex(ValueError, "correspondência única"):
                sa._comprovante_kardex("2026-11", [self.k], self.model(copies=2))
            self.assertEqual(len(sa._comprovante_kardex("2026-11", [self.k], self.model())["ajustes_sha256"]), 64)

    def test_absence_does_not_become_zero_and_requires_analitico(self):
        with patch.object(sa.adjustments, "load_registry", return_value={"meses": {}}):
            with patch.object(sa.db, "rpc") as persist:
                with self.assertRaisesRegex(ValueError, "Confirme o total"):
                    sa.save_month("2026-11", 100, 0)
                with self.assertRaisesRegex(ValueError, "Nenhum ajuste confirmado"):
                    sa.save_month("2026-11", 100, 0, estoque_validado=True)
                persist.assert_not_called()
