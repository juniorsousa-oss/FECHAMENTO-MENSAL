"""Configuração gerencial KARDEX separada dos lançamentos históricos.

Grupos usam associação exclusiva de TES. Condições executáveis classificam
subgrupos em fila, sem modificar registros nem valores físicos.
"""
from __future__ import annotations

import copy
import re
import uuid
from datetime import date

import requests

import inventory_db as db

CONFIG_KEY = "fm_kardex_grupos_v1"
UNASSIGNED = "SEM GRUPO"

def empty() -> dict:
    from kardex_conditions import TEMPLATES
    return {"versao": 7, "grupos": [], "condicoes": [
        {"id": item["id"], "nome": item["nome"], "regra": item["regra"]}
        for item in TEMPLATES
    ]}


def _migrate_conditions(data: dict) -> dict:
    """Migra condições uma vez, preservando grupos e exclusões anteriores.

    Até V4: migrações históricas. V5 -> V6: revoga a lista especial de
    consumo TES 520 sem OP e introduz o ajuste de estoque prioritário.
    V6 não recria condições excluídas. V7 reposiciona o ajuste residual.
    """
    from kardex_conditions import TEMPLATES
    version = int(data.get("versao") or 1)
    if version >= 7:
        return data
    upgraded = copy.deepcopy(data)
    if version < 4:
        if version < 2:
            legacy = list(upgraded.get("condicoes") or [])
            known_names = {t["nome"].casefold() for t in TEMPLATES}
            original = [
                t for t in TEMPLATES
                if t["regra"] in (
                    "producao_interna", "consumo_op", "acerto_gerencial",
                    "material_consumo", "chapas_barras", "adequacao_custo"
                )
            ]
            upgraded["condicoes"] = [
                {"id": t["id"], "nome": t["nome"], "regra": t["regra"]}
                for t in original
            ] + [
                item for item in legacy
                if isinstance(item, dict)
                and str(item.get("nome") or "").casefold() not in known_names
            ]
        if version < 3:
            current = upgraded.get("condicoes") or []
            present = {x.get("id") for x in current if isinstance(x, dict)}
            additions = {t["regra"]: t for t in TEMPLATES if t["id"] not in present}
            for name, anchor in (
                ("consumo_epi", "consumo_op"),
                ("tc_tp_consumo", "consumo_epi"),
            ):
                template = additions.get(name)
                if not template:
                    continue
                anchor_index = next(
                    (i for i, x in enumerate(current) if x.get("regra") == anchor),
                    None
                )
                insert_at = anchor_index + 1 if anchor_index is not None else 0
                current.insert(insert_at, {
                    "id": template["id"], "nome": template["nome"], "regra": template["regra"]
                })
            for name in ("ajuste_estoque", "retorno_producao"):
                template = additions.get(name)
                if template:
                    current.append({
                        "id": template["id"], "nome": template["nome"], "regra": template["regra"]
                    })
            upgraded["condicoes"] = current
        current = list(upgraded.get("condicoes") or [])
        present = {item.get("id") for item in current if isinstance(item, dict)}
        new_priority = [
            template for template in TEMPLATES
            if template["regra"] in ("consumo_epi_ep", "transferencia_armazem")
            and template["id"] not in present
        ]
        # Não alterar a ordem que o usuário definiu para as regras preexistentes.
        upgraded["condicoes"] = [
            {"id": item["id"], "nome": item["nome"], "regra": item["regra"]}
            for item in new_priority
        ] + current

    # Ao migrar versões anteriores à V6, a regra antiga de consumo
    # para 54 materiais 520 sem OP deve ser DESATIVADA, mesmo que
    # estivesse ativa em V5. As demais condições e grupos são preservados.
    current = [
        item for item in (upgraded.get("condicoes") or [])
        if item.get("regra") != "consumo_lista_520_sem_op"
    ]
    template = next(t for t in TEMPLATES if t["regra"] == "ajuste_520_sem_op")
    if version < 6 and not any(item.get("regra") == "ajuste_520_sem_op" for item in current):
        current.insert(0, {
            "id": template["id"], "nome": template["nome"], "regra": template["regra"]
        })
    # Preservar a ordem das regras específicas e as exclusões do usuário.
    idx = next((idx for idx, entry in enumerate(current)
                if entry.get("regra") == "ajuste_520_sem_op"), None)
    if idx is not None:
        entry = current.pop(idx)
        pos = next((idx for idx, other in enumerate(current)
                    if other.get("regra") in ("ajuste_estoque", "retorno_producao")),
                   len(current))
        current.insert(pos, entry)
    upgraded["condicoes"] = current
    upgraded["versao"] = 7
    return upgraded

