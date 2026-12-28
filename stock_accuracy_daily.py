"""Prévia diária da acurácia S2. Não grava indicadores ou confirmações."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import central_fechamento_data as central
import kardex_adjustments as adjustments
import kardex_conditions as conditions
import movement_store
import movements as mv
from report_parser import _parse_rows, parse_inventory_report

TZ = ZoneInfo("America/Sao_Paulo")


class PreviewUnavailable(ValueError):
    """Pré-requisito da prévia ainda não atendido."""


def _local_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone(TZ)
    except (AttributeError, ValueError):
        pass
    raise PreviewUnavailable("A fonte não informou um horário de recebimento verificável.")


def checked_receipts(raw, normalized, consumed, today: date) -> dict:
    receipts = {}
    for key, label in (("analitico", "Analítico"), ("kardex_s2", "Kardex S2")):
        source, norm, sync = raw.get(key, {}), normalized.get(key, {}), consumed.get(key, {})
        version = source.get("version")
        if (not source.get("available") or source.get("status") != "ATUALIZADO" or not version
                or not norm.get("available") or norm.get("stale") or norm.get("status") != "ATUALIZADO"
                or norm.get("source_version") != version):
            raise PreviewUnavailable(f"{label}: aguarde a normalização da versão mais recente na Central.")
        received = _local_timestamp(source.get("last_received_at"))
        if received.date() != today:
            raise PreviewUnavailable(f"{label}: ainda sem recebimento válido de {today:%d/%m}.")
        token = central.source_token(source)
        status = sync.get("status")
        # ATENÇÃO is deliberately allowed only for an applied Analítico. The
        # downloaded version must prove that no warning affects S2 balances.
        allowed = ("ATUALIZADO", "ATENÇÃO") if key == "analitico" else ("ATUALIZADO",)
        if status not in allowed or sync.get("version_token") != token:
            raise PreviewUnavailable(f"{label}: versão {version} ainda não aplicada no Fechamento.")
        receipts[key] = {"token": token, "version": version, "received": received,
                         "normalized_sha256": norm.get("content_sha256"), "sync_status": status,
                         "sync_rows": sync.get("rows_count"), "sync_warning": sync.get("error_message")}
    return receipts


def _check_analitico_warning(frame: pd.DataFrame, receipt: dict):
    if receipt.get("sync_status") != "ATENÇÃO":
        return
    try:
        parsed = parse_inventory_report(frame, "ANALITICO NORMALIZADO")
        errors = parsed["errors"]
    except (ValueError, KeyError, TypeError):
        raise PreviewUnavailable("O Analítico aplicado tem falha de estrutura ou conteúdo.") from None
    # Reconcile the entire file with the applied receipt first; never ignore
    # unknown rows or a changed file just because this indicator is S2-only.
    # E2, EP and 20 are the other explicit warehouse codes in this workflow.
    known_outside_s2 = {"E2", "EP", "20"}
    relevant = [
        error for error in errors
        if str(error.get("armz") or "").strip().upper() not in known_outside_s2
    ]
    if (not errors or receipt.get("sync_rows") != parsed["valid_rows"]
            or receipt.get("sync_warning") != f"{len(errors)} inconsistência(s)"
            or any(str(error.get("armz") or "").strip().upper() != "S2"
                   or error.get("motivo") != "SEM CUSTO OU VALOR NEGATIVO"
                   for error in relevant)):
        raise PreviewUnavailable(
            "Atenção no Analítico: não foi possível comprovar que as inconsistências "
            "são somente de custo no S2 ou pertencem a outros armazéns identificados."
        )


def stock_codes_positive(frame: pd.DataFrame) -> int:
    """Consolida por código preservando saldo negativo antes da soma."""
    _, rows = _parse_rows(frame)
    header = next((i for i,r in enumerate(rows) if r.get("A") == "CODIGO"), -1)
    if header < 0 or rows[header].get("G") != "ARMZ" or rows[header].get("H") != "SALDO EM ESTOQUE":
        raise PreviewUnavailable("Analítico sem o leiaute verificado de código, armazém e saldo.")
    sums = defaultdict(Decimal)
    for row in rows[header + 1:]:
        warehouse = str(row.get("G") or "").strip().upper()
        if not warehouse and (row.get("A") not in (None, "") or row.get("H") not in (None, "")):
            raise PreviewUnavailable("Analítico contém linha de estoque sem armazém identificável.")
        if warehouse != "S2":
            continue
        code = mv.identifier(row.get("A"), 8)
        if not re.fullmatch(r"[0-9]{8}", code):
            raise PreviewUnavailable("Analítico S2 contém código de material inválido.")
        try:
            cell = row.get("H")
            if cell is None or cell == "":
                raise ValueError("Saldo ausente")
            balance = mv.decimal(cell)
        except (ValueError, InvalidOperation):
            raise PreviewUnavailable(f"Analítico S2 contém saldo inválido para o código {code}.") from None
        sums[code] += balance
    if not sums:
        raise PreviewUnavailable("O Analítico não contém linhas válidas do S2.")
    return sum(balance > 0 for balance in sums.values())


def _active_scope(model, today: date, token: str):
    month = today.isoformat()[:7]
    scopes = [seg for seg in model.get("coverage_metas", [])
              if seg.get("armazem") == "S2" and seg.get("competencia") == month]
    if not scopes:
        raise PreviewUnavailable("Kardex S2 ainda sem cobertura da competência corrente.")
    cutoff = max(date.fromisoformat(seg["periodo_fim"]) for seg in scopes)
    # Aceita relatório diário extraído depois de encerrar o dia anterior.
    if cutoff < today - timedelta(days=1) or cutoff > today:
        raise PreviewUnavailable("A data de corte do Kardex S2 está desatualizada ou é futura.")
    start = today.replace(day=1)
    for i in range((cutoff - start).days + 1):
        day = (start + timedelta(days=i)).isoformat()
        if sum(seg["periodo_inicio"] <= day <= seg["periodo_fim"] for seg in scopes) != 1:
            raise PreviewUnavailable("A cobertura do Kardex S2 possui lacunas ou sobreposições.")
    last = next(seg for seg in scopes if seg["periodo_fim"] == cutoff.isoformat())
    meta = next((m for m in model["imports"] if m.get("import_id") == last.get("import_id")), {})
    current = (meta.get("fontes_central") or {}).get("kardex_s2") or {}
    if current.get("token") != token:
        raise PreviewUnavailable("O Kardex vigente não corresponde ao último recibo aplicado do S2.")
    return start, cutoff


def compute(model, config, analyst_frame, receipts, today: date) -> dict:
    start, cutoff = _active_scope(model, today, receipts["kardex_s2"]["token"])
    if (config.get("planilha_setta") or {}).get("inicio", "~") > start.isoformat():
        raise PreviewUnavailable("A competência não possui as regras vigentes de classificação do Kardex.")
    frame = model["frame"]
    if frame.empty:
        raise PreviewUnavailable("Kardex sem movimentos verificáveis.")
    data = frame["data"].astype(str)
    rows = frame.loc[frame["armazem"].eq("S2") & data.between(start.isoformat(), cutoff.isoformat())]
    if rows.empty:
        raise PreviewUnavailable("Kardex sem movimentos verificáveis no recorte S2.")
    tagged = conditions.classify(rows, config)  # Usa o subgrupo gerencial vigente, não cores/registro manual.
    keys = [
        adjustments.row_key(r.data, r.codigo, r.armazem, r.tes, r.documento)
        for r in tagged.itertuples(index=False)
    ]
    counts = Counter(keys)
    candidate_ix = tagged["subgrupo_usuario"].eq(adjustments.STOCK_ADJUSTMENT).tolist()
    candidates = [key for key, candidate in zip(keys, candidate_ix) if candidate]
    if any(not key or counts[key] != 1 for key in candidates):
        raise PreviewUnavailable("Há ajustes sem chave completa ou com correspondência duplicada no Kardex S2.")
    _check_analitico_warning(analyst_frame, receipts["analitico"])
    total = stock_codes_positive(analyst_frame)
    if not total or len(candidates) > total:
        raise PreviewUnavailable("A base do S2 não é suficiente para calcular a prévia com segurança.")
    return {
        "armazem": "S2", "inicio": start, "corte": cutoff,
        "codigos_saldo_positivo": total, "movimentos_ajuste": len(candidates),
        "valor": (total - len(candidates)) / total * 100,
        "analitico": receipts["analitico"], "kardex": receipts["kardex_s2"],
    }


def _in_month(entry, month):
    meta = entry.get("meta") or {}
    if meta.get("escopos"):
        return any(scope.get("competencia") == month and scope.get("armazem") == "S2"
                   for scope in meta["escopos"])
    return ("S2" in (meta.get("armazens") or [])
            and str(meta.get("periodo_inicio") or "")[:7] <= month <= str(meta.get("periodo_fim") or "")[:7])


def _by_key(rows):
    return {row["source_key"]: row for row in rows or []}


def _load_receipts(keys, today):
    raw = central.api_call("bundle_state", {"source_keys": keys, "derived_keys": []}).get("data") or {}
    norm = central.api_call("source_normalized_status", {"keys": keys}).get("data") or []
    # Don't reread a cached application receipt when checking for concurrent changes.
    consumed = central.api_call(
        "consumer_sync_status", {"consumer_key": central.CONSUMER_KEY}, timeout=15
    ).get("data") or []
    return checked_receipts(_by_key(raw.get("sources")), _by_key(norm), _by_key(consumed), today)


@st.cache_data(ttl=45, max_entries=2, show_spinner=False)
def current(today: date) -> dict:
    """Carrega somente insumos da competência corrente após verificar versões."""
    import inventory_db as db
    import kardex_group_config as groups
    import requests

    month, keys = today.isoformat()[:7], ["analitico", "kardex_s2"]
    if db.get_month(today):
        raise PreviewUnavailable("A competência corrente já está encerrada.")
    receipts = _load_receipts(keys, today)
    pack, meta = central.download_normalized_source("analitico")
    expected = receipts["analitico"]
    if (pack.get("source_key") != "analitico" or meta.get("source_version") != expected["version"]
            or meta.get("content_sha256") != expected["normalized_sha256"]
            or not expected["normalized_sha256"]):
        raise PreviewUnavailable("O Analítico mudou durante a leitura. Atualize a página para tentar novamente.")
    sheets = [sheet["name"] for sheet in pack.get("sheets", []) if isinstance(sheet, dict)
              and "saldos em estoque" in str(sheet.get("name", "")).casefold()]
    if len(sheets) != 1:
        raise PreviewUnavailable("O Analítico não contém uma aba de saldos identificável sem ambiguidade.")
    frame = central.normalized_frame(pack, sheet_name=sheets[0])
    entries = [e for e in movement_store.list_imports() if _in_month(e, month)]
    if not entries:
        raise PreviewUnavailable("O Kardex S2 da competência ainda não foi aplicado.")
    model = mv.build_model(movement_store.load_history(entries))
    # Leitura direta para não acionar a migração de uma configuração anterior.
    response = requests.get(f"{db.supabase_url()}/rest/v1/fm_configuracoes", headers=db._headers(),
                            params={"select": "valor", "chave": f"eq.{groups.CONFIG_KEY}", "limit": 1}, timeout=20)
    db._raise(response)
    records = response.json()
    if not records:
        raise PreviewUnavailable("As regras vigentes do Kardex ainda não foram configuradas.")
    config = groups.validated(records[0]["valor"])
    result = compute(model, config, frame, receipts, today)
    if _load_receipts(keys, today) != receipts:
        raise PreviewUnavailable("As fontes mudaram durante a conferência. Aguarde a nova prévia.")
    return result


def render(today: date):
    st.markdown("**PRÉVIA DIÁRIA · S2**")
    try:
        result = current(today)
    except PreviewUnavailable as exc:
        st.info(str(exc))
        return
    except Exception:
        st.warning("Não foi possível conferir as fontes da prévia diária.")
        return
    a, b, c = st.columns(3)
    a.metric("ACURÁCIA PARCIAL", f"{result['valor']:.2f}%".replace(".", ","))
    b.metric("CÓDIGOS COM SALDO POSITIVO", f"{result['codigos_saldo_positivo']:,}".replace(",", "."))
    c.metric("AJUSTES DO KARDEX", f"{result['movimentos_ajuste']:,}".replace(",", "."))
    if result["analitico"]["sync_status"] == "ATENÇÃO":
        st.caption(
            "O Analítico tem apontamentos de custo no S2 ou inconsistências em outros armazéns. "
            "A prévia considera exclusivamente os saldos do S2."
        )
    st.caption(
        f"Kardex S2 v{result['kardex']['version']}: {result['inicio']:%d/%m} a {result['corte']:%d/%m/%Y}. "
        f"Analítico v{result['analitico']['version']} recebido em {result['analitico']['received']:%d/%m às %Hh%M}. "
        "A prévia não grava o fechamento."
    )
