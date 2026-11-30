"""Identidade dos relatórios operacionais SETTA conforme a referência MRP."""
from datetime import datetime
from functools import lru_cache
from math import ceil
from textwrap import wrap
from zoneinfo import ZoneInfo

from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

CHARCOAL = "333333"
HEADER = "424242"
YELLOW = "FFBB00"
WHITE = "FFFFFF"
ZEBRA = "F0F0F0"
BORDER = "D9D9D9"
HEADER_ROW = 4


def metadata(context=""):
    stamp = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y às %H:%M")
    return "SETTA  |  " + "  |  ".join(part for part in (context, f"Gerado em {stamp}") if part)


@lru_cache(maxsize=128)
def look(kind, shade="", horizontal="left", padding=1, multiline=False):
    """Componentes compartilhados e reutilizados inclusive no modo streaming."""
    bold, fg, bg, size = {
        "title": (True, WHITE, CHARCOAL, 19),
        "context": (True, CHARCOAL, YELLOW, 10),
        "header": (True, WHITE, HEADER, 10),
        "group": (True, CHARCOAL, "E0E0E0", 11),
        "total": (True, CHARCOAL, "FFE7A0", 11),
        "body": (False, CHARCOAL, "" if shade == "transparent" else shade or WHITE, 11),
        "warning": (True, "991B1B", "FDE8E8", 11),
        "attention": (True, "92400E", "FFF3D6", 11),
        "adjustment": (True, CHARCOAL, "FFCC99", 11),
    }[kind]
    font = Font(name="Calibri", size=size, bold=bold, color=fg)
    fill = PatternFill("solid", fgColor=bg) if bg else PatternFill()
    align = Alignment(horizontal=horizontal, vertical="center", indent=padding if horizontal != "center" else 0,
                      wrap_text=multiline or kind == "header")
    border = Border(
        bottom=Side(style="thin", color=BORDER) if kind not in ("title", "context", "header") else None)
    return font, fill, align, border


def apply(cell, kind, shade="", horizontal="left", padding=1, multiline=False):
    cell.font, cell.fill, cell.alignment, cell.border = look(kind, shade, horizontal, padding, multiline)


def banner(ws, title, columns, context="", *, streaming=False, spacer=True):
    """Faixas de largura total nas linhas 1 e 2. A linha 3 separa as faixas da grade."""
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = YELLOW
    ws.sheet_format.defaultRowHeight = 22
    if columns == 1:
        ws.column_dimensions["A"].width = max(48, ws.column_dimensions["A"].width)
    for n, value, kind, height in ((1, title.upper(), "title", 36),
                                    (2, metadata(context), "context", 23)):
        ws.row_dimensions[n].height = height
        if streaming:
            cells = []
            for col in range(1, columns + 1):
                cell = WriteOnlyCell(ws, value if col == 1 else None)
                apply(cell, kind)
                cells.append(cell)
            ws.append(cells)
            if columns > 1:
                ws.merged_cells.add(f"A{n}:{get_column_letter(columns)}{n}")
        else:
            for col in range(1, columns + 1):
                apply(ws.cell(n, col, value if col == 1 else None), kind)
            if columns > 1:
                ws.merge_cells(start_row=n, start_column=1, end_row=n, end_column=columns)
    if spacer:
        ws.row_dimensions[3].height = 7
        if streaming:
            ws.append([])


def row_height(value, column_width, indent=2):
    if not isinstance(value, str) or not value:
        return 22
    usable = max(10, int(column_width) - 3 * indent)
    lines = sum(max(1, len(wrap(line, width=usable))) for line in value.splitlines())
    return max(22, min(210, 12 + 15 * lines))


def apply_table(ws, *, frozen="A", numeric_format=""):
    """Estiliza uma tabela já escrita com o cabeçalho em HEADER_ROW."""
    columns = ws.max_column
    ws.freeze_panes = f"{frozen}{HEADER_ROW + 1}"
    ws.auto_filter.ref = f"A{HEADER_ROW}:{get_column_letter(columns)}{ws.max_row}"
    ws.row_dimensions[HEADER_ROW].height = 34
    for cell in ws[HEADER_ROW]:
        apply(cell, "header", horizontal="center")
    for index, row in enumerate(ws.iter_rows(min_row=HEADER_ROW + 1), HEADER_ROW + 1):
        height = 22
        for cell in row:
            value = cell.value
            numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
            multiline = isinstance(value, str) and len(value) > 30
            if numeric and numeric_format:
                cell.number_format = numeric_format
            apply(cell, "body", shade=ZEBRA if index % 2 == 0 else WHITE,
                  horizontal="right" if numeric else "left", padding=2 if multiline else 1,
                  multiline=multiline)
            if multiline:
                height = max(height, row_height(value, ws.column_dimensions[cell.column_letter].width))
        ws.row_dimensions[index].height = height
