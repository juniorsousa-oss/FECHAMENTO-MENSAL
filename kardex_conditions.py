"""Avaliação sequencial e exclusiva das condições/subgrupos do KARDEX.

Uma linha só pode receber a primeira condição verdadeira. As regras
operam somente em uma cópia da visão, sem modificar registros persistidos.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import pandas as pd

PRODUCTION = "PRODUÇÃO INTERNA"
CONSUMPTION = "CONSUMO OP"
MANAGEMENT = "ACERTO GERÊNCIAL"
CONSUMABLE = "MATERIAL DE CONSUMO"
SHEET_BAR = "ADEQUAÇÃO DE CHAPAS E BARRAS"
COST = "ADEQUAÇÃO DE CUSTO"
EPI = "CONSUMO DE EPI"
TRANSFER = "TRANSFERÊNCIA DE ARMAZÉM"
FALLBACK_STOCK = "ADEQUAÇÃO DE ESTOQUE"
STOCK_ADJUSTMENT = "AJUSTE DE ESTOQUE"
ELECTROLYTIC_COPPER_CONSUMPTION = "CONSUMO DE OP"
# Dezembro/2026 é a competência aberta quando a regra foi corrigida.
SETTA_OP_CONSUMPTION_START = "2026-12-01"
SETTA_OP_CONSUMPTION_RULE = "kardex_setta_520_550_op"
SETTA_INVENTORY_OP_RULE = "kardex_setta_999_699_op"
SETTA_INVENTORY_RULE = "kardex_setta_inventario"
INVENTORY = "INVENTÁRIO"
OTHER_ADJUSTMENTS = "DEMAIS AJUSTES"
# Produtos identificados pelo titular na coluna ADEQUAÇÃO do KARDEX de dezembro.
# Escopo TES 520 / S2 / CC600307: não reclassificar compras, inventário ou TES 550.
SETTA_DEC_520_CONSUMABLE_CODES = frozenset((
    '00000402', '00020091', '00060034', '00060101', '00060105',
    '00060122', '00060662', '00060664', '00060671', '00100023',
    '00100782', '03000113', '03000239', '03000288', '04010030',
    '04010043', '04010066', '04010078', '04010104', '04010106',
    '04010194', '04010331', '04010653', '04010727', '04010733',
    '04010735', '04010740', '04010756', '04010761', '04010789',
    '04010823', '04010870', '04011045', '04020014', '06050210',
))

PRODUCTION_RETURN = "RETORNO DE PRODUÇÃO"

# Identificadores estáveis. A lista persistida define a ordem e pode ser
# reorganizada em Cadastros. Deletar uma regra remove sua aplicação.
TEMPLATES = [
    {"id": "kardex_cond_11_epi_ep", "regra": "consumo_epi_ep", "nome": EPI,
     "criterio": "Toda baixa TES 520 no armazém EP, independentemente do CC ou OP"},
    {"id": "kardex_cond_12_transferencia", "regra": "transferencia_armazem", "nome": TRANSFER,
     "criterio": "TES 547 — transferência de armazém"},
    {"id": "kardex_cond_01_producao_interna", "regra": "producao_interna", "nome": PRODUCTION,
     "criterio": "TES 020/040 + tipo PA ou PI"},
    {"id": "kardex_cond_02_consumo_op", "regra": "consumo_op", "nome": CONSUMPTION,
     "criterio": "Saída com OP na AE OU baixa TES 520 de chapa/barra com CC 600307"},
    {"id": "kardex_cond_07_consumo_epi", "regra": "consumo_epi", "nome": EPI,
     "criterio": "TES 520/540 + centro de custo 601401 identificado no campo AE (CC601401)"},
    {"id": "kardex_cond_08_tc_tp_consumo", "regra": "tc_tp_consumo", "nome": CONSUMABLE,
     "criterio": "TES 520 + identificação explícita de MATERIAL USADO TC/TP (tipo considerado II para análise)"},
    {"id": "kardex_cond_03_acerto_gerencial", "regra": "acerto_gerencial", "nome": MANAGEMENT,
     "criterio": "TES 520/550 + CC informado diferente de 600307"},
    {"id": "kardex_cond_04_material_consumo", "regra": "material_consumo", "nome": CONSUMABLE,
     "criterio": "TES 520/550 + tipo II"},
    {"id": "kardex_cond_05_chapas_barras", "regra": "chapas_barras", "nome": SHEET_BAR,
     "criterio": "TES 020/030/040/540/550 + CC 600307 + material de chapa/barra (520 vai para CONSUMO OP)"},
    {"id": "kardex_cond_06_adequacao_custo", "regra": "adequacao_custo", "nome": COST,
     "criterio": "TES 030/540 (quando não houver condição anterior)"},
    {"id": "kardex_cond_14_ajuste_520_sem_op", "regra": "ajuste_520_sem_op",
     "nome": "AJUSTE DE ESTOQUE — TES 520 SEM OP", "subgrupo": STOCK_ADJUSTMENT,
     "criterio": "TES 520 sem OP, somente se nenhuma condição específica ativa se aplicar"},
    {"id": "kardex_cond_09_ajuste_estoque", "regra": "ajuste_estoque", "nome": STOCK_ADJUSTMENT,
     "criterio": "TES 020/520, grupo FLUXO DE ESTOQUE e sem condição anterior"},
    {"id": "kardex_cond_10_retorno_producao", "regra": "retorno_producao", "nome": PRODUCTION_RETURN,
     "criterio": "TES 040, grupo FLUXO DE ESTOQUE e sem condição anterior"},
]

# Regras da planilha de novembro. Não integram a fila padrão legada.
SETTA_TEMPLATES = [
    {"id": f"kardex_setta_{rule}", "regra": "setta_" + rule, "nome": name, "criterio": criterion}
    for rule, name, criterion in [
        ("520_barra_cobre", "520 · Barra de cobre eletrolítico",
         "Saída TES 520 de BARRA DE COBRE ELETROLÍTICO → CONSUMO DE OP, mesmo sem OP na AE (consumo indireto nas OPs)"),
        ("520_ii", "520 · Tipo II", "TES 520 + tipo II → MATERIAL DE CONSUMO"),
        ("520_ep", "520 · Tipo EP", "TES 520 + tipo EP → MATERIAL DE CONSUMO"),
        ("550_ii", "550 · Tipo II", "TES 550 + tipo II → CONSUMO"),
        ("550_ep", "550 · Tipo EP", "TES 550 + tipo EP → CONSUMO"),
        ("lista_consumo", "520/550 · Produtos de consumo",
         "Código marcado SIM na lista: TES 520 → MATERIAL DE CONSUMO; TES 550 → CONSUMO"),
        ("020_tc_tp", "020 · Transformador TC/TP", "TES 020 + produto TC/TP → PRODUÇÃO INTERNA"),
        ("040_tc_tp", "040 · Transformador TC/TP", "TES 040 + produto TC/TP → PRODUÇÃO INTERNA"),
        ("550_tc_tp", "550 · Transformador TC/TP de produção",
         "TES 550 + produto TC/TP do tipo PI → PRODUÇÃO INTERNA"),
    ]
]
TEMPLATE_BY_ID = {item["id"]: item for item in TEMPLATES + SETTA_TEMPLATES}
TEMPLATE_BY_RULE = {item["regra"]: item for item in TEMPLATES + SETTA_TEMPLATES}


@lru_cache(maxsize=1)
def sheet_bar_codes() -> frozenset[str]:
    source = Path(__file__).parent / "config" / "kardex_chapas_barras_codigos.json"
    payload = json.loads(source.read_text("utf-8"))
    return frozenset(payload["codigos"])


def _normalize_text(value) -> str:
    raw = unicodedata.normalize("NFKD", str(value or "").upper())
    return re.sub(r"[^A-Z0-9]+", " ", "".join(ch for ch in raw if not unicodedata.combining(ch))).strip()


def _tc_tp_designation(frame: pd.DataFrame) -> pd.Series:
    """Somente indicação explícita de 'MATERIAL USADO TC TP'; não inferir de 'TC' ou 'TP' soltos.

    Pode estar no grupo/categoria ou na descrição original do material.
    """
    expressions = []
    for key in ("grupo", "descricao"):
        if key not in frame.columns:
            continue
        text = frame[key].fillna("").astype(str).map(_normalize_text)
        expressions.append(text.str.contains(r"\bMATERIAL(?:\s+USADO)?\s+TC\s+TP\b", regex=True))
    if not expressions:
        return pd.Series(False, index=frame.index)
    result = expressions[0]
    for expression in expressions[1:]:
        result = result | expression
    return result


def classify(frame: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Visão gerencial única para tela e Excel sem alterar movimentos históricos."""
    from kardex_group_config import planilha_mask
    from kardex_adjustments import apply_confirmed

    active = planilha_mask(frame, config)
    if not active.any():
        return _classify_legacy(frame, config)
    out = frame.copy()
    idx = out.index
    # Posições únicas para manter a ordem inclusive com índices repetidos.
    out.index = pd.RangeIndex(len(out))
    selected = active.to_numpy(dtype=bool)
    revised = _classify_setta(out.loc[selected], config)
    revised = apply_confirmed(revised, config.get("_ajustes_confirmados"), reclassify=False)
    if not active.all():
        legacy = _classify_legacy(out.loc[~selected], config)
        revised = pd.concat([legacy, revised]).sort_index()
    revised.index = idx
    return revised


