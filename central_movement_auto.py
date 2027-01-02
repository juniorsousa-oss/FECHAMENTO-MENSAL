"""Scoped revisions for Kardex and additive refresh for OPS in the open month."""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from threading import Lock
from time import monotonic

import central_movement_feeds as feeds
from period_access import business_today, is_admin
import kardex_history as history
import movement_store as store
import movements as mv
import ops_lot_source as ops

_LOCK = Lock()
_REFRESH_KEY = "_fm_refresh_movement_sources"
_KARDEX_CHECK_KEY = "_fm_last_admin_kardex_check"


def admin_kardex_due(session):
    """Check movement sources on admin use, without touching public sessions."""
    if not is_admin(session):
        return False
    now = monotonic()
    if now - session.get(_KARDEX_CHECK_KEY, float("-inf")) < 180:
        return False
    session[_KARDEX_CHECK_KEY] = now
    return True


class ReviewRequired(ValueError):
    """Only this module's deliberately public-safe validation messages."""


def request_admin_refresh(session):
    session.pop(_REFRESH_KEY, None)
    if is_admin(session):
        session[_REFRESH_KEY] = True


def pending_admin_refresh(session):
    return bool(session.pop(_REFRESH_KEY, False) and is_admin(session))


def _assert_authorized(can_write):
    if not can_write():
        raise ReviewRequired("A sessão ADM não está mais ativa.")


def _number(value):
    return None if value is None else Decimal(str(value))


def _kardex_key(row):
    return tuple(_number(row.get(k)) if k in mv.NUMERIC else row.get(k)
                 for k in mv.COLUMNS.values()) + (row["data"],)


def _ops_key(row):
    return (*ops._record_key(row), _number(row["quantidade"]), row.get("documento") or "")


def _current_subset(parsed, today, *, target_month=None):
    month = target_month or today.isoformat()[:7]
    all_rows = parsed["rows"]
    dates = [date.fromisoformat(r["data"]) for r in all_rows]
    if any(d > today for d in dates):
        raise ReviewRequired("A fonte contém movimentos com data futura.")
    rows = [r for r, d in zip(all_rows, dates) if d.isoformat()[:7] == month]
    if not rows:
        raise ReviewRequired("Sem movimentos da competência corrente " + month + ".")
    # These boundaries only delimit the overlap audit. Missing dates do not
    # declare coverage or authorize deletion.
    start, end = min(r["data"] for r in rows), max(r["data"] for r in rows)
    meta = {**parsed["meta"], "periodo_inicio": start, "periodo_fim": end,
            "periodo_informado": False, "linhas_fora_do_recorte_automatico": len(all_rows) - len(rows)}
    if meta.get("versao") == ops.VERSION:
        meta["movimentos_validos"] = len(rows)
        meta["registros_consolidados_por_dia"] = len(rows)
    return {"meta": meta, "rows": rows}


def _prove_additive(incoming, existing, key):
    fresh, old = Counter(map(key, incoming)), Counter(map(key, existing))
    if old - fresh:
        raise ReviewRequired(
            "Há movimentos vigentes ausentes ou modificados no arquivo novo. "
            "A base foi preservada; confira o período e as diferenças no alimentador."
        )
    added = fresh - old
    if any(fresh[k] > 1 for k in added):
        raise ReviewRequired("A fonte contém novos movimentos de identidade repetida; confira o alimentador.")
    return sum(added.values())


def _overlap(rows, start, end):
    return [row for row in rows if start <= row["data"] <= end]


def _assert_open(today, read_closed_months, *, target_month=None):
    month = target_month or today.isoformat()[:7]
    current = today.isoformat()[:7]
    prior = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    if month not in {current, prior}:
        raise ReviewRequired("Selecione apenas a competência corrente ou a imediatamente anterior.")
    if month in {str(key)[:7] for key in read_closed_months()}:
        raise ReviewRequired("A competência corrente está encerrada. O histórico foi preservado.")
    return month


def _active_kardex(entries, month):
    month_start = month + "-01"
    candidates = [
        row for row in entries
        if (not (meta := row.get("meta") or {}).get("periodo_inicio")
            or not meta.get("periodo_fim")
            or (str(meta["periodo_inicio"])[:7] <= month and str(meta["periodo_fim"]) >= month_start))
    ]
    active = history.resolve(store.load_history(candidates))
    return [row for pack in active["imports"] for row in pack["rows"]
            if row["data"][:7] == month and row["armazem"] in {"S2", "EP", "E2"}]


