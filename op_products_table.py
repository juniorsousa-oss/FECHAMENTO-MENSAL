"""Apresentação da tabela de produtos, sem regras de cálculo ou exportação."""
from decimal import Decimal, InvalidOperation
from html import escape
import re

import pandas as pd

QUANTITIES = ("Solicitado", "Separado", "Conferido", "Baixado")
COLUMNS = ("Código", "Material", *QUANTITIES, "Conclusão")
_PENDING_ACTION = re.compile(r"^(?:Separar|Conferir) [\d.,]+$")
_MISSING_LOT = re.compile(r"^Lote (.+): falta ([\d.,]+)$", re.IGNORECASE)


def _text(value):
    return "—" if pd.isna(value) or value in ("", "NI") else str(value)


def _quantity(value):
    raw = _text(value)
    if raw == "—":
        return raw
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return raw
    if not number.is_finite():
        return "—"
    # Não arredondar a quantidade calculada, inclusive fracionários.
    result = f"{number:,f}"
    if "." in result:
        result = result.rstrip("0").rstrip(".")
    return result.translate(str.maketrans(".,", ",."))


def _conclusion(text):
    first, *details = text.split(" · ")
    match = _MISSING_LOT.fullmatch(first)
    if match:
        lot, missing = match.groups()
        return "missing", f"Falta baixar: {missing}", [f"Lote: {lot}", *details]
    for prefix, tone, title in (
        ("Falta de baixa:", "missing", "Falta baixar:"),
        ("Falta líquida:", "missing", "Falta baixar:"),
        ("Baixado acima do conferido:", "excess", "Baixa a maior:"),
        ("Excesso líquido:", "excess", "Baixa a maior:"),
    ):
        if first.startswith(prefix):
            return tone, title + first[len(prefix):], details
    if _PENDING_ACTION.fullmatch(first):
        return "open", first, details
    if first.startswith(("Demanda em aberto", "Falta separar", "Falta conferência", "Falta conferir")):
        return "open", first, details
    return "neutral", first, details


def _orientation_notes(details):
    """Quebra evidências em linhas sem alterar o conteúdo das pendências."""
    parts = []
    for note in filter(None, details):
        if note.startswith(("Lote(s): ", "Lote(s) OPS: ")):
            heading, lots = note.split(": ", 1)
            prefix = "Lote OPS" if heading.endswith("OPS") else "Lote"
            parts.extend(f'<span class="fm-prod-note fm-prod-lot">{prefix}: {escape(lot.strip())}</span>'
                         for lot in lots.split("; ") if lot.strip())
        elif _PENDING_ACTION.fullmatch(note):
            parts.append(f'<span class="fm-prod-badge fm-prod-next">{escape(note)}</span>')
        elif note.startswith("Pendência apontada no Geral: "):
            step = note.removeprefix("Pendência apontada no Geral: ")
            parts.append(f'<span class="fm-prod-note fm-prod-next">Também pendente: {escape(step)}</span>')
        else:
            parts.append(f'<span class="fm-prod-note">{escape(note)}</span>')
    return "".join(parts)


def render_products_table(table, *, count_label=""):
    """Uma única tabela sem truncar a conclusão, numeração nem lote."""
    if table.empty:
        return ""
    headers = "".join(
        f'<th scope="col" role="columnheader" class="fm-prod-h-{i}">{label}</th>'
        for i, label in enumerate(COLUMNS)
    )
    body = []
    for *cells, conclusion in table.loc[:, list(COLUMNS)].itertuples(index=False, name=None):
        code, material, *quantities = cells
        tone, label, details = _conclusion(_text(conclusion))
        amounts = "".join(
            f'<td role="cell" class="fm-prod-num fm-prod-q{index}">'
            f'<span class="fm-prod-mobile-label" aria-hidden="true">{name}</span>'
            f'{escape(_quantity(value))}</td>'
            for index, (name, value) in enumerate(zip(QUANTITIES, quantities))
        )
        notes = _orientation_notes(details)
        body.append(
            f'<tr role="row" class="fm-prod-{tone}">'
            f'<th scope="row" role="rowheader" class="fm-prod-code">{escape(_text(code))}</th>'
            f'<td role="cell" class="fm-prod-name">{escape(_text(material))}</td>'
            f'{amounts}<td role="cell" class="fm-prod-result">'
            f'<div class="fm-prod-orientation"><span class="fm-prod-badge">{escape(label)}</span>'
            f'{notes}</div></td></tr>'
        )
    count = len(body)
    shown = count_label or ("1 item exibido" if count == 1 else f"{count} itens exibidos")
    return (
        '<div class="fm-prod"><div class="fm-prod-top">'
        f'<strong>Produtos da OP</strong><span>{escape(shown)}</span></div>'
        '<div class="fm-prod-shell"><table role="table" aria-label="Produtos da OP">'
        f'<thead role="rowgroup"><tr role="row">{headers}</tr></thead>'
        f'<tbody role="rowgroup">{"".join(body)}</tbody></table></div></div>'
    )
