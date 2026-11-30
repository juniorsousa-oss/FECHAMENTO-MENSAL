"""Exportação integral, sob demanda, da conferência de baixas SETTA."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import json

import pandas as pd
from openpyxl.utils import get_column_letter

import setta_excel as brand

TABLES = (
    ("RESUMO_OP", "ops"),
    ("PRODUTOS", "items"),
    ("LOTES", "lots"),
    ("RELATORIO_MES", "general"),
    ("SALDOS_ENDERECOS", "stock"),
    ("MOVIMENTOS_KARDEX", "movements"),
)


def _safe_cell(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (dict, list, tuple, set)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@"):
        # Conteúdos de planilhas externas não podem tornar-se fórmulas Excel.
        return "'" + value
    return value


def _frame(values) -> pd.DataFrame:
    if isinstance(values, pd.DataFrame):
        result = values.copy()
    else:
        result = pd.DataFrame(values or [])
    for col in result.columns:
        result[col] = result[col].map(_safe_cell)
    return result


def export_complete_report(model: dict) -> bytes:
    """Retorna Excel com TODOS os registros, independente de filtro/paginação."""
    output = BytesIO()
    meta = model.get("source_meta") or {}
    sources = [
        {"fonte": key, **value}
        for key, value in meta.items()
    ]
    sources += [
        {"fonte": "KARDEX", **entry}
        for entry in model.get("history_meta") or []
    ]
    if model.get("master_plan_meta"):
        sources.append({"fonte": "FOR001 PLANO MESTRE", **model["master_plan_meta"]})
    if model.get("catalog_meta"):
        sources.append({"fonte": "CADASTROS / TIPOS DE MATERIAL", **model["catalog_meta"]})
    coverage = model.get("coverage") or {}
    summary = pd.DataFrame([
        {"indicador": "Referência da conferência", "valor": model.get("as_of")},
        {"indicador": "Armazéns selecionados", "valor": ", ".join(model.get("warehouses") or ())},
        {"indicador": "KARDEX disponível", "valor": "SIM" if model.get("history_available") else "NÃO"},
        {"indicador": "Período inicial", "valor": coverage.get("inicio")},
        {"indicador": "Período final", "valor": coverage.get("fim")},
        {"indicador": "Movimentos após a base", "valor": model.get("movimentos_apos_base", 0)},
        {"indicador": "Linhas com saldo negativo", "valor": model.get("negative_stock_rows", 0)},
        {"indicador": "Versão da regra", "valor": model.get("version", "")},
        {"indicador": "Itens MES", "valor": len(model.get("general") or [])},
        {"indicador": "Movimentos vinculados à OP", "valor": len(model.get("movements") or [])},
    ])
    for field, value in (model.get("diagnostico_baixas") or {}).items():
        summary.loc[len(summary)] = {
            "indicador": "Diagnóstico · " + str(field),
            "valor": value,
        }
    with pd.ExcelWriter(output, engine="openpyxl") as excel:
        summary.to_excel(excel, sheet_name="PARAMETROS", index=False, startrow=brand.HEADER_ROW - 1)
        for sheet, key in TABLES:
            frame = _frame(model.get(key))
            if frame.empty and len(frame.columns) == 0:
                frame = pd.DataFrame(columns=["SEM REGISTROS"])
            frame.to_excel(excel, sheet_name=sheet, index=False, startrow=brand.HEADER_ROW - 1)
        _frame(sources).to_excel(excel, sheet_name="FONTES", index=False, startrow=brand.HEADER_ROW - 1)
        _frame([{"intervalo_inicio": start, "intervalo_fim": end}
                for start, end in coverage.get("intervalos") or []]).to_excel(
                    excel, sheet_name="COBERTURA", index=False, startrow=brand.HEADER_ROW - 1)
        for worksheet in excel.book.worksheets:
            if worksheet.max_row < brand.HEADER_ROW:
                worksheet.cell(brand.HEADER_ROW, 1, "SEM REGISTROS")
            for col in range(1, worksheet.max_column + 1):
                max_width = max(
                    (len(str(worksheet.cell(row, col).value or ""))
                     for row in range(brand.HEADER_ROW, min(201 + brand.HEADER_ROW, worksheet.max_row + 1))),
                    default=10,
                )
                worksheet.column_dimensions[get_column_letter(col)].width = min(max(max_width + 5, 16), 55)
            brand.banner(worksheet, "Conferência de baixas  /  " + worksheet.title.replace("_", " "),
                         worksheet.max_column, str(model.get("as_of") or "Fechamento Mensal"))
            brand.apply_table(worksheet, numeric_format="#,##0.######")
    return output.getvalue()