def _sync_kardex(key, entry, today, read_closed_months, can_write):
    month = _assert_open(today, read_closed_months)
    token = entry["token"]
    raw = feeds.parse_current_source(key, token)
    part = _current_subset(raw, today)
    # Keep explicitly declared empty days in scope. For reports without declared
    # bounds, do not claim dates outside the visible movements.
    if raw["meta"].get("periodo_informado"):
        begin = max(today.replace(day=1), date.fromisoformat(raw["meta"]["periodo_inicio"]))
        finish = min(today, date.fromisoformat(raw["meta"]["periodo_fim"]))
        if any(not begin.isoformat() <= row["data"] <= finish.isoformat() for row in part["rows"]):
            raise ReviewRequired("Há movimentos fora do período declarado.")
        part["meta"].update(periodo_inicio=begin.isoformat(), periodo_fim=finish.isoformat(),
                            periodo_informado=True)
    batch = history.merge_central_kardex({key: part}, {key: token}, current_month=month,
                                        allow_partial=True)
    entries = store.list_imports()
    feeds.verify_current(key, token)
    if entries != store.list_imports():
        raise ReviewRequired("O histórico Kardex mudou durante a conferência. Atualize de novo.")
    _assert_open(today, read_closed_months)
    _assert_authorized(can_write)
    store.save_import(batch, entries)
    feeds.verify_current(key, token)
    _assert_authorized(can_write)
    feeds.mark_applied(key, entry, len(part["rows"]))
    scope = batch["meta"]["escopos"][0]
    return (f"Kardex {scope['armazem']} · {scope['periodo_inicio']} a "
            f"{scope['periodo_fim']} · {len(part['rows']):,} movimentos vigentes."
            .replace(",", "."))


def ops_open_month_choices(today, read_closed_months):
    """The prior month is available only while it remains open."""
    current = today.isoformat()[:7]
    prior = (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]
    closed = {str(key)[:7] for key in read_closed_months()}
    return [month for month in (current, prior) if month not in closed]


def load_open_ops(entry, today, read_closed_months, *, target_month=None):
    """Read the official source in an explicitly chosen open month."""
    month = _assert_open(today, read_closed_months, target_month=target_month)
    parsed = feeds.load_parsed("ops", entry["token"])
    # The receipt is source-wide, so a prior-month-only commit must not mark a
    # revision that also contains as-yet unapplied current-month movements.
    if month != today.isoformat()[:7] and any(
        row["data"][:7] == today.isoformat()[:7] for row in parsed["rows"]
    ):
        raise ReviewRequired("A fonte contém movimentos do mês corrente. Aplique a competência corrente primeiro.")
    return _current_subset(parsed, today, target_month=month)


def plan_open_ops(parsed, current, today, read_closed_months, *, target_month=None):
    month = _assert_open(today, read_closed_months, target_month=target_month)
    if any(row["data"][:7] != month or row["data"] > today.isoformat()
           for row in parsed["rows"]):
        raise ReviewRequired("A revisão OPS aceita somente movimentos do mês aberto até hoje.")
    plan = ops.plan_period_replace(parsed, current)
    impact = plan["impact"]
    previous = _overlap(current.get("rows") or [], impact["periodo_inicio"], impact["periodo_fim"])
    fresh, old = Counter(map(_ops_key, parsed["rows"])), Counter(map(_ops_key, previous))
    differences = [
        {**row, "situacao": label}
        for label, rows, delta in (("Vigente ausente ou alterado", previous, old - fresh),
                                   ("Recebido novo ou alterado", parsed["rows"], fresh - old))
        for row in rows if delta[_ops_key(row)]
    ]
    impact["ops_incluidos_ou_alterados"] = sum((fresh - old).values())
    impact["ops_ausentes_ou_alterados"] = sum((old - fresh).values())
    plan["differences"] = differences
    return plan


def assert_ops_periods_open(parsed, current, replace_mode, read_closed_months):
    """The manual fallback must not replace any closed-month movement either."""
    closed = {str(key)[:7] for key in read_closed_months()}
    fresh = parsed["rows"]
    start, end = parsed["meta"]["periodo_inicio"], parsed["meta"]["periodo_fim"]
    selected = {row["op"] for row in fresh}
    affected = [row for row in current.get("rows", [])
                if (row["op"] in selected if replace_mode == "op"
                    else start <= row["data"] <= end)]
    if any(row["data"][:7] in closed for row in (*fresh, *affected)):
        raise ReviewRequired("O arquivo ou as OPs selecionadas atingem uma competência encerrada. "
                             "O histórico foi preservado; use somente o período em aberto.")


