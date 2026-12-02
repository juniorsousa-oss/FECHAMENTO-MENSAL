from __future__ import annotations

import base64
import html
import io
import sys
from time import perf_counter

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

_FM_RUN_STARTED = perf_counter()

# Tabelas flexíveis SETTA: acompanha a quantidade de linhas filtradas.
def _setta_table_height(data, requested=None):
    """Altura baseada nas linhas reais (DataFrame ou pandas.Styler)."""
    if isinstance(requested, str):
        return requested
    frame = getattr(data, "data", data)
    try:
        rows = len(frame)
    except (TypeError, ValueError, AttributeError):
        return requested if isinstance(requested, int) and requested >= 120 else None
    ceiling = max(120, requested) if isinstance(requested, int) and requested > 0 else 600
    return int(min(ceiling, max(120, 42 + 35 * (min(max(0, rows), 100) + 1))))


def _setta_dataframe(data, *args, **kwargs):
    height = _setta_table_height(data, kwargs.get("height"))
    if height is None:
        kwargs.pop("height", None)
    else:
        kwargs["height"] = height
    return st.dataframe(data, *args, **kwargs)


def _setta_data_editor(data, *args, **kwargs):
    if kwargs.get("num_rows") != "dynamic":
        height = _setta_table_height(data, kwargs.get("height"))
        if height is None:
            kwargs.pop("height", None)
        else:
            kwargs["height"] = height
    return st.data_editor(data, *args, **kwargs)


from PIL import Image, ImageDraw, ImageFont
from cb_balance_math import (
    CB_COUNT_COLUMNS, contagens_por_fonte,
    saldo_categoria as _sum_cb_category, numero_br as _decimal_number_br,
)
from competence_calendar import default_analysis_month, latest_closed_month, selectable_months, snapshot_is_current
from closing_dashboard import (
    close_selected_month, official_closing_keys, read_quality_rows, valid_closing_base,
)

import inventory_db as db
import central_fechamento_data as central_data
from report_parser import parse_inventory_report, parse_inventory_balance_report
from cb_parser import (
    find_bar_catalog_matches,
    normalize_bar_identifier,
    normalize_code,
    parse_barramentos_excel,
    parse_cadastros,
    parse_cadastros_frame,
    parse_chapas_eml,
    parse_interno_excel,
    resolve_chapa_rows,
)
from ui import inject_css, render_shell, section_surface

ROOT = Path(__file__).parent
FAVICON_FILE = ROOT / "config" / "favicon_setta.b64"
TZ = ZoneInfo("America/Sao_Paulo")

CONNECTED_API_SOURCE_KEYS = {
    "analitico",
    "cadastros",
    "relatorio_geral",
    "endereco",
}

DEFAULT_CONFIG = {
    "title": "FECHAMENTO MENSAL",
    "subtitle": "Inventário • Conferências • Baixas • Movimentações • Fechamento",
    "sidebar_title": "FECHAMENTO MENSAL",
    "sidebar_subtitle": "Análises de inventário",
    "menu_labels": {
        "Dashboard": "DASHBOARD",
        "Conferência de chapas e barramentos": "CONFERÊNCIA DE CHAPAS E BARRAMENTOS",
        "Conferência de baixas": "CONFERÊNCIA DE BAIXAS",
        "Análise de movimentações": "ANÁLISE DE MOVIMENTAÇÕES",
        "Relatórios": "RELATÓRIOS",
        "Configurações": "CONFIGURAÇÕES",
    },
}

PAGES = [
    "Dashboard",
    "Conferência de chapas e barramentos",
    "Conferência de baixas",
    "Análise de movimentações",
    "Relatórios",
    "Configurações",
]

MONTHS_PT = {
    1: "JANEIRO",
    2: "FEVEREIRO",
    3: "MARÇO",
    4: "ABRIL",
    5: "MAIO",
    6: "JUNHO",
    7: "JULHO",
    8: "AGOSTO",
    9: "SETEMBRO",
    10: "OUTUBRO",
    11: "NOVEMBRO",
    12: "DEZEMBRO",
}




CB_SOURCE_LABELS = {
    "CHAPAS_EMAIL": "CHAPAS · E-MAIL",
    "BARRAMENTOS_EXCEL": "BARRAMENTOS · EXCEL",
    "INTERNO_EXCEL": "ALMOXARIFADO · BARRAS",
    "INTERNO_MANUAL": "ALMOXARIFADO · MANUAL",
}


@st.cache_data(show_spinner=False, ttl=600, max_entries=1)
def load_global_visual_config() -> dict:
    """Cache Streamlit persiste entre reruns; lru_cache era recriado por execução."""
    try:
        return central_data.load_visual_config() or {}
    except Exception:
        return {}


GLOBAL_VISUAL_CONFIG = load_global_visual_config()


@st.cache_resource(show_spinner=False, max_entries=1)
def browser_icon():
    try:
        raw = central_data.favicon_bytes(GLOBAL_VISUAL_CONFIG)
        if raw:
            image = Image.open(io.BytesIO(raw))
            image.load()
            return image
    except Exception:
        pass

    try:
        raw = base64.b64decode(
            FAVICON_FILE.read_text(encoding="utf-8").strip(),
            validate=True,
        )
        image = Image.open(io.BytesIO(raw))
        image.load()
        return image
    except Exception:
        return "📄"


st.set_page_config(
    page_title="FECHAMENTO MENSAL | SETTA",
    page_icon=browser_icon(),
    layout="wide",
    initial_sidebar_state="expanded",
)

inject_css()


@st.cache_data(show_spinner=False, max_entries=4)
def cached_parse_cadastros(raw: bytes, file_name: str) -> dict:
    return parse_cadastros(raw, file_name)


@st.cache_data(show_spinner=False)
def build_almox_barras_model() -> bytes:
    output = io.BytesIO()
    model = pd.DataFrame(
        columns=["BARRAMENTO", "QUANTIDADE"]
    )
    with pd.ExcelWriter(
        output,
        engine="openpyxl",
    ) as writer:
        model.to_excel(
            writer,
            index=False,
            sheet_name="CONTAGEM",
        )

        ws = writer.book["CONTAGEM"]
        ws.freeze_panes = "A2"
        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 18

    output.seek(0)
    return output.getvalue()


def supplement_cb_historical_counts(
    saved_items: list[dict],
    count_rows: list[dict],
    exclusion_rows: list[dict],
    catalog: list[dict],
) -> list[dict]:
    """Anexa contagens legadas ausentes do histórico sem recalcular o fechamento.

    O histórico antigo guarda apenas ajustes. Os saldos ausentes ficam em branco
    porque não há fotografia de reconciliação arquivada para esses códigos.
    """
    combined = list(saved_items or [])
    included_codes = {normalize_code(row.get("codigo")) for row in combined}
    excluded_codes = {
        normalize_code(row.get("codigo"))
        for row in exclusion_rows or []
        if bool(row.get("ativo", True))
    }
    by_code: dict[str, list[dict]] = {}
    for row in count_rows or []:
        codigo = normalize_code(row.get("codigo"))
        if not codigo or codigo in included_codes or codigo in excluded_codes:
            continue
        by_code.setdefault(codigo, []).append(row)

    catalog_map = {
        normalize_code(row.get("codigo")): row
        for row in catalog or []
        if normalize_code(row.get("codigo"))
    }
    for codigo, raw_counts in sorted(by_code.items()):
        manual = [
            row for row in raw_counts
            if str(row.get("fonte") or "") == "INTERNO_MANUAL"
        ]
        selected_counts = [
            row for row in raw_counts
            if str(row.get("fonte") or "") not in {"INTERNO_MANUAL", "INTERNO_EXCEL"}
        ]
        if manual:
            selected_counts.extend(manual)
        else:
            selected_counts.extend(
                row for row in raw_counts
                if str(row.get("fonte") or "") == "INTERNO_EXCEL"
            )
        physical = sum(float(row.get("quantidade_fisica") or 0) for row in selected_counts)
        item = catalog_map.get(codigo) or {}
        categoria = str(item.get("categoria") or "").strip().upper()
        unidade = "PC" if codigo in {"06000210", "06000211"} else (
            "KG" if categoria == "CHAPA" else "MT" if categoria == "BARRA DE COBRE" else ""
        )
        combined.append({
            "codigo": codigo,
            "categoria": categoria,
            "descricao": str(item.get("descricao") or ""),
            "um": unidade,
            "saldo_fechamento": None,
            "saldo_atual": None,
            "saldo_base_ajuste": None,
            "base_origem": "NÃO ARQUIVADA",
            "fisico": physical,
            "custo_unitario": None,
            "contagem_assumida_zero": False,
            "diferenca_qtd": 0,
            "previsao_valor": 0,
            "situacao_contagem": "CONTAGEM HISTÓRICA · SEM AJUSTE ARQUIVADO",
        })
    return combined


def build_cb_protheus_movement_report(
    items: list[dict],
    competencia: date,
) -> bytes:
    """Exporta todas as contagens arquivadas; só divergências geram movimentos."""
    rows = []

    def _numero_ou_vazio(valor):
        return None if valor is None or pd.isna(valor) else float(valor)

    for item in items or []:
        try:
            ajuste = float(item.get("diferenca_qtd") or 0)
        except Exception:
            ajuste = 0.0

        # Contagens sem ajuste são essenciais para rastreabilidade do fechamento.
        possui_movimento = abs(ajuste) > 1e-9

        try:
            previsao = float(item.get("previsao_valor") or 0)
        except Exception:
            previsao = 0.0

        rows.append(
            {
                "COMPETÊNCIA": month_label(competencia),
                "CATEGORIA": str(item.get("categoria") or ""),
                "CÓDIGO": str(item.get("codigo") or ""),
                "DESCRIÇÃO": str(item.get("descricao") or ""),
                "U.M.": str(item.get("um") or ""),
                "AÇÃO PROTHEUS": (
                    "SEM MOVIMENTAÇÃO" if not possui_movimento
                    else "INSERIR" if ajuste > 0 else "BAIXAR"
                ),
                "QUANTIDADE PROTHEUS": abs(ajuste),
                "AJUSTE QTD (SINAL)": ajuste,
                "SALDO FECHAMENTO": _numero_ou_vazio(item.get("saldo_fechamento")),
                "SALDO ATUAL": _numero_ou_vazio(item.get("saldo_atual")),
                "SALDO BASE AJUSTE": _numero_ou_vazio(item.get("saldo_base_ajuste")),
                "BASE USADA": str(item.get("base_origem") or ""),
                "FÍSICO": float(item.get("fisico") or 0),
                "CUSTO UNITÁRIO (R$)": _numero_ou_vazio(item.get("custo_unitario")),
                "IMPACTO (R$)": previsao,
                "VALOR MOVIMENTAÇÃO (R$)": abs(previsao),
                "CONTAGEM ASSUMIDA ZERO": bool(
                    item.get("contagem_assumida_zero")
                ),
                "SITUAÇÃO CONTAGEM": str(
                    item.get("situacao_contagem")
                    or ("DIVERGÊNCIA" if possui_movimento else "CONFERIDO")
                ),
            }
        )

    import setta_excel as brand

    report = pd.DataFrame(rows)
    output = io.BytesIO()

    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        report.to_excel(
            writer,
            index=False,
            sheet_name="MOVIMENTAÇÃO PROTHEUS",
            startrow=brand.HEADER_ROW - 1,
        )

        ws = writer.book["MOVIMENTAÇÃO PROTHEUS"]


        widths = {
            "A": 18,
            "B": 20,
            "C": 16,
            "D": 48,
            "E": 10,
            "F": 18,
            "G": 22,
            "H": 20,
            "I": 20,
            "J": 18,
            "K": 20,
            "L": 18,
            "M": 16,
            "N": 22,
            "O": 18,
            "P": 26,
            "Q": 24,
        }
        for column, width in widths.items():
            ws.column_dimensions[column].width = width

        qty_format = '#,##0.000'
        money_format = 'R$ #,##0.00;[Red]R$ -#,##0.00'
        unit_money_format = 'R$ #,##0.0000;[Red]R$ -#,##0.0000'

        brand.banner(ws, "Movimentação Protheus  /  Chapas e barramentos", ws.max_column,
                     f"Competência {competencia:%m/%Y}")
        brand.apply_table(ws)
        for row_idx in range(brand.HEADER_ROW + 1, ws.max_row + 1):
            for col_idx in [7, 8, 9, 10, 11, 13]:
                ws.cell(row_idx, col_idx).number_format = qty_format
            ws.cell(row_idx, 14).number_format = unit_money_format
            ws.cell(row_idx, 15).number_format = money_format
            ws.cell(row_idx, 16).number_format = money_format

    output.seek(0)
    return output.getvalue()


@st.cache_data(show_spinner=False, ttl=300, max_entries=2)
def load_api_sources() -> list[dict]:
    sources = db.list_data_sources()
    return [
        row
        for row in sources
        if str(row.get("source_key") or "").strip().lower()
        in CONNECTED_API_SOURCE_KEYS
    ]


@st.cache_data(show_spinner=False, ttl=30, max_entries=2)
def load_inventory_overview() -> tuple[list[dict], list[dict]]:
    # São leituras independentes: executar juntas corta uma viagem sequencial.
    url, key = db.supabase_url(), db.supabase_key()
    with ThreadPoolExecutor(max_workers=2) as executor:
        imports = executor.submit(
            db.read_with_connection, db.list_inventory_imports, url, key
        )
        summaries = executor.submit(
            db.read_with_connection, db.list_inventory_summaries, url, key
        )
        return imports.result(), summaries.result()


@st.cache_data(show_spinner=False, ttl=90, max_entries=4)
def load_cb_adjustment_history() -> list[dict]:
    return db.list_cb_adjustment_history()


@st.cache_data(show_spinner=False, ttl=600, max_entries=4)
def cached_parse_cb_source(raw: bytes, file_name: str, source: str) -> dict:
    if source == "chapas":
        return parse_chapas_eml(raw, file_name)
    if source == "barramentos":
        return parse_barramentos_excel(raw, file_name)
    if source == "almoxarifado":
        return parse_interno_excel(raw, file_name)
    raise ValueError("Fonte física inválida.")


@st.cache_data(show_spinner=False, ttl=25, max_entries=6)
def load_cb_page_snapshot(competencia: date, *, include_feeder: bool = True) -> dict[str, list[dict]]:
    """Leituras independentes da conferência, com cache curto e invalidação nas gravações.

    As requisições são de leitura; o cache evita repetir consultas a cada
    filtro ou abertura de seção. Nenhuma quantidade, valor ou critério é alterado.
    """
    sources = {
        "saldos": lambda: db.list_cb_system_balances(competencia),
        "catalogo": db.list_cb_catalog,
        "contagens": lambda: db.list_cb_counts(competencia),
        "exclusoes": lambda: db.list_cb_exclusions(competencia),
    }
    if include_feeder:
        sources.update({
            "mapeamentos_chapas": db.list_cb_sheet_mappings,
            "mapeamentos_fisicos": db.list_cb_physical_mappings,
            "importacoes": lambda: db.list_cb_imports(competencia),
        })
    # Resolve credenciais uma única vez na thread Streamlit. Nenhum worker
    # acessa st.secrets, evitando autenticação incorreta em segundo plano.
    url, key = db.supabase_url(), db.supabase_key()
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="fm-cb") as pool:
        futures = {
            name: pool.submit(db.read_with_connection, reader, url, key)
            for name, reader in sources.items()
        }
        return {name: futures[name].result() for name in sources}



def month_start(value: date | datetime) -> date:
    return date(value.year, value.month, 1)


def previous_month(value: date) -> date:
    if value.month == 1:
        return date(value.year - 1, 12, 1)
    return date(value.year, value.month - 1, 1)


def closing_date(competencia: date) -> date:
    """Último dia do mês da competência, usado como data efetiva do fechamento."""
    if competencia.month == 12:
        next_month = date(competencia.year + 1, 1, 1)
    else:
        next_month = date(competencia.year, competencia.month + 1, 1)
    return next_month - timedelta(days=1)


def competencia_from_source_update(meta: dict) -> date:
    """A fonte atualizada no mês seguinte pertence ao fechamento anterior."""
    raw = str((meta or {}).get("last_update_at") or "").strip()
    if raw:
        try:
            updated_at = datetime.fromisoformat(
                raw.replace("Z", "+00:00")
            )
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=TZ)
            local_date = updated_at.astimezone(TZ).date()
            return previous_month(month_start(local_date))
        except Exception:
            pass

    return previous_month(
        month_start(datetime.now(TZ).date())
    )


def month_label(value: date) -> str:
    return f"{MONTHS_PT[value.month]}/{value.year}"


def money_br(value: object) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except Exception:
        return "—"
    sign = "-" if number < 0 else ""
    text = f"{abs(number):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {sign}{text}"


def number_br(value: object, decimals: int = 3) -> str:
    # A exibição deve respeitar a mesma precisão decimal usada na soma.
    return _decimal_number_br(value, decimals)


def delta_class(value: float | None) -> str:
    if value is None:
        return ""
    if value < 0:
        return " negative"
    if value > 0:
        return " positive"
    return ""


def stock_card(title: str, initial: float | None, final: float | None) -> str:
    summary = None if initial is None or final is None else final - initial
    return (
        '<div class="inventory-box">'
        f'<div class="inventory-box-title">{title}</div>'
        '<div class="inventory-row">'
        '<div class="inventory-label">Inicial</div>'
        f'<div class="inventory-value">{money_br(initial)}</div>'
        '</div>'
        '<div class="inventory-row">'
        '<div class="inventory-label">Final</div>'
        f'<div class="inventory-value">{money_br(final)}</div>'
        '</div>'
        '<div class="inventory-row">'
        '<div class="inventory-label">Resumo</div>'
        f'<div class="inventory-value{delta_class(summary)}">{money_br(summary)}</div>'
        '</div>'
        '</div>'
    )


