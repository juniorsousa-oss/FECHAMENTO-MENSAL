from __future__ import annotations

import base64
import gzip
import json
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

import inventory_db as db

CONSUMER_KEY = "fechamento_mensal"
TZ = ZoneInfo("America/Sao_Paulo")
SESSION = requests.Session()
SESSION.headers.update({"Connection": "keep-alive"})


def _headers() -> dict[str, str]:
    key = db.supabase_key()
    return {
        "Authorization": f"Bearer {key}",
        "apikey": key,
        "Content-Type": "application/json",
    }


class CentralUnavailable(RuntimeError):
    """Falha de transporte ou resposta inválida da Central."""

    def __init__(self, status_code: int | None = None):
        self.status_code = status_code
        code = f" (HTTP {status_code})" if status_code is not None else ""
        super().__init__(f"A Central de APIs está temporariamente indisponível{code}.")


def api_call(action: str, payload: dict | None = None, timeout: int = 45) -> dict:
    try:
        response = SESSION.post(
            f"{db.supabase_url().rstrip('/')}/functions/v1/setta-data-api",
            headers=_headers(),
            json={"action": action, "payload": payload or {}},
            timeout=timeout,
        )
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise CentralUnavailable() from exc
    if response.status_code >= 500 or response.status_code == 429:
        raise CentralUnavailable(response.status_code)
    try:
        data = response.json()
    except ValueError as exc:
        raise CentralUnavailable(response.status_code) from exc
    if not isinstance(data, dict):
        raise CentralUnavailable(response.status_code)
    if not response.ok or not data.get("ok"):
        detail = str(data.get("error") or "")
        if re.search(r"<!doctype\s+html|<html\b", detail, re.IGNORECASE):
            proxy_code = re.search(r"\b(5[0-9]{2})\s*:", detail)
            raise CentralUnavailable(int(proxy_code.group(1)) if proxy_code else None)
        raise RuntimeError(detail or f"HTTP {response.status_code}")
    return data


def _download_signed(url: str) -> requests.Response:
    try:
        response = SESSION.get(url, timeout=120)
        response.raise_for_status()
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise CentralUnavailable() from exc
    except requests.HTTPError as exc:
        raise CentralUnavailable(response.status_code) from exc
    return response


def source_state() -> dict:
    return source_state_for("analitico")


def source_token(meta: dict) -> str:
    return f"v{int(meta.get('version') or 0)}|{meta.get('last_update_at') or ''}"


def download_analitico() -> tuple[bytes, dict]:
    meta = api_call(
        "source_download",
        {"source_key": "analitico"},
        timeout=30,
    ).get("data") or {}
    signed_url = str(meta.get("signed_url") or "")
    if not signed_url:
        raise RuntimeError("ANALÍTICO sem URL de leitura.")
    response = _download_signed(signed_url)
    return response.content, meta


def load_visual_config() -> dict:
    row = api_call(
        "visual_get",
        {"app_key": "setta_global"},
        timeout=30,
    ).get("data") or {}
    return {
        "logo_data": row.get("logo_data") or "",
        "logo_mime": row.get("logo_mime") or "image/png",
        "favicon_data": row.get("favicon_data") or "",
        "favicon_mime": row.get("favicon_mime") or "image/png",
    }


def favicon_bytes(config: dict | None = None) -> bytes:
    cfg = config or load_visual_config()
    data = str(cfg.get("favicon_data") or "").strip()
    if not data:
        return b""
    try:
        return base64.b64decode(data, validate=True)
    except Exception:
        return b""


@st.cache_data(ttl=45, max_entries=2, show_spinner=False)
def _consumer_status_rows() -> list[dict]:
    """Estado pequeno, comum ao Analítico e CADASTROS; consulta uma vez por janela."""
    return api_call(
        "consumer_sync_status",
        {"consumer_key": CONSUMER_KEY},
        timeout=15,
    ).get("data") or []


def sync_state() -> dict:
    return sync_state_for("analitico")


def commit_sync(
    version_token: str,
    source_updated_at: Any,
    rows_count: int,
    *,
    status: str = "ATUALIZADO",
    error_message: str | None = None,
) -> dict:
    response = api_call(
        "consumer_sync_commit",
        {
            "consumer_key": CONSUMER_KEY,
            "source_key": "analitico",
            "version_token": version_token,
            "source_updated_at": source_updated_at,
            "rows_count": int(rows_count or 0),
            "status": status,
            "error_message": error_message,
        },
        timeout=30,
    ).get("data") or {}
    _consumer_status_rows.clear()
    return response


