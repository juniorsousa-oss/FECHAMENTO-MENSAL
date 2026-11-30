"""Visual do anexo preservado em todos os modelos de planilha SETTA."""
import unittest
from datetime import date
from io import BytesIO

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import PatternFill

import cb_divergence_export
import issue_check_export
import kardex_adjustments
import manual_issue_candidates
import movements
import reports
import setta_excel as brand


class SharedSettaDesignTests(unittest.TestCase):
    def test_exports_share_visual_standard(self):
        frames = [
            (reports.export_stock([], [], trace=[("Origem", "Histórico")]), 4),
            (reports.export_issues({"ops": pd.DataFrame(), "items": pd.DataFrame()}), 4),
            (reports.export_kardex(pd.DataFrame(), {"grupos": []}), 4),
            (manual_issue_candidates.export_excel({"rows": [], "summary": {}}), 4),
            (issue_check_export.export_complete_report({}), 4),
            (cb_divergence_export.export_divergences(pd.DataFrame([{
                "Código": "00000001", "Status": "DIVERGÊNCIA",
            }]), date(2026, 11, 1)), 5),
        ]
        for blob, header in frames:
            book = load_workbook(BytesIO(blob), data_only=True)
            try:
                for ws in book:
                    with self.subTest(sheet=ws.title):
                        col = ws.max_column
                        self.assertFalse(ws.sheet_view.showGridLines)
                        self.assertTrue(ws.sheet_properties.tabColor.rgb.endswith(brand.YELLOW))
                        self.assertTrue(ws["A1"].value)
                        self.assertTrue(ws["A2"].value.startswith("SETTA  |"))
                        self.assertEqual(ws["A1"].font.name, "Calibri")
                        self.assertEqual(ws["A1"].font.sz, 19)
                        self.assertTrue(ws["A1"].fill.fgColor.rgb.endswith(brand.CHARCOAL))
                        self.assertTrue(ws["A2"].fill.fgColor.rgb.endswith(brand.YELLOW))
                        self.assertTrue(ws.cell(header, 1).fill.fgColor.rgb.endswith(brand.HEADER))
                        self.assertTrue(ws.cell(header, 1).alignment.wrap_text)
                        if col > 1:
                            self.assertTrue(any(r.min_row == r.max_row == 1 and r.max_col == col
                                                for r in ws.merged_cells.ranges))
            finally:
                book.close()

    def test_marked_adjustment_round_trips_through_new_layout(self):
        frame = pd.DataFrame([{
            "data": "2026-11-18", "codigo": "00000001", "descricao": "PRODUTO", "tipo": "MP",
            "armazem": "S2", "tes": "020", "valor_entrada": 7.25, "valor_saida": 0,
            "ae_original": "CC600307", "descricao_tes": "ENTRADA", "documento": "DOCX",
            "liquido_valor": 7.25, "qtd_saida": 0, "cc_identificado": "", "op_identificada": "",
            "um": "PC", "id_registro": "LEGIT", "linha_origem": 2,
        }])
        cfg = {
            "versao": 7, "grupos": [{"id": "g", "nome": "FLUXO DE ESTOQUE", "tes": ["020"]}],
            "condicoes": [],
            "planilha_setta": {"inicio": "2026-11-01", "subgrupos_tes": {"020": "AJUSTE DE ESTOQUE"},
                              "codigos_consumo": []},
        }
        original = movements.export_excel(frame, cfg)
        self.assertEqual(kardex_adjustments.parse_orange_marked_excel(original), [])
        wb = load_workbook(BytesIO(original))
        ws = wb["Movimentações"]
        ws["G5"].fill = PatternFill("solid", fgColor="FFCC99")
        stream = BytesIO()
        wb.save(stream)
        [found] = kardex_adjustments.parse_orange_marked_excel(stream.getvalue())
        self.assertEqual(found["chave"], "2026-11-18|S2|020|00000001|DOCX")
        self.assertEqual(found["entrada"], 7.25)