def _classify_setta(frame: pd.DataFrame, config: dict) -> pd.DataFrame:
    from kardex_group_config import group_series

    out = frame.copy()
    profile = config["planilha_setta"]
    tes = out["tes"].astype(str).str.zfill(3)
    kind = out["tipo"].fillna("").astype(str).str.strip().str.upper()
    description = out["descricao"].fillna("").astype(str).map(_normalize_text)
    tc_tp = description.str.match(r"^(?:TC|TP)(?: |$)")
    zero = pd.Series(0, index=out.index)
    outgoing = (
        pd.to_numeric(out.get("qtd_saida", zero), errors="coerce").fillna(0).gt(0)
        | pd.to_numeric(out.get("valor_saida", zero), errors="coerce").fillna(0).gt(0)
    )
    copper_bar = description.str.match(r"^BARRA DE COBRE ELETROLITICO(?: |$)")
    out["grupo_usuario"] = group_series(out, config)
    default = out["grupo_usuario"].where(out["grupo_usuario"].ne("FLUXO DE ESTOQUE"), FALLBACK_STOCK)
    out["subgrupo_usuario"] = tes.map(profile["subgrupos_tes"]).fillna(default)
    out["condicao_id"] = ""
    out["condicao_ordem"] = pd.Series(pd.NA, index=out.index, dtype="Int64")
    out["tipo_analise"] = kind
    short_consumption = "CONSUMO"
    by_tes = tes.map({"520": CONSUMABLE, "550": short_consumption})
    listed = out["codigo"].fillna("").astype(str).str.strip().str.zfill(8).isin(profile["codigos_consumo"])
    current_rules = out["data"].astype("string").str[:10].ge(SETTA_OP_CONSUMPTION_START).fillna(False)
    matches = {
        # A exceção histórica é preservada; a condição de dezembro é prioritária.
        "setta_520_barra_cobre": (tes.eq("520") & outgoing & copper_bar & ~current_rules, ELECTROLYTIC_COPPER_CONSUMPTION),
        "setta_520_ii": (tes.eq("520") & kind.eq("II"), CONSUMABLE),
        "setta_520_ep": (tes.eq("520") & kind.eq("EP"), CONSUMABLE),
        "setta_550_ii": (tes.eq("550") & kind.eq("II"), short_consumption),
        "setta_550_ep": (tes.eq("550") & kind.eq("EP"), short_consumption),
        "setta_lista_consumo": (by_tes.notna() & listed, by_tes),
        "setta_020_tc_tp": (tes.eq("020") & tc_tp, PRODUCTION),
        "setta_040_tc_tp": (tes.eq("040") & tc_tp, PRODUCTION),
        "setta_550_tc_tp": (tes.eq("550") & tc_tp & kind.eq("PI"), PRODUCTION),
    }
    # Uma saída vinculada a OP é consumo da ordem, antes de tipo, lista
    # ou subgrupo-base. Manter o fechamento de novembro sem reclassificação.
    # OP é extraída do campo AE pelo modelo, nunca presumida por CC/código.
    op = out.get("op_identificada", pd.Series("", index=out.index))
    op = op.fillna("").astype(str).str.strip().str.fullmatch(r"OP\d+", case=False)
    op_outgoing = (
        pd.to_numeric(out.get("qtd_saida", zero), errors="coerce").fillna(0).ne(0)
        | pd.to_numeric(out.get("valor_saida", zero), errors="coerce").fillna(0).ne(0)
    )
    op_consumption = current_rules & tes.isin(["520", "550"]) & op & op_outgoing
    inventory_op = current_rules & tes.isin(["999", "699"]) & op & op_outgoing
    inventory = current_rules & tes.isin(["499", "999", "699"]) & ~inventory_op
    # Exceção validada: barras eletrolíticas baixadas no CC são usadas nas OPs,
    # sem inventar preenchimento de AE nem número de OP.
    copper_op = current_rules & tes.eq("520") & outgoing & copper_bar & ~op_consumption
    warehouse = out["armazem"].fillna("").astype(str).str.strip().str.upper()
    cc = out.get("cc_identificado", pd.Series("", index=out.index))
    cc = cc.fillna("").astype(str).str.strip().str.lstrip("0")
    code = out["codigo"].fillna("").astype(str).str.strip().str.zfill(8)
    # Adequações de dezembro: as condições são restritas à natureza do movimento,
    # sem transformar as aquisições ou o inventário dos mesmos produtos.
    marked_consumption = (current_rules & warehouse.eq("S2") & cc.eq("600307")
                          & tes.eq("520") & code.isin(SETTA_DEC_520_CONSUMABLE_CODES)
                          & ~op & op_outgoing)
    return_consumption = (current_rules & warehouse.eq("S2") & tes.eq("020")
                          & kind.eq("II") & cc.eq("600307"))
    production_040 = (current_rules & warehouse.eq("S2") & tes.eq("040")
                      & kind.isin(["PA", "PI"]))
    epi_564 = (current_rules & warehouse.eq("EP") & tes.eq("564") & kind.eq("EP"))
    for mask, label, rule_id in (
        (op_consumption, ELECTROLYTIC_COPPER_CONSUMPTION, SETTA_OP_CONSUMPTION_RULE),
        (inventory_op, ELECTROLYTIC_COPPER_CONSUMPTION, SETTA_INVENTORY_OP_RULE),
        (inventory, INVENTORY, SETTA_INVENTORY_RULE),
        (copper_op, ELECTROLYTIC_COPPER_CONSUMPTION, "kardex_setta_520_barra_cobre"),
        (marked_consumption & ~copper_op, CONSUMABLE, "kardex_setta_520_consumo_dez"),
        (return_consumption, CONSUMABLE, "kardex_setta_020_ii_dez"),
        (production_040, PRODUCTION, "kardex_setta_040_pa_pi_dez"),
        (epi_564, EPI, "kardex_setta_564_epi_dez"),
    ):
        out.loc[mask, "subgrupo_usuario"] = label
        out.loc[mask, "condicao_id"] = rule_id
        out.loc[mask, "condicao_ordem"] = 0
    pending = ~(op_consumption | inventory_op | inventory | copper_op | marked_consumption
                | return_consumption | production_040 | epi_564)
    active_rules = [item for item in config.get("condicoes", []) if item.get("regra") in matches]
    for priority, item in enumerate(active_rules, 1):
        mask, target = matches[item["regra"]]
        mask = mask & pending
        out.loc[mask, "subgrupo_usuario"] = target.loc[mask] if isinstance(target, pd.Series) else target
        out.loc[mask, "condicao_id"] = item["id"]
        out.loc[mask, "condicao_ordem"] = priority
        pending &= ~mask
    # AJUSTE DE ESTOQUE é exclusivo do S2. Não excluir movimentos dos demais
    # armazéns nem alterar entradas/saídas: apenas separar seu subgrupo.
    other_adjustments = (current_rules & warehouse.ne("") & warehouse.ne("S2")
                         & out["subgrupo_usuario"].eq(STOCK_ADJUSTMENT))
    out.loc[other_adjustments, "subgrupo_usuario"] = OTHER_ADJUSTMENTS
    out.loc[other_adjustments, "condicao_id"] = "kardex_setta_demais_ajustes"
    out.loc[other_adjustments, "condicao_ordem"] = 0
    return out


