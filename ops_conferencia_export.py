"""Relatório SETTA de OPs e materiais, sob demanda e sem reprocessar as bases."""

from collections import Counter
from datetime import date, datetime
from io import BytesIO
from math import isfinite

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

import setta_excel as brand

MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FILENAME = "SETTA - Conferencia de Baixas.xlsx"
QUANTITY = "#,##0.######"
QUANTITY_FORMATS = ("#,##0",) + tuple("#,##0." + "0" * places for places in range(1, 7))
_GRID_SIDE = Side(style="thin", color=brand.BORDER)
_GRID = Border(left=_GRID_SIDE, right=_GRID_SIDE, top=_GRID_SIDE, bottom=_GRID_SIDE)
_HEADER_SIDE = Side(style="thin", color="696969")
_HEADER_GRID = Border(left=_HEADER_SIDE, right=_HEADER_SIDE, top=_HEADER_SIDE, bottom=_HEADER_SIDE)
COUNT = '#,##0;[Red](#,##0);"–"'
MONEY = '"R$" #,##0.00;[Red]("R$" #,##0.00)'
DATE = "dd/mm/yyyy"
PERCENT = "0.00%"

# Rótulo na planilha, chave do modelo, largura em caracteres e formato nativo.
OP_COLUMNS = (
    ("OP", "OP", 16, "@"), ("Cliente", "Cliente", 30, "@"),
    ("Projeto", "Descrição", 40, "@"),
    ("Faturamento", "DT FAT.", 15, DATE),
    ("Itens: falta baixar", "Falta baixar", 15, COUNT),
    ("Itens: baixa a maior", "Baixa a maior", 15, COUNT),
    ("Itens a validar", "Validar antes", 15, COUNT),
    ("Itens a separar/conferir", "Separar/conferir", 16, COUNT),
    ("Baixa prevista (R$)", "Valor previsto", 18, MONEY),
    ("Baixa real (R$)", "Valor real", 18, MONEY),
    ("Baixa real mês (R$)", "Valor real mês", 20, MONEY),
    ("Materiais no mês", "Materiais baixados mês", 16, COUNT),
)
ITEM_COLUMNS = (
    ("OP", "OP", 15, "@"), ("Código", "Código", 12, "@"),
    ("Material", "Material", 51, "@"),
    ("Ação", "Ação", 20, "@"),
    ("Lote", "Lote", 14, "@"), ("UM", "Unidade", 7, "@"),
    ("Falta baixar", "Falta baixar", 11, QUANTITY),
    ("Baixa a maior", "Baixa a maior", 12, QUANTITY),
    ("Qtd. a validar", "Qtd. a validar", 13, QUANTITY),
    ("Conclusão", "Conclusão", 64, "@"),
)
ACTIONS = ("Falta baixar", "Baixa a maior", "Validar antes", "Revisar fluxo", "Separar/conferir")
TONE = {"Falta baixar": "warning", "Baixa a maior": "danger", "Validar antes": "info",
        "Revisar fluxo": "info", "Separar/conferir": "body"}
EPS = 0.000001
OP_BANDS = (("Identificação da OP", 4), ("Situação dos materiais", 4), ("Valores de baixa", 4))
ITEM_BANDS = (("Identificação do material", 3), ("Tratativa", 3),
              ("Quantidades por lote", 3), ("Orientação", 1))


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
        return str(raw)
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    return number / 100 if fmt == PERCENT else number