def normalize_tes(value: object) -> str:
    code = str(value or "").strip()
    return code.zfill(3) if re.fullmatch(r"\d{1,3}", code) else ""

def validated(data: dict, known_tes: set[str] | None = None) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Configuração de grupos inválida.")
    output = _migrate_conditions(copy.deepcopy(data))
    output.setdefault("grupos", [])
    output.setdefault("condicoes", [])
    output["versao"] = 7
    if not isinstance(output["grupos"], list) or not isinstance(output["condicoes"], list):
        raise ValueError("Estrutura inválida de grupos ou condições.")
    names, owners, ids = set(), {}, set()
    for group in output["grupos"]:
        if not isinstance(group, dict):
            raise ValueError("Grupo inválido.")
        ident = str(group.get("id") or "")
        name = str(group.get("nome") or "").strip()
        if not ident or ident in ids or not 1 <= len(name) <= 80 or name.upper() == UNASSIGNED:
            raise ValueError("Identificador ou nome de grupo inválido.")
        if name.casefold() in names:
            raise ValueError("Já existe um grupo com esse nome.")
        ids.add(ident); names.add(name.casefold()); group["nome"] = name
        codes = group.get("tes", [])
        if not isinstance(codes, list):
            raise ValueError("As TES do grupo precisam ser uma lista.")
        unique_codes = []
        for raw in codes:
            code = normalize_tes(raw)
            if not code or (known_tes is not None and code not in known_tes):
                raise ValueError(f"TES inválida ou não cadastrada: {raw}")
            if code in owners and owners[code] != ident:
                raise ValueError(f"TES {code} está vinculada a mais de um grupo.")
            owners[code] = ident
            if code not in unique_codes:
                unique_codes.append(code)
        group["tes"] = unique_codes
    from kardex_conditions import TEMPLATE_BY_ID, TEMPLATE_BY_RULE
    condition_names = {}
    rule_names = set()
    for condition in output["condicoes"]:
        if not isinstance(condition, dict):
            raise ValueError("Condição inválida.")
        ident = str(condition.get("id") or "")
        title = str(condition.get("nome") or "").strip()
        if not ident or ident in ids or not 1 <= len(title) <= 120:
            raise ValueError("Identificador ou nome da condição inválido.")
        rule_id = str(condition.get("regra") or "")
        existing = condition_names.get(title.casefold())
        # MATERIAL DE CONSUMO possui duas verificações sequenciais, com
        # identificadores distintos, mas o mesmo subgrupo de destino.
        permitted_pairs = (
            {"tc_tp_consumo", "material_consumo"},
            {"consumo_epi_ep", "consumo_epi"},
        )
        if existing is not None and {existing, rule_id} not in permitted_pairs:
            raise ValueError("Já existe uma condição com esse nome.")
        if rule_id:
            template = TEMPLATE_BY_RULE.get(rule_id)
            if template is None or template["id"] != ident or template["nome"] != title:
                raise ValueError("Condição automática com regra ou identificador inválido.")
            if rule_id in rule_names:
                raise ValueError("Regra executável cadastrada mais de uma vez.")
            rule_names.add(rule_id)
        ids.add(ident); condition_names[title.casefold()] = rule_id or ident; condition["nome"] = title
    result = {"versao": 7, "grupos": output["grupos"], "condicoes": output["condicoes"]}
    profile = output.get("planilha_setta")
    if profile is not None:
        if not isinstance(profile, dict):
            raise ValueError("Configuração das regras da planilha inválida.")
        start = str(profile.get("inicio") or "")
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-01", start):
            raise ValueError("As regras da planilha devem começar no primeiro dia da competência.")
        date.fromisoformat(start)
        labels = profile.get("subgrupos_tes")
        if not isinstance(labels, dict) or any(
            not normalize_tes(code) or code != normalize_tes(code) or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
            for code, name in labels.items()
        ):
            raise ValueError("Subgrupos-base por TES inválidos.")
        codes = profile.get("codigos_consumo")
        if not isinstance(codes, list) or len(codes) > 10000 or any(
            not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code) for code in codes
        ):
            raise ValueError("Lista de códigos de consumo inválida.")
        additions = profile.get("tes_incluidas", [])
        if not isinstance(additions, list) or any(
            not isinstance(code, str) or not normalize_tes(code) or code != normalize_tes(code)
            for code in additions
        ):
            raise ValueError("TES incluídas pela planilha inválidas.")
        result["planilha_setta"] = {
            "inicio": start,
            "subgrupos_tes": {code: name.strip() for code, name in labels.items()},
            "codigos_consumo": sorted(set(codes)),
            "tes_incluidas": sorted(set(additions)),
        }
    return result