def _classify_legacy(frame: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Aplica a fila aos lançamentos, assegurando exclusão entre subgrupos."""
    import kardex_group_config as groups

    out = frame.copy()
    if out.empty:
        out["grupo_usuario"] = pd.Series(dtype="object")
        out["subgrupo_usuario"] = pd.Series(dtype="object")
        out["condicao_id"] = pd.Series(dtype="object")
        out["condicao_ordem"] = pd.Series(dtype="Int64")
        out["tipo_analise"] = pd.Series(dtype="object")
        return out
    group = groups.group_series(out, config)
    out["grupo_usuario"] = group
    out["subgrupo_usuario"] = group.where(group.ne("FLUXO DE ESTOQUE"), FALLBACK_STOCK)
    out["condicao_id"] = ""
    out["condicao_ordem"] = pd.Series(pd.NA, index=out.index, dtype="Int64")

    tes = out["tes"].astype(str)
    kind = out["tipo"].fillna("").astype(str).str.strip().str.upper()
    tc_tp = tes.eq("520") & _tc_tp_designation(out)
    # Tipo para análise, mantendo a classificação original do KARDEX íntegra.
    out["tipo_analise"] = kind.where(~tc_tp, "II")
    cc = out["cc_identificado"].fillna("").astype(str).str.strip()
    cc = cc.str.lstrip("0").replace("", "0")
    cc_provided = out["cc_identificado"].fillna("").astype(str).str.strip().ne("")
    op = out["op_identificada"].fillna("").astype(str).str.strip().ne("")
    warehouse = out["armazem"].fillna("").astype(str).str.strip().str.upper()
    # Uma saída só é considerada existente quando quantidade OU valor sai.
    outgoing = (
        pd.to_numeric(out["qtd_saida"], errors="coerce").fillna(0).ne(0)
        | pd.to_numeric(out["valor_saida"], errors="coerce").fillna(0).ne(0)
    )
    sheets_520 = tes.eq("520") & cc_provided & cc.eq("600307") & out["codigo"].isin(sheet_bar_codes())
    # Ajuste 520 sem OP é residual; regras específicas ativas prevalecem.
    ajuste_520_sem_op = tes.eq("520") & ~op
    matches = {
        "ajuste_520_sem_op": ajuste_520_sem_op,
        "consumo_epi_ep": tes.eq("520") & warehouse.eq("EP") & outgoing,
        "transferencia_armazem": tes.eq("547"),
        "producao_interna": tes.isin(["020", "040"]) & kind.isin(["PA", "PI"]),
        "consumo_op": outgoing & (op | sheets_520),
        "consumo_epi": tes.isin(["520", "540"]) & cc_provided & cc.eq("601401"),
        "tc_tp_consumo": tc_tp,
        "acerto_gerencial": tes.isin(["520", "550"]) & cc_provided & cc.ne("600307"),
        "material_consumo": tes.isin(["520", "550"]) & kind.eq("II"),
        "chapas_barras": tes.isin(["020", "030", "040", "540", "550"])
        & cc_provided & cc.eq("600307") & out["codigo"].isin(sheet_bar_codes()),
        "adequacao_custo": tes.isin(["030", "540"]),
        "ajuste_estoque": tes.isin(["020", "520"]) & group.eq("FLUXO DE ESTOQUE"),
        "retorno_producao": tes.eq("040") & group.eq("FLUXO DE ESTOQUE"),
    }

    # A regra residual nunca sobrepõe condições específicas ativas,
    # ainda que o usuário a mova para o topo da fila de prioridade.
    specific_rule_names = {
        "consumo_epi_ep", "transferencia_armazem", "producao_interna",
        "consumo_op", "consumo_epi", "tc_tp_consumo", "acerto_gerencial",
        "material_consumo", "chapas_barras", "adequacao_custo",
    }
    active_specific_rules = {
        entry.get("regra") for entry in config.get("condicoes", [])
        if isinstance(entry, dict) and entry.get("regra") in specific_rule_names
    }
    specific_matches = pd.Series(False, index=out.index)
    for specific_rule in active_specific_rules:
        specific_matches |= matches[specific_rule]
    matches["ajuste_520_sem_op"] &= ~specific_matches

    pending = pd.Series(True, index=out.index)
    for priority, item in enumerate(config.get("condicoes", []), 1):
        rule = TEMPLATE_BY_RULE.get(item.get("regra", ""))
        if rule is None or rule["regra"] not in matches:
            continue  # Condições sem critério programado não classificam.
        mask = matches[rule["regra"]] & pending
        if not mask.any():
            continue
        out.loc[mask, "subgrupo_usuario"] = rule.get("subgrupo", rule["nome"])
        out.loc[mask, "condicao_id"] = item["id"]
        out.loc[mask, "condicao_ordem"] = priority
        pending &= ~mask
    import kardex_adjustments as adjustment_registry
    return adjustment_registry.apply_confirmed(
        out, config.get("_ajustes_confirmados")
    )