def _worksheet(book, name, columns, bands, context, freeze):
    ws = book.create_sheet(name)
    ws.freeze_panes = f"{freeze}{brand.HEADER_ROW + 1}"
    for index, (_, _, width, _) in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.sheet_view.zoomScale = 90
    ws.row_dimensions[3].height = 21
    ws.row_dimensions[brand.HEADER_ROW].height = 31
    ws.print_title_rows = f"1:{brand.HEADER_ROW}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = Worksheet.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.oddFooter.right.text = "Página &P de &N"
    brand.banner(ws, f"Conferência de baixas  /  {name}", len(columns), context,
                 streaming=True, spacer=False)
    ws.sheet_format.defaultRowHeight = 24
    sections = []
    for label, span in bands:
        start = len(sections) + 1
        for offset in range(span):
            cell = WriteOnlyCell(ws, label.upper() if offset == 0 else None)
            brand.apply(cell, "total", horizontal="center")
            sections.append(cell)
        if span > 1:
            ws.merged_cells.add(f"{get_column_letter(start)}3:{get_column_letter(start + span - 1)}3")
    ws.append(sections)
    header = []
    for label, _, _, _ in columns:
        cell = WriteOnlyCell(ws, label)
        brand.apply(cell, "header", horizontal="center")
        cell.border = _HEADER_GRID
        header.append(cell)
    ws.append(header)
    return ws


def _quantity_format(value):
    # An optional decimal part can leave the locale separator visible on integers.
    # Use the displayed precision (up to six places) without rounding the cell itself.
    if value is None:
        return QUANTITY_FORMATS[0]
    decimals = f"{value:.6f}".split(".")[1].rstrip("0")
    return QUANTITY_FORMATS[len(decimals)]


def _append(ws, columns, values, severity, row_number, styled_key):
    shade = brand.ZEBRA if row_number % 2 == 0 else brand.WHITE
    kind = {"danger": "warning", "warning": "attention", "info": "group"}.get(severity, "body")
    cells = []
    height = 24
    for _, key, width, fmt in columns:
        value = _value(values.get(key), fmt, key)
        cell = WriteOnlyCell(ws, value)
        if isinstance(value, str):
            # Explicit string cell even for data beginning with =,+,-,@ (no formula).
            cell.data_type = "s"
        cell.number_format = _quantity_format(value) if fmt == QUANTITY else fmt
        wrap = isinstance(value, str) and (len(value) > width - 4 or "\n" in value)
        highlight = (kind if key == styled_key else
                     "attention" if key == "Falta baixar" and value else
                     "warning" if key == "Baixa a maior" and value else
                     "group" if key == "Qtd. a validar" and value else
                     "body")
        identifier = key in ("OP", "Código", "Lote", "Unidade")
        brand.apply(cell, highlight, shade=shade,
                    horizontal="center" if identifier or fmt == DATE else "left" if fmt == "@" else "right",
                    multiline=wrap)
        cell.border = _GRID
        if wrap:
            height = max(height, brand.row_height(value, width, indent=0 if identifier else 1) - 4)
        cells.append(cell)
    if height > 24:
        ws.row_dimensions[row_number].height = height
    ws.append(cells)


def _format_quantity(value):
    return f"{value:,.6f}".rstrip("0").rstrip(".").translate(str.maketrans(".,", ",."))


def _as_text(raw):
    return str(raw) if pd.notna(raw) else ""


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if isfinite(n) else None


