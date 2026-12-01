from io import BytesIO
import unittest

import pandas as pd
from openpyxl import load_workbook

import issue_check
import operational_status as rules
import reports
from test_lot_conference import CODE, LOT_A, LOT_B, META, OP, mes, move

OP2, OP3 = "26011101002", "26011101003"
METRICS = ("saldo_g9_prod", "empenho_g9_prod", "disponivel_g9_prod",
           "alocado_g9_prod", "restante_g9_prod", "falta_g9_prod")


def line(op, qty, *, batch=LOT_A, **extra):
    return {**mes(batch, qty), "Projeto": op, **extra}


def address(qty, commitment, *, batch=LOT_A, location="G9-PROD", warehouse="S2"):
    return {
        "Produto": CODE, "Lote": batch, "Armazem": warehouse,
        "Endereco": location, "Quantidade": qty, "Empenho": commitment,
    }


def snapshot(lines, stock, ops=(), *, history=True, catalog=None, warehouses=("S2",)):
    general = issue_check.parse_general(pd.DataFrame(lines))
    stock = issue_check.parse_stock(pd.DataFrame(stock), require_commitment=True)
    raw = issue_check.reconcile_ops(
        general, stock, list(ops), ops_meta=META if history else None,
        as_of="2026-11-04", warehouses=warehouses,
    )
    return rules.apply(raw, {}, catalog)


class TestAvailability(unittest.TestCase):
    def test_net_fifo_same_result_in_excel_and_no_double_count_when_filtered(self):
        result = snapshot([line(OP, 6), line(OP2, 5), line(OP3, 1)], [address(12, 3)])
        items = result["lot_items"].set_index("op")
        expected = {OP: (12, 3, 9, 6, 3, 0),
                    OP2: (12, 3, 3, 3, 0, 2),
                    OP3: (12, 3, 0, 0, 0, 1)}
        for op, values in expected.items():
            self.assertEqual(tuple(items.loc[op, list(METRICS)]), values)
        self.assertEqual(items.loc[OP3, "resultado_lote"], rules.NAO_CONSUMIDO_SEM)
        self.assertFalse(items.loc[OP, "divergente"])
        self.assertTrue(items.loc[OP3, "divergente"])
        self.assertFalse(items.loc[OP2, "divergente"])  # regra anterior ao reporte
        data = reports.export_issues(result, alerts_only=True)
        with BytesIO(data) as handle:
            workbook = load_workbook(handle, data_only=True)
            values = list(workbook.active.values)
            headers = values[3]
            self.assertEqual(len(values), 5)
            row = dict(zip(headers, values[4]))
            self.assertEqual(row["OP"], OP3)
            self.assertEqual(row["Disponível antes da linha"], 0)
            self.assertEqual(row["Falta em produção"], 1)
            self.assertEqual(row["Resultado"], rules.NAO_CONSUMIDO_SEM)
            workbook.close()

    def test_interleaved_duplicates_and_issued_quantity_do_not_spend_twice(self):
        result = snapshot(
            [line(OP, 4), line(OP2, 4), line(OP, 4), line(OP3, 3, batch=LOT_B)],
            [address(6, 0), address(3, 0, batch=LOT_B)],
            [move(LOT_A, 2)],
        )
        items = result["lot_items"].set_index("op")
        self.assertEqual(len(items), 3)
        self.assertEqual(items.loc[OP, "pendente"], 6)
        self.assertEqual(items.loc[OP, "alocado_g9_prod"], 2)
        self.assertEqual(items.loc[OP2, "alocado_g9_prod"], 4)
        self.assertEqual(items.loc[OP3, "alocado_g9_prod"], 3)

    def test_fully_committed_does_not_indicate_production_and_net_alternative(self):
        result = snapshot([line(OP, 2)], [
            address(5, 7), address(9, 9, location="DOCA"),
            address("2,25", "0,25", location="G9-01"),
            address(40, 0, warehouse="S1"),
        ])
        row = result["lot_items"].iloc[0]
        self.assertEqual(tuple(row[list(METRICS)]), (5, 7, 0, 0, 0, 2))
        self.assertEqual(row.resultado_lote, rules.NAO_CONSUMIDO_OUTRO)
        self.assertIn("G9-01", row.outros_enderecos)
        self.assertNotIn("DOCA", row.outros_enderecos)
        self.assertEqual(result["stock"][0]["saldo"], 5)

    def test_no_allocation_without_history_or_for_consumable(self):
        for history, catalog in ((False, None), (True, {CODE: "II"})):
            result = snapshot([line(OP, 2)], [address(4, 0)], history=history, catalog=catalog)
            row = result["lot_items"].iloc[0]
            self.assertIsNone(row.alocado_g9_prod)
            self.assertFalse(row.divergente)

    def test_no_false_allocation_when_compensating_lot_is_ambiguous(self):
        result = snapshot(
            [line(OP, 4), line(OP, 4, batch=LOT_B)],
            [address(4, 0), address(4, 0, batch=LOT_B)],
            [move("999992", 2)],
        )
        pending = result["lot_items"].loc[lambda df: df["lote"].isin({LOT_A, LOT_B})]
        self.assertTrue(pending["pendencia_indeterminada"].all())
        self.assertTrue(pending["alocado_g9_prod"].isna().all())

    def test_real_source_must_not_assume_missing_column_is_zero(self):
        raw = address(3, 0)
        del raw["Empenho"]
        with self.assertRaisesRegex(ValueError, "campos ausentes: empenho"):
            issue_check.parse_stock(pd.DataFrame([raw]), require_commitment=True)

    def test_same_address_adjustments_net_before_clip_and_warehouses_do_not_cross_debit(self):
        result = snapshot([line(OP, 9)], [
            address(9, 12), address(2, 0), address(8, 1, warehouse="EP"),
        ], warehouses=("EP", "S2"))
        row = result["lot_items"].iloc[0]
        self.assertEqual(tuple(row[list(METRICS)]), (19, 13, 7, 7, 0, 2))