def section_band(kicker: str, title: str, note: str) -> None:
    st.markdown(
        f"""
        <div class="section-band">
            <div class="section-band-kicker">{kicker}</div>
            <div class="section-band-title">{title}</div>
            <div class="section-band-note">{note}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def cb_stage_header(number: str, title: str, description: str) -> None:
    """Divisor de etapa exclusivo da conferência de chapas e barramentos."""
    st.markdown(
        '<div class="cb-stage-header">'
        f'<span class="cb-stage-number">{html.escape(number)}</span>'
        '<div class="cb-stage-copy">'
        f'<div class="cb-stage-name">{html.escape(title)}</div>'
        f'<div class="cb-stage-description">{html.escape(description)}</div>'
        '</div></div>',
        unsafe_allow_html=True,
    )



@st.cache_resource(show_spinner=False, ttl=300, max_entries=4)
def load_central_analitico(version_token: str) -> tuple[dict, dict, dict]:
    del version_token
    source, meta = central_data.download_preferred_source("analitico")
    file_name = str(meta.get("last_file_name") or "ANALITICO.xltx")
    if source.get("normalized"):
        frame = central_data.normalized_frame(
            source["pack"],
            sheet_contains="saldos em estoque",
            fallback_last=True,
        )
        parsed = parse_inventory_report(frame, file_name)
        balance = parse_inventory_balance_report(frame, file_name)
    else:
        raw = source["raw"]
        parsed = parse_inventory_report(raw, file_name)
        balance = parse_inventory_balance_report(raw, file_name)
    return parsed, balance, meta


@st.cache_resource(show_spinner=False, ttl=300, max_entries=4)
def load_central_cadastros(
    version_token: str,
) -> tuple[dict, dict]:
    del version_token
    source, meta = central_data.download_preferred_source("cadastros")
    file_name = str(
        meta.get("last_file_name") or "CADASTROS.xltx"
    )
    if source.get("normalized"):
        frame = central_data.normalized_frame(source["pack"])
        parsed = parse_cadastros_frame(frame, file_name)
    else:
        parsed = parse_cadastros(source["raw"], file_name)
    return parsed, meta


@st.cache_resource(show_spinner=False, ttl=360, max_entries=6)
def _cached_preview_summaries(competencia: date, version_token: str, _rows: list[dict]) -> list[dict]:
    # A chave inclui a versão da fonte; o payload extenso não é re-hasheado a cada filtro.
    del version_token
    return build_preview_summaries(competencia, _rows)


def build_preview_summaries(competencia: date, rows: list[dict]) -> list[dict]:
    if not rows:
        return []

    frame = pd.DataFrame(rows).copy()
    frame["valor_estoque"] = pd.to_numeric(
        frame.get("valor_estoque"), errors="coerce"
    ).fillna(0.0)
    frame["armz"] = frame.get("armz", "").fillna("").astype(str).str.strip()
    frame["tp"] = frame.get("tp", "").fillna("").astype(str).str.strip()
    key = competencia.replace(day=1).isoformat()

    output = [
        {
            "competencia": key,
            "dimensao": "TOTAL",
            "chave": "TOTAL",
            "armz": None,
            "tp": None,
            "valor_total": float(frame["valor_estoque"].sum()),
            "itens": int(len(frame)),
        }
    ]

    for armz, group in frame.groupby("armz", dropna=False):
        if not str(armz).strip():
            continue
        output.append(
            {
                "competencia": key,
                "dimensao": "ARMZ",
                "chave": f"ARMZ:{armz}",
                "armz": str(armz),
                "tp": None,
                "valor_total": float(group["valor_estoque"].sum()),
                "itens": int(len(group)),
            }
        )

    for tp, group in frame.groupby("tp", dropna=False):
        if not str(tp).strip():
            continue
        output.append(
            {
                "competencia": key,
                "dimensao": "TP",
                "chave": f"TP:{tp}",
                "armz": None,
                "tp": str(tp),
                "valor_total": float(group["valor_estoque"].sum()),
                "itens": int(len(group)),
            }
        )

    for (armz, tp), group in frame.groupby(["armz", "tp"], dropna=False):
        if not str(armz).strip() or not str(tp).strip():
            continue
        output.append(
            {
                "competencia": key,
                "dimensao": "ARMZ_TP",
                "chave": f"ARMZ_TP:{armz}|{tp}",
                "armz": str(armz),
                "tp": str(tp),
                "valor_total": float(group["valor_estoque"].sum()),
                "itens": int(len(group)),
            }
        )

    return output


def build_manual_closing_context(
    competencia: date,
    balance_rows: list[dict],
    central_parsed: dict,
) -> dict:
    """Converte a fotografia manual do último dia em uma base de fechamento."""
    metadata_rows = list(central_parsed.get("rows") or []) + list(
        central_parsed.get("errors") or []
    )

    by_pair: dict[tuple[str, str], dict] = {}
    by_code: dict[str, list[dict]] = {}
    for row in metadata_rows:
        code = normalize_code(row.get("codigo"))
        armz = str(row.get("armz") or "").strip()
        if not code:
            continue
        by_pair[(code, armz)] = row
        by_code.setdefault(code, []).append(row)

    parsed: list[dict] = []
    errors: list[dict] = []

    for index, row in enumerate(balance_rows or [], start=1):
        code = normalize_code(row.get("codigo"))
        armz = str(row.get("armz") or "").strip()
        meta = by_pair.get((code, armz))
        if meta is None:
            candidates = by_code.get(code) or []
            if len(candidates) == 1:
                meta = candidates[0]
        meta = meta or {}

        tp = str(row.get("tp") or meta.get("tp") or "").strip() or "SEM TP"
        descricao = str(
            row.get("descricao") or meta.get("descricao") or ""
        ).strip()
        descricao_armazem = str(
            row.get("descricao_armazem")
            or meta.get("descricao_armazem")
            or ""
        ).strip()

        try:
            saldo = float(row.get("saldo") or 0)
        except Exception:
            saldo = 0.0
        try:
            valor_estoque = float(row.get("valor_estoque") or 0)
        except Exception:
            valor_estoque = 0.0

        item = {
            "linha": index,
            "codigo": code,
            "tp": tp,
            "armz": armz,
            "saldo": saldo,
            "valor_estoque": valor_estoque,
            "descricao": descricao,
            "descricao_armazem": descricao_armazem,
        }

        reasons = []
        if not tp:
            reasons.append("TP NÃO INFORMADO")
        if not armz:
            reasons.append("ARMZ NÃO INFORMADO")
        if saldo <= 0:
            reasons.append("SEM SALDO OU SALDO NEGATIVO")
        if valor_estoque <= 0:
            reasons.append("SEM CUSTO OU VALOR NEGATIVO")

        if reasons:
            errors.append({**item, "motivo": " / ".join(reasons)})
        else:
            parsed.append(
                {
                    key: value
                    for key, value in item.items()
                    if key != "linha"
                }
            )

    first = (balance_rows or [{}])[0] if balance_rows else {}
    return {
        "file_name": str(first.get("arquivo_nome") or "CARGA_MANUAL.xlsx"),
        "rows": parsed,
        "errors": errors,
        "total_rows": len(parsed) + len(errors),
        "valid_rows": len(parsed),
        "invalid_rows": len(errors),
        "total_value": sum(
            float(item.get("valor_estoque") or 0)
            for item in parsed
        ),
        "source_updated_at": first.get("importado_em"),
        "source_kind": "manual_closing",
        "competencia": competencia.isoformat(),
    }


def central_analitico_context(force: bool = False) -> dict:
    if force:
        central_data.source_state_for.clear()
        central_data._consumer_status_rows.clear()
        st.session_state.pop("_fm_analitico_synced", None)
    try:
        meta = central_data.source_state()
    except Exception as exc:
        return {"available": False, "error": str(exc)}

    if not meta or not bool(meta.get("available", True)):
        return {"available": False, "meta": meta, "error": "ANALÍTICO indisponível."}

    token = central_data.source_token(meta)
    if force:
        load_central_analitico.clear()

    try:
        parsed, balance, download_meta = load_central_analitico(token)
        status = "ATUALIZADO" if not parsed.get("errors") else "ATENÇÃO"
        # A sincronização já confirmada nesta sessão não precisa consultar
        # novamente o endpoint a cada alteração de filtro.
        signature = (token, status)
        if st.session_state.get("_fm_analitico_synced") != signature:
            sync = central_data.sync_state()
            if (
                str(sync.get("version_token") or "") != token
                or str(sync.get("status") or "").upper() != status
            ):
                central_data.commit_sync(
                    token,
                    meta.get("last_update_at"),
                    int(parsed.get("valid_rows") or 0),
                    status=status,
                    error_message=(
                        None if status == "ATUALIZADO"
                        else f"{int(parsed.get('invalid_rows') or 0)} inconsistência(s)"
                    ),
                )
            st.session_state["_fm_analitico_synced"] = signature
        return {
            "available": True,
            "meta": {**meta, **download_meta},
            "token": token,
            "parsed": parsed,
            "balance": balance,
            "status": status,
        }
    except Exception as exc:
        try:
            central_data.commit_sync(
                token,
                meta.get("last_update_at"),
                0,
                status="ERRO",
                error_message=str(exc)[:1500],
            )
        except Exception:
            pass
        return {
            "available": False,
            "meta": meta,
            "token": token,
            "status": "ERRO",
            "error": str(exc),
        }


def central_cadastros_context(
    force: bool = False, *, include_parsed: bool = True,
) -> dict:
    if force:
        central_data.source_state_for.clear()
        central_data._consumer_status_rows.clear()
        st.session_state.pop("_fm_cadastros_synced", None)
    try:
        meta = central_data.source_state_for("cadastros")
    except Exception as exc:
        return {
            "available": False,
            "status": "ERRO",
            "error": str(exc),
        }

    if not meta or not bool(meta.get("available", True)):
        return {
            "available": False,
            "meta": meta,
            "status": "INDISPONÍVEL",
            "error": "CADASTROS indisponível na Central de Dados.",
        }

    token = central_data.source_token(meta)

    if force:
        load_central_cadastros.clear()

    try:
        parsed, download_meta = {}, {}
        # Checar a existência do catálogo apenas na primeira validação da versão,
        # em vez de baixar a tabela inteira a cada rerun de filtros e widgets.
        confirmed = st.session_state.get("_fm_cadastros_synced") == token
        needs_sync = False
        if force or not confirmed:
            sync = central_data.sync_state_for("cadastros")
            try:
                _catalog_empty = not db.has_cb_catalog()
            except Exception:
                _catalog_empty = False
            needs_sync = (
                force
                or _catalog_empty
                or str(sync.get("version_token") or "") != token
                or str(sync.get("status") or "").upper() != "ATUALIZADO"
            )
        if needs_sync or include_parsed:
            parsed, download_meta = load_central_cadastros(token)
        if force or not confirmed:
            if needs_sync:
                db.sync_cb_catalog(parsed["candidates"])
                central_data.commit_source_sync(
                    "cadastros",
                    token,
                    meta.get("last_update_at"),
                    int(parsed.get("total_candidates") or 0),
                    status="ATUALIZADO",
                )
            st.session_state["_fm_cadastros_synced"] = token

        return {
            "available": True,
            "meta": {**meta, **download_meta},
            "token": token,
            "parsed": parsed,
            "status": "ATUALIZADO",
            "synchronized": needs_sync,
        }
    except Exception as exc:
        try:
            central_data.commit_source_sync(
                "cadastros",
                token,
                meta.get("last_update_at"),
                0,
                status="ERRO",
                error_message=str(exc)[:1500],
            )
        except Exception:
            pass

        return {
            "available": False,
            "meta": meta,
            "token": token,
            "status": "ERRO",
            "error": str(exc),
        }


def render_central_status(context: dict) -> None:
    meta = context.get("meta") or {}
    parsed = context.get("parsed") or {}
    status = str(context.get("status") or "INDISPONÍVEL").upper()
    cols = st.columns(4)
    cols[0].metric("FONTE", "ANALÍTICO")
    cols[1].metric("STATUS", status)
    cols[2].metric("VERSÃO", f"V{int(meta.get('version') or 0)}")
    cols[3].metric(
        "REGISTROS",
        f"{int(parsed.get('valid_rows') or meta.get('rows_count') or 0):,}".replace(",", "."),
    )
    st.caption(
        "ÚLTIMA ATUALIZAÇÃO · "
        + central_data.format_dt(meta.get("last_update_at"))
    )


def render_manual_contingency() -> None:
    with st.expander("CONTINGÊNCIA MANUAL", expanded=False):
        col_a, col_b = st.columns([0.8, 1.8])
        with col_a:
            competencia_input = st.date_input(
                "COMPETÊNCIA",
                value=previous_month(
                    month_start(datetime.now(TZ).date())
                ),
                format="DD/MM/YYYY",
                key="fm_contingencia_competencia",
            )
            competencia_input = month_start(competencia_input)
        with col_b:
            uploaded = st.file_uploader(
                "RELATÓRIO ANALÍTICO",
                type=["xlsx", "xltx"],
                accept_multiple_files=False,
                key="fm_contingencia_analitico",
            )

        if uploaded is None:
            return

        try:
            parsed = parse_inventory_report(uploaded.getvalue(), uploaded.name)
        except Exception as exc:
            st.error(f"RELATÓRIO INVÁLIDO: {exc}")
            return

        m1, m2, m3 = st.columns(3)
        m1.metric("LINHAS VÁLIDAS", f"{parsed['valid_rows']:,}".replace(",", "."))
        m2.metric("ERROS", parsed["invalid_rows"])
        m3.metric("VALOR", money_br(parsed["total_value"]))

        has_errors = bool(parsed["errors"])
        if has_errors:
            st.warning(
                "INCONSISTÊNCIAS IDENTIFICADAS. A ANÁLISE PODE CONTINUAR, "
                "MAS O FECHAMENTO NÃO PODE SER GRAVADO."
            )
            _setta_dataframe(
                pd.DataFrame(parsed["errors"]),
                use_container_width=True,
                hide_index=True,
            )

        st.caption("Esta carga prepara a base para conferência. Não encerra a competência.")
        if st.button(
            "PROCESSAR CONTINGÊNCIA",
            type="primary",
            use_container_width=True,
            key="fm_processar_contingencia",
            disabled=has_errors,
        ):
            if competencia_input.isoformat() in official_closing_keys(
                db.list_inventory_imports(), db.list_manual_closing_records()
            ):
                st.warning("Esta competência já foi encerrada. A base não foi substituída.")
                return
            db.import_inventory_report(
                competencia_input,
                uploaded.name,
                parsed["rows"],
            )
            load_inventory_overview.clear()
            st.session_state["_import_ok"] = (
                f"Base de {month_label(competencia_input)} importada para conferência."
            )
            st.query_params["mes"] = competencia_input.strftime("%Y-%m")
            st.rerun()


def render_cb_feeders(
    cb_month, cb_closing_stock_items, _closing_label, standby_catalog,
    cb_catalog, cb_mappings, physical_mapping_lookup, cadastros_context,
    cb_imports, visible_months,
):
    """Carregamentos de chapas, barramentos e saldo histórico apenas em Configurações."""
    with st.expander(
        (
            f"ALIMENTAR SALDO DO FECHAMENTO · {_closing_label}"
            if not cb_closing_stock_items
            else f"ATUALIZAR SALDO DO FECHAMENTO · {_closing_label}"
        ),
        expanded=not bool(cb_closing_stock_items),
    ):
        cb_analytic_file = st.file_uploader(
            f"Relatório Analítico da posição de {_closing_label}",
            type=["xlsx", "xltx"],
            key="cb_analytic_file",
            help=(
                "Esta carga é a fotografia do último dia da competência. "
                "O saldo atual continuará vindo automaticamente da Central de Dados."
            ),
        )

        if cb_analytic_file is not None:
            try:
                parsed_cb_analytic = parse_inventory_balance_report(
                    cb_analytic_file.getvalue(),
                    cb_analytic_file.name,
                )

                sa, sb, sc = st.columns(3)
                sa.metric(
                    "Linhas lidas",
                    parsed_cb_analytic["total_rows"],
                )
                sb.metric(
                    "Saldos negativos → 0",
                    parsed_cb_analytic["adjusted_negative"],
                )
                sc.metric(
                    "Saldos inválidos → 0",
                    parsed_cb_analytic["invalid_balance"],
                )

                st.caption(
                    "O VALOR EM ESTOQUE desta carga será usado para valorizar "
                    "as divergências do fechamento. O saldo atual não substitui esta fotografia."
                )

                if st.button(
                    "SALVAR SALDO DO FECHAMENTO",
                    type="primary",
                    use_container_width=True,
                    key="cb_save_analytic",
                ):
                    db.save_cb_system_balances(
                        cb_month,
                        cb_analytic_file.name,
                        parsed_cb_analytic["rows"],
                    )
                    st.session_state["_cb_base_flash"] = (
                        f"Saldo do fechamento de {_closing_label} salvo."
                    )
                    load_cb_page_snapshot.clear()
                    st.rerun()
            except Exception as exc:
                st.error(
                    f"Não foi possível ler o Relatório Analítico do fechamento: {exc}"
                )

    cb_stage_header(
        "02",
        "ALIMENTAÇÃO FÍSICA",
        "Importe as fontes de chapas, barramentos e almoxarifado e confira suas correspondências.",
    )
    # st.expander e st.tabs executam TODAS as seções mesmo fechadas.
    # A chave abaixo só constrói controles e análises quando solicitados.
    if st.toggle(
        "GERENCIAR FONTES E CONTAGENS",
        key="fm_cb_open_sources",
        value=False,
    ):
        cb_source_active = st.segmented_control(
            "Fonte de contagem",
            ["CHAPAS · E-MAIL", "BARRAMENTOS · EXCEL", "ALMOXARIFADO · BARRAS"],
            default="CHAPAS · E-MAIL",
            key="fm_cb_source_active",
        )

        if cb_source_active == "CHAPAS · E-MAIL":
            email_file = st.file_uploader(
                "E-mail do setor de chapas",
                type=["eml"],
                key="cb_chapas_eml",
                help=(
                    "Use preferencialmente o arquivo .EML. O leitor pega "
                    "automaticamente a tabela mais recente da conversa."
                ),
            )

            if email_file is not None:
                try:
                    parsed_email = cached_parse_cb_source(
                        email_file.getvalue(), email_file.name, "chapas"
                    )

                    detected_comp = parsed_email.get("competencia")
                    _data_contagem = parsed_email.get("data_contagem")
                    _data_txt = (
                        _data_contagem.strftime("%d/%m/%Y")
                        if _data_contagem else "—"
                    )
                    if detected_comp:
                        _fechamento_txt = closing_date(
                            detected_comp
                        ).strftime("%d/%m/%Y")
                        st.caption(
                            "Data da contagem: " + _data_txt
                            + " · Fechamento sugerido: " + _fechamento_txt
                            + " · Competência sugerida: "
                            + month_label(detected_comp)
                            + f" · {parsed_email['tables_found']} tabela(s) de histórico encontrada(s)"
                        )
                    else:
                        st.caption(
                            "Data da contagem: " + _data_txt
                            + " · Competência sem determinação automática"
                            + f" · {parsed_email['tables_found']} tabela(s) de histórico encontrada(s)"
                        )

                    resolved_email = resolve_chapa_rows(
                        parsed_email["rows"],
                        cb_mappings,
                        cb_catalog,
                    )

                    _email_total_chapas = sum(
                        max(float(row.get("chapas") or 0), 0.0)
                        for row in parsed_email["rows"]
                    )
                    _email_total_peso = sum(
                        max(float(row.get("peso_total") or 0), 0.0)
                        for row in parsed_email["rows"]
                    )

                    em1, em2, em3, em4, em5 = st.columns(5)
                    em1.metric(
                        "Linhas do e-mail",
                        len(parsed_email["rows"]),
                    )
                    em2.metric(
                        "Códigos consolidados",
                        len(resolved_email["resolved"]),
                    )
                    em3.metric(
                        "Quantidade física",
                        f"{_email_total_chapas:,.0f} chapas"
                        .replace(",", "."),
                    )
                    em4.metric(
                        "Peso físico",
                        f"{_email_total_peso:,.3f} kg"
                        .replace(",", "X")
                        .replace(".", ",")
                        .replace("X", "."),
                    )
                    em5.metric(
                        "Sem vínculo",
                        len(resolved_email["unresolved"]),
                    )

                    if resolved_email["unresolved"]:
                        st.warning(
                            "Existem descrições de chapas ainda não vinculadas "
                            "a um código Protheus. Resolva os vínculos abaixo; "
                            "depois disso eles ficarão salvos para os próximos meses."
                        )

                        chapa_options = [
                            row
                            for row in standby_catalog
                            if row.get("categoria") == "CHAPA"
                        ]
                        option_labels = [
                            f"{row.get('codigo')} · {row.get('descricao')}"
                            for row in chapa_options
                        ]

                        mapping_rows = []
                        for index, row in enumerate(
                            resolved_email["unresolved"]
                        ):
                            mapping_rows.append(
                                {
                                    "ID": index,
                                    "Dimensão": row.get("dimensao"),
                                    "Descrição": row.get("descricao"),
                                    "Chapas": row.get("chapas"),
                                    "Peso total": row.get("peso_total"),
                                    "Código Protheus": (
                                        option_labels[0]
                                        if option_labels
                                        else ""
                                    ),
                                }
                            )

                        mapping_df = pd.DataFrame(mapping_rows)
                        edited_mapping = _setta_data_editor(
                            mapping_df,
                            use_container_width=True,
                            hide_index=True,
                            disabled=[
                                "ID",
                                "Dimensão",
                                "Descrição",
                                "Chapas",
                                "Peso total",
                            ],
                            column_config={
                                "Código Protheus": st.column_config.SelectboxColumn(
                                    "Código Protheus",
                                    options=option_labels,
                                    required=True,
                                )
                            },
                            key="cb_mapping_editor",
                        )

                        if st.button(
                            "SALVAR VÍNCULOS DE CHAPAS",
                            type="primary",
                            use_container_width=True,
                            key="cb_save_sheet_maps",
                        ):
                            if not option_labels:
                                st.error(
                                    "Não há códigos de CHAPA disponíveis no standby do CADASTROS."
                                )
                            else:
                                for _, edit_row in edited_mapping.iterrows():
                                    source_row = resolved_email[
                                        "unresolved"
                                    ][int(edit_row["ID"])]
                                    selected_label = str(
                                        edit_row["Código Protheus"]
                                    )
                                    selected_code = selected_label.split(
                                        " · ",
                                        1,
                                    )[0].strip()

                                    db.save_cb_sheet_mapping(
                                        source_row.get(
                                            "dimensao_norm"
                                        )
                                        or "*",
                                        source_row.get(
                                            "descricao_norm"
                                        )
                                        or "",
                                        source_row.get(
                                            "dimensao"
                                        )
                                        or "",
                                        source_row.get(
                                            "descricao"
                                        )
                                        or "",
                                        selected_code,
                                        "CONFIRMADO",
                                        "APP · E-MAIL CHAPAS",
                                    )
                                load_cb_page_snapshot.clear()
                                st.rerun()
                    else:
                        preview_email = pd.DataFrame(
                            resolved_email["resolved"]
                        )
                        if not preview_email.empty:
                            _setta_dataframe(
                                preview_email.rename(
                                    columns={
                                        "codigo": "Código",
                                        "quantidade_fisica": "Físico",
                                        "observacao": "Origem",
                                    }
                                ),
                                use_container_width=True,
                                hide_index=True,
                            )

                        mismatch = (
                            detected_comp is not None
                            and detected_comp != cb_month
                        )
                        if mismatch:
                            st.error(
                                "COMPETÊNCIA DIFERENTE DA CONTAGEM: "
                                + "fechamento selecionado em "
                                + month_label(cb_month)
                                + ", mas a data " + _data_txt
                                + " indica " + month_label(detected_comp)
                                + ". Nenhum registro foi gravado."
                            )
                            if detected_comp in visible_months:
                                st.button(
                                    "ALTERAR PARA "
                                    + month_label(detected_comp),
                                    type="primary",
                                    use_container_width=True,
                                    key="cb_change_email_month",
                                    on_click=_select_cb_competencia,
                                    args=(detected_comp,),
                                )
                            else:
                                st.warning(
                                    "A competência sugerida não está disponível "
                                    "na seleção. Regularize a base de estoque "
                                    "dessa competência antes da importação."
                                )
                        else:
                            # Para datas intermediárias, a competência é
                            # escolha explícita do operador, não inferência.
                            email_confirmed = True
                            if detected_comp is None:
                                st.warning(
                                    "A data da contagem não permite determinar "
                                    "com segurança a competência. Confira o "
                                    "fechamento antes de importar."
                                )
                                email_confirmed = st.checkbox(
                                    "CONFIRMO A IMPORTAÇÃO EM "
                                    + month_label(cb_month)
                                    + " (fechamento "
                                    + closing_date(cb_month).strftime("%d/%m/%Y")
                                    + ")",
                                    key="cb_confirm_email_month_"
                                    + cb_month.strftime("%Y%m"),
                                )
                            if email_confirmed and st.button(
                                "IMPORTAR CONTAGEM DE CHAPAS",
                                type="primary",
                                use_container_width=True,
                                key="cb_import_email",
                            ):
                                db.save_cb_counts_batch(
                                    cb_month,
                                    "CHAPAS_EMAIL",
                                    email_file.name,
                                    resolved_email["resolved"],
                                )
                                st.session_state["_cb_count_flash"] = (
                                    "Contagem de chapas importada em "
                                    + month_label(cb_month) + "."
                                )
                                load_cb_page_snapshot.clear()
                                st.rerun()
                except Exception as exc:
                    st.error(
                        f"Não foi possível ler o e-mail de chapas: {exc}"
                    )

        if cb_source_active == "BARRAMENTOS · EXCEL":
            bar_file = st.file_uploader(
                "Planilha da produção de barramentos",
                type=["xlsx", "xltx"],
                key="cb_barramentos_file",
                help=(
                    "Todos os itens do relatório precisam estar vinculados "
                    "a um código do CADASTROS antes da importação."
                ),
            )

            if bar_file is not None:
                try:
                    parsed_bar = cached_parse_cb_source(
                        bar_file.getvalue(), bar_file.name, "barramentos"
                    )

                    catalog_bar = {
                        str(row.get("codigo") or "").strip(): row
                        for row in standby_catalog
                        if row.get("categoria") == "BARRA_COBRE"
                    }
                    cad_master_lookup = (
                        (cadastros_context.get("parsed") or {})
                        .get("master_lookup")
                        or {}
                    )

                    valid_bar_rows = []
                    bar_issues = []
                    auto_bar_catalog = {}

                    for row in parsed_bar["rows"]:
                        source_code = normalize_code(
                            row.get("codigo")
                        )

                        # 1) Já existe como barra no standby.
                        mapped_code = (
                            source_code
                            if source_code in catalog_bar
                            else ""
                        )

                        # 2) Já existe vínculo persistente de meses anteriores.
                        if not mapped_code:
                            mapped_code = physical_mapping_lookup.get(
                                (
                                    "BARRAMENTOS_EXCEL",
                                    source_code,
                                ),
                                "",
                            )

                        # 3) Correspondência direta com o CADASTROS.
                        # A própria origem BARRAMENTOS valida a categoria.
                        if (
                            not mapped_code
                            and source_code in cad_master_lookup
                        ):
                            mapped_code = source_code
                            cadastro_item = cad_master_lookup[source_code]
                            auto_bar_catalog[source_code] = {
                                "descricao": str(
                                    cadastro_item.get("descricao")
                                    or ""
                                ).strip(),
                                "referencia": str(
                                    cadastro_item.get("referencia")
                                    or row.get("modelo")
                                    or ""
                                ).strip(),
                                "ult_preco": float(
                                    cadastro_item.get("ult_preco")
                                    or 0
                                ),
                            }

                        item = (
                            catalog_bar.get(mapped_code)
                            or cad_master_lookup.get(mapped_code)
                        )
                        if item is None:
                            bar_issues.append(
                                {
                                    "Código origem": source_code,
                                    "Modelo": row.get("modelo"),
                                    "Físico (m)": float(
                                        row.get("quantidade_fisica")
                                        or 0
                                    ),
                                    "Consumo (m)": float(
                                        row.get("consumo")
                                        or 0
                                    ),
                                }
                            )
                            continue

                        quantidade = float(
                            row.get("quantidade_fisica")
                            or 0
                        )
                        consumo = float(
                            row.get("consumo")
                            or 0
                        )
                        criterio = str(
                            row.get("criterio")
                            or ""
                        ).strip()

                        valid_bar_rows.append(
                            {
                                "codigo": mapped_code,
                                "quantidade_fisica": quantidade,
                                "consumo": consumo,
                                "observacao": (
                                    f"{row.get('modelo') or ''} · "
                                    f"{criterio or 'CONTAGEM'} "
                                    f"{quantidade:.3f} m · "
                                    f"Consumo informado {consumo:.3f} m"
                                    + (
                                        f" · origem {source_code}"
                                        if mapped_code != source_code
                                        else ""
                                    )
                                ).strip(" ·"),
                            }
                        )

                    br1, br2, br3, br4 = st.columns(4)
                    br1.metric(
                        "Itens do relatório",
                        parsed_bar["total_rows"],
                    )
                    br2.metric(
                        "Vinculados",
                        len(valid_bar_rows),
                    )
                    br3.metric(
                        "Físico total",
                        f"{float(parsed_bar['total_metros']):,.3f} m"
                        .replace(",", "X")
                        .replace(".", ",")
                        .replace("X", "."),
                    )
                    br4.metric(
                        "Sem vínculo",
                        len(bar_issues),
                    )

                    if valid_bar_rows:
                        preview_bar = pd.DataFrame(
                            valid_bar_rows
                        ).rename(
                            columns={
                                "codigo": "Código sistema",
                                "quantidade_fisica": "Contagem (m)",
                                "consumo": "Consumo informado (m)",
                                "observacao": "Detalhe",
                            }
                        )
                        _setta_dataframe(
                            preview_bar,
                            use_container_width=True,
                            hide_index=True,
                        )

                    if bar_issues:
                        st.warning(
                            "A importação fica bloqueada até que TODOS os itens "
                            "do relatório possuam vínculo com um código do sistema."
                        )

                        bar_options = [
                            f"{row.get('codigo')} · {row.get('descricao')}"
                            for row in standby_catalog
                            if row.get("categoria") == "BARRA_COBRE"
                        ]
                        mapping_rows = []
                        for index, issue in enumerate(bar_issues):
                            mapping_rows.append(
                                {
                                    "ID": index,
                                    "Código origem": issue.get(
                                        "Código origem"
                                    ),
                                    "Modelo": issue.get("Modelo"),
                                    "Físico (m)": issue.get(
                                        "Físico (m)"
                                    ),
                                    "Consumo (m)": issue.get(
                                        "Consumo (m)"
                                    ),
                                    "Vincular ao código": "",
                                }
                            )

                        edited_bar_maps = _setta_data_editor(
                            pd.DataFrame(mapping_rows),
                            use_container_width=True,
                            hide_index=True,
                            disabled=[
                                "ID",
                                "Código origem",
                                "Modelo",
                                "Físico (m)",
                                "Consumo (m)",
                            ],
                            column_config={
                                "Vincular ao código": (
                                    st.column_config.SelectboxColumn(
                                        "Vincular ao código",
                                        options=[""] + bar_options,
                                        required=True,
                                    )
                                )
                            },
                            key="cb_bar_mapping_editor",
                        )

                        if st.button(
                            "SALVAR VÍNCULOS DOS BARRAMENTOS",
                            type="primary",
                            use_container_width=True,
                            key="cb_save_bar_maps",
                        ):
                            missing_links = edited_bar_maps[
                                edited_bar_maps[
                                    "Vincular ao código"
                                ].astype(str).str.strip() == ""
                            ]
                            if not missing_links.empty:
                                st.error(
                                    "Vincule todos os itens antes de salvar."
                                )
                            else:
                                for _, edit_row in (
                                    edited_bar_maps.iterrows()
                                ):
                                    source_issue = bar_issues[
                                        int(edit_row["ID"])
                                    ]
                                    selected_code = str(
                                        edit_row[
                                            "Vincular ao código"
                                        ]
                                    ).split(" · ", 1)[0].strip()

                                    db.save_cb_physical_mapping(
                                        "BARRAMENTOS_EXCEL",
                                        str(
                                            source_issue.get(
                                                "Código origem"
                                            )
                                            or ""
                                        ),
                                        str(
                                            source_issue.get(
                                                "Modelo"
                                            )
                                            or ""
                                        ),
                                        selected_code,
                                    )
                                st.session_state[
                                    "_cb_count_flash"
                                ] = (
                                    "Vínculos dos barramentos salvos."
                                )
                                load_cb_page_snapshot.clear()
                                st.rerun()

                    elif valid_bar_rows and st.button(
                        "IMPORTAR CONTAGEM DE BARRAMENTOS",
                        type="primary",
                        use_container_width=True,
                        key="cb_import_bars",
                    ):
                        # Se o código veio diretamente do CADASTROS e ainda
                        # não estava classificado no standby, a própria
                        # contagem de barramentos confirma sua categoria.
                        for auto_code, auto_item in (
                            auto_bar_catalog.items()
                        ):
                            db.confirm_cb_catalog_item(
                                auto_code,
                                "BARRA_COBRE",
                                auto_item.get("descricao") or "",
                                auto_item.get("referencia") or "",
                                float(
                                    auto_item.get("ult_preco")
                                    or 0
                                ),
                            )

                        db.save_cb_counts_batch(
                            cb_month,
                            "BARRAMENTOS_EXCEL",
                            bar_file.name,
                            valid_bar_rows,
                        )
                        st.session_state["_cb_count_flash"] = (
                            "Contagem de barramentos importada. "
                            "Todos os itens possuem vínculo com o sistema."
                        )
                        load_cb_page_snapshot.clear()
                        st.rerun()
                except Exception as exc:
                    st.error(
                        f"Não foi possível ler a planilha de barramentos: {exc}"
                    )

        if cb_source_active == "ALMOXARIFADO · BARRAS":
            internal_file = st.file_uploader(
                "Planilha do almoxarifado de barras",
                type=["xlsx", "xltx"],
                key="cb_internal_file",
                help=(
                    "Layout recomendado: BARRAMENTO + QUANTIDADE. "
                    "BARRAMENTO pode ser código, referência ou medida em "
                    "mm/polegadas. QUANTIDADE é tratada como número de barras "
                    "de 3 m, salvo quando a célula indicar metros."
                ),
            )

            st.download_button(
                "RELATÓRIO MODELO",
                data=build_almox_barras_model(),
                file_name="MODELO_CONTAGEM_ALMOX_BARRAS.xlsx",
                mime=(
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                ),
                type="tertiary",
                use_container_width=False,
                key="cb_download_internal_model",
            )

            if internal_file is not None:
                try:
                    parsed_internal = cached_parse_cb_source(
                        internal_file.getvalue(), internal_file.name, "almoxarifado"
                    )

                    internal_catalog_rows = [
                        row
                        for row in standby_catalog
                        if row.get("categoria") == "BARRA_COBRE"
                    ]
                    internal_catalog = {
                        str(row.get("codigo") or "").strip(): row
                        for row in internal_catalog_rows
                    }

                    internal_valid = []
                    internal_issues = []

                    for row in parsed_internal["rows"]:
                        source_key = str(
                            row.get("chave_origem") or ""
                        ).strip()
                        identifier = str(
                            row.get("identificador") or source_key
                        ).strip()
                        direct_code = str(
                            row.get("codigo_direto") or ""
                        ).strip()

                        mapped_code = (
                            direct_code
                            if direct_code in internal_catalog
                            else ""
                        )

                        if not mapped_code:
                            mapped_code = physical_mapping_lookup.get(
                                ("INTERNO_EXCEL", source_key),
                                "",
                            )

                        match_origin = ""
                        if mapped_code:
                            match_origin = (
                                "CÓDIGO"
                                if mapped_code == direct_code
                                else "VÍNCULO SALVO"
                            )

                        similarity = None
                        matched_dimension = ""

                        if not mapped_code:
                            auto_matches = find_bar_catalog_matches(
                                identifier,
                                internal_catalog_rows,
                            )

                            if auto_matches:
                                best_match = auto_matches[0]
                                mapped_code = str(
                                    best_match.get("codigo")
                                    or ""
                                ).strip()
                                similarity = float(
                                    best_match.get(
                                        "_match_similarity"
                                    )
                                    or 0
                                )
                                matched_dimension = str(
                                    best_match.get(
                                        "_match_dimension"
                                    )
                                    or ""
                                ).strip()

                                match_origin = str(
                                    best_match.get(
                                        "_match_mode"
                                    )
                                    or "SIMILARIDADE"
                                ).strip()

                                if similarity < 99.99:
                                    match_origin += (
                                        f" · {similarity:.2f}%"
                                    )
                            else:
                                internal_issues.append(
                                    {
                                        "Chave origem": source_key,
                                        "Barramento informado": identifier,
                                        "Quantidade informada": float(
                                            row.get(
                                                "quantidade_informada"
                                            )
                                            or 0
                                        ),
                                        "Leitura": str(
                                            row.get(
                                                "modo_quantidade"
                                            )
                                            or ""
                                        ),
                                        "Contagem calculada (m)": float(
                                            row.get(
                                                "quantidade_fisica"
                                            )
                                            or 0
                                        ),
                                        "Sugestões": "",
                                    }
                                )
                                continue

                        catalog_item = internal_catalog.get(
                            mapped_code,
                            {},
                        )
                        internal_valid.append(
                            {
                                "codigo": mapped_code,
                                "chave_origem": source_key,
                                "identificador": identifier,
                                "quantidade_informada": float(
                                    row.get(
                                        "quantidade_informada"
                                    )
                                    or 0
                                ),
                                "modo_quantidade": str(
                                    row.get(
                                        "modo_quantidade"
                                    )
                                    or ""
                                ),
                                "quantidade_fisica": float(
                                    row.get(
                                        "quantidade_fisica"
                                    )
                                    or 0
                                ),
                                "descricao": str(
                                    catalog_item.get(
                                        "descricao"
                                    )
                                    or ""
                                ).strip(),
                                "medida_encontrada": matched_dimension,
                                "similaridade": similarity,
                                "vinculo": match_origin,
                                "observacao": (
                                    f"{parsed_internal['sheet']} · "
                                    f"informado {identifier} · "
                                    f"{row.get('quantidade_origem') or ''} · "
                                    f"{match_origin}"
                                ).strip(" ·"),
                            }
                        )

                    in1, in2, in3 = st.columns(3)
                    in1.metric(
                        "Itens do relatório",
                        parsed_internal["total_rows"],
                    )
                    in2.metric(
                        "Vinculados",
                        len(internal_valid),
                    )
                    in3.metric(
                        "Sem vínculo",
                        len(internal_issues),
                    )

                    if internal_valid:
                        preview_internal = pd.DataFrame(
                            [
                                {
                                    "Barramento informado": row.get(
                                        "identificador"
                                    ),
                                    "Quantidade informada": row.get(
                                        "quantidade_informada"
                                    ),
                                    "Leitura": row.get(
                                        "modo_quantidade"
                                    ),
                                    "Contagem (m)": row.get(
                                        "quantidade_fisica"
                                    ),
                                    "Código sistema": row.get(
                                        "codigo"
                                    ),
                                    "Descrição": row.get(
                                        "descricao"
                                    ),
                                    "Medida encontrada": row.get(
                                        "medida_encontrada"
                                    ),
                                    "Semelhança": (
                                        (
                                            f"{float(row.get('similaridade')):.2f}%"
                                        )
                                        if row.get("similaridade") is not None
                                        else ""
                                    ),
                                    "Vínculo": row.get(
                                        "vinculo"
                                    ),
                                }
                                for row in internal_valid
                            ]
                        )
                        _setta_dataframe(
                            preview_internal,
                            use_container_width=True,
                            hide_index=True,
                        )

                    if internal_issues:
                        st.warning(
                            "A importação fica bloqueada até que TODOS os itens "
                            "da contagem do almoxarifado estejam vinculados."
                        )

                        internal_options = sorted(
                            [
                                (
                                    f"{row.get('codigo')} · "
                                    f"{row.get('descricao')}"
                                )
                                for row in internal_catalog_rows
                            ]
                        )

                        mapping_rows = [
                            {
                                "ID": index,
                                "Barramento informado": issue.get(
                                    "Barramento informado"
                                ),
                                "Quantidade informada": issue.get(
                                    "Quantidade informada"
                                ),
                                "Leitura": issue.get("Leitura"),
                                "Contagem (m)": issue.get(
                                    "Contagem calculada (m)"
                                ),
                                "Sugestões encontradas": issue.get(
                                    "Sugestões"
                                ),
                                "Vincular ao código": "",
                            }
                            for index, issue in enumerate(
                                internal_issues
                            )
                        ]

                        edited_internal_maps = _setta_data_editor(
                            pd.DataFrame(mapping_rows),
                            use_container_width=True,
                            hide_index=True,
                            disabled=[
                                "ID",
                                "Barramento informado",
                                "Quantidade informada",
                                "Leitura",
                                "Contagem (m)",
                                "Sugestões encontradas",
                            ],
                            column_config={
                                "Vincular ao código": (
                                    st.column_config.SelectboxColumn(
                                        "Vincular ao código",
                                        options=[""] + internal_options,
                                        required=True,
                                    )
                                )
                            },
                            key="cb_internal_mapping_editor",
                        )

                        if st.button(
                            "SALVAR VÍNCULOS DO ALMOXARIFADO",
                            type="primary",
                            use_container_width=True,
                            key="cb_save_internal_maps",
                        ):
                            missing_links = edited_internal_maps[
                                edited_internal_maps[
                                    "Vincular ao código"
                                ].astype(str).str.strip() == ""
                            ]
                            if not missing_links.empty:
                                st.error(
                                    "Vincule todos os itens antes de salvar."
                                )
                            else:
                                for _, edit_row in (
                                    edited_internal_maps.iterrows()
                                ):
                                    issue = internal_issues[
                                        int(edit_row["ID"])
                                    ]
                                    selected_code = str(
                                        edit_row[
                                            "Vincular ao código"
                                        ]
                                    ).split(" · ", 1)[0].strip()

                                    db.save_cb_physical_mapping(
                                        "INTERNO_EXCEL",
                                        str(
                                            issue.get(
                                                "Chave origem"
                                            )
                                            or ""
                                        ),
                                        str(
                                            issue.get(
                                                "Barramento informado"
                                            )
                                            or ""
                                        ),
                                        selected_code,
                                    )
                                st.session_state[
                                    "_cb_count_flash"
                                ] = (
                                    "Vínculos do almoxarifado salvos."
                                )
                                load_cb_page_snapshot.clear()
                                st.rerun()

                    elif internal_valid and st.button(
                        "IMPORTAR CONTAGEM DO ALMOXARIFADO",
                        type="primary",
                        use_container_width=True,
                        key="cb_import_internal",
                    ):
                        for linked_row in internal_valid:
                            if str(
                                linked_row.get("vinculo")
                                or ""
                            ) not in {
                                "CÓDIGO",
                                "VÍNCULO SALVO",
                            }:
                                db.save_cb_physical_mapping(
                                    "INTERNO_EXCEL",
                                    str(
                                        linked_row.get(
                                            "chave_origem"
                                        )
                                        or ""
                                    ),
                                    str(
                                        linked_row.get(
                                            "identificador"
                                        )
                                        or ""
                                    ),
                                    str(
                                        linked_row.get("codigo")
                                        or ""
                                    ),
                                )

                        db.save_cb_counts_batch(
                            cb_month,
                            "INTERNO_EXCEL",
                            internal_file.name,
                            internal_valid,
                        )
                        st.session_state["_cb_count_flash"] = (
                            "Contagem do almoxarifado importada. "
                            "Todos os itens possuem vínculo com o sistema."
                        )
                        load_cb_page_snapshot.clear()
                        st.rerun()
                except Exception as exc:
                    st.error(
                        f"Não foi possível processar a contagem do almoxarifado: {exc}"
                    )

            with st.expander(
                "LANÇAMENTO MANUAL",
                expanded=False,
            ):
                manual_options = [
                    (
                        str(row.get("codigo")),
                        str(row.get("descricao") or ""),
                        (
                            "KG"
                            if row.get("categoria") == "CHAPA"
                            else "MT"
                        ),
                    )
                    for row in standby_catalog
                    if row.get("categoria") == "BARRA_COBRE"
                ]
                manual_labels = [
                    f"{code} · {description} · {unit}"
                    for code, description, unit in manual_options
                ]

                if manual_labels:
                    manual_selected = st.selectbox(
                        "Material",
                        manual_labels,
                        key="cb_manual_code",
                    )
                    manual_code = manual_selected.split(
                        " · ",
                        1,
                    )[0].strip()
                    manual_unit = next(
                        (
                            unit
                            for code, _, unit in manual_options
                            if code == manual_code
                        ),
                        "",
                    )

                    manual_qty = st.number_input(
                        f"Quantidade física ({manual_unit or 'U.M.'})",
                        min_value=0.0,
                        value=0.0,
                        step=1.0,
                        format="%.6f",
                        key="cb_manual_qty",
                    )
                    manual_obs = st.text_input(
                        "Observação",
                        key="cb_manual_obs",
                    )

                    if st.button(
                        "SALVAR CONTAGEM MANUAL",
                        type="primary",
                        use_container_width=True,
                        key="cb_save_manual",
                    ):
                        db.save_cb_count(
                            cb_month,
                            "INTERNO_MANUAL",
                            manual_code,
                            manual_qty,
                            manual_obs,
                            "Lançamento manual no aplicativo",
                        )
                        st.session_state["_cb_count_flash"] = (
                            "Contagem manual salva."
                        )
                        load_cb_page_snapshot.clear()
                        st.rerun()

    flash_count = st.session_state.pop(
        "_cb_count_flash",
        None,
    )
    if flash_count:
        st.success(flash_count)

    if cb_imports:
        with st.expander("IMPORTAÇÕES DA COMPETÊNCIA"):
            imports_view = pd.DataFrame(cb_imports)
            if not imports_view.empty:
                imports_view["fonte"] = imports_view[
                    "fonte"
                ].map(
                    lambda value: CB_SOURCE_LABELS.get(
                        str(value),
                        str(value),
                    )
                )
                _setta_dataframe(
                    imports_view[
                        [
                            "fonte",
                            "arquivo_nome",
                            "linhas",
                            "importado_em",
                        ]
                    ].rename(
                        columns={
                            "fonte": "Fonte",
                            "arquivo_nome": "Arquivo",
                            "linhas": "Linhas",
                            "importado_em": "Importado em",
                        }
                    ),
                    use_container_width=True,
                    hide_index=True,
                )



def api_sources_summary(
    sources: list[dict],
    error: str = "",
) -> dict:
    if error:
        return {
            "status": "ERRO",
            "css": "error",
            "healthy": 0,
            "total": 0,
            "last_update": "—",
        }

    if not sources:
        return {
            "status": "INDISPONÍVEL",
            "css": "warn",
            "healthy": 0,
            "total": 0,
            "last_update": "—",
        }

    ok_statuses = {
        "ATUALIZADO",
        "VALIDO",
        "VÁLIDO",
        "OK",
        "ONLINE",
        "ATIVO",
    }
    bad_statuses = {
        "ERRO",
        "INDISPONIVEL",
        "INDISPONÍVEL",
        "OFFLINE",
        "FALHA",
    }

    statuses = [
        str(row.get("status") or "").strip().upper()
        for row in sources
    ]
    healthy = sum(status in ok_statuses for status in statuses)

    if any(status in bad_statuses for status in statuses):
        overall = "ERRO"
        css = "error"
    elif healthy == len(sources):
        overall = "ATUALIZADO"
        css = "ok"
    else:
        overall = "ATENÇÃO"
        css = "warn"

    latest_update = None
    for row in sources:
        raw = str(row.get("last_update_at") or "").strip()
        if not raw:
            continue
        stamp = pd.to_datetime(raw, errors="coerce", utc=True)
        if pd.isna(stamp):
            continue
        if latest_update is None or stamp > latest_update:
            latest_update = stamp

    latest_label = (
        central_data.format_dt(latest_update.isoformat())
        if latest_update is not None
        else "—"
    )

    return {
        "status": overall,
        "css": css,
        "healthy": healthy,
        "total": len(sources),
        "last_update": latest_label,
    }


def api_status_cards_html(
    sources: list[dict],
) -> str:
    cards = ['<div class="api-status-grid">']

    status_colors = {
        "ATUALIZADO": "#22c55e",
        "VALIDO": "#22c55e",
        "VÁLIDO": "#22c55e",
        "OK": "#22c55e",
        "ONLINE": "#22c55e",
        "ATIVO": "#22c55e",
        "ATENÇÃO": "#f59e0b",
        "PENDENCIA": "#f59e0b",
        "PENDÊNCIA": "#f59e0b",
        "ERRO": "#ef4444",
        "INDISPONIVEL": "#ef4444",
        "INDISPONÍVEL": "#ef4444",
        "OFFLINE": "#ef4444",
        "FALHA": "#ef4444",
    }

    for row in sources:
        name = html.escape(
            str(
                row.get("name")
                or row.get("source_key")
                or "FONTE"
            )
        )
        status = str(
            row.get("status") or "INDISPONÍVEL"
        ).strip().upper()
        accent = status_colors.get(status, "#94a3b8")
        version = int(row.get("version") or 0)
        rows_count = int(row.get("rows_count") or 0)
        rows_text = f"{rows_count:,}".replace(",", ".")
        updated = html.escape(
            central_data.format_dt(
                row.get("last_update_at")
            )
        )
        origin = html.escape(
            str(row.get("origin") or "—")
        )

        cards.append(
            '<div class="api-status-card" '
            f'style="--api-accent:{accent}">'
            f'<div class="api-status-name">{name}</div>'
            f'<div class="api-status-value">{html.escape(status)}</div>'
            '<div class="api-status-meta">'
            f'V{version} · {updated} · {rows_text} REGISTROS · {origin}'
            '</div>'
            '</div>'
        )

    cards.append("</div>")
    return "".join(cards)

def validation_badge(info: dict) -> str:
    status = str(info.get("status") or "").strip().upper()
    invalid = int(info.get("linhas_invalidas") or 0)
    if status == "VALIDO":
        return '<span class="validation-badge validation-ok">VALIDADO</span>'
    label = f"PENDÊNCIA · {invalid}" if invalid else "PENDÊNCIA"
    return f'<span class="validation-badge validation-pending">{label}</span>'


def history_table_html(
    months: list[date],
    lookup: dict[tuple[str, str, str], dict],
    imports_map: dict[str, dict],
    closed_keys: set[str] | None,
) -> str:
    rows = [
        '<div class="history-wrap history-desktop">',
        '<div class="history-row history-head">',
        '<div class="history-cell">Competência</div>',
        '<div class="history-cell">Estoque inicial</div>',
        '<div class="history-cell">Estoque final</div>',
        '<div class="history-cell">Resumo</div>',
        '<div class="history-cell">Validação</div>',
        '</div>',
    ]

    compact = ['<div class="history-mobile">']
    for competencia in months:
        current_value = dimension_value(
            lookup,
            competencia,
            "TOTAL",
            "TOTAL",
        )
        prev_comp = previous_month(competencia)
        prev_exists = prev_comp.isoformat() in imports_map
        initial_value = (
            dimension_value(lookup, prev_comp, "TOTAL", "TOTAL")
            if prev_exists
            else None
        )
        summary = (
            None
            if initial_value is None or current_value is None
            else current_value - initial_value
        )
        info = imports_map.get(competencia.isoformat(), {})
        closing_label = (
            "Não verificado" if closed_keys is None else
            "Encerrado" if competencia.isoformat() in closed_keys else "Em aberto"
        )

        compact.append(
            '<details class="history-compact-row"><summary>'
            f'<span>{month_label(competencia)}</span>{validation_badge(info)}</summary>'
            '<dl>'
            f'<dt>Fechamento</dt><dd>{closing_label}</dd>'
            f'<dt>Inicial</dt><dd>{money_br(initial_value)}</dd>'
            f'<dt>Final</dt><dd>{money_br(current_value)}</dd>'
            f'<dt>Variação</dt><dd>{money_br(summary)}</dd>'
            '</dl></details>'
        )

        rows.extend(
            [
                '<div class="history-row">',
                f'<div class="history-cell history-month" data-label="Competência">{month_label(competencia)}</div>',
                f'<div class="history-cell history-money" data-label="Estoque inicial">{money_br(initial_value)}</div>',
                f'<div class="history-cell history-money" data-label="Estoque final">{money_br(current_value)}</div>',
                f'<div class="history-cell history-money{delta_class(summary)}" data-label="Resumo">{money_br(summary)}</div>',
                f'<div class="history-cell" data-label="Validação">{validation_badge(info)}<br>{closing_label}</div>',
                '</div>',
            ]
        )

    rows.append('</div>')
    compact.append("</div>")
    return "".join(rows + compact)


def summary_cards_html(
    initial_value: float | None,
    final_value: float | None,
) -> str:
    summary = (
        None
        if initial_value is None or final_value is None
        else final_value - initial_value
    )
    return (
        '<div class="summary-grid">'
        '<div class="summary-card">'
        '<div class="summary-card-label">ESTOQUE INICIAL TOTAL</div>'
        f'<div class="summary-card-value">{money_br(initial_value)}</div>'
        '</div>'
        '<div class="summary-card">'
        '<div class="summary-card-label">ESTOQUE FINAL TOTAL</div>'
        f'<div class="summary-card-value">{money_br(final_value)}</div>'
        '</div>'
        '<div class="summary-card">'
        '<div class="summary-card-label">VARIAÇÃO DO ESTOQUE</div>'
        f'<div class="summary-card-value{delta_class(summary)}">{money_br(summary)}</div>'
        '</div>'
        '</div>'
    )


def tp_comparison_html(
    product_types: list[str],
    previous: date,
    selected: date,
    previous_exists: bool,
    lookup: dict[tuple[str, str, str], dict],
) -> str:
    rows = [
        '<div class="tp-table">',
        '<div class="tp-table-row tp-table-head">',
        '<div class="tp-table-cell">TIPO</div>',
        f'<div class="tp-table-cell">{MONTHS_PT[previous.month] if previous_exists else "ESTOQUE INICIAL"}</div>',
        f'<div class="tp-table-cell">{MONTHS_PT[selected.month]}</div>',
        '</div>',
    ]

    initial_total = 0.0
    final_total = 0.0

    for tp in product_types:
        initial_value = (
            dimension_value(lookup, previous, "TP", f"TP:{tp}")
            if previous_exists
            else None
        )
        final_value = dimension_value(
            lookup,
            selected,
            "TP",
            f"TP:{tp}",
        )
        if initial_value is not None:
            initial_total += float(initial_value)
        final_total += float(final_value)

        rows.extend(
            [
                '<div class="tp-table-row">',
                f'<div class="tp-table-cell tp-table-type" data-label="TIPO">{tp}</div>',
                f'<div class="tp-table-cell tp-table-money" data-label="ANTERIOR">{money_br(initial_value)}</div>',
                f'<div class="tp-table-cell tp-table-money" data-label="ATUAL">{money_br(final_value)}</div>',
                '</div>',
            ]
        )

    rows.extend(
        [
            '<div class="tp-table-row tp-table-total">',
            '<div class="tp-table-cell tp-table-type" data-label="TIPO">TOTAL</div>',
            f'<div class="tp-table-cell tp-table-money" data-label="ANTERIOR">{money_br(initial_total if previous_exists else None)}</div>',
            f'<div class="tp-table-cell tp-table-money" data-label="ATUAL">{money_br(final_total)}</div>',
            '</div>',
            '</div>',
        ]
    )
    return "".join(rows)


def _export_font(size: int, bold: bool = False):
    """Fonte escalável robusta para o PNG exportado no Streamlit Cloud."""
    candidates = [
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"
        if bold
        else "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except Exception:
            continue

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def export_tp_png(
    product_types: list[str],
    previous: date,
    selected: date,
    previous_exists: bool,
    lookup: dict[tuple[str, str, str], dict],
    config: dict,
) -> bytes:
    """Gera um resumo mensal compacto e pronto para envio à contabilidade."""
    import setta_excel as brand

    width = 1100
    outer = 24
    header_h = 96
    month_h = 58
    row_h = 54
    total_h = 62
    footer_gap = 24

    ordered_types = [
        tp for tp in ["EP", "II", "MP", "PA", "PI"]
        if tp in product_types
    ]
    ordered_types += [
        tp for tp in product_types
        if tp not in ordered_types
    ]

    rows_count = len(ordered_types)
    height = (
        outer
        + header_h
        + month_h
        + rows_count * row_h
        + total_h
        + footer_gap
    )

    canvas = Image.new("RGB", (width, height), "#f7f8fa")
    draw = ImageDraw.Draw(canvas)

    x0 = outer
    x3 = width - outer
    table_w = x3 - x0

    type_w = 230
    month_w = (table_w - type_w) / 2

    x1 = x0 + type_w
    x2 = x1 + month_w

    y0 = outer
    y1 = y0 + header_h
    y2 = y1 + month_h
    body_bottom = y2 + rows_count * row_h
    y3 = body_bottom + total_h

    border = "#c9ced6"
    dark = "#" + brand.CHARCOAL
    muted = "#667085"
    header_bg = "#" + brand.CHARCOAL
    month_bg = "#" + brand.HEADER
    total_bg = "#FFE7A0"
    accent = "#" + brand.YELLOW

    title_font = _export_font(34, True)
    month_font = _export_font(20, True)
    type_font = _export_font(19, True)
    value_font = _export_font(19, False)
    total_font = _export_font(20, True)
    fallback_logo_font = _export_font(50, True)

    # Cartão principal
    draw.rounded_rectangle(
        (x0, y0, x3, y3),
        radius=14,
        fill="#ffffff",
        outline=border,
        width=2,
    )

    # Cabeçalho
    draw.rounded_rectangle(
        (x0, y0, x3, y1),
        radius=14,
        fill=header_bg,
    )
    draw.rectangle((x0, y1 - 14, x3, y1), fill=header_bg)

    # Detalhe da marca
    draw.rectangle((x0, y1 - 6, x3, y1), fill=accent)

    logo_area_right = x0 + 285
    draw.rectangle((x0+8, y0+8, logo_area_right-12, y1-12), fill="#FFFFFF")
    draw.line(
        (logo_area_right, y0 + 18, logo_area_right, y1 - 18),
        fill=border,
        width=2,
    )

    # Logo configurada
    logo_data = str(config.get("logo_data") or "").strip()
    logo_mime = str(config.get("logo_mime") or "").lower()
    logo_drawn = False

    if logo_data and "svg" not in logo_mime:
        try:
            raw = base64.b64decode(logo_data)
            logo = Image.open(io.BytesIO(raw)).convert("RGBA")
            logo.thumbnail((205, 64))
            logo_x = int(x0 + 28)
            logo_y = int(y0 + (header_h - logo.height) / 2)
            canvas.paste(logo, (logo_x, logo_y), logo)
            logo_drawn = True
        except Exception:
            logo_drawn = False

    if not logo_drawn:
        label = "Setta"
        bbox = draw.textbbox((0, 0), label, font=fallback_logo_font)
        label_h = bbox[3] - bbox[1]
        draw.text(
            (x0 + 34, y0 + (header_h - label_h) / 2 - 4),
            label,
            font=fallback_logo_font,
            fill="#2f3135",
        )

    # Título do relatório
    title = "VALOR EM ESTOQUE"
    bbox = draw.textbbox((0, 0), title, font=title_font)
    title_w = bbox[2] - bbox[0]
    title_h = bbox[3] - bbox[1]
    title_x = logo_area_right + ((x3 - logo_area_right) - title_w) / 2
    title_y = y0 + (header_h - title_h) / 2 - 3
    draw.text(
        (title_x, title_y),
        title,
        font=title_font,
        fill="#FFFFFF",
    )

    # Cabeçalho da tabela
    draw.rectangle((x0, y1, x3, y2), fill=month_bg)

    previous_label = (
        MONTHS_PT[previous.month]
        if previous_exists
        else "ESTOQUE INICIAL"
    )
    selected_label = MONTHS_PT[selected.month]

    for label, left, right in [
        ("TIPO", x0, x1),
        (previous_label, x1, x2),
        (selected_label, x2, x3),
    ]:
        bbox = draw.textbbox((0, 0), label, font=month_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text(
            (
                left + (right - left - tw) / 2,
                y1 + (month_h - th) / 2 - 2,
            ),
            label,
            font=month_font,
            fill="#ffffff",
        )

    initial_total = 0.0
    final_total = 0.0

    y = y2
    for index, tp in enumerate(ordered_types):
        initial_value = (
            dimension_value(
                lookup,
                previous,
                "TP",
                f"TP:{tp}",
            )
            if previous_exists
            else None
        )
        final_value = dimension_value(
            lookup,
            selected,
            "TP",
            f"TP:{tp}",
        )

        if initial_value is not None:
            initial_total += float(initial_value)
        final_total += float(final_value)

        draw.rectangle((x0, y, x3, y + row_h), fill="#" + (brand.ZEBRA if index % 2 else brand.WHITE))

        # TP centralizado
        bbox = draw.textbbox((0, 0), tp, font=type_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text(
            (
                x0 + (x1 - x0 - tw) / 2,
                y + (row_h - th) / 2 - 2,
            ),
            tp,
            font=type_font,
            fill=dark,
        )

        # Valores alinhados à direita
        for value, left, right in [
            (money_br(initial_value), x1, x2),
            (money_br(final_value), x2, x3),
        ]:
            bbox = draw.textbbox((0, 0), value, font=value_font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            draw.text(
                (
                    right - tw - 24,
                    y + (row_h - th) / 2 - 2,
                ),
                value,
                font=value_font,
                fill=dark,
            )

        y += row_h

    # Total
    draw.rectangle((x0, body_bottom, x3, y3), fill=total_bg)

    bbox = draw.textbbox((0, 0), "TOTAL", font=total_font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text(
        (
            x0 + (x1 - x0 - tw) / 2,
            body_bottom + (total_h - th) / 2 - 2,
        ),
        "TOTAL",
        font=total_font,
        fill=dark,
    )

    for value, left, right in [
        (
            money_br(initial_total if previous_exists else None),
            x1,
            x2,
        ),
        (money_br(final_total), x2, x3),
    ]:
        bbox = draw.textbbox((0, 0), value, font=total_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text(
            (
                right - tw - 24,
                body_bottom + (total_h - th) / 2 - 2,
            ),
            value,
            font=total_font,
            fill=dark,
        )

    # Grade da tabela
    for x in [x0, x1, x2, x3]:
        draw.line((x, y1, x, y3), fill=border, width=1)

    draw.line((x0, y1, x3, y1), fill=border, width=1)
    draw.line((x0, y2, x3, y2), fill=border, width=1)

    line_y = y2
    for _ in range(rows_count):
        line_y += row_h
        draw.line((x0, line_y, x3, line_y), fill=border, width=1)

    draw.line((x0, body_bottom, x3, body_bottom), fill=border, width=1)
    draw.line((x0, y3, x3, y3), fill=border, width=1)

    output = io.BytesIO()
    canvas.save(
        output,
        format="PNG",
        optimize=True,
    )
    return output.getvalue()

def parse_competencia(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def summary_lookup(rows: list[dict]) -> dict[tuple[str, str, str], dict]:
    result: dict[tuple[str, str, str], dict] = {}
    for row in rows:
        competencia = str(row.get("competencia") or "")[:10]
        dimensao = str(row.get("dimensao") or "")
        chave = str(row.get("chave") or "")
        result[(competencia, dimensao, chave)] = row
    return result


def dimension_rows(
    summaries: list[dict],
    competencia: date,
    dimension: str,
) -> list[dict]:
    key = competencia.isoformat()
    return [
        row
        for row in summaries
        if str(row.get("competencia") or "")[:10] == key
        and str(row.get("dimensao") or "") == dimension
    ]


def dimension_value(
    lookup: dict[tuple[str, str, str], dict],
    competencia: date,
    dimension: str,
    key: str,
) -> float:
    row = lookup.get((competencia.isoformat(), dimension, key))
    if not row:
        return 0.0
    return float(row.get("valor_total") or 0)


def build_cb_reconciliation(
    closing_stock_items: list[dict],
    current_stock_items: list[dict],
    catalog: list[dict],
    counts: list[dict],
) -> pd.DataFrame:
    # CADASTROS funciona como universo em standby. O item só entra na
    # análise final quando possui saldo sistêmico > 0 ou quando alguma
    # fonte física foi vinculada a ele.
    standby_catalog = {
        str(row.get("codigo") or "").strip(): row
        for row in catalog
        if bool(row.get("ativo", True))
        and str(row.get("status") or "").upper() == "CONFIRMADO"
    }

    stock_by_code: dict[str, dict] = {}
    for row in closing_stock_items:
        codigo = normalize_code(row.get("codigo"))
        if codigo not in standby_catalog:
            continue

        current = stock_by_code.setdefault(
            codigo,
            {
                "saldo": 0.0,
                "valor_estoque": 0.0,
                "armz": set(),
                "descricao": "",
            },
        )
        current["saldo"] += max(
            float(row.get("saldo") or 0),
            0.0,
        )
        current["valor_estoque"] += max(
            float(row.get("valor_estoque") or 0),
            0.0,
        )
        armz = str(row.get("armz") or "").strip()
        if armz:
            current["armz"].add(armz)
        if not current["descricao"]:
            current["descricao"] = str(
                row.get("descricao") or ""
            ).strip()

    current_by_code: dict[str, dict] = {}
    for row in current_stock_items:
        codigo = normalize_code(row.get("codigo"))
        if codigo not in standby_catalog:
            continue
        current = current_by_code.setdefault(
            codigo,
            {"saldo": 0.0},
        )
        current["saldo"] += max(
            float(row.get("saldo") or 0),
            0.0,
        )

    counts_by_code: dict[str, list[dict]] = {}
    for row in counts:
        codigo = normalize_code(row.get("codigo"))
        if codigo not in standby_catalog:
            continue
        counts_by_code.setdefault(codigo, []).append(row)

    # Base final de VISUALIZAÇÃO = saldo no fechamento, saldo atual
    # ou item presente em contagem. Isso garante que aumentos ocorridos
    # depois da virada também apareçam na comparação item a item.
    analysis_codes = {
        codigo
        for codigo, data in stock_by_code.items()
        if float(data.get("saldo") or 0) > 0
    }
    if current_stock_items:
        analysis_codes.update(
            codigo
            for codigo, data in current_by_code.items()
            if float(data.get("saldo") or 0) > 0
        )
    analysis_codes.update(counts_by_code.keys())

    result: list[dict] = []

    for codigo in sorted(analysis_codes):
        item = standby_catalog[codigo]
        stock_data = stock_by_code.get(
            codigo,
            {
                "saldo": 0.0,
                "valor_estoque": 0.0,
                "armz": set(),
                "descricao": "",
            },
        )
        raw_counts = counts_by_code.get(codigo, [])

        # O setor interno é alimentado por Excel OU manual.
        # Se houver lançamento manual para o mesmo código, ele substitui
        # a parcela do Excel interno, evitando dupla contagem.
        manual_internal = [
            row for row in raw_counts
            if str(row.get("fonte") or "") == "INTERNO_MANUAL"
        ]
        item_counts = [
            row for row in raw_counts
            if str(row.get("fonte") or "") not in {
                "INTERNO_EXCEL",
                "INTERNO_MANUAL",
            }
        ]
        if manual_internal:
            item_counts.extend(manual_internal)
        else:
            item_counts.extend(
                row for row in raw_counts
                if str(row.get("fonte") or "") == "INTERNO_EXCEL"
            )

        saldo = max(float(stock_data.get("saldo") or 0), 0.0)
        _has_current_snapshot = bool(current_stock_items)
        saldo_atual = (
            max(
                float((current_by_code.get(codigo) or {}).get("saldo") or 0),
                0.0,
            )
            if _has_current_snapshot
            else None
        )
        saldo_base_ajuste = (
            min(saldo, float(saldo_atual))
            if saldo_atual is not None
            else saldo
        )
        base_origem = (
            "ATUAL"
            if saldo_atual is not None
            and float(saldo_atual) < saldo - 1e-9
            else "FECHAMENTO"
        )
        variacao_saldo = (
            None
            if saldo_atual is None
            else float(saldo_atual) - saldo
        )
        valor_estoque = max(
            float(stock_data.get("valor_estoque") or 0),
            0.0,
        )

        # Prioridade de valorização:
        # 1) custo médio efetivo do estoque = valor em estoque / saldo;
        # 2) último preço do CADASTROS somente quando não houver valor
        #    de estoque utilizável para o material.
        if valor_estoque > 0 and saldo > 0:
            custo_unitario = valor_estoque / saldo
            custo_origem = "ANALÍTICO · VALOR / SALDO"
        else:
            custo_unitario = float(item.get("ult_preco") or 0)
            custo_origem = (
                "CADASTROS · ÚLT. PREÇO"
                if custo_unitario > 0
                else "SEM CUSTO"
            )

        physical = (
            sum(
                float(row.get("quantidade_fisica") or 0)
                for row in item_counts
            )
            if item_counts
            else None
        )
        consumo_informado = sum(
            float(row.get("consumo") or 0)
            for row in item_counts
            if str(row.get("fonte") or "")
            == "BARRAMENTOS_EXCEL"
        )

        source_parts = []
        for row in item_counts:
            source_label = CB_SOURCE_LABELS.get(
                str(row.get("fonte") or ""),
                str(row.get("fonte") or ""),
            )
            source_text = (
                f"{source_label}: "
                + f"{float(row.get('quantidade_fisica') or 0):,.3f}"
                .replace(",", "X")
                .replace(".", ",")
                .replace("X", ".")
            )
            row_consumo = float(row.get("consumo") or 0)
            if (
                str(row.get("fonte") or "")
                == "BARRAMENTOS_EXCEL"
                and row_consumo > 0
            ):
                source_text += (
                    " · consumo "
                    + f"{row_consumo:,.3f}"
                    .replace(",", "X")
                    .replace(".", ",")
                    .replace("X", ".")
                )
            source_parts.append(source_text)

        # Regra operacional: confrontar a contagem com o MENOR saldo
        # entre a posição do fechamento e a posição atual. Se uma baixa
        # posterior já reduziu o estoque, ela não deve ser baixada novamente.
        diferenca_qtd = (
            None
            if physical is None
            else physical - saldo_base_ajuste
        )
        diferenca_rs = (
            None
            if diferenca_qtd is None or custo_unitario <= 0
            else diferenca_qtd * custo_unitario
        )

        tolerancia_automatica = (
            item.get("categoria") == "BARRA_COBRE"
            and physical is not None
            and abs(float(diferenca_qtd or 0)) < 3.0
        )

        if physical is None:
            status = "SEM CONTAGEM"
        elif tolerancia_automatica:
            status = "CONFERIDO"
        elif abs(float(diferenca_qtd or 0)) <= 1e-9:
            status = "CONFERIDO"
        else:
            status = "DIVERGÊNCIA"

        descricao = str(
            item.get("descricao")
            or stock_data.get("descricao")
            or ""
        ).strip()

        result.append(
            {
                "Categoria": (
                    "CHAPA"
                    if item.get("categoria") == "CHAPA"
                    else "BARRA DE COBRE"
                ),
                "Código": codigo,
                "Descrição": descricao,
                "U.M.": (
                    "PC"
                    if codigo in {"06000210", "06000211"}
                    else (
                        "KG"
                        if item.get("categoria") == "CHAPA"
                        else "MT"
                    )
                ),
                "ARMZ": ", ".join(
                    sorted(stock_data.get("armz") or set())
                ),
                "Saldo fechamento": saldo,
                "Saldo atual": saldo_atual,
                "Variação atual x fechamento": variacao_saldo,
                "Saldo base ajuste": saldo_base_ajuste,
                "Base usada": base_origem,
                **contagens_por_fonte(item_counts),
                "Físico": physical,
                "Contagem assumida zero": False,
                "Consumo informado": (
                    consumo_informado
                    if item.get("categoria") == "BARRA_COBRE"
                    and consumo_informado > 0
                    else None
                ),
                "Diferença Qtd": diferenca_qtd,
                "Custo unitário": custo_unitario,
                "Origem custo": custo_origem,
                "Diferença R$": diferenca_rs,
                "Fontes físicas": " | ".join(source_parts),
                "Tolerância automática": tolerancia_automatica,
                "Status": status,
            }
        )

    return pd.DataFrame(result)

def cb_kpi_html(
    total_items: int,
    counted_items: int,
    divergent_items: int,
    divergence_rs: float,
) -> str:
    return f"""
    <div class="cb-kpi-grid">
        <div class="cb-kpi" style="--cb-accent:#2563eb">
            <div class="cb-kpi-label">ITENS DA BASE</div>
            <div class="cb-kpi-value">{total_items}</div>
            <div class="cb-kpi-note">Chapas e barras monitoradas</div>
        </div>
        <div class="cb-kpi" style="--cb-accent:#16a34a">
            <div class="cb-kpi-label">ITENS CONTADOS</div>
            <div class="cb-kpi-value">{counted_items}</div>
            <div class="cb-kpi-note">Com uma fonte física definida</div>
        </div>
        <div class="cb-kpi" style="--cb-accent:#dc2626">
            <div class="cb-kpi-label">DIVERGÊNCIAS</div>
            <div class="cb-kpi-value">{divergent_items}</div>
            <div class="cb-kpi-note">Quantidade física ≠ sistema</div>
        </div>
        <div class="cb-kpi" style="--cb-accent:#d97706">
            <div class="cb-kpi-label">DIFERENÇA EM R$</div>
            <div class="cb-kpi-value">{money_br(divergence_rs)}</div>
            <div class="cb-kpi-note">Físico − menor saldo × custo unitário</div>
        </div>
    </div>
    """


@st.cache_data(show_spinner=False, ttl=300, max_entries=2)
def load_app_config() -> dict:
    return db.load_config()


if "app_cfg" not in st.session_state:
    try:
        remote_cfg = load_app_config()
    except Exception:
        remote_cfg = {}

    try:
        fallback_logo_data = base64.b64encode(
            (ROOT / "config" / "logo_setta.svg").read_bytes()
        ).decode()
    except Exception:
        fallback_logo_data = ""

    default_logo_data = str(
        GLOBAL_VISUAL_CONFIG.get("logo_data") or fallback_logo_data
    )
    default_logo_mime = str(
        GLOBAL_VISUAL_CONFIG.get("logo_mime") or "image/svg+xml"
    )

    remote_menu_labels = remote_cfg.get("menu_labels")
    if not isinstance(remote_menu_labels, dict):
        remote_menu_labels = {}

    st.session_state.app_cfg = {
        **DEFAULT_CONFIG,
        **remote_cfg,
        "menu_labels": {
            **DEFAULT_CONFIG["menu_labels"],
            **remote_menu_labels,
        },
        "logo_data": default_logo_data,
        "logo_mime": default_logo_mime,
    }

cfg = st.session_state.app_cfg

try:
    api_sources = load_api_sources()
    api_sources_error = ""
except Exception as exc:
    api_sources = []
    api_sources_error = str(exc)

api_summary = api_sources_summary(
    api_sources,
    api_sources_error,
)

# A URL é lida somente na primeira execução da sessão.
# Depois disso, a navegação é 100% via session_state, evitando reload completo do navegador.
if "_fm_nav_initialized" not in st.session_state:
    query_page = str(
        st.query_params.get("pagina", "") or ""
    ).strip()
    st.session_state.nav_page = (
        query_page if query_page in PAGES else PAGES[0]
    )
    st.session_state["_fm_nav_initialized"] = True

page = str(
    st.session_state.get("nav_page") or PAGES[0]
)
if page not in PAGES:
    page = PAGES[0]
    st.session_state.nav_page = page

def _set_fm_page(target: str) -> None:
    if target in PAGES:
        st.session_state.nav_page = target


def _select_cb_competencia(target: date) -> None:
    """Troca a competência antes de remontar o seletor Streamlit."""
    st.session_state["cb_month"] = target
    st.session_state["fm_feeder_month"] = target
    st.query_params["mes_cb"] = target.strftime("%Y-%m")


def _refresh_fm_data() -> None:
    """Atualiza imediatamente dados cacheados, sob comando do operador."""
    load_api_sources.clear()
    load_inventory_overview.clear()
    load_cb_page_snapshot.clear()
    load_cb_adjustment_history.clear()
    load_central_analitico.clear()
    load_central_cadastros.clear()
    _cached_preview_summaries.clear()
    central_data.source_state_for.clear()
    central_data._consumer_status_rows.clear()
    st.session_state.pop("_fm_analitico_synced", None)
    st.session_state.pop("_fm_cadastros_synced", None)
    st.session_state.pop("fm_reports_ready", None)
    # Recarrega o KARDEX apenas quando solicitado, evitando invalidar modelos
    # de grandes históricos durante a navegação normal.
    for name, callback in (
        ("movement_analysis_ui", "_reload"),
        ("issue_check_ui", "_reload"),
    ):
        module = sys.modules.get(name)
        if module is not None:
            getattr(module, callback)()


menu_labels = cfg.get("menu_labels") or {}
PAGE_ICONS = {
    "Dashboard": "dashboard",
    "Conferência de chapas e barramentos": "layers",
    "Conferência de baixas": "fact_check",
    "Análise de movimentações": "swap_horiz",
    "Relatórios": "description",
    "Configurações": "settings",
}


def _fm_page_label(section: str) -> str:
    default = DEFAULT_CONFIG["menu_labels"].get(section, section)
    configured = str(menu_labels.get(section) or "").strip()
    if section == "Conferência de chapas e barramentos" and configured.casefold() == "chapas e barramentos":
        return "Chapas e barramentos"
    if section == "Análise de movimentações" and configured.casefold() == "kardex":
        return "Kardex"
    return configured if configured and configured != default else section


render_shell(
    title=str(cfg.get("title") or "Fechamento Mensal"),
    page_label=_fm_page_label(page),
    route_id=PAGES.index(page),
)

_sidebar_status_class = {
    "ok": "status-ok",
    "warn": "status-warning",
    "error": "status-error",
}.get(
    str(api_summary.get("css") or ""),
    "status-warning",
)

with st.sidebar:
    with st.container(key="setta_route_list"):
        st.html('<div class="sidebar-brand">Navegação</div>')
        for _index, internal_page in enumerate(PAGES):
            if internal_page == "Configurações":
                st.html('<div class="sidebar-section-label">Sistema</div>')
            st.button(
                ("Chapas e barramentos" if internal_page == "Conferência de chapas e barramentos"
                 and _fm_page_label(internal_page) == internal_page else _fm_page_label(internal_page)),
                key=f"setta_nav_{_index}",
                type=("primary" if page == internal_page else "secondary"),
                icon=f":material/{PAGE_ICONS[internal_page]}:",
                help=_fm_page_label(internal_page),
                width="stretch",
                on_click=_set_fm_page,
                args=(internal_page,),
            )

    with st.container(key="fm_sidebar_status"):
        st.html(
            '<div class="sidebar-status-section">'
            '<div class="sidebar-section-label sidebar-status-label">Status geral</div>'
            '<div class="sidebar-status-card">'
            '<div class="sidebar-status-name">Conexões</div>'
            f'<div class="sidebar-status-value {_sidebar_status_class}">{html.escape(str(api_summary["status"]))}</div>'
            '<div class="sidebar-status-meta">'
            f'<div>Atualização: {html.escape(str(api_summary.get("last_update") or "—"))}</div>'
            f'<div>Bases: {api_summary["healthy"]}/{api_summary["total"]}</div>'
            '</div></div></div>'
        )
        st.button(
            "Atualizar dados",
            key="fm_sidebar_refresh_data",
            on_click=_refresh_fm_data,
            icon=":material/refresh:",
            width="stretch",
            help="Atualiza as fontes, o resumo e os relatórios sem reiniciar a sessão.",
        )

# Placeholder estável: substitui o conteúdo da página anterior logo no início
# da navegação, antes de consultar fontes ou executar relatórios pesados.
_fm_page_surface = st.empty()

_needs_inventory_core = page in {
    "Dashboard",
    "Conferência de chapas e barramentos",
    "Relatórios",
} or (
    page == "Configurações"
    and st.session_state.get("fm_settings_area") == "ALIMENTADORES"
    and st.session_state.get("fm_feeder_type") in (
        "ANALÍTICO", "CHAPAS E BARRAMENTOS"
    )
)

central_context = {"available": False, "meta": {}}
current_competencia = previous_month(
    month_start(datetime.now(TZ).date())
)
# Posição corrente acompanha o calendário; fechamento usa a competência anterior.
live_competencia = month_start(datetime.now(TZ).date())
central_balance_preview = []
imports = []
summaries = []
data_error = ""
persisted_import_keys = set()
central_parsed = {}
imports_by_month = {}
summary_map = {}
available_months = []
visible_months = []
history_months = []

if _needs_inventory_core:
    _force_central_fm = bool(
        st.session_state.pop("_force_central_fm", False)
    )
    central_context = central_analitico_context(
        force=_force_central_fm
    )
    current_competencia = competencia_from_source_update(
        central_context.get("meta") or {}
    )
    _current_analitico = bool(central_context.get("available")) and snapshot_is_current(
        central_context.get("meta") or {}, live_competencia,
    )
    central_balance_preview = (
        (central_context.get("balance") or {}).get("rows") or []
        if _current_analitico else []
    )

    try:
        imports, summaries = load_inventory_overview()
    except Exception as exc:
        imports = []
        summaries = []
        data_error = str(exc)

    persisted_import_keys = {
        str(row.get("competencia") or "")[:10]
        for row in imports
    }
    central_parsed = central_context.get("parsed") or {}
    if _current_analitico and central_parsed.get("rows"):
        current_key = live_competencia.isoformat()
        preview_errors = list(
            central_parsed.get("errors") or []
        )
        # Não substituir uma base importada pela prévia do Analítico.
        # A importação não equivale ao fechamento oficial.
        if current_key not in persisted_import_keys:
            imports.append(
            {
                "competencia": current_key,
                "arquivo_nome": str(
                    (central_context.get("meta") or {}).get(
                        "last_file_name"
                    )
                    or "ANALITICO.xltx"
                ),
                "total_linhas": int(
                    central_parsed.get("total_rows") or 0
                ),
                "linhas_validas": int(
                    central_parsed.get("valid_rows") or 0
                ),
                "linhas_invalidas": int(
                    central_parsed.get("invalid_rows")
                    or len(preview_errors)
                ),
                "valor_total": float(
                    central_parsed.get("total_value") or 0
                ),
                "status": (
                    "PENDENCIA"
                    if preview_errors
                    else "VALIDO"
                ),
                "importado_em": (
                    central_context.get("meta") or {}
                ).get("last_update_at"),
                "preview": True,
                "source_version": (central_context.get("meta") or {}).get("version"),
                "content_sha256": (central_context.get("meta") or {}).get("content_sha256"),
            }
        )
            summaries.extend(
                _cached_preview_summaries(
                    live_competencia,
                    str(central_context.get("token") or ""),
                    central_parsed["rows"],
                )
            )

    imports_by_month = {
        str(row.get("competencia") or "")[:10]: row
        for row in imports
    }
    summary_map = summary_lookup(summaries)
    available_months = sorted(
        [
            parsed
            for parsed in (
                parse_competencia(row.get("competencia"))
                for row in imports
            )
            if parsed is not None
        ]
    )

    # Competências em análise não dependem de uma importação fechada.
    # Meses em conferência permanecem selecionáveis sem gravação automática.
    visible_months = selectable_months(
        available_months,
        live_competencia,
        current_competencia,
    )
    # O histórico mantém as bases carregadas e a prévia vigente,
    # mas a situação oficial é consultada separadamente.
    history_months = [
        competencia for competencia in available_months
        if competencia >= date(2026, 1, 1)
    ]


_FM_CORE_READY = perf_counter()

with _fm_page_surface.container(key=f"fm_route_body_{PAGES.index(page)}"):
    if page == "Dashboard":
        dashboard_closing_month = previous_month(live_competencia)
        try:
            _official_closed_keys = official_closing_keys(
                imports, db.list_manual_closing_records()
            )
            _closing_status_available = not bool(data_error)
        except Exception:
            _official_closed_keys = set()
            _closing_status_available = False

        if data_error:
            st.error(f"Não foi possível carregar a base do fechamento: {data_error}")

        flash = st.session_state.pop("_import_ok", None)
        if flash:
            st.success(flash)

        if not visible_months:
            st.info("Nenhum fechamento mensal visível foi importado ainda.")
        else:
            default_month = default_analysis_month(
                str(st.query_params.get("mes", "") or ""), visible_months, live_competencia,
            )
            analysis_col, closing_col = st.columns(2)
            selected_month = analysis_col.selectbox(
                "Mês em análise",
                visible_months,
                index=visible_months.index(default_month),
                format_func=month_label,
            )
            _selected_month_query = selected_month.strftime("%Y-%m")
            if str(st.query_params.get("mes", "") or "") != _selected_month_query:
                st.query_params["mes"] = _selected_month_query
            _dashboard_summaries = list(summaries)
            _dashboard_imports_by_month = dict(imports_by_month)
            _dashboard_summary_map = dict(summary_map)
            _dashboard_selected_context = central_parsed
            _reference_source = (
                "ANALÍTICO GRAVADO"
                if selected_month.isoformat() in persisted_import_keys
                else "BASE DA COMPETÊNCIA"
            )

            _manual_snapshot_rows = []
            _manual_snapshot_error = ""
            if (selected_month == dashboard_closing_month
                    and dashboard_closing_month.isoformat() not in _official_closed_keys):
                try:
                    _manual_snapshot_rows = db.list_cb_system_balances(
                        selected_month
                    )
                except Exception as exc:
                    _manual_snapshot_error = str(exc)

                if _manual_snapshot_rows:
                    _closing_day_label = closing_date(
                        selected_month
                    ).strftime("%d/%m/%Y")
                    _dashboard_source_choice = st.radio(
                        "Fonte do estoque da competência",
                        [
                            _reference_source,
                            f"CARGA MANUAL · {_closing_day_label}",
                        ],
                        horizontal=True,
                        key="fm_dashboard_stock_source",
                        help=(
                            "O Analítico gravado pertence à competência selecionada. "
                            "A carga manual de Chapas e Barramentos é uma prévia de conferência."
                        ),
                    )

                    _manual_file_name = str(
                        _manual_snapshot_rows[0].get("arquivo_nome")
                        or "CARGA_MANUAL.xlsx"
                    )
                    _manual_imported_at = central_data.format_dt(
                        _manual_snapshot_rows[0].get("importado_em")
                    )
                    st.caption(
                        "Carga manual disponível: "
                        + _manual_file_name
                        + " · importada em "
                        + _manual_imported_at
                    )

                    if _dashboard_source_choice.startswith("CARGA MANUAL"):
                        _dashboard_selected_context = (
                            build_manual_closing_context(
                                selected_month,
                                _manual_snapshot_rows,
                                central_parsed,
                            )
                        )
                        _manual_key = selected_month.isoformat()
                        _manual_errors = list(
                            _dashboard_selected_context.get("errors") or []
                        )

                        _dashboard_summaries = [
                            row
                            for row in _dashboard_summaries
                            if str(row.get("competencia") or "")[:10]
                            != _manual_key
                        ]
                        _manual_summaries = build_preview_summaries(
                            selected_month,
                            _dashboard_selected_context.get("rows") or [],
                        )
                        _dashboard_summaries.extend(_manual_summaries)
                        _dashboard_summary_map = summary_lookup(
                            _dashboard_summaries
                        )

                        _dashboard_imports_by_month[_manual_key] = {
                            "competencia": _manual_key,
                            "arquivo_nome": _manual_file_name,
                            "total_linhas": int(
                                _dashboard_selected_context.get("total_rows") or 0
                            ),
                            "linhas_validas": int(
                                _dashboard_selected_context.get("valid_rows") or 0
                            ),
                            "linhas_invalidas": int(
                                _dashboard_selected_context.get("invalid_rows")
                                or len(_manual_errors)
                            ),
                            "valor_total": float(
                                _dashboard_selected_context.get("total_value") or 0
                            ),
                            "status": (
                                "PENDENCIA"
                                if _manual_errors
                                else "VALIDO"
                            ),
                            "importado_em": (
                                _dashboard_selected_context.get(
                                    "source_updated_at"
                                )
                            ),
                            "preview": True,
                            "manual_snapshot": True,
                        }

                elif _manual_snapshot_error:
                    st.warning(
                        "Não foi possível consultar a carga manual do fechamento: "
                        + _manual_snapshot_error
                    )

            import_info = _dashboard_imports_by_month.get(
                selected_month.isoformat(),
                {},
            )
            status = str(import_info.get("status") or "")
            previous = previous_month(selected_month)
            previous_exists = (
                previous.isoformat() in _dashboard_imports_by_month
            )

            _has_selected_snapshot = bool(import_info)
            _selected_key = selected_month.isoformat()
            _closed = _selected_key in _official_closed_keys
            _saved_base = imports_by_month.get(_selected_key, {})
            _selected_historical = selected_month < live_competencia
            _selected_pending = int(import_info.get("linhas_invalidas") or 0)
            with analysis_col:
                if import_info.get("manual_snapshot"):
                    st.caption("Carga manual para conferência")
                elif _selected_historical and _selected_key in persisted_import_keys:
                    st.caption("Base do Analítico gravada")
                elif selected_month == live_competencia and import_info:
                    st.caption("Posição atual do Analítico · ainda não é fechamento")
            with closing_col:
                if not _closing_status_available:
                    st.metric("Fechamento", "Não verificado")
                    st.caption("Não foi possível consultar a situação oficial.")
                elif _closed:
                    st.metric("Fechamento", "Encerrado")
                    st.caption("Fechamento confirmado manualmente.")
                elif _selected_historical:
                    st.metric("Fechamento", "Em aberto")
                    st.caption("Só encerra após confirmação manual.")
                else:
                    st.metric("Fechamento", "Em andamento")
                    last_closed = latest_closed_month(_official_closed_keys, live_competencia)
                    if last_closed:
                        st.caption(f"Último fechamento confirmado: {month_label(last_closed)}")
                _close_action_slot = st.container()

            if not _has_selected_snapshot:
                st.info(f"Sem dados de estoque para {month_label(selected_month)}.")
            elif status != "VALIDO":
                with st.expander(f"Revisar {_selected_pending} "
                                 + ("pendência" if _selected_pending == 1 else "pendências")
                                 if _selected_pending else "Revisar pendências",
                                 icon=":material/fact_check:"):
                    try:
                        quality_rows = read_quality_rows(
                            import_info, selected_month, live_competencia,
                            _dashboard_selected_context, central_parsed, db.list_import_errors,
                        )
                    except Exception:
                        st.warning("Não foi possível consultar os detalhes. Tente atualizar as fontes.")
                    else:
                        if quality_rows:
                            _setta_dataframe(pd.DataFrame(quality_rows), width="stretch", hide_index=True)
                        else:
                            st.caption("Nenhuma linha de detalhe está disponível nesta fonte.")

            previous_status = str(
                _dashboard_imports_by_month.get(previous.isoformat(), {}).get("status") or ""
            )
            if previous_exists and previous_status != "VALIDO":
                st.warning(
                    f"Estoque inicial com pendência na base de {month_label(previous)}."
                )

            dashboard_detail = st.segmented_control(
                "Visualização do painel", (["Resumo", "Armazém", "Tipo", "Histórico"]
                                            if _has_selected_snapshot else ["Resumo", "Histórico"]),
                default="Resumo", required=True, width="stretch",
                key="fm_dashboard_detail", label_visibility="collapsed",
            )

            with section_surface("dashboard", dashboard_detail):
                if dashboard_detail == "Resumo" and _has_selected_snapshot:
                    st.markdown("**Resumo do estoque**")

                    final_total = dimension_value(
                        _dashboard_summary_map, selected_month, "TOTAL", "TOTAL"
                    )
                    initial_total = (
                        dimension_value(_dashboard_summary_map, previous, "TOTAL", "TOTAL")
                        if previous_exists
                        else None
                    )

                    st.markdown(
                        summary_cards_html(
                            initial_total,
                            final_total,
                        ),
                        unsafe_allow_html=True,
                    )

                if dashboard_detail == "Armazém":
                    current_warehouses = {
                        str(row.get("armz") or "")
                        for row in dimension_rows(_dashboard_summaries, selected_month, "ARMZ")
                    }
                    previous_warehouses = (
                        {
                            str(row.get("armz") or "")
                            for row in dimension_rows(_dashboard_summaries, previous, "ARMZ")
                        }
                        if previous_exists and _has_selected_snapshot
                        else set()
                    )
                    warehouses = sorted(current_warehouses | previous_warehouses)

                    if warehouses:
                        for start in range(0, len(warehouses), 3):
                            columns = st.columns(3)
                            for column, armz in zip(columns, warehouses[start : start + 3]):
                                initial_value = (
                                    dimension_value(
                                        _dashboard_summary_map,
                                        previous,
                                        "ARMZ",
                                        f"ARMZ:{armz}",
                                    )
                                    if previous_exists
                                    else None
                                )
                                final_value = dimension_value(
                                    _dashboard_summary_map,
                                    selected_month,
                                    "ARMZ",
                                    f"ARMZ:{armz}",
                                )
                                with column:
                                    st.markdown(
                                        stock_card(
                                            f"ARMAZÉM {armz}",
                                            initial_value,
                                            final_value,
                                        ),
                                        unsafe_allow_html=True,
                                    )
                    else:
                        st.info("Sem detalhamento por armazém nesta competência.")

                if dashboard_detail == "Tipo":
                    current_types = {
                        str(row.get("tp") or "")
                        for row in dimension_rows(_dashboard_summaries, selected_month, "TP")
                    }
                    previous_types = (
                        {
                            str(row.get("tp") or "")
                            for row in dimension_rows(_dashboard_summaries, previous, "TP")
                        }
                        if previous_exists and _has_selected_snapshot
                        else set()
                    )
                    product_types = sorted(current_types | previous_types)

                    if product_types:
                        st.markdown(
                            tp_comparison_html(
                                product_types,
                                previous,
                                selected_month,
                                previous_exists,
                                _dashboard_summary_map,
                            ),
                            unsafe_allow_html=True,
                        )

                        png_data = export_tp_png(
                            product_types,
                            previous,
                            selected_month,
                            previous_exists,
                            _dashboard_summary_map,
                            cfg,
                        )
                        download_left, download_right = st.columns([3.3, 1])
                        with download_right:
                            st.download_button(
                                "Exportar por tipo (PNG)",
                                data=png_data,
                                file_name=(
                                    "valor_em_estoque_"
                                    + selected_month.strftime("%Y_%m")
                                    + ".png"
                                ),
                                mime="image/png",
                                use_container_width=True,
                                key=f"download_tp_png_{selected_month.isoformat()}",
                            )
                    else:
                        st.info("Sem detalhamento por tipo nesta competência.")

                if dashboard_detail == "Histórico":
                    history_view = st.segmented_control(
                        "Visualização do histórico",
                        ["FECHAMENTOS", "VALOR DAS BAIXAS", "ACURÁCIA DO ESTOQUE"],
                        default="FECHAMENTOS", required=True,
                        key="fm_history_view",
                        width="stretch",
                        label_visibility="collapsed",
                    )
                    with section_surface("history", history_view):
                        if history_view == "ACURÁCIA DO ESTOQUE":
                            from stock_accuracy import render as render_stock_accuracy
                            render_stock_accuracy()
                        elif history_view == "FECHAMENTOS":
                            st.markdown(
                                history_table_html(
                                    history_months,
                                    _dashboard_summary_map,
                                    _dashboard_imports_by_month,
                                    _official_closed_keys if _closing_status_available else None,
                                ),
                                unsafe_allow_html=True,
                            )
                        elif history_view == "VALOR DAS BAIXAS":
                            st.caption(
                                "BAIXAS ESTIMADAS = ESTOQUE INICIAL + COMPRAS − ESTOQUE FINAL. "
                                "Compras são apuradas somente de movimentos identificáveis no "
                                "KARDEX; períodos com cobertura ou classificação incompleta "
                                "são sinalizados sem calcular uma baixa definitiva."
                            )
                            try:
                                from closing_purchases import closing_write_off
                                from movement_analysis_ui import _imports as _kardex_imports, _purchase_summary
                                import movements as _kardex_moves
                                import kardex_history as _kardex_history

                                _kardex_registry = _kardex_imports()
                                _kardex_purchases = {}
                                if _kardex_registry:
                                    _kardex_tokens = tuple(
                                        (item["chave"], item.get("atualizado_em", ""),
                                         item.get("meta") or {})
                                        for item in _kardex_registry
                                    )
                                    _kardex_purchases = _purchase_summary(
                                        _kardex_tokens,
                                        _kardex_moves.rules()["versao"] + _kardex_history.VERSION,
                                    )

                                _write_off_rows = []
                                for _competencia in history_months:
                                    _last = previous_month(_competencia)
                                    _initial = (
                                        dimension_value(_dashboard_summary_map, _last, "TOTAL", "TOTAL")
                                        if _last.isoformat() in _dashboard_imports_by_month
                                        else None
                                    )
                                    _final = dimension_value(
                                        _dashboard_summary_map, _competencia, "TOTAL", "TOTAL"
                                    )
                                    _purchases_info = _kardex_purchases.get(
                                        _competencia.strftime("%Y-%m")
                                    )
                                    _write_off = closing_write_off(
                                        _initial, _final, _purchases_info
                                    )
                                    if _initial is None:
                                        _status = "PENDENTE · ESTOQUE INICIAL"
                                    elif _purchases_info is None:
                                        _status = "PENDENTE · KARDEX NÃO CARREGADO"
                                    elif _purchases_info["armazens_pendentes"]:
                                        _status = (
                                            "PENDENTE · ARMAZÉNS "
                                            + ", ".join(_purchases_info["armazens_pendentes"])
                                        )
                                    elif _purchases_info["registros_revisar"]:
                                        _status = (
                                            "PENDENTE · "
                                            + str(_purchases_info["registros_revisar"])
                                            + " ENTRADAS A CLASSIFICAR"
                                        )
                                    else:
                                        _status = "CALCULADO · CONFERIR CONTABILMENTE"

                                    _write_off_rows.append({
                                        "Competência": month_label(_competencia),
                                        "Estoque inicial": _initial,
                                        "Compras identificadas": (
                                            _purchases_info["compras"]
                                            if _purchases_info is not None else None
                                        ),
                                        "Estoque final": _final,
                                        "Valor das baixas": _write_off,
                                        "Situação": _status,
                                    })
                                if _write_off_rows:
                                    st.dataframe(
                                        pd.DataFrame(_write_off_rows),
                                        hide_index=True,
                                        use_container_width=True,
                                        column_config={
                                            column: st.column_config.NumberColumn(
                                                column, format="R$ %.2f"
                                            )
                                            for column in (
                                                "Estoque inicial", "Compras identificadas",
                                                "Estoque final", "Valor das baixas"
                                            )
                                        },
                                    )
                                else:
                                    st.info("Nenhuma competência com estoque consolidado no histórico.")
                                st.caption(
                                    "Critério de compras: CFOP 1101/1102, 2101/2102 e 3101/3102 "
                                    "ou TES explicitamente de compra, aquisição ou importação, "
                                    "sem devoluções e transferências. O indicador não substitui "
                                    "a conciliação contábil."
                                )
                            except Exception as exc:
                                st.error(
                                    "Não foi possível calcular as baixas a partir do KARDEX: "
                                    + str(exc)
                                )



        if visible_months and _selected_historical and _closing_status_available and not _closed:
            with _close_action_slot:
                if not valid_closing_base(_saved_base):
                    st.caption("Para fechar, importe uma base válida do período em Configurações → Alimentadores → Analítico.")
                elif import_info.get("manual_snapshot"):
                    st.caption("Volte à base gravada para confirmar o fechamento oficial.")
                else:
                    _base_stamp = str(_saved_base["importado_em"])
                    _close_confirmed = st.checkbox(
                        f"Conferi a base de {month_label(selected_month)} e quero encerrar.",
                        key=f"fm_confirm_close_{_selected_key}_{_base_stamp}",
                    )
                    if st.button(
                        "GRAVAR FECHAMENTO DA COMPETÊNCIA", type="primary",
                        width="stretch", disabled=not _close_confirmed,
                        key=f"fm_close_{_selected_key}",
                    ):
                        try:
                            close_selected_month(
                                selected_month, live_competencia, _base_stamp, _close_confirmed,
                                db.list_inventory_imports, db.list_manual_closing_records,
                                db.save_manual_closing_record,
                            )
                            st.session_state["_import_ok"] = (
                                f"{month_label(selected_month)} encerrado manualmente."
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"NÃO FOI POSSÍVEL GRAVAR O FECHAMENTO: {exc}")


    elif page == "Conferência de chapas e barramentos":
        section_band("CONFERÊNCIA", "CHAPAS E BARRAMENTOS", "")

        if not visible_months:
            st.info(
                "Importe primeiro uma competência no Dashboard para utilizar esta conferência."
            )
        else:
            query_cb_month = str(
                st.query_params.get("mes_cb", "") or ""
            ).strip()
            cb_query_date = None
            if len(query_cb_month) == 7:
                try:
                    cb_query_date = date.fromisoformat(
                        query_cb_month + "-01"
                    )
                except Exception:
                    cb_query_date = None

            cb_default_month = (
                cb_query_date
                if cb_query_date in visible_months
                else (live_competencia if live_competencia in visible_months else visible_months[-1])
            )

            def _update_cb_month_link():
                st.query_params["mes_cb"] = st.session_state["cb_month"].strftime("%Y-%m")

            cb_month = st.selectbox(
                "Competência da conferência",
                visible_months,
                index=visible_months.index(cb_default_month),
                format_func=month_label,
                key="cb_month",
                on_change=_update_cb_month_link,
            )
            _cb_stage_key = f"cb_visible_stage_{cb_month.isoformat()}"
            _cb_step_labels = {"Conferir": "1. Conferir", "Revisar ajustes": "2. Revisar ajustes",
                               "Finalizar": "3. Finalizar", "Estoque": "Consultar estoque"}
            _cb_stage = st.radio(
                "Etapa da conferência", list(_cb_step_labels), horizontal=True,
                key=_cb_stage_key, format_func=_cb_step_labels.get,
                label_visibility="collapsed",
            )

            with section_surface("chapas", _cb_stage):
                def _go_cb_stage(stage):
                    st.session_state[_cb_stage_key] = stage

                force_cadastros = bool(
                    st.session_state.pop(
                        "_force_cb_cadastros",
                        False,
                    )
                )
                cadastros_context = central_cadastros_context(
                    force=force_cadastros, include_parsed=False
                )

                if cadastros_context.get("synchronized"):
                    load_cb_page_snapshot.clear()
                try:
                    cb_sources = load_cb_page_snapshot(cb_month, include_feeder=False)
                    cb_closing_stock_items = cb_sources["saldos"]
                    cb_catalog = cb_sources["catalogo"]
                    cb_counts = cb_sources["contagens"]
                    cb_exclusions = cb_sources["exclusoes"]
                    cb_error = ""
                except Exception as exc:
                    cb_closing_stock_items = []
                    cb_catalog = []
                    cb_counts = []
                    cb_exclusions = []
                    cb_error = str(exc)

                if cb_error:
                    st.error(
                        f"Não foi possível carregar a conferência: {cb_error}"
                    )

                # O Analítico da Central representa o saldo sistêmico atual.
                # O saldo do fechamento é uma fotografia separada, alimentada manualmente
                # e persistida por competência.
                cb_current_stock_items = list(central_balance_preview or [])

                standby_catalog = [
                    row
                    for row in cb_catalog
                    if bool(row.get("ativo", True))
                    and str(row.get("status") or "").upper() != "IGNORADO"
                ]
                standby_lookup = {
                    str(row.get("codigo") or "").strip(): row
                    for row in standby_catalog
                }

                # Tratativa efetiva = material selecionado/confirmado e ainda não removido.
                # CANDIDATO permanece disponível no standby, mas não participa de saldo,
                # conferência, diferença ou previsão enquanto não for confirmado.
                treatment_catalog = [
                    row
                    for row in cb_catalog
                    if bool(row.get("ativo", True))
                    and str(row.get("status") or "").upper() == "CONFIRMADO"
                ]
                treatment_lookup = {
                    str(row.get("codigo") or "").strip(): row
                    for row in treatment_catalog
                }

                stock_positive_codes = set()
                for row in cb_closing_stock_items:
                    code = normalize_code(row.get("codigo"))
                    if (
                        code in treatment_lookup
                        and max(float(row.get("saldo") or 0), 0.0) > 0
                    ):
                        stock_positive_codes.add(code)

                current_positive_codes = set()
                for row in cb_current_stock_items:
                    code = normalize_code(row.get("codigo"))
                    if (
                        code in treatment_lookup
                        and max(float(row.get("saldo") or 0), 0.0) > 0
                    ):
                        current_positive_codes.add(code)

                counted_codes = {
                    normalize_code(row.get("codigo"))
                    for row in cb_counts
                    if normalize_code(row.get("codigo")) in treatment_lookup
                }
                excluded_codes_current = {
                    str(row.get("codigo") or "").strip()
                    for row in cb_exclusions
                    if bool(row.get("ativo", True))
                }
                source_analysis_codes = (
                    stock_positive_codes
                    | current_positive_codes
                    | counted_codes
                )
                final_analysis_codes = (
                    source_analysis_codes - excluded_codes_current
                )
                standby_only_codes = (
                    set(standby_lookup) - source_analysis_codes
                )

                for _flash_key in ("_cb_base_flash", "_cb_count_flash"):
                    _flash_msg = st.session_state.pop(_flash_key, None)
                    if _flash_msg:
                        st.success(_flash_msg)
                _closing_label = closing_date(cb_month).strftime("%d/%m/%Y")
                _current_snapshot_available = bool(central_context.get("available")) and bool(cb_current_stock_items)
                if not cb_error:
                    _missing_inputs = []
                    if not cb_closing_stock_items:
                        _missing_inputs.append("Sem base de fechamento")
                    if not _current_snapshot_available:
                        _missing_inputs.append("Sem saldo atual")
                    if not cb_counts:
                        _missing_inputs.append("Sem contagem")
                    if _missing_inputs:
                        st.caption(" · ".join(_missing_inputs))
                    if (
                        (_cb_stage in ("Estoque", "Conferir") and _missing_inputs)
                        and st.button("Abrir alimentadores", key="fm_cb_to_feeders",
                                      type="primary" if _cb_stage == "Conferir" else "secondary")
                    ):
                        st.session_state["fm_settings_area"] = "ALIMENTADORES"
                        st.session_state["fm_feeder_type"] = "CHAPAS E BARRAMENTOS"
                        st.session_state["fm_feeder_month"] = cb_month
                        _set_fm_page("Configurações")
                        st.rerun()

                if _cb_stage == "Estoque":
                    st.markdown(
                        f"""
                        <div class="cb-overview-grid">
                            <div class="cb-overview-card">
                                <span>CADASTROS</span><strong>{len(standby_catalog)}</strong>
                                <small>Materiais no cadastro</small>
                            </div>
                            <div class="cb-overview-card">
                                <span>COM SALDO</span>
                                <strong>{len((stock_positive_codes | current_positive_codes) - excluded_codes_current)}</strong>
                                <small>Materiais em tratativa</small>
                            </div>
                            <div class="cb-overview-card">
                                <span>CONTADOS</span><strong>{len(counted_codes)}</strong>
                                <small>Com informação física</small>
                            </div>
                            <div class="cb-overview-card cb-overview-card-final">
                                <span>BASE DE ANÁLISE</span><strong>{len(final_analysis_codes)}</strong>
                                <small>Itens considerados na conferência</small>
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

                    with st.expander(
                        f"STANDBY · {len(standby_only_codes)} MATERIAIS",
                        expanded=False,
                    ):
                        standby_view = pd.DataFrame(
                            [
                                {
                                    "Código": row.get("codigo"),
                                    "Categoria": (
                                        "CHAPA"
                                        if row.get("categoria") == "CHAPA"
                                        else "BARRA DE COBRE"
                                    ),
                                    "Descrição": row.get("descricao"),
                                    "Referência": row.get("referencia") or "",
                                    "Últ. preço": float(
                                        row.get("ult_preco") or 0
                                    ),
                                }
                                for row in standby_catalog
                                if str(row.get("codigo") or "").strip()
                                in standby_only_codes
                            ]
                        )
                        if standby_view.empty:
                            st.info(
                                "Todos os materiais compatíveis já participam da análise atual."
                            )
                        else:
                            _setta_dataframe(
                                standby_view,
                                use_container_width=True,
                                hide_index=True,
                            )

                    def _saldo_categoria(rows, categoria, eligible_codes):
                        # Mesma regra para posição atual e fotografia histórica:
                        # somar os saldos originais com Decimal, sem ponto flutuante.
                        return _sum_cb_category(
                            rows, categoria, eligible_codes,
                            treatment_lookup, normalize_code,
                        )

                    _saldo_codes = set(final_analysis_codes)
                    _chapa_atual = _saldo_categoria(
                        cb_current_stock_items,
                        "CHAPA",
                        _saldo_codes,
                    )
                    _chapa_fechamento = _saldo_categoria(
                        cb_closing_stock_items,
                        "CHAPA",
                        _saldo_codes,
                    )
                    _barra_atual = _saldo_categoria(
                        cb_current_stock_items,
                        "BARRA_COBRE",
                        _saldo_codes,
                    )
                    _barra_fechamento = _saldo_categoria(
                        cb_closing_stock_items,
                        "BARRA_COBRE",
                        _saldo_codes,
                    )

                    _chapa_fechamento_text = (
                        f"{number_br(_chapa_fechamento)} KG"
                        if cb_closing_stock_items else "SEM BASE"
                    )
                    _barra_fechamento_text = (
                        f"{number_br(_barra_fechamento)} MT"
                        if cb_closing_stock_items else "SEM BASE"
                    )
                    st.markdown(
                        f"""
                        <div class="cb-balance-grid">
                            <div class="cb-balance-card">
                                <div class="cb-balance-top">
                                    <strong>CHAPAS</strong><span>QUANTIDADE · KG</span>
                                </div>
                                <div class="cb-balance-pair">
                                    <div><span>SALDO ATUAL</span>
                                        <strong>{f'{number_br(_chapa_atual)} KG' if _current_snapshot_available else 'SEM SALDO ATUAL'}</strong></div>
                                    <div><span>FECHAMENTO · {_closing_label}</span>
                                        <strong>{_chapa_fechamento_text}</strong></div>
                                </div>
                            </div>
                            <div class="cb-balance-card">
                                <div class="cb-balance-top">
                                    <strong>BARRAMENTOS</strong><span>QUANTIDADE · MT</span>
                                </div>
                                <div class="cb-balance-pair">
                                    <div><span>SALDO ATUAL</span>
                                        <strong>{f'{number_br(_barra_atual)} MT' if _current_snapshot_available else 'SEM SALDO ATUAL'}</strong></div>
                                    <div><span>FECHAMENTO · {_closing_label}</span>
                                        <strong>{_barra_fechamento_text}</strong></div>
                                </div>
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

                reconciliation = pd.DataFrame()
                cb_adjustment_snapshot = pd.DataFrame()
                cb_report_snapshot = pd.DataFrame()
                cb_missing_count = 0

                if _cb_stage != "Estoque" and (cb_closing_stock_items or cb_counts):
                    reconciliation = build_cb_reconciliation(
                        cb_closing_stock_items,
                        cb_current_stock_items,
                        cb_catalog,
                        cb_counts,
                    )
                    movement_comparison = reconciliation.copy()

                    if not reconciliation.empty:
                        saldo_num = pd.to_numeric(
                            reconciliation["Saldo fechamento"],
                            errors="coerce",
                        ).fillna(0)
                        saldo_atual_num = pd.to_numeric(
                            reconciliation["Saldo atual"],
                            errors="coerce",
                        ).fillna(0)
                        variacao_num = pd.to_numeric(
                            reconciliation["Variação atual x fechamento"],
                            errors="coerce",
                        ).fillna(0)
                        fisico_num = pd.to_numeric(
                            reconciliation["Físico"],
                            errors="coerce",
                        ).fillna(0)
                        diff_num = pd.to_numeric(
                            reconciliation["Diferença Qtd"],
                            errors="coerce",
                        ).fillna(0)

                        useful_mask = (
                            saldo_num.abs().gt(1e-9)
                            | saldo_atual_num.abs().gt(1e-9)
                            | variacao_num.abs().gt(1e-9)
                            | fisico_num.abs().gt(1e-9)
                            | diff_num.abs().gt(1e-9)
                        )
                        reconciliation = reconciliation[
                            useful_mask
                        ].copy()

                        # Barras com diferença inferior a uma barra padrão (3 m),
                        # para mais ou para menos, são aceitas automaticamente e
                        # deixam de compor a análise ativa.
                        if "Tolerância automática" in reconciliation.columns:
                            reconciliation = reconciliation[
                                ~reconciliation[
                                    "Tolerância automática"
                                ].fillna(False)
                            ].copy()

                    if not movement_comparison.empty:
                        _movement_view = movement_comparison.copy()
                        _movement_view["Variação atual x fechamento"] = pd.to_numeric(
                            _movement_view["Variação atual x fechamento"],
                            errors="coerce",
                        ).fillna(0)
                        _movement_view = _movement_view[
                            _movement_view["Variação atual x fechamento"].abs() > 1e-9
                        ].copy()

                        if not _movement_view.empty:
                            _inc = int(
                                (_movement_view["Variação atual x fechamento"] > 0).sum()
                            )
                            _dec = int(
                                (_movement_view["Variação atual x fechamento"] < 0).sum()
                            )
                            st.caption(
                                f"MOVIMENTAÇÃO DESDE O FECHAMENTO: {_inc} ITEM(NS) AUMENTARAM "
                                f"E {_dec} ITEM(NS) REDUZIRAM O SALDO."
                            )
                            with st.expander(
                                "DETALHAR MOVIMENTAÇÃO · SALDO ATUAL × FECHAMENTO",
                                expanded=False,
                            ):
                                _movement_display = _movement_view[
                                    [
                                        "Categoria",
                                        "Código",
                                        "Descrição",
                                        "U.M.",
                                        "Saldo fechamento",
                                        "Saldo atual",
                                        "Variação atual x fechamento",
                                        "Saldo base ajuste",
                                        "Base usada",
                                    ]
                                ].sort_values(
                                    "Variação atual x fechamento",
                                    ascending=False,
                                )
                                _setta_dataframe(
                                    _movement_display,
                                    use_container_width=True,
                                    hide_index=True,
                                    column_config={
                                        "Saldo fechamento": st.column_config.NumberColumn(
                                            "Saldo fechamento",
                                            format="localized",
                                        ),
                                        "Saldo atual": st.column_config.NumberColumn(
                                            "Saldo atual",
                                            format="localized",
                                        ),
                                        "Variação atual x fechamento": st.column_config.NumberColumn(
                                            "Variação atual x fechamento",
                                            format="localized",
                                        ),
                                        "Saldo base ajuste": st.column_config.NumberColumn(
                                            "Saldo base ajuste",
                                            format="localized",
                                            help="Menor saldo entre Fechamento e Atual.",
                                        ),
                                    },
                                )

                    excluded_codes = {
                        str(row.get("codigo") or "").strip()
                        for row in cb_exclusions
                        if bool(row.get("ativo", True))
                    }

                    reconciliation_all = reconciliation.copy()

                    # Arquiva todas as contagens feitas, mesmo sem divergência,
                    # toleradas ou com saldo e físico zero. Respeita remoções manuais.
                    cb_report_snapshot = movement_comparison[
                        movement_comparison["Físico"].notna()
                        & ~movement_comparison["Código"].astype(str).isin(excluded_codes)
                    ].copy()

                    if excluded_codes and not reconciliation.empty:
                        reconciliation = reconciliation[
                            ~reconciliation["Código"].astype(str).isin(
                                excluded_codes
                            )
                        ].copy()

                    if not reconciliation.empty:
                        cb_missing_count = int(
                            (reconciliation["Status"] == "SEM CONTAGEM").sum()
                        )
                        cb_adjustment_snapshot = reconciliation[
                            reconciliation["Status"] == "DIVERGÊNCIA"
                        ].copy()

                    if _cb_stage == "Conferir":
                        if reconciliation.empty:
                            st.info(
                                "Nenhum material com saldo, contagem ou diferença "
                                "permanece na análise desta competência."
                            )
                        else:
                            if "cb_filter_applied_category" not in st.session_state:
                                st.session_state["cb_filter_applied_category"] = "TODOS"
                            if "cb_filter_applied_status" not in st.session_state:
                                st.session_state["cb_filter_applied_status"] = "TODOS"
                            if "cb_filter_applied_search" not in st.session_state:
                                st.session_state["cb_filter_applied_search"] = ""

                            with st.form(
                                "cb_filters_form",
                                clear_on_submit=False,
                            ):
                                (
                                    filter_col1,
                                    filter_col2,
                                    filter_col3,
                                    filter_col4,
                                ) = st.columns(
                                    [1.05, 1.05, 1.35, 0.72]
                                )

                                with filter_col1:
                                    draft_category = st.selectbox(
                                        "Categoria",
                                        [
                                            "TODOS",
                                            "CHAPA",
                                            "BARRA DE COBRE",
                                        ],
                                        index=[
                                            "TODOS",
                                            "CHAPA",
                                            "BARRA DE COBRE",
                                        ].index(
                                            st.session_state[
                                                "cb_filter_applied_category"
                                            ]
                                        ),
                                        key="cb_filter_draft_category",
                                    )

                                with filter_col2:
                                    draft_status = st.selectbox(
                                        "Status",
                                        [
                                            "TODOS",
                                            "DIVERGÊNCIA",
                                            "CONFERIDO",
                                            "SEM CONTAGEM",
                                        ],
                                        index=[
                                            "TODOS",
                                            "DIVERGÊNCIA",
                                            "CONFERIDO",
                                            "SEM CONTAGEM",
                                        ].index(
                                            st.session_state[
                                                "cb_filter_applied_status"
                                            ]
                                        ),
                                        key="cb_filter_draft_status",
                                    )

                                with filter_col3:
                                    draft_search = st.text_input(
                                        "Código ou descrição",
                                        value=st.session_state[
                                            "cb_filter_applied_search"
                                        ],
                                        placeholder="Filtrar material",
                                        key="cb_filter_draft_search",
                                    ).strip()

                                with filter_col4:
                                    st.markdown(
                                        '<div style="height:28px"></div>',
                                        unsafe_allow_html=True,
                                    )
                                    apply_filters = st.form_submit_button(
                                        "APLICAR",
                                        use_container_width=True,
                                    )

                            if apply_filters:
                                st.session_state[
                                    "cb_filter_applied_category"
                                ] = draft_category
                                st.session_state[
                                    "cb_filter_applied_status"
                                ] = draft_status
                                st.session_state[
                                    "cb_filter_applied_search"
                                ] = draft_search

                            filter_category = st.session_state[
                                "cb_filter_applied_category"
                            ]
                            filter_status = st.session_state[
                                "cb_filter_applied_status"
                            ]
                            filter_search = st.session_state[
                                "cb_filter_applied_search"
                            ]

                            shown = reconciliation.copy()

                            if filter_category != "TODOS":
                                shown = shown[
                                    shown["Categoria"] == filter_category
                                ]

                            if filter_status != "TODOS":
                                shown = shown[
                                    shown["Status"] == filter_status
                                ]

                            if filter_search:
                                needle = filter_search.upper()
                                shown = shown[
                                    shown["Código"].astype(str).str.upper().str.contains(
                                        needle,
                                        regex=False,
                                    )
                                    | shown["Descrição"].astype(str).str.upper().str.contains(
                                        needle,
                                        regex=False,
                                    )
                                ]

                            filtered_counted_mask = shown["Físico"].notna()
                            filtered_divergent_mask = (
                                shown["Status"] == "DIVERGÊNCIA"
                            )
                            filtered_divergence_total = float(
                                shown.loc[
                                    filtered_divergent_mask,
                                    "Diferença R$",
                                ].fillna(0).abs().sum()
                            )

                            st.markdown(
                                cb_kpi_html(
                                    len(shown),
                                    int(filtered_counted_mask.sum()),
                                    int(filtered_divergent_mask.sum()),
                                    filtered_divergence_total,
                                ),
                                unsafe_allow_html=True,
                            )


                            # Exportação da conferência ativa da competência, não apenas
                            # das linhas exibidas pelos filtros da tabela. Mantém as
                            # exclusões manuais e a tolerância automática dos barramentos.
                            if not cb_adjustment_snapshot.empty:
                                from cb_divergence_export import export_divergences

                                try:
                                    divergence_excel = export_divergences(
                                        cb_adjustment_snapshot, cb_month
                                    )
                                except Exception as exc:
                                    st.error(
                                        "Não foi possível preparar a exportação de divergências: "
                                        + str(exc)
                                    )
                                else:
                                    st.download_button(
                                        f"EXPORTAR TODAS AS DIVERGÊNCIAS "
                                        f"({len(cb_adjustment_snapshot)}) · EXCEL",
                                        data=divergence_excel,
                                        file_name=(
                                            "DIVERGENCIAS_CHAPAS_BARRAMENTOS_SETTA_"
                                            + cb_month.strftime("%Y-%m")
                                            + ".xlsx"
                                        ),
                                        mime=(
                                            "application/vnd.openxmlformats-officedocument."
                                            "spreadsheetml.sheet"
                                        ),
                                        type="secondary",
                                        use_container_width=True,
                                        key="cb_export_divergencias_excel",
                                    )
                                    st.caption(
                                        "Exporta todos os materiais com status DIVERGÊNCIA "
                                        "na competência, independentemente dos filtros da tela. "
                                        "Inclui saldos, quantidades, valores e armazéns para "
                                        "conferência e ajuste manual no ERP. "
                                        "Não movimenta estoque automaticamente."
                                    )

                            shown_display = shown.copy()

                            # Mantém os dados auxiliares no cálculo, mas não ocupa a
                            # grade operacional com colunas que não precisam ser conferidas.
                            shown_display = shown_display.drop(
                                columns=[
                                    "ARMZ",
                                    "Custo unitário",
                                    "Origem custo",
                                    "Fontes físicas",
                                    "Tolerância automática",
                                    "Contagem assumida zero",
                                ],
                                errors="ignore",
                            )

                            # Mantém todas as colunas quantitativas como números
                            # reais. Isso permite classificação matemática correta no
                            # data_editor e evita ordenação lexicográfica de textos.
                            for col in [
                                *CB_COUNT_COLUMNS,
                                "Saldo fechamento",
                                "Saldo atual",
                                "Variação atual x fechamento",
                                "Saldo base ajuste",
                                "Físico",
                                "Consumo informado",
                                "Diferença Qtd",
                                "Diferença R$",
                            ]:
                                if col in shown_display.columns:
                                    numeric = pd.to_numeric(
                                        shown_display[col],
                                        errors="coerce",
                                    )
                                    shown_display[col] = numeric if col in CB_COUNT_COLUMNS else numeric.fillna(0.0)

                            count_columns_config = {
                                label: st.column_config.NumberColumn(
                                    label, format="localized", help=help_text,
                                )
                                for label, help_text in zip(CB_COUNT_COLUMNS, (
                                    "Contagem importada do e-mail de chapas e barramentos.",
                                    "Contagem da planilha da produção de barramentos.",
                                    "Contagem da planilha do almoxarifado. Se houver lançamento manual para o código, ele substitui a planilha.",
                                ))
                            }
                            st.caption("Contagens na unidade do item. Em branco: sem registro na fonte. Zero: contagem registrada como zero.")

                            if st.toggle(
                                "Gerenciar exclusões da análise",
                                key="cb_manage_analysis_exclusions",
                                help="Desmarque para retornar à tabela de conferência.",
                            ):
                                shown_display.insert(
                                    0,
                                    "Remover",
                                    False,
                                )

                                with st.form(
                                    "cb_remove_analysis_form",
                                    clear_on_submit=False,
                                ):
                                    editable = _setta_data_editor(
                                        shown_display,
                                        use_container_width=True,
                                        hide_index=True,
                                        disabled=[
                                            col
                                            for col in shown_display.columns
                                            if col != "Remover"
                                        ],
                                        column_config={
                                            **count_columns_config,
                                            "Remover": st.column_config.CheckboxColumn(
                                                "Remover",
                                                help=(
                                                    "Marque todos os itens desejados. "
                                                    "A tela só será atualizada ao confirmar."
                                                ),
                                            ),
                                            "Saldo fechamento": st.column_config.NumberColumn(
                                                "Saldo fechamento",
                                                format="localized",
                                                help="Base oficial do cálculo. Posição do último dia da competência.",
                                            ),
                                            "Saldo atual": st.column_config.NumberColumn(
                                                "Saldo atual",
                                                format="localized",
                                                help="Saldo do Analítico atual.",
                                            ),
                                            "Variação atual x fechamento": st.column_config.NumberColumn(
                                                "Variação atual x fechamento",
                                                format="localized",
                                                help="Saldo atual menos saldo do fechamento.",
                                            ),
                                            "Saldo base ajuste": st.column_config.NumberColumn(
                                                "Saldo base ajuste",
                                                format="localized",
                                                help="Menor saldo entre Fechamento e Atual. É a base usada para calcular a diferença.",
                                            ),
                                            "Base usada": st.column_config.TextColumn(
                                                "Base usada",
                                                help="ATUAL quando o saldo atual é menor; FECHAMENTO nos demais casos.",
                                            ),
                                            "Físico": st.column_config.NumberColumn(
                                                "Físico",
                                                format="localized",
                                            ),
                                            "Consumo informado": st.column_config.NumberColumn(
                                                "Consumo informado",
                                                format="localized",
                                            ),
                                            "Diferença Qtd": st.column_config.NumberColumn(
                                                "Diferença Qtd",
                                                format="localized",
                                            ),
                                            "Diferença R$": st.column_config.NumberColumn(
                                                "Diferença R$",
                                                format="R$ %.2f",
                                            ),
                                        },
                                        key="cb_reconciliation_editor",
                                    )

                                    remove_submitted = st.form_submit_button(
                                        "REMOVER SELECIONADOS DA ANÁLISE",
                                        type="secondary",
                                        use_container_width=True,
                                    )

                                if remove_submitted:
                                    selected_to_remove = editable[
                                        editable["Remover"] == True
                                    ]

                                    if selected_to_remove.empty:
                                        st.warning(
                                            "Selecione pelo menos um item para remover."
                                        )
                                    else:
                                        for code in selected_to_remove[
                                            "Código"
                                        ].astype(str):
                                            db.set_cb_exclusion(
                                                cb_month,
                                                code,
                                                True,
                                                "REMOVIDO MANUALMENTE NA CONFERÊNCIA",
                                            )

                                        st.session_state["_cb_count_flash"] = (
                                            f"{len(selected_to_remove)} item(ns) removido(s) "
                                            "da análise desta competência."
                                        )
                                        load_cb_page_snapshot.clear()
                                        st.rerun()
                            else:
                                _setta_dataframe(
                                    shown_display,
                                    use_container_width=True,
                                    hide_index=True,
                                    column_config={
                                        **count_columns_config,
                                        "Diferença R$": st.column_config.NumberColumn(
                                            "Diferença R$", format="R$ %.2f",
                                        ),
                                    },
                                )

                        if excluded_codes:
                            excluded_view = reconciliation_all[
                                reconciliation_all["Código"].astype(str).isin(
                                    excluded_codes
                                )
                            ].copy()

                            with st.expander(
                                f"REMOVIDOS DA ANÁLISE · {len(excluded_codes)}",
                                expanded=False,
                            ):
                                restore_options = [
                                    (
                                        f"{row['Código']} · {row['Descrição']}"
                                    )
                                    for _, row in excluded_view.iterrows()
                                ]

                                if restore_options:
                                    restore_selected = st.selectbox(
                                        "Restaurar item",
                                        restore_options,
                                        key="cb_restore_item",
                                    )
                                    restore_code = restore_selected.split(
                                        " · ",
                                        1,
                                    )[0].strip()

                                    if st.button(
                                        "RESTAURAR NA ANÁLISE",
                                        use_container_width=True,
                                        key="cb_restore_analysis_item",
                                    ):
                                        db.set_cb_exclusion(
                                            cb_month,
                                            restore_code,
                                            False,
                                            "",
                                        )
                                        load_cb_page_snapshot.clear()
                                        st.rerun()

                from cb_review import (
                    ADJUSTMENT_COLUMNS,
                    confirmation_key,
                    effective_adjustments,
                    finalization_rows,
                    missing_zero_preview,
                )

                _zero_preview = missing_zero_preview(reconciliation)
                _zero_state = f"_cb_assume_missing_zero_{cb_month.isoformat()}"
                _zero_widget = f"cb_assume_missing_zero_{cb_month.isoformat()}"

                def _save_cb_zero_choice():
                    st.session_state[_zero_state] = st.session_state[_zero_widget]

                _assume_missing_zero = cb_missing_count > 0 and bool(st.session_state.get(_zero_state))
                if _cb_stage == "Revisar ajustes" and cb_missing_count > 0:
                    with st.expander(f"Materiais sem contagem · {cb_missing_count}"):
                        _setta_dataframe(
                            _zero_preview.reindex(columns=ADJUSTMENT_COLUMNS[:-1]),
                            use_container_width=True,
                            hide_index=True,
                            column_config={
                                "Diferença R$": st.column_config.NumberColumn(
                                    "Diferença R$", format="R$ %.2f",
                                ),
                            },
                        )
                        st.caption(f"Impacto se Físico = 0: {money_br(_zero_preview['Diferença R$'].sum())}.")
                    _assume_missing_zero = st.checkbox(
                        "Considerar Físico = 0 nos materiais sem contagem",
                        value=_assume_missing_zero,
                        key=_zero_widget,
                        on_change=_save_cb_zero_choice,
                        help="Calcula a baixa contra o menor saldo entre Fechamento e Atual.",
                    )

                _finalization_snapshot = finalization_rows(
                    cb_report_snapshot, _zero_preview, _assume_missing_zero,
                )
                if _cb_stage == "Revisar ajustes" and (bool(cb_closing_stock_items) or bool(cb_counts)):
                    _review_adjustments = effective_adjustments(_finalization_snapshot)
                    if not _review_adjustments.empty:
                        with st.expander(f"Ajustes propostos · {len(_review_adjustments)}", expanded=True):
                            _setta_dataframe(
                                _review_adjustments,
                                use_container_width=True,
                                hide_index=True,
                                column_config={
                                    "Diferença R$": st.column_config.NumberColumn(
                                        "Diferença R$", format="R$ %.2f",
                                    ),
                                },
                            )
                    else:
                        st.info("Nenhum ajuste de quantidade na revisão atual.")

                    _adj_chapa = (
                        _finalization_snapshot[
                            _finalization_snapshot["Categoria"] == "CHAPA"
                        ].copy()
                        if not _finalization_snapshot.empty
                        else pd.DataFrame()
                    )
                    _adj_barra = (
                        _finalization_snapshot[
                            _finalization_snapshot["Categoria"] == "BARRA DE COBRE"
                        ].copy()
                        if not _finalization_snapshot.empty
                        else pd.DataFrame()
                    )

                    def _adj_sum(frame, column):
                        if frame.empty or column not in frame.columns:
                            return 0.0
                        return float(
                            pd.to_numeric(
                                frame[column],
                                errors="coerce",
                            ).fillna(0).sum()
                        )

                    _chapa_qtd_prev = _adj_sum(_adj_chapa, "Diferença Qtd")
                    _chapa_val_prev = _adj_sum(_adj_chapa, "Diferença R$")
                    _barra_qtd_prev = _adj_sum(_adj_barra, "Diferença Qtd")
                    _barra_val_prev = _adj_sum(_adj_barra, "Diferença R$")
                    _total_val_prev = _chapa_val_prev + _barra_val_prev

                    _fp1, _fp2, _fp3, _fp4, _fp5 = st.columns(5)
                    _fp1.metric(
                        "CHAPAS · AJUSTE",
                        f"{_chapa_qtd_prev:+,.3f} KG"
                        .replace(",", "X").replace(".", ",").replace("X", "."),
                    )
                    _fp2.metric(
                        "CHAPAS · PREVISÃO",
                        money_br(_chapa_val_prev),
                    )
                    _fp3.metric(
                        "BARRAMENTOS · AJUSTE",
                        f"{_barra_qtd_prev:+,.3f} MT"
                        .replace(",", "X").replace(".", ",").replace("X", "."),
                    )
                    _fp4.metric(
                        "BARRAMENTOS · PREVISÃO",
                        money_br(_barra_val_prev),
                    )
                    _fp5.metric(
                        "IMPACTO LÍQUIDO PREVISTO",
                        money_br(_total_val_prev),
                    )

                _can_finalize_adjustments = (
                    bool(cb_closing_stock_items)
                    and _current_snapshot_available
                    and (cb_missing_count == 0 or _assume_missing_zero)
                )
                _review_key = confirmation_key(
                    cb_month.isoformat(), _finalization_snapshot, _assume_missing_zero,
                )
                _confirmed_snapshot_key = f"_cb_confirmed_review_{cb_month.isoformat()}"
                _review_confirmed = st.session_state.get(_confirmed_snapshot_key) == _review_key

                def _confirm_cb_review():
                    if st.session_state[_review_key]:
                        st.session_state[_confirmed_snapshot_key] = _review_key
                    else:
                        st.session_state.pop(_confirmed_snapshot_key, None)

                if _cb_stage == "Revisar ajustes" and _can_finalize_adjustments:
                    st.checkbox(
                        "Revisei os ajustes.",
                        value=_review_confirmed,
                        key=_review_key,
                        on_change=_confirm_cb_review,
                    )

                if _cb_stage == "Conferir" and cb_counts:
                    st.button("Ir para revisão de ajustes", type="primary",
                              key="fm_cb_next_review", on_click=_go_cb_stage, args=("Revisar ajustes",))
                elif _cb_stage == "Revisar ajustes" and _review_confirmed and _can_finalize_adjustments:
                    st.button("Ir para finalização", type="primary",
                              key="fm_cb_next_finalize", on_click=_go_cb_stage, args=("Finalizar",))

                if _cb_stage == "Finalizar":
                    try:
                        _adjustment_history = load_cb_adjustment_history()
                        _adjustment_history_error = ""
                    except Exception as exc:
                        _adjustment_history = []
                        _adjustment_history_error = str(exc)

                    _current_adjustment_record = next(
                        (
                            row
                            for row in _adjustment_history
                            if str(row.get("competencia") or "")[:10]
                            == cb_month.isoformat()
                        ),
                        None,
                    )

                    if _current_adjustment_record:
                        st.success(
                            "AJUSTES DE "
                            + month_label(cb_month)
                            + " JÁ REGISTRADOS · última gravação "
                            + central_data.format_dt(
                                _current_adjustment_record.get("atualizado_em")
                                or _current_adjustment_record.get("finalizado_em")
                            )
                        )

                    if _can_finalize_adjustments and not _review_confirmed:
                        st.warning("Confirme a conferência em Revisar ajustes antes de finalizar.")
                    elif cb_missing_count > 0 and not _assume_missing_zero:
                        st.warning("Há materiais sem contagem. Confira os dados em Revisar ajustes.")
                    elif cb_missing_count > 0 and _assume_missing_zero:
                        st.caption(f"Físico = 0 considerado para {cb_missing_count} materiais.")

                    _finalize_label = (
                        "ATUALIZAR REGISTRO DOS AJUSTES"
                        if _current_adjustment_record
                        else "FINALIZAR E REGISTRAR AJUSTES"
                    )

                    if st.button(
                        _finalize_label,
                        type="primary",
                        use_container_width=True,
                        disabled=not (_can_finalize_adjustments and _review_confirmed),
                        key="cb_finalize_adjustments",
                    ):
                        _rows_to_save = (
                            _finalization_snapshot.to_dict("records")
                            if not _finalization_snapshot.empty
                            else []
                        )
                        db.finalize_cb_adjustments(
                            cb_month,
                            closing_date(cb_month),
                            _rows_to_save,
                        )
                        load_cb_adjustment_history.clear()
                        st.session_state["_cb_count_flash"] = (
                            "Ajustes de "
                            + month_label(cb_month)
                            + " registrados no histórico mensal."
                        )
                        load_cb_page_snapshot.clear()
                        st.rerun()

                    if _adjustment_history_error:
                        st.warning(
                            "Não foi possível carregar o histórico de ajustes: "
                            + _adjustment_history_error
                        )
                    elif _adjustment_history:
                        # O histórico mensal possui consultas e formatações próprias: só
                        # executá-las quando o usuário solicitar abrir esta área.
                        if st.toggle(
                            "HISTÓRICO DE AJUSTES · MÊS A MÊS",
                            key="fm_cb_open_adjustment_history",
                            value=False,
                        ):
                            _history_rows = []
                            for row in _adjustment_history:
                                _comp = pd.to_datetime(
                                    row.get("competencia"),
                                    errors="coerce",
                                )
                                _label = (
                                    month_label(_comp.date())
                                    if not pd.isna(_comp)
                                    else str(row.get("competencia") or "")
                                )
                                _history_rows.append(
                                    {
                                        "Competência": _label,
                                        "Chapas · ajuste (KG)": (
                                            float(row.get("chapas_entrada_qtd") or 0)
                                            - float(row.get("chapas_saida_qtd") or 0)
                                        ),
                                        "Chapas · previsão (R$)": (
                                            float(row.get("chapas_entrada_valor") or 0)
                                            - float(row.get("chapas_saida_valor") or 0)
                                        ),
                                        "Barramentos · ajuste (MT)": (
                                            float(row.get("barramentos_entrada_qtd") or 0)
                                            - float(row.get("barramentos_saida_qtd") or 0)
                                        ),
                                        "Barramentos · previsão (R$)": (
                                            float(row.get("barramentos_entrada_valor") or 0)
                                            - float(row.get("barramentos_saida_valor") or 0)
                                        ),
                                        "Impacto líquido (R$)": float(
                                            row.get("previsao_valor_liquido") or 0
                                        ),
                                        "Movimentação prevista (R$)": float(
                                            row.get("previsao_valor_movimentado") or 0
                                        ),
                                        "Itens": int(row.get("itens_ajuste") or 0),
                                        "Finalizado em": central_data.format_dt(
                                            row.get("finalizado_em")
                                        ),
                                    }
                                )

                            _history_df = pd.DataFrame(_history_rows)
                            for _col in [
                                "Chapas · previsão (R$)",
                                "Barramentos · previsão (R$)",
                                "Impacto líquido (R$)",
                                "Movimentação prevista (R$)",
                            ]:
                                _history_df[_col] = _history_df[_col].map(money_br)

                            _history_df["Chapas · ajuste (KG)"] = _history_df[
                                "Chapas · ajuste (KG)"
                            ].map(lambda value: number_br(value, 3))
                            _history_df["Barramentos · ajuste (MT)"] = _history_df[
                                "Barramentos · ajuste (MT)"
                            ].map(lambda value: number_br(value, 3))

                            _setta_dataframe(
                                _history_df,
                                use_container_width=True,
                                hide_index=True,
                            )

                            _history_month_options = [
                                str(row.get("competencia") or "")[:10]
                                for row in _adjustment_history
                            ]
                            _history_month_selected = st.selectbox(
                                "Detalhar competência",
                                _history_month_options,
                                format_func=lambda value: month_label(
                                    date.fromisoformat(value)
                                ),
                                key="cb_adjustment_history_month",
                            )

                            try:
                                _history_items = db.list_cb_adjustment_items(
                                    _history_month_selected
                                )
                            except Exception as exc:
                                _history_items = []
                                st.warning(
                                    "Não foi possível carregar os itens do histórico: "
                                    + str(exc)
                                )

                            if _history_items:
                                _history_items_df = pd.DataFrame(_history_items).rename(
                                    columns={
                                        "codigo": "Código",
                                        "categoria": "Categoria",
                                        "descricao": "Descrição",
                                        "um": "U.M.",
                                        "saldo_fechamento": "Saldo fechamento",
                                        "saldo_atual": "Saldo atual",
                                        "saldo_base_ajuste": "Saldo base ajuste",
                                        "base_origem": "Base usada",
                                        "fisico": "Físico",
                                        "contagem_assumida_zero": "Contagem assumida zero",
                                        "diferenca_qtd": "Ajuste Qtd",
                                        "custo_unitario": "Custo unitário",
                                        "previsao_valor": "Previsão R$",
                                    }
                                )
                                _history_detail_view = _history_items_df[
                                    [
                                        "Categoria",
                                        "Código",
                                        "Descrição",
                                        "U.M.",
                                        "Saldo fechamento",
                                        "Saldo atual",
                                        "Saldo base ajuste",
                                        "Base usada",
                                        "Físico",
                                        "Contagem assumida zero",
                                        "Ajuste Qtd",
                                        "Custo unitário",
                                        "Previsão R$",
                                    ]
                                ].copy()

                                for _col in [
                                    "Saldo fechamento",
                                    "Saldo atual",
                                    "Saldo base ajuste",
                                    "Físico",
                                    "Ajuste Qtd",
                                ]:
                                    _history_detail_view[_col] = _history_detail_view[
                                        _col
                                    ].map(lambda value: number_br(value, 3))

                                _history_detail_view["Custo unitário"] = (
                                    _history_detail_view["Custo unitário"]
                                    .map(
                                        lambda value: (
                                            "—"
                                            if pd.isna(value)
                                            else (
                                                "R$ "
                                                + f"{float(value):,.4f}"
                                                .replace(",", "X")
                                                .replace(".", ",")
                                                .replace("X", ".")
                                            )
                                        )
                                    )
                                )
                                _history_detail_view["Previsão R$"] = (
                                    _history_detail_view["Previsão R$"].map(money_br)
                                )

                                _setta_dataframe(
                                    _history_detail_view,
                                    use_container_width=True,
                                    hide_index=True,
                                    column_config={
                                        "Contagem assumida zero": st.column_config.CheckboxColumn(
                                            "Contagem assumida zero",
                                        ),
                                    },
                                )

                                _history_competencia_date = date.fromisoformat(
                                    _history_month_selected
                                )
                                # Históricos anteriores arquivavam somente divergências.
                                # Completa com registros físicos já existentes, sem tocar
                                # nas movimentações financeiras finalizadas no banco.
                                try:
                                    _historical_counts = db.list_cb_counts(
                                        _history_month_selected
                                    )
                                    _historical_exclusions = db.list_cb_exclusions(
                                        _history_month_selected
                                    )
                                except Exception as exc:
                                    _historical_counts = []
                                    _historical_exclusions = []
                                    st.warning(
                                        "Não foi possível complementar as contagens "
                                        "históricas: " + str(exc)
                                    )
                                _complete_history_items = supplement_cb_historical_counts(
                                    _history_items,
                                    _historical_counts,
                                    _historical_exclusions,
                                    cb_catalog,
                                )
                                _movement_report = build_cb_protheus_movement_report(
                                    _complete_history_items,
                                    _history_competencia_date,
                                )
                                st.download_button(
                                    "EXPORTAR RELATÓRIO DE MOVIMENTAÇÃO · PROTHEUS",
                                    data=_movement_report,
                                    file_name=(
                                        "MOVIMENTACAO_PROTHEUS_"
                                        + _history_competencia_date.strftime("%Y-%m")
                                        + ".xlsx"
                                    ),
                                    mime=(
                                        "application/vnd.openxmlformats-officedocument."
                                        "spreadsheetml.sheet"
                                    ),
                                    use_container_width=True,
                                    key=(
                                        "cb_download_protheus_movement_"
                                        + _history_month_selected
                                    ),
                                )
                                st.caption(
                                    "O relatório reúne contagens com e sem divergência. "
                                    "AÇÃO PROTHEUS = SEM MOVIMENTAÇÃO não gera lançamento. "
                                    "Para contagens históricas sem ajuste arquivado, os saldos "
                                    "permanecem em branco: não recalculamos fechamentos antigos."
                                )

    elif page == "Conferência de baixas":
        from issue_check_ui import render_issue_check

        render_issue_check()

    elif page == "Análise de movimentações":
        # KARDEX: versões persistentes por mês/armazém, com substituição e consulta das bases vigentes.
        from movement_analysis_ui import render_movement_analysis

        render_movement_analysis()

    elif page == "Relatórios":
        from reports_ui import render_reports

        _report_month = default_analysis_month(
            str(st.query_params.get("mes", "") or ""), visible_months, live_competencia,
        )
        render_reports(summaries=summaries, imports=imports, competence=_report_month)

    else:
        settings_view = st.segmented_control(
            "Área de configurações",
            ["STATUS API", "ALIMENTADORES", "MENU", "REGRAS", "DESEMPENHO"],
            default="STATUS API", required=True,
            format_func=lambda value: {
                "STATUS API": "Bases e alertas", "ALIMENTADORES": "Alimentadores",
                "MENU": "Menu", "REGRAS": "Regras", "DESEMPENHO": "Desempenho",
            }[value],
            key="fm_settings_area",
            label_visibility="collapsed",
            width="stretch",
        )

        with section_surface("settings", settings_view):
            if settings_view == "ALIMENTADORES":
                feeder = st.segmented_control(
                    "Fonte de alimentação",
                    ["KARDEX", "OPS", "AJUSTES DE ESTOQUE", "ANALÍTICO", "CHAPAS E BARRAMENTOS"],
                    default="KARDEX", required=True,
                    key="fm_feeder_type",
                    width="stretch",
                )
                with section_surface("feeders", feeder):
                    if feeder == "KARDEX":
                        from movement_analysis_ui import render_kardex_feeder
                        render_kardex_feeder(
                            current_month=live_competencia.isoformat()[:7],
                            read_closed_months=lambda: official_closing_keys(
                                db.list_inventory_imports(), db.list_manual_closing_records()
                            ),
                        )
                    elif feeder == "AJUSTES DE ESTOQUE":
                        from movement_analysis_ui import render_adjustments_feeder
                        render_adjustments_feeder()
                    elif feeder == "OPS":
                        from issue_check_ui import render_issue_check, render_ops_feeder

                        ops_view = st.radio(
                            "Área do OPS", ["Importar OPS", "Diagnóstico da conferência"],
                            horizontal=True, key="fm_ops_settings_view", label_visibility="collapsed",
                        )
                        with section_surface("ops_source", ops_view):
                            if ops_view == "Diagnóstico da conferência":
                                render_issue_check(diagnostics=True)
                            else:
                                render_ops_feeder()
                    elif feeder == "ANALÍTICO":
                        section_band(
                            "01 · ALIMENTAÇÃO", "ANALÍTICO DE ESTOQUE",
                            "Carga manual de contingência por competência. "
                            "A conexão automática segue monitorada em STATUS API.",
                        )
                        render_manual_contingency()
                    elif feeder == "CHAPAS E BARRAMENTOS":
                        section_band(
                            "02 · ALIMENTAÇÃO", "ESTOQUE E CONTAGENS FÍSICAS",
                            "Importe a posição de fechamento e as contagens do setor de "
                            "chapas, barramentos e almoxarifado.",
                        )
                        if not visible_months:
                            st.warning("Nenhuma competência disponível para alimentar.")
                        else:
                            cb_month = st.selectbox(
                                "Competência a alimentar",
                                visible_months,
                                index=len(visible_months) - 1,
                                format_func=month_label,
                                key="fm_feeder_month",
                            )
                            try:
                                cadastros_context = central_cadastros_context()
                                if cadastros_context.get("synchronized"):
                                    load_cb_page_snapshot.clear()
                                cb_sources = load_cb_page_snapshot(cb_month)
                                cb_catalog = cb_sources["catalogo"]
                                standby_catalog = [
                                    row for row in cb_catalog
                                    if bool(row.get("ativo", True))
                                    and str(row.get("status") or "").upper() != "IGNORADO"
                                ]
                                physical_mapping_lookup = {
                                    (str(row.get("fonte") or "").strip(),
                                     str(row.get("chave_origem") or "").strip()):
                                    str(row.get("codigo") or "").strip()
                                    for row in cb_sources["mapeamentos_fisicos"]
                                    if str(row.get("status") or "").upper() == "CONFIRMADO"
                                }
                                render_cb_feeders(
                                    cb_month,
                                    cb_sources["saldos"],
                                    closing_date(cb_month).strftime("%d/%m/%Y"),
                                    standby_catalog,
                                    cb_catalog,
                                    cb_sources["mapeamentos_chapas"],
                                    physical_mapping_lookup,
                                    cadastros_context,
                                    cb_sources["importacoes"],
                                    visible_months,
                                )
                            except Exception as exc:
                                st.error("Não foi possível carregar os alimentadores: " + str(exc))

            if settings_view == "STATUS API":
                if api_sources_error:
                    st.error("Não foi possível consultar o status das fontes: " + api_sources_error)
                else:
                    healthy, attention = [], []
                    for source in api_sources:
                        bucket = healthy if api_sources_summary([source])["healthy"] else attention
                        bucket.append(source)
                    if attention:
                        st.warning(f"{len(attention)} fonte(s) precisam de atenção.")
                        st.markdown(api_status_cards_html(attention), unsafe_allow_html=True)
                    elif healthy:
                        st.success(f"{len(healthy)} fontes em dia.")
                    else:
                        st.info("Nenhuma fonte disponível.")
                    if healthy:
                        with st.expander("Fontes em dia"):
                            st.markdown(api_status_cards_html(healthy), unsafe_allow_html=True)

                if st.button("Atualizar status", key="fm_refresh_api_status", icon=":material/refresh:"):
                    load_api_sources.clear()
                    st.rerun()

                with st.expander("Manutenção das fontes", icon=":material/settings:"):
                    st.caption("Reprocesse uma base quando o arquivo já estiver atualizado e o resultado precisar ser revisto.")
                    control_b, control_c = st.columns(2)
                    if control_b.button(
                        "Reprocessar Analítico",
                        use_container_width=True,
                        key="fm_reprocess_analitico",
                    ):
                        load_central_analitico.clear()
                        load_api_sources.clear()
                        result = central_analitico_context(force=True)
                        if result.get("available"):
                            st.session_state["_api_flash"] = (
                                "ANALÍTICO REPROCESSADO COM SUCESSO."
                            )
                        else:
                            st.session_state["_api_flash"] = (
                                "FALHA AO REPROCESSAR ANALÍTICO: "
                                + str(result.get("error") or "")
                            )
                        st.rerun()

                    if control_c.button(
                        "Reprocessar Cadastros",
                        use_container_width=True,
                        key="fm_reprocess_cadastros",
                    ):
                        load_central_cadastros.clear()
                        result = central_cadastros_context(force=True)
                        load_api_sources.clear()
                        if result.get("available"):
                            st.session_state["_api_flash"] = (
                                "CADASTROS REPROCESSADO COM SUCESSO."
                            )
                        else:
                            st.session_state["_api_flash"] = (
                                "FALHA AO REPROCESSAR CADASTROS: "
                                + str(result.get("error") or "")
                            )
                        st.rerun()

                    api_flash = st.session_state.pop(
                        "_api_flash",
                        None,
                    )
                    if api_flash:
                        if api_flash.startswith("FALHA"):
                            st.error(api_flash)
                        else:
                            st.success(api_flash)

                st.markdown(
                    '<div class="topic-divider"></div>',
                    unsafe_allow_html=True,
                )
            if settings_view == "MENU":
                section_band(
                    "01 · NAVEGAÇÃO",
                    "NOMES DOS BOTÕES",
                    "Altere somente o texto exibido no menu lateral. A identificação interna das páginas permanece fixa para preservar a navegação e as regras do aplicativo.",
                )

                current_menu_labels = cfg.get("menu_labels") or {}

                with st.form("fm_menu_labels_form"):
                    edited_menu_labels = {}

                    for internal_page in PAGES:
                        edited_menu_labels[internal_page] = st.text_input(
                            internal_page.upper(),
                            value=str(
                                current_menu_labels.get(
                                    internal_page,
                                    DEFAULT_CONFIG["menu_labels"].get(
                                        internal_page,
                                        internal_page,
                                    ),
                                )
                            ),
                            key=(
                                "cfg_menu_"
                                + internal_page.lower()
                                .replace(" ", "_")
                                .replace("ç", "c")
                                .replace("ã", "a")
                                .replace("á", "a")
                                .replace("é", "e")
                            ),
                        )

                    save_menu = st.form_submit_button(
                        "SALVAR NOMES DO MENU",
                        type="primary",
                        use_container_width=True,
                    )

                if save_menu:
                    normalized_menu_labels = {
                        internal_page: (
                            str(
                                edited_menu_labels.get(
                                    internal_page,
                                    "",
                                )
                            ).strip()
                            or DEFAULT_CONFIG["menu_labels"].get(
                                internal_page,
                                internal_page,
                            )
                        )
                        for internal_page in PAGES
                    }

                    new_config = {
                        **cfg,
                        "menu_labels": normalized_menu_labels,
                    }

                    try:
                        db.save_config(new_config)
                        load_app_config.clear()
                        st.session_state.app_cfg = new_config
                        st.session_state["_menu_cfg_saved"] = True
                        st.rerun()
                    except Exception as exc:
                        st.error(
                            "NÃO FOI POSSÍVEL SALVAR OS NOMES DO MENU: "
                            + str(exc)
                        )

                if st.session_state.pop(
                    "_menu_cfg_saved",
                    False,
                ):
                    st.success(
                        "NOMES DO MENU ATUALIZADOS COM SUCESSO."
                    )

                if st.button(
                    "RESTAURAR NOMES PADRÃO",
                    use_container_width=True,
                    key="fm_restore_menu_labels",
                ):
                    restored_config = {
                        **cfg,
                        "menu_labels": {
                            **DEFAULT_CONFIG["menu_labels"],
                        },
                    }
                    try:
                        db.save_config(restored_config)
                        load_app_config.clear()
                        st.session_state.app_cfg = restored_config
                        st.rerun()
                    except Exception as exc:
                        st.error(
                            "NÃO FOI POSSÍVEL RESTAURAR O MENU: "
                            + str(exc)
                        )

            if settings_view == "REGRAS":
                section_band(
                    "01 · REGRAS",
                    "VALIDAÇÃO DO ANALÍTICO",
                    "",
                )
                st.markdown(
                    """
                    - CODIGO, TP, ARMZ, SALDO EM ESTOQUE E VALOR EM ESTOQUE SÃO OBRIGATÓRIOS.
                    - SALDO OU VALOR NEGATIVO BLOQUEIA SOMENTE A GRAVAÇÃO DO FECHAMENTO.
                    - TP OU ARMZ VAZIO BLOQUEIA SOMENTE A GRAVAÇÃO DO FECHAMENTO.
                    - CÓDIGO DUPLICADO NO MESMO ARMAZÉM BLOQUEIA SOMENTE A GRAVAÇÃO DO FECHAMENTO.
                    - ANÁLISES, COMPARAÇÕES E CONFERÊNCIAS CONTINUAM DISPONÍVEIS MESMO COM INCONSISTÊNCIAS.
                    """
                )


            if settings_view == "DESEMPENHO":
                section_band(
                    "04 · DIAGNÓSTICO",
                    "TEMPO DE RESPOSTA DO APLICATIVO",
                    "Mede o processamento no servidor Streamlit. Não inclui atraso da rede ou renderização do navegador.",
                )
                previous = st.session_state.get("_fm_perf_last")
                if previous:
                    st.caption(
                        f"ÚLTIMA ABA CONCLUÍDA: {previous['pagina']} · "
                        f"{previous['timestamp']}"
                    )
                    p1, p2, p3 = st.columns(3)
                    p1.metric("CARREGAMENTO / FONTES", f"{previous['core_s']:.2f} s")
                    p2.metric("PROCESSAMENTO DA TELA", f"{previous['render_s']:.2f} s")
                    p3.metric("TOTAL NO SERVIDOR", f"{previous['total_s']:.2f} s")
                    st.caption(
                        "Na próxima abertura de uma aba, o tempo correspondente ficará "
                        "registrado aqui. A medição indica onde concentrar a próxima "
                        "otimização; não equivale ao tempo total sentido no navegador."
                    )
                else:
                    st.info("Abra uma aba do aplicativo e retorne aqui para consultar a medição.")

    st.html(f'<span class="setta-ready-marker" data-setta-aba-pronta="{PAGES.index(page)}" aria-hidden="true"></span>')


st.markdown(
    '<div class="footer">SETTA | Fechamento Mensal de Inventário</div>',
    unsafe_allow_html=True,
)

_FM_RUN_FINISHED = perf_counter()
st.session_state["_fm_perf_last"] = {
    "pagina": page,
    "core_s": round(_FM_CORE_READY - _FM_RUN_STARTED, 3),
    "render_s": round(_FM_RUN_FINISHED - _FM_CORE_READY, 3),
    "total_s": round(_FM_RUN_FINISHED - _FM_RUN_STARTED, 3),
    "timestamp": datetime.now(TZ).strftime("%d/%m/%Y %H:%M:%S"),
}