def _item_rows(source, *, has_ops, stale_ops=False):
    """Só recomenda baixa para falta líquida com saldo por lote incontroverso."""
    reason = _as_text(source.get("Inconsistência"))
    pending = _as_text(source.get("Pendência da demanda"))
    observation = _as_text(source.get("Observação OPS"))
    outcome = _as_text(source.get("Resultado"))
    reported = _number(source.get("Reportado (inferido)"))
    checked = (reported if reported is not None
               else _number(source.get("Conferido (inferido)")))
    issued = _number(source.get("Baixado"))
    delta = _number(source.get("Diferença"))
    raw_lots = source.get("Detalhes por lote")
    lots = raw_lots if isinstance(raw_lots, (tuple, list)) else ()
    missing = [(lot, gap) for lot, _, _, gap, _ in lots if lot and gap is not None and gap > EPS]
    excess = [(lot, gap) for lot, _, _, _, gap in lots if lot and gap is not None and gap > EPS]
    base = {key: source.get(key) for key in ("OP", "Código", "Material", "Unidade")}

    refs = tuple(dict.fromkeys(
        lot.strip() for field in ("Lotes Geral", "Lotes OPS")
        for lot in _as_text(source.get(field)).split(",") if lot.strip()
    ))
    known_lots = ", ".join(refs) or None

    def line(action, conclusion, lot=None, amount=None, review=None):
        return {**base, "Ação": action, "Lote": lot, "Conclusão": conclusion,
                "Qtd. a validar": review, action: amount}

    def mixed_review(prefix):
        net = _format_quantity(abs(delta))
        check = f"{prefix} no total: {net}. Validar antes de lançar."
        return [
            line("Validar antes", f"Falta no lote pela base. {check}", lot, review=q)
            for lot, q in missing
        ] + [
            line("Validar antes", f"Baixa a maior no lote pela base. {check}", lot, review=q)
            for lot, q in excess
        ]

    if stale_ops:
        return ([line("Validar antes", "Reconferir a OP com a versão mais recente do OPS.")]
                if _item_rows(source, has_ops=has_ops) else [])
    if not _as_text(source.get("Código")):
        return [line("Validar antes", "Material sem código. Não lançar.", known_lots, review=checked)]
    stage_review = _as_text(source.get("Baixa sem etapa"))
    if stage_review:
        return [line("Revisar fluxo", stage_review, known_lots)]
    review = _as_text(source.get("Revisão de reporte"))
    if review:
        return [line("Validar antes", review, known_lots,
                     review=_number(source.get("Quantidade a validar")))]
    # Um excesso já apurado contra a conferência não é pendência de separação
    # só porque o campo explícito de reporte do material está vazio.
    if reported is not None and reported <= EPS and (
        reason != "Baixa acima do conferido" or delta is None or delta >= -EPS
    ):
        return ([line("Separar/conferir", pending + ". Ainda não é baixa.", known_lots)]
                if pending else [])
    if not has_ops:
        return [line("Validar antes", "OP sem referência no OPS. Não lançar.", known_lots, review=checked)]
    if reason == "Baixa sem referência no Geral":
        return [line("Validar antes", "Baixa sem referência no Geral. Não lançar.",
                     known_lots, review=issued)]
    if delta is None and (reason or outcome not in ("", "Regularizado") and not pending):
        return [line("Validar antes", "Sem quantidade de referência confiável. Não lançar.", known_lots, review=issued)]
    if delta is not None and delta > EPS:
        gap = _format_quantity(delta)
        coherent = (issued is not None and checked is not None and issued > EPS
                    and abs(checked - issued - delta) <= EPS
                    and abs(sum(q for _, q in missing) - sum(q for _, q in excess) - delta) <= EPS)
        exact_lots = bool(lots) and all(m is not None and x is not None for _, _, _, m, x in lots)
        if coherent and exact_lots and missing and excess:
            original = [(lot, qty) for lot, qty, _, _, _ in lots
                        if qty is not None and qty > EPS]
            if (len(original) == len(missing) == 1 and original[0][0] == missing[0][0]
                    and abs(sum(q for _, q in original) - checked) <= EPS):
                lot, original_qty = original[0]
                others = "; ".join(f"{other}: {_format_quantity(qty)}" for other, qty in excess)
                return [line("Falta baixar", f"{'Reportado' if reported is not None else 'Conferido'} no lote original: "
                             f"{_format_quantity(original_qty)}. "
                             f"Já baixado em outro lote: {others}.", lot, delta)]
            return mixed_review("Falta")
        if issued is None or checked is None or issued < -EPS or abs(checked - issued - delta) > EPS or excess or not missing or any(
            m is None or x is None for _, _, _, m, x in lots
        ) or abs(sum(q for _, q in missing) - delta) > EPS:
            return [line("Validar antes", f"Falta líquida: {gap}. Conferir lotes ou estornos antes de lançar.",
                         known_lots, review=delta)]
        return [line("Falta baixar", "Conferir saldo no MES antes de lançar.", lot, q)
                for lot, q in missing]
    if delta is not None and delta < -EPS:
        extra = -delta
        if missing and excess and all(m is not None and x is not None for _, _, _, m, x in lots):
            return mixed_review("Baixa a maior")
        if missing and excess:
            return [line("Validar antes", "Há falta e excesso em lotes diferentes. Não lançar.",
                         known_lots, review=extra)]
        detail = ("Possível duplicidade. Conferir estorno." if "duplicidade" in observation.casefold()
                  else "Conferir lançamento e estorno. Não baixar novamente.")
        if excess and abs(sum(q for _, q in excess) - extra) <= EPS:
            return [line("Baixa a maior", detail, lot, q) for lot, q in excess]
        return [line("Baixa a maior", detail, known_lots, amount=extra)]
    if pending:
        return [line("Separar/conferir", pending + ". Ainda não é baixa.", known_lots)]
    if observation:
        return [line("Validar antes", "Quantidade bate; conferir a troca de lote. Não lançar.",
                     known_lots, review=checked)]
    return []