def create_group(data: dict, name: str, *, known_tes: set[str]) -> dict:
    updated = validated(data, known_tes)
    updated["grupos"].append({"id":uuid.uuid4().hex, "nome":name, "tes":[]})
    return validated(updated, known_tes)

def assign_group(data: dict, ident: str, codes: list[str], *, known_tes: set[str], name: str | None = None) -> dict:
    updated = validated(data, known_tes)
    found = next((g for g in updated["grupos"] if g["id"] == ident), None)
    if found is None:
        raise ValueError("Grupo não encontrado.")
    found["tes"] = codes
    if name is not None:
        found["nome"] = name
    return validated(updated, known_tes)

def delete_group(data: dict, ident: str, *, known_tes: set[str]) -> dict:
    updated = validated(data, known_tes)
    if not any(g["id"] == ident for g in updated["grupos"]):
        raise ValueError("Grupo não encontrado.")
    updated["grupos"] = [g for g in updated["grupos"] if g["id"] != ident]
    return validated(updated, known_tes)

def create_condition(data: dict, name: str, *, known_tes: set[str]) -> dict:
    updated = validated(data, known_tes)
    updated["condicoes"].append({"id": uuid.uuid4().hex, "nome": name})
    return validated(updated, known_tes)

def add_predefined_condition(data: dict, template_id: str, *, known_tes: set[str]) -> dict:
    """Reativa uma regra anteriormente excluída; mantém a prioridade da fila atual."""
    from kardex_conditions import TEMPLATE_BY_ID
    cfg = validated(data, known_tes)
    template = TEMPLATE_BY_ID.get(template_id)
    if template is None:
        raise ValueError("Regra predefinida desconhecida.")
    if any(item["id"] == template_id for item in cfg["condicoes"]):
        raise ValueError("Condição já cadastrada.")
    cfg["condicoes"].append({
        "id": template_id, "nome": template["nome"], "regra": template["regra"]
    })
    return validated(cfg, known_tes)


def move_condition(data: dict, ident: str, direction: int, *, known_tes: set[str]) -> dict:
    cfg = validated(data, known_tes)
    if direction not in (-1, 1):
        raise ValueError("Direção da prioridade inválida.")
    positions = [i for i, condition in enumerate(cfg["condicoes"])
                 if condition["id"] == ident]
    if not positions:
        raise ValueError("Condição não encontrada.")
    current = positions[0]
    destination = current + direction
    if 0 <= destination < len(cfg["condicoes"]):
        cfg["condicoes"][current], cfg["condicoes"][destination] = (
            cfg["condicoes"][destination], cfg["condicoes"][current]
        )
    return validated(cfg, known_tes)


