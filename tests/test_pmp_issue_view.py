from decimal import Decimal
import unittest

from pmp_issue_view import calculate, parse_ops, parse_plan


def plan_row(op, billing=None, loading=None, client="CLIENTE"):
    row = [None] * 20
    row[0], row[2], row[3] = op, client, "PRODUTO"
    row[17], row[18], row[19] = billing, loading, 5
    return row


def test_plan_duplicates_and_dates():
    h = plan_row("ORDEM PRODUÇÃO", "DT FAT.", "DT CARREGAMENTO", "CLIENTE")
    plan, conflicts = parse_plan([h, plan_row("123", "01/11/2026", client="A"),
                                  plan_row("123", "02/11/2026", "03/11/2026", "B")])
    assert len(plan) == 1
    assert plan["123"]["cliente"] == "B"
    assert plan["123"]["carregamento"] == "03/11/2026"
    assert conflicts == {"123"}


def test_tes_excludes_only_three_codes():
    header = {"B": "Ord Producao", "C": "Tipo RE/DE", "D": "Produto",
              "F": "Quantidade", "K": "DT Emissao", "N": "Lote", "O": "TP Movimento"}
    rows = [("OPS", 2, header, None)]
    for i, tes in enumerate(("010", "020", "040", "520", "550", "999", "777"), 3):
        rows.append(("OPS", i, {"B": "123", "C": "RE0", "D": "00000001",
                                "F": 2, "K": "2026-12-01", "N": "L1", "O": tes}, None))
    quantities, seen, lots = parse_ops(rows)
    assert quantities["123", "00000001"] == Decimal(8)
    assert seen == {"123"}
    assert lots["123", "00000001"] == {"L1"}


def test_counts_by_code_partial_and_excess():
    context = {"cliente": "A", "descricao": "P", "faturamento": "01/12/2026",
               "carregamento": "NI", "patio": "1"}
    plan = {"123": context, "456": context, "789": context}
    def item(code, needed, attended, conf, lot):
        return {"op": "123", "codigo": code, "necessaria": Decimal(needed),
                "atendida": Decimal(attended), "conferencia": conf, "lote": lot}
    general = [item("00000001", 5, 5, "2026-12-01", "A"),
               item("00000001", 5, 5, "2026-12-01", "B"),
               item("00000002", 4, 4, "2026-12-01", "C"),
               item("00000003", 3, 3, "", "D")]
    amounts = {("123", "00000001"): Decimal(11),
               ("123", "00000002"): Decimal(2),
               ("123", "00000003"): Decimal(3),
               ("456", "00000004"): Decimal(1)}
    summary, detail = calculate(plan, set(), general, amounts, {"123", "456"}, {})
    row = summary.set_index("OP").loc["123"]
    assert row["Itens totais"] == 3
    assert row["Separados"] == 3
    assert row["Conferidos"] == 2
    assert row["Baixados"] == 2
    assert row["Pend. baixa"] == 1
    assert row["Prioridade"] == "ALTA"
    assert "Baixa parcial" in row["Resultado"]
    assert "Baixa excedente" in row["Resultado"]
    assert "Baixa sem conferência" in row["Resultado"]
    assert len(detail[detail["OP"] == "123"]) == 3
    assert "Sem referência no Geral" in summary.set_index("OP").loc["456", "Resultado"]
    assert "Sem referência no OPS" in summary.set_index("OP").loc["789", "Resultado"]


def test_difference_is_against_confirmed_not_requested():
    context = {"cliente": "A", "descricao": "P", "faturamento": "NI",
               "carregamento": "NI", "patio": "0"}
    plan = {"123": context, "456": context}
    general = [
        {"op": "123", "codigo": "00000001", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "lote": "A"},
        {"op": "123", "codigo": "00000002", "necessaria": Decimal(10),
         "atendida": Decimal(5), "conferencia": "2026-12-01", "lote": "B"},
        {"op": "456", "codigo": "00000003", "necessaria": Decimal(10),
         "atendida": Decimal(10), "conferencia": "2026-12-01", "lote": "C"},
    ]
    amounts = {("123", "00000001"): Decimal(5), ("123", "00000002"): Decimal(7)}
    summary, details = calculate(plan, set(), general, amounts, {"123"}, {})
    by_code = details.set_index("Código")
    assert by_code.loc["00000001", "Diferença"] == 0
    assert by_code.loc["00000001", "Inconsistência"] == ""
    assert by_code.loc["00000002", "Diferença"] == -2
    assert by_code.loc["00000003", "Diferença"] == 10
    assert "sem referência no OPS" in by_code.loc["00000003", "Inconsistência"]
    assert summary.set_index("OP").loc["123", "Inconsistências"] == 1


class TestPmpIssueView(unittest.TestCase):
    def test_plan(self):
        test_plan_duplicates_and_dates()

    def test_tes(self):
        test_tes_excludes_only_three_codes()

    def test_counts(self):
        test_counts_by_code_partial_and_excess()

    def test_difference(self):
        test_difference_is_against_confirmed_not_requested()