def export_workbook(view, details, *, card_status=None, material_conclusion=None,
                    context="", stale_orders=(), public_period=None, issue_month_label=""):
    """Gera a lista de ação dos filtros; quantidades no resumo contam materiais, não unidades."""
    if public_period is not None:
        start, end = public_period
        billing = pd.to_datetime(view["DT FAT."], format="%d/%m/%Y", errors="coerce")
        reported = pd.to_datetime(view["Data de reporte"], format="%Y-%m-%d", errors="coerce")
        in_month = billing.between(pd.Timestamp(start), pd.Timestamp(end))
        in_month_report = reported.between(pd.Timestamp(start), pd.Timestamp(end))
        view = view.loc[in_month | in_month_report].copy()
        # Uma OP reportada no mês pode ter NF anterior ou posterior. O Excel
        # público não expõe a data de faturamento fora da competência.
        view.loc[~in_month.loc[view.index], "DT FAT."] = ""
        context = f"Mês atual · {start:%m/%Y}"
    if issue_month_label:
        context += f" · Competência da baixa: {issue_month_label}"
    output = BytesIO()
    book = Workbook(write_only=True)
    ws_ops = _worksheet(book, "OPs Geral", OP_COLUMNS, OP_BANDS, context, "B")
    ws_items = _worksheet(book, "Materiais", ITEM_COLUMNS, ITEM_BANDS, context, "C")
    selected = details.loc[details["OP"].isin(view["OP"])]
    groups = selected.groupby("OP", sort=False).indices
    item_lists = {action: [] for action in ACTIONS}
    item_count = 0
    stale_orders = set(stale_orders)
    for op_count, source in enumerate(view.to_dict("records"), 1):
        op = dict(source)
        has_ops = not op.get("Sem referência OPS", False)
        materials = selected.iloc[groups.get(op["OP"], [])].to_dict("records")
        counts = Counter()
        for material in materials:
            classified = _item_rows(material, has_ops=has_ops, stale_ops=op["OP"] in stale_orders)
            for action in {line["Ação"] for line in classified}:
                counts["Separar/conferir" if action == "Revisar fluxo" else action] += 1
            if op["OP"] not in stale_orders:
                for line in classified:
                    item_lists[line["Ação"]].append(line)
        if op["OP"] in stale_orders:
            item_lists["Validar antes"].append({
                "OP": op["OP"], "Ação": "Validar antes",
                "Conclusão": "OP com baixa atualizada. Reexportar com o OPS mais recente.",
            })
        op.update({action: counts[action] for action in ACTIONS})
        _append(ws_ops, OP_COLUMNS, op, "body", brand.HEADER_ROW + op_count, None)
    for action, lines in item_lists.items():
        for line in lines:
            item_count += 1
            _append(ws_items, ITEM_COLUMNS, line, TONE[action], brand.HEADER_ROW + item_count, "Ação")
    for ws, cols, count in ((ws_ops, OP_COLUMNS, len(view)), (ws_items, ITEM_COLUMNS, item_count)):
        ws.auto_filter.ref = f"A{brand.HEADER_ROW}:{get_column_letter(len(cols))}{brand.HEADER_ROW + count}"
    book.save(output)
    return output.getvalue()