def delete_condition(data: dict, ident: str, *, known_tes: set[str]) -> dict:
    updated = validated(data, known_tes)
    if not any(c["id"] == ident for c in updated["condicoes"]):
        raise ValueError("Condição não encontrada.")
    updated["condicoes"] = [c for c in updated["condicoes"] if c["id"] != ident]
    return validated(updated, known_tes)

def group_owner(data: dict) -> dict[str, str]:
    return {code: group["nome"] for group in data["grupos"] for code in group["tes"]}

def planilha_mask(frame, data: dict):
    import pandas as pd
    profile = data.get("planilha_setta")
    if not profile or "data" not in frame:
        return pd.Series(False, index=frame.index)
    return frame["data"].astype("string").str[:10].ge(profile["inicio"]).fillna(False)


def group_series(frame, data: dict):
    tes = frame["tes"].astype(str).str.zfill(3)
    group = tes.map(group_owner(data)).fillna(UNASSIGNED)
    profile = data.get("planilha_setta")
    if profile:
        group = group.mask(~planilha_mask(frame, data) & tes.isin(profile["tes_incluidas"]), UNASSIGNED)
        if "data" in frame:
            from kardex_conditions import SETTA_OP_CONSUMPTION_START
            current = (planilha_mask(frame, data)
                       & frame["data"].astype("string").str[:10].ge(SETTA_OP_CONSUMPTION_START).fillna(False))
            # INVENTÁRIO pertence ao fluxo de estoque, não a VENDAS (TES 699).
            group = group.mask(current & tes.isin(["499", "699", "999"]), "FLUXO DE ESTOQUE")
            if {"armazem", "tipo"}.issubset(frame.columns):
                warehouse = frame["armazem"].fillna("").astype(str).str.strip().str.upper()
                kind = frame["tipo"].fillna("").astype(str).str.strip().str.upper()
                group = group.mask(current & tes.eq("564") & warehouse.eq("EP") & kind.eq("EP"),
                                   "FLUXO DE ESTOQUE")
    return group


def summarize(frame, data: dict):
    """Uma movimentação por grupo; SEM GRUPO recebe todas as TES não vinculadas."""
    import movements as mv
    work = frame.copy()
    work["grupo_usuario"] = group_series(work, data)
    summary = mv.summarize(work, ["grupo_usuario"])
    summary["tes_distintas"] = work.groupby("grupo_usuario")["tes"].nunique().reindex(summary["grupo_usuario"]).to_numpy()
    return summary

def load() -> dict:
    response = requests.get(
        f"{db.supabase_url()}/rest/v1/fm_configuracoes",
        headers=db._headers(),
        params={"select":"valor", "chave":f"eq.{CONFIG_KEY}", "limit":"1"},
        timeout=20,
    )
    db._raise(response)
    records = response.json() or []
    payload = records[0]["valor"] if records else empty()
    data = validated(payload)
    # O registro físico possui persistência própria e não é alterado pela TES.
    import kardex_adjustments as adjustment_registry
    data["_ajustes_confirmados"] = adjustment_registry.load_registry()
    if records and int(payload.get("versao") or 1) < 7:
        # Migração persistente V7; respeita regras excluídas.
        db.rpc("fm_salvar_configuracao", {"p_chave": CONFIG_KEY, "p_valor": data}, timeout=45)
    return data

def save(data: dict, *, known_tes: set[str]) -> dict:
    payload = validated(data, known_tes)
    db.rpc("fm_salvar_configuracao", {"p_chave":CONFIG_KEY, "p_valor":payload}, timeout=45)
    # Confirma leitura persistida antes de anunciar sucesso.
    persisted = load()
    if validated(persisted, known_tes) != payload:
        raise RuntimeError("Configuração não confirmada após gravação.")
    return persisted
