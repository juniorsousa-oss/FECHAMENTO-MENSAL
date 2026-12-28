import unittest
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

import ops_conferencia_export as export
import pmp_issue_view as view

D = Decimal


def fixtures():
    plan, general, amounts, lots, actual = {}, [], {}, {}, {}
    for index in range(16):
        op = f"001234{index:02d}"
        plan[op] = {"cliente": "Cliente demonstrativo" if index != 15 else "Outro cliente",
                    "descricao": "=Projeto fictício" if index == 0 else "Conjunto demonstrativo",
                    "faturamento": "02/12/2026", "carregamento": "01/12/2026", "patio": "3"}
        code = f"00000{index:03d}"
        general.append({"op": op, "codigo": code, "descricao": "=Material fictício" if index == 0 else "Material base",
                        "necessaria": D(10), "atendida": D(10),
                        "conferencia": "2026-11-29", "lote": "000001", "reporte": "2026-11-30"})
        amounts[op, code] = D(10)
        lots[op, code] = {"000001": D(10)}
        actual[op] = D("12.34")
    # A confirmed discrepancy with two different lots.
    amounts["00123401", "00000001"] = D(9)
    lots["00123401", "00000001"] = {"000001": D(7), "000002": D(2)}
    # Material without reference in Geral for an otherwise matched OP.
    amounts["00123402", "00000099"] = D(4)
    lots["00123402", "00000099"] = {"000099": D(4)}
    # Separate open demand with same confirmed and issued quantities.
    general[3].update(necessaria=D(12))
    # OP lacking confirmation of source coverage, not a known zero issue.
    del amounts["00123404", "00000004"]
    del lots["00123404", "00000004"]
    del actual["00123404"]
    return view.calculate(plan, set(), general, amounts, set(actual), lots,
                          actual, prices={"00000000": D("1.25")})


def sheet_rows(sheet, header=4):
    labels = [cell.value for cell in sheet[header]]
    return [dict(zip(labels, row)) for row in sheet.iter_rows(min_row=header + 1, values_only=True)]


