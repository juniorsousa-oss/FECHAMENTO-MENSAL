"""Relatório SETTA de OPs e materiais, sob demanda e sem reprocessar as bases."""

from datetime import date, datetime
from io import BytesIO
from math import isfinite

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter

import setta_excel as brand

MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FILENAME = "SETTA - Conferencia de Baixas.xlsx"
QUANTITY = "#,##0.######"
COUNT = "#,##0"
MONEY = '"R$" #,##0.00;[Red]("R$" #,##0.00)'
DATE = "dd/mm/yyyy"
PERCENT = "0.00%"

# Rótulo na planilha, chave do modelo, largura em caracteres e formato nativo.
OP_COLUMNS = (
    ("OP", "OP", 17, "@"), ("Cliente", "Cliente", 31, "@"),
    ("Descrição", "Descrição", 42, "@"), ("Status", "Status", 30, "@"),
    ("Prioridade", "Prioridade", 14, "@"),
    ("Data de reporte", "Data de reporte", 16, DATE),
    ("Data de faturamento", "DT FAT.", 17, DATE),
    ("Data de carregamento", "DT CARREGAMENTO", 18, DATE),
    ("Dias no pátio", "Dias parado pátio", 14, COUNT),
    ("Itens solicitados", "Itens totais", 15, COUNT),
    ("Itens separados", "Separados", 15, COUNT),
    ("Itens conferidos", "Conferidos", 15, COUNT),
    ("Itens baixados", "Baixados", 15, COUNT),
    ("% de itens baixados", "% baixa", 16, PERCENT),
    ("Baixa prevista (R$)", "Valor previsto", 20, MONEY),
    ("Baixa real (R$)", "Valor real", 20, MONEY),
    ("Itens divergentes", "Inconsistências", 17, COUNT),
    ("Itens com baixa sem referência", "Itens sem referência", 20, COUNT),
    ("Itens a separar", "Pend. separação", 16, COUNT),
    ("Itens a conferir", "Pend. conferência", 16, COUNT),
    ("Itens a baixar", "Pend. baixa", 15, COUNT),
    ("Demanda em aberto", "Demanda em aberto", 17, "@"),
    ("OP sem referência no Geral", "Sem referência Geral", 19, "@"),
    ("OP sem referência no OPS", "Sem referência OPS", 19, "@"),
    ("Datas de reporte registradas", "Datas de reporte", 29, "@"),
    ("Conclusão", "Resultado", 61, "@"),
)
ITEM_COLUMNS = (
    ("OP", "OP", 17, "@"), ("Código", "Código", 13, "@"),
    ("Material", "Material", 44, "@"), ("Situação", "Situação", 33, "@"),
    ("Unidade", "Unidade", 12, "@"),
    ("Solicitado", "Necessário", 13, QUANTITY),
    ("Separado", "Atendido", 13, QUANTITY),
    ("Conferido", "Conferido (inferido)", 13, QUANTITY),
    ("Baixado", "Baixado", 13, QUANTITY),
    ("Conferido − baixado", "Diferença", 18, QUANTITY),
    ("Lotes do Relatório Geral", "Lotes Geral", 24, "@"),
    ("Lotes de baixa", "Lotes OPS", 24, "@"),
    ("Falta de baixa por lote", "Falta por lote", 27, "@"),
    ("Excesso de baixa por lote", "Excesso por lote", 27, "@"),
    ("Pendência de baixa", "Pendente baixa", 17, QUANTITY),
    ("Ação para demanda aberta", "Pendência da demanda", 30, "@"),
    ("Conclusão", "Conclusão", 64, "@"),
    ("Data de reporte da OP", "Data de reporte", 19, DATE),
    ("Movimentos no OPS", "Movimentos OPS", 58, "@"),
    ("Nota de lote", "Nota de lote", 40, "@"),
)
BOOL_FIELDS = {"Demanda em aberto", "Sem referência Geral", "Sem referência OPS"}


def _display_day(value):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(value), fmt).date()
        except ValueError:
            pass
    return None


def _value(raw, fmt, key):
    if raw is None or pd.isna(raw):
        return None
    if fmt == DATE:
        return raw if isinstance(raw, date) else _display_day(raw)
    if fmt == "@":
        return ("Sim" if raw else "Não") if key in BOOL_FIELDS else str(raw)
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    return number / 100 if fmt == PERCENT else number


def _worksheet(book, name, columns, context, freeze):
    ws = book.create_sheet(name)
    ws.freeze_panes = f"{freeze}{brand.HEADER_ROW + 1}"
    for index, (_, _, width, _) in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    for row in (1, 2, 3, brand.HEADER_ROW):
        # In write-only mode these dimensions must be defined before appending.
        ws.row_dimensions[row].height = {1: 36, 2: 23, 3: 7}.get(row, 34)
    ws.sheet_view.zoomScale = 90
    brand.banner(ws, f"Conferência de baixas  /  {name}", len(columns), context, streaming=True)
    header = []
    for label, _, _, _ in columns:
        cell = WriteOnlyCell(ws, label)
        brand.apply(cell, "header", horizontal="center")
        header.append(cell)
    ws.append(header)
    return ws