def format_dt(value: Any) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(value)



@st.cache_data(ttl=35, max_entries=6, show_spinner=False)
def source_state_for(source_key: str) -> dict:
    key = str(source_key or "").strip()
    if not key:
        return {}

    payload = api_call(
        "bundle_state",
        {
            "source_keys": [key],
            "derived_keys": [],
        },
        timeout=30,
    ).get("data") or {}

    for row in payload.get("sources") or []:
        if (
            isinstance(row, dict)
            and str(row.get("source_key") or "") == key
        ):
            return row
    return {}


def download_source(source_key: str) -> tuple[bytes, dict]:
    key = str(source_key or "").strip()
    meta = api_call(
        "source_download",
        {"source_key": key},
        timeout=30,
    ).get("data") or {}

    signed_url = str(meta.get("signed_url") or "")
    if not signed_url:
        raise RuntimeError(
            f"{key.upper()} sem URL de leitura."
        )

    response = _download_signed(signed_url)
    return response.content, meta


def download_normalized_source(source_key: str) -> tuple[dict, dict]:
    key = str(source_key or "").strip()
    meta = api_call(
        "source_normalized_download",
        {"source_key": key},
        timeout=30,
    ).get("data") or {}
    signed_url = str(meta.get("signed_url") or "")
    if not signed_url:
        raise RuntimeError(f"{key.upper()} normalizado sem URL de leitura.")
    response = _download_signed(signed_url)
    pack = json.loads(gzip.decompress(response.content).decode("utf-8"))
    if str(pack.get("format") or "") != "SETTA_SOURCE_V1":
        raise RuntimeError(f"Formato normalizado inválido para {key.upper()}.")
    return pack, meta


def normalized_frame(
    pack: dict,
    *,
    sheet_name: str | None = None,
    sheet_contains: str | None = None,
    fallback_last: bool = False,
) -> pd.DataFrame:
    sheets = [
        row for row in (pack.get("sheets") or [])
        if isinstance(row, dict)
    ]
    if not sheets:
        raise ValueError("Pacote normalizado sem planilhas.")

    selected = None
    if sheet_name is not None:
        selected = next(
            (row for row in sheets if str(row.get("name") or "") == sheet_name),
            None,
        )
    if selected is None and sheet_contains:
        wanted = sheet_contains.casefold()
        selected = next(
            (
                row for row in sheets
                if wanted in str(row.get("name") or "").casefold()
            ),
            None,
        )
    if selected is None:
        selected = sheets[-1] if fallback_last else sheets[0]

    frame = pd.DataFrame(selected.get("rows") or [])
    frame.attrs["sheet_name"] = str(selected.get("name") or "NORMALIZADO")
    return frame


def download_preferred_source(source_key: str) -> tuple[dict, dict]:
    """Normalizado primeiro; Excel bruto apenas para fontes legadas."""
    try:
        pack, meta = download_normalized_source(source_key)
        return {"normalized": True, "pack": pack}, meta
    except CentralUnavailable:
        raise
    except Exception:
        raw, meta = download_source(source_key)
        return {"normalized": False, "raw": raw}, meta


def sync_state_for(source_key: str) -> dict:
    key = str(source_key or "").strip()
    for row in _consumer_status_rows():
        if (
            isinstance(row, dict)
            and str(row.get("source_key") or "") == key
        ):
            return row
    return {}


def commit_source_sync(
    source_key: str,
    version_token: str,
    source_updated_at: Any,
    rows_count: int,
    *,
    status: str = "ATUALIZADO",
    error_message: str | None = None,
) -> dict:
    key = str(source_key or "").strip()

    response = api_call(
        "consumer_sync_commit",
        {
            "consumer_key": CONSUMER_KEY,
            "source_key": key,
            "version_token": version_token,
            "source_updated_at": source_updated_at,
            "rows_count": int(rows_count or 0),
            "status": status,
            "error_message": error_message,
        },
        timeout=30,
    ).get("data") or {}
    _consumer_status_rows.clear()
    return response