class TestOpsConferenceWorkbook(unittest.TestCase):
    def test_all_filtered_orders_and_materials_with_native_values(self):
        summary, details = fixtures()
        filtered = view.filter_orders(summary, "Cliente demonstrativo", "Todas",
                                      (date(2026, 12, 2),))
        filtered = filtered.copy()
        filtered["Valor real mês"] = D("2.34")
        filtered["Materiais baixados mês"] = 1
        payload = export.export_workbook(filtered, details, card_status=view.card_status,
                                         material_conclusion=view.material_conclusion,
                                         context="Relatório de OPs v7", issue_month_label="12/2026")
        book = load_workbook(BytesIO(payload))
        self.assertEqual(book.sheetnames, ["OPs Geral", "Materiais"])
        op_ws, mat_ws = book.worksheets
        self.assertEqual(op_ws.freeze_panes, "B5")
        self.assertEqual(mat_ws.freeze_panes, "C5")
        self.assertTrue(op_ws.auto_filter.ref.endswith("19"))
        self.assertIn("Relatório de OPs v7", op_ws["A2"].value)
        ops = {r["OP"]: r for r in sheet_rows(op_ws)}
        items = {(r["OP"], r["Código"]): r for r in sheet_rows(mat_ws)}
        self.assertEqual((len(ops), len(items)), (15, 4))
        self.assertIn("00123414", ops)
        self.assertNotIn("00123415", ops)
        self.assertEqual(ops["00123400"]["Projeto"], "=Projeto fictício")
        self.assertEqual(ops["00123400"]["Faturamento"], datetime(2026, 12, 2))
        self.assertEqual(ops["00123400"]["Baixa prevista (R$)"], 12.50)
        self.assertEqual(ops["00123400"]["Baixa real (R$)"], 12.34)
        self.assertEqual(ops["00123400"]["Baixa real mês (R$)"], 2.34)
        self.assertEqual(ops["00123400"]["Materiais no mês"], 1)
        self.assertIn("12/2026", op_ws["A2"].value)
        self.assertEqual(ops["00123402"]["Itens a validar"], 1)
        self.assertNotIn(("00123400", "00000000"), items)
        self.assertEqual(items["00123401", "00000001"]["Ação"], "Falta baixar")
        self.assertEqual(items["00123401", "00000001"]["Falta baixar"], 1)
        self.assertIn("000002: 2", items["00123401", "00000001"]["Conclusão"])
        self.assertIn("sem referência no Geral", items["00123402", "00000099"]["Conclusão"])
        self.assertIn("Separar 2", items["00123403", "00000003"]["Conclusão"])
        self.assertIsNone(items["00123404", "00000004"]["Falta baixar"])
        self.assertTrue(all(cell.data_type != "f" for ws in book for row in ws for cell in row))

    def test_layout_keeps_columns_filterable_and_highlights_actions(self):
        summary, details = fixtures()
        book = load_workbook(BytesIO(export.export_workbook(summary, details)))
        ops, materials = book.worksheets
        self.assertEqual(set(map(str, ops.merged_cells.ranges)),
                         {"A1:L1", "A2:L2", "A3:D3", "E3:H3", "I3:L3"})
        self.assertEqual(set(map(str, materials.merged_cells.ranges)),
                         {"A1:J1", "A2:J2", "A3:C3", "D3:F3", "G3:I3"})
        self.assertEqual(ops["I3"].value, "VALORES DE BAIXA")
        self.assertEqual(materials["G3"].value, "QUANTIDADES POR LOTE")
        self.assertEqual(materials["C4"].value, "Material")
        self.assertGreaterEqual(materials.column_dimensions["C"].width, 50)
        self.assertGreaterEqual(materials.column_dimensions["J"].width, 60)
        self.assertEqual(materials["D5"].value, "Falta baixar")
        self.assertEqual(materials["D5"].fill.fgColor.rgb[-6:], "FFF3D6")
        self.assertEqual(materials["B5"].alignment.horizontal, "center")
        for sheet in (ops, materials):
            self.assertEqual(sheet.print_title_rows, "$1:$4")
            self.assertEqual(sheet.page_setup.orientation, "landscape")
            self.assertTrue(sheet.auto_filter.ref.startswith("A4:"))
            self.assertFalse(sheet.sheet_view.showGridLines)

    def test_numeric_cells_keep_values_and_show_only_needed_decimal_places(self):
        for value, expected in ((None, "#,##0"), (0, "#,##0"), (12, "#,##0"),
                                (1.00000000001, "#,##0"), (2.5, "#,##0.0"),
                                (0.0042, "#,##0.0000"), (-1.234567, "#,##0.000000")):
            self.assertEqual(export._quantity_format(value), expected)
        summary, details = fixtures()
        book = load_workbook(BytesIO(export.export_workbook(summary, details)))
        ops, materials = book.worksheets
        self.assertEqual(materials["G5"].value, 1)
        self.assertEqual(materials["G5"].number_format, "#,##0")
        self.assertEqual(materials["E5"].value, "000001")
        for cell in (ops["A4"], ops["A5"], materials["D4"], materials["G5"], materials["H5"]):
            self.assertTrue(all(getattr(cell.border, side).style == "thin"
                                for side in ("left", "right", "top", "bottom")))

    def test_action_requires_reconciled_lots_and_never_reissues_excess(self):
        item = {"OP":"0001", "Código":"00000001", "Material":"Item", "Unidade":"UN",
                "Conferido (inferido)": 10, "Baixado": 3, "Diferença": 7,
                "Detalhes por lote": (("001",4,3,1,0),("002",6,0,6,0))}
        lines = export._item_rows(item, has_ops=True)
        self.assertEqual([(l["Lote"],l["Falta baixar"]) for l in lines], [("001",1),("002",6)])
        self.assertTrue(all(l["Ação"] == "Falta baixar" for l in lines))
        self.assertEqual(export._item_rows(item, has_ops=False)[0]["Ação"], "Validar antes")
        self.assertEqual(export._item_rows(item, has_ops=True, stale_ops=True)[0]["Ação"], "Validar antes")
        item["Detalhes por lote"] = (("001",10,3,None,None),)
        self.assertEqual(export._item_rows(item, has_ops=True)[0]["Ação"], "Validar antes")
        item.update(Baixado=12, Diferença=-2, **{"Detalhes por lote":(("001",10,12,0,2),),
                    "Observação OPS":"Possível duplicidade."})
        line, = export._item_rows(item, has_ops=True)
        self.assertEqual((line["Ação"],line["Baixa a maior"],line["Lote"]),("Baixa a maior",2,"001"))
        self.assertIn("duplicidade",line["Conclusão"])

    def test_mixed_lots_keep_the_net_shortage_in_the_only_confirmed_original_lot(self):
        item = {
            "OP": "0001", "Código": "00110173", "Material": "Barramento",
            "Conferido (inferido)": 5, "Baixado": 3, "Diferença": 2,
            "Lotes Geral": "066113", "Lotes OPS": "064220",
            "Detalhes por lote": (("064220",0,3,0,3),("066113",5,0,5,0)),
        }
        line, = export._item_rows(item, has_ops=True)
        self.assertEqual((line["Ação"], line["Lote"], line["Falta baixar"]),
                         ("Falta baixar", "066113", 2))
        self.assertIn("064220: 3", line["Conclusão"])
        item["Detalhes por lote"] = (("064220",0,3,0,3),("066113",2,0,2,0),("066114",3,0,3,0))
        lines = export._item_rows(item, has_ops=True)
        self.assertEqual([(l["Lote"], l["Qtd. a validar"]) for l in lines],
                         [("066113", 2), ("066114", 3), ("064220", 3)])
        self.assertTrue(all(l["Ação"] == "Validar antes" and "Falta no total: 2" in l["Conclusão"] for l in lines))
        self.assertTrue(all(not l.get("Falta baixar") and not l.get("Baixa a maior") for l in lines))

    def test_export_ui_prepares_only_on_click_and_downloads_excel(self):
        program = """
from pmp_issue_view import exports, filter_orders
from test_ops_conferencia_export import fixtures
summary, details = fixtures()
chosen = filter_orders(summary, "Cliente demonstrativo", "Todas")
exports(chosen, details, tokens=(("ops", 7, ""),))
"""
        app = AppTest.from_string(program).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.get("download_button"))
        app.button(key="fm_pmp_prepare_export").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.get("download_button")[0].proto.label, "Baixar Excel")


if __name__ == "__main__":
    unittest.main()