def _append(ws, columns, values, severity, row_number, styled_key):
    shade = brand.ZEBRA if row_number % 2 == 0 else brand.WHITE
    kind = {"danger": "warning", "warning": "attention", "info": "group"}.get(severity, "body")
    cells = []
    height = 22
    for _, key, width, fmt in columns:
        value = _value(values.get(key), fmt, key)
        cell = WriteOnlyCell(ws, value)
        if isinstance(value, str):
            # Explicit string cell even for data beginning with =,+,-,@ (no formula).
            cell.data_type = "s"
        cell.number_format = fmt
        wrap = isinstance(value, str) and (len(value) > width - 4 or "\n" in value)
        brand.apply(cell, kind if key == styled_key else "body", shade=shade,
                    horizontal="left" if fmt == "@" else "center" if fmt == DATE else "right",
                    multiline=wrap)
        if wrap:
            height = max(height, brand.row_height(value, width, indent=1))
        cells.append(cell)
    if height > 22:
        ws.row_dimensions[row_number].height = height
    ws.append(cells)


def _format_quantity(value):
    return f"{value:,.6f}".rstrip("0").rstrip(".").translate(str.maketrans(".,", ",."))


def _as_text(raw):
    return str(raw) if pd.notna(raw) else ""


def _item_display(source, *, has_ops, material_conclusion):
    row = dict(source)
    reason = _as_text(row.get("Inconsistência"))
    pending = _as_text(row.get("Pendência da demanda"))
    result = _as_text(row.get("Resultado"))
    observation = _as_text(row.get("Observação OPS"))
    if not has_ops:
        row.update(Baixado=None, Diferença=None)
        row["Pendente baixa"] = None
        label, tone, conclusion = "Sem referência no OPS", "info", "Baixa não apurada: OP sem referência no OPS."
    elif reason == "Baixa sem referência no Geral":
        label, tone, conclusion = "Baixa sem referência no Geral", "info", material_conclusion(row, True)
    elif reason:
        label, tone, conclusion = "Divergência de quantidade", "danger", material_conclusion(row, True)
    elif pending:
        label, tone, conclusion = "Pendência", "warning", pending
    elif observation:
        label, tone, conclusion = "Observação", "info", observation
    else:
        label = "Regularizado" if not result or result == "Regularizado" else "Observação"
        tone = "ok" if label == "Regularizado" else "info"
        conclusion = result or label
    if pending and has_ops and pending not in conclusion:
        conclusion += " · " + pending
    if observation and observation not in conclusion:
        conclusion += " · " + observation
    lots = row.get("Detalhes por lote")
    if isinstance(lots, (list, tuple)) and has_ops:
        for key, pos in (("Falta por lote", 3), ("Excesso por lote", 4)):
            row[key] = "; ".join(
                f"{lot[0]}: {_format_quantity(lot[pos])}"
                for lot in lots if lot[pos] is not None and lot[pos] > 0
            ) or None
    row["Situação"], row["Conclusão"] = label, conclusion
    return row, tone


def export_workbook(view, details, *, card_status, material_conclusion, context=""):
    """Gera o retrato dos filtros aplicados, incluindo todas as páginas e materiais."""
    output = BytesIO()
    book = Workbook(write_only=True)
    ws_ops = _worksheet(book, "OPs Geral", OP_COLUMNS, context, "B")
    ws_items = _worksheet(book, "Materiais", ITEM_COLUMNS, context, "C")
    selected = details.loc[details["OP"].isin(view["OP"])]
    groups = selected.groupby("OP", sort=False).indices
    item_count = 0
    for op_count, source in enumerate(view.to_dict("records"), 1):
        status, badge = card_status(source)
        op = dict(source)
        op["Status"] = badge
        dates = op.get("Datas de reporte")
        op["Datas de reporte"] = "; ".join(
            parsed.strftime("%d/%m/%Y")
            for day in dates if (parsed := _display_day(day)) is not None
        ) if isinstance(dates, (list, tuple)) else None
        has_ops = not op.get("Sem referência OPS", False)
        materials = selected.iloc[groups.get(op["OP"], [])]
        op["Itens sem referência"] = op.get("Materiais sem referência no Geral",
            int(materials["Inconsistência"].eq("Baixa sem referência no Geral").sum()))
        if not has_ops:
            op["Baixados"] = op["% baixa"] = op["Pend. baixa"] = None
        _append(ws_ops, OP_COLUMNS, op, status, brand.HEADER_ROW + op_count, "Status")
        for material in materials.to_dict("records"):
            material["Data de reporte"] = op.get("Data de reporte")
            values, tone = _item_display(material, has_ops=has_ops, material_conclusion=material_conclusion)
            item_count += 1
            _append(ws_items, ITEM_COLUMNS, values, tone, brand.HEADER_ROW + item_count, "Situação")
    for ws, cols, count in ((ws_ops, OP_COLUMNS, len(view)), (ws_items, ITEM_COLUMNS, item_count)):
        ws.auto_filter.ref = f"A{brand.HEADER_ROW}:{get_column_letter(len(cols))}{brand.HEADER_ROW + count}"
    book.save(output)
    return output.getvalue()