def apply_open_ops(parsed, entry, today, read_closed_months, can_write, *,
                   expected_previous_sha=None, allow_reviewed=False, target_month=None):
    _assert_authorized(can_write)
    current = ops.load()
    plan = plan_open_ops(parsed, current, today, read_closed_months, target_month=target_month)
    impact = plan["impact"]
    sha = impact["sha256_anterior"]
    if expected_previous_sha is not None and sha != expected_previous_sha:
        raise ReviewRequired("O histórico OPS mudou desde a prévia. Atualize a conferência.")
    added = impact["ops_incluidos_ou_alterados"]
    missing = impact["ops_ausentes_ou_alterados"]
    if missing and not allow_reviewed:
        raise ReviewRequired(
            f"OPS do mês aberto: {missing} registro(s) vigente(s) ausente(s) ou alterado(s). "
            "Nada foi substituído. Revise em Configurações → Alimentadores → OPS."
        )
    feeds.verify_current("ops", entry["token"])
    _assert_open(today, read_closed_months, target_month=target_month)
    _assert_authorized(can_write)
    if added or missing:
        result = ops.save(parsed, expected_previous_sha=sha)
    else:
        meta = ops.read_meta()
        if (meta.get("sha256") or "") != sha or meta.get("versao") != ops.VERSION:
            raise ReviewRequired("O histórico OPS mudou durante a conferência. Atualize de novo.")
        result = {"saved": False, "meta": meta, "impact": impact}
    _assert_authorized(can_write)
    feeds.verify_current("ops", entry["token"])
    feeds.mark_applied("ops", entry, len(parsed["rows"]))
    return {**result, "ops_incluidos_ou_alterados": added}


def commit_reviewed_open_ops(parsed, entry, today, read_closed_months, can_write, *,
                             expected_previous_sha, target_month=None):
    if not _LOCK.acquire(blocking=False):
        raise ReviewRequired("Já existe uma integração de movimentos em andamento. Tente novamente.")
    try:
        return apply_open_ops(parsed, entry, today, read_closed_months, can_write,
                              expected_previous_sha=expected_previous_sha, allow_reviewed=True,
                              target_month=target_month)
    finally:
        _LOCK.release()


def _sync_ops(entry, today, read_closed_months, can_write):
    parsed = _current_subset(feeds.parse_current_source("ops", entry["token"]), today)
    result = apply_open_ops(parsed, entry, today, read_closed_months, can_write)
    changes = result["ops_incluidos_ou_alterados"]
    return f"OPS por lote · {today:%Y-%m} · {changes:,} movimentos novos.".replace(",", ".")


def refresh_open_movements(today, read_closed_months, *, can_write, kardex_only=False):
    """Admin only; an unavailable or malformed source cannot block other warehouses."""
    if not can_write():
        return {"warning": [], "success": []}
    if not _LOCK.acquire(blocking=False):
        return {"warning": ["Já existe uma integração de movimentos em andamento."], "success": []}
    result = {"warning": [], "success": []}
    try:
        feeds.feed_state.clear()
        state = feeds.feed_state()
        sources = list(feeds.KARDEX_KEYS)
        if not kardex_only:
            sources.append("ops")
        for key in sources:
            entry = state.get(key) or {}
            label = "OPS por lote" if key == "ops" else feeds.LABELS[key]
            if entry.get("applied"):
                continue
            if not entry.get("current"):
                result["warning"].append(f"{label}: aguardando normalização na Central.")
                continue
            try:
                if key == "ops":
                    message = _sync_ops(entry, today, read_closed_months, can_write)
                else:
                    message = _sync_kardex(key, entry, today, read_closed_months, can_write)
                result["success"].append(message)
            except ReviewRequired as exc:
                result["warning"].append(f"{label}: integração automática não confirmada. {exc}")
            except Exception:
                result["warning"].append(f"{label}: não foi possível validar ou confirmar a gravação.")
    except Exception:
        result["warning"].append("Central: não foi possível conferir os movimentos.")
    finally:
        _LOCK.release()
    return result
