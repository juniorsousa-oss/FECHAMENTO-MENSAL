"""Indicador oficial de acurácia de estoque por competência (persistido)."""
from __future__ import annotations

import re
import hashlib
from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st
import pandas as pd

import inventory_db as db
import kardex_adjustments as adjustments

CONFIG_KEY = "fm_acuracia_estoque_v1"
INICIO_INTEGRACAO = "2026-11"


def accuracy(total: int, adjustments: int) -> float:
    if total <= 0 or adjustments < 0 or adjustments > total:
        raise ValueError("A quantidade de ajustes deve estar entre 0 e os itens conferidos.")
    return (total - adjustments) / total


@st.cache_data(ttl=60, show_spinner=False)
def load() -> dict:
    import requests
    response = requests.get(
        f"{db.supabase_url()}/rest/v1/fm_configuracoes",
        headers=db._headers(),
        params={"select": "valor", "chave": f"eq.{CONFIG_KEY}", "limit": "1"},
        timeout=20,
    )
    db._raise(response)
    data = response.json() or []
    obj = data[0].get("valor") if data else {}
    return obj if isinstance(obj, dict) else {}


def _comprovante_kardex(month: str, confirmed: list, model: dict) -> dict:
    start = date.fromisoformat(month + "-01")
    end = start.replace(day=monthrange(start.year, start.month)[1])
    if end > datetime.now(ZoneInfo("America/Sao_Paulo")).date():
        raise ValueError("Aguarde o término da competência antes de gravar o indicador final.")
    if not confirmed or any(key.split("|")[1] != "S2" for key in confirmed):
        raise ValueError("É necessário confirmar movimentos de ajuste do Kardex S2 antes de gravar.")
    covers = [
        (str(scope["periodo_inicio"]), str(scope["periodo_fim"]))
        for scope in model.get("coverage_metas", [])
        if scope.get("competencia") == month and scope.get("armazem") == "S2"
    ]
    days = ((start + timedelta(days=i)).isoformat() for i in range(end.day))
    if any(not any(first <= day <= last for first, last in covers) for day in days):
        raise ValueError(f"O Kardex vigente do S2 precisa cobrir de {start:%d/%m} a {end:%d/%m}, sem dias faltantes.")
    frame = model["frame"]
    scope = frame.loc[frame["armazem"].eq("S2") & frame["data"].astype(str).str[:7].eq(month)]
    evidence = Counter(
        adjustments.row_key(r.data, r.codigo, r.armazem, r.tes, r.documento)
        for r in scope.itertuples(index=False)
    )
    if any(evidence[key] != 1 for key in confirmed):
        raise ValueError("Há ajustes confirmados sem correspondência única no Kardex vigente do S2.")
    return {
        "ajustes_sha256": hashlib.sha256("\n".join(sorted(confirmed)).encode("utf-8")).hexdigest(),
        "base_s2_validada": True,
    }


def _modelo_vigente():
    import movement_analysis_ui as movement
    # Não use a lista cacheada de imports para validar um fechamento.
    sources = movement.store.list_imports()
    tokens = tuple((i["chave"], i.get("atualizado_em", ""), i.get("meta") or {}) for i in sources)
    return movement._model(tokens, movement.mv.rules()["versao"] + movement.history.VERSION)


def save_month(month: str, total: int, count: int, note: str = "", *, estoque_validado=False) -> dict:
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("Competência inválida.")
    date.fromisoformat(month + "-01")
    rate = accuracy(int(total), int(count))
    registered = adjustments.load_registry().get("meses", {}).get(month)
    proof = {}
    if month >= INICIO_INTEGRACAO:
        if not estoque_validado:
            raise ValueError("Confirme o total consolidado do Analítico S2 no último dia do mês.")
        confirmed = [key for key in (registered or []) if key.split("|")[1] == "S2"]
        if not confirmed:
            raise ValueError("Nenhum ajuste confirmado do Kardex S2 foi informado nesta competência.")
        proof = _comprovante_kardex(month, confirmed, _modelo_vigente())
    else:
        confirmed = registered
    if confirmed is not None and len(confirmed) != int(count):
        raise ValueError(
            f"O indicador informa {count} ajustes, mas o KARDEX possui "
            f"{len(confirmed)} movimentos confirmados. Regularize antes de gravar."
        )
    load.clear()
    current = load()
    months = dict(current.get("meses") or {})
    months[month] = {
        "itens_conferidos": int(total),
        "ajustes_confirmados": int(count),
        "itens_sem_ajuste": int(total) - int(count),
        "acuracia": round(rate * 100, 6),
        "status": "FECHADO",
        "armazem": "S2",
        "observacao": str(note or "").strip()[:400],
        **proof,
    }
    data = {"versao": 1, "meses": months}
    db.rpc("fm_salvar_configuracao",
           {"p_chave": CONFIG_KEY, "p_valor": data}, timeout=45)
    load.clear()
    verified = load()
    if verified.get("meses", {}).get(month) != months[month]:
        raise RuntimeError("O indicador não foi confirmado no banco de dados.")
    return months[month]


def render() -> None:
    st.caption(
        "ACURÁCIA (%) = (ITENS CONFERIDOS − AJUSTES CONFIRMADOS) / "
        "ITENS CONFERIDOS × 100. Ajustes são os movimentos expressamente "
        "validados no Kardex, sem incluir material de consumo."
    )
    try:
        records = load().get("meses") or {}
        registry = adjustments.load_registry()
    except Exception as exc:
        st.error("Não foi possível consultar o histórico de acurácia: " + str(exc))
        return
    today_local = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    if today_local.isoformat()[:7] not in records:
        from stock_accuracy_daily import render as render_daily
        render_daily(today_local)
    if records:
        display = []
        for month, row in sorted(records.items(), reverse=True):
            display.append({
                "Competência": month[5:7] + "/" + month[:4],
                "Armazém": row.get("armazem") or "S2",
                "Itens conferidos": row.get("itens_conferidos"),
                "Ajustes confirmados": row.get("ajustes_confirmados"),
                "Itens sem ajuste": row.get("itens_sem_ajuste"),
                "Acurácia (%)": row.get("acuracia"),
                "Situação": row.get("status"),
            })
        st.dataframe(
            pd.DataFrame(display), hide_index=True, use_container_width=True,
            column_config={
                "Acurácia (%)": st.column_config.NumberColumn(
                    "Acurácia (%)", format="%.2f%%"
                )
            },
        )
        latest = display[0]
        left, mid, right = st.columns(3)
        left.metric("ACURÁCIA · " + latest["Armazém"] + " · " + latest["Competência"],
                    f"{float(latest['Acurácia (%)']):.2f}%".replace(".", ","))
        mid.metric("ITENS CONFERIDOS", latest["Itens conferidos"])
        right.metric("AJUSTES REAIS", latest["Ajustes confirmados"])
    else:
        st.info("Nenhum indicador de acurácia registrado.")

    today = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m")
    options = sorted({today} | set(records) | set(registry.get("meses") or {}), reverse=True)
    if not options:
        options = ["2026-10"]
    with st.expander("REGISTRAR OU CORRIGIR INDICADOR", expanded=False):
        month = st.selectbox(
            "Competência", options,
            format_func=lambda text: text[5:] + "/" + text[:4],
            key="fm_accuracy_month",
        )
        data = records.get(month) or {}
        confirmed = (registry.get("meses") or {}).get(month)
        integrated = month >= INICIO_INTEGRACAO
        verified_count = len([k for k in (confirmed or []) if not integrated or k.split("|")[1] == "S2"])
        reference = str(verified_count) if confirmed is not None else "não informados"
        st.caption(
            f"Ajustes confirmados no KARDEX S2 para {month}: {reference}. "
            "Para alterar essa relação, utilize Configurações → Alimentadores → Ajustes de Estoque."
        )
        with st.form("fm_accuracy_save"):
            total = st.number_input(
                "Itens conferidos", min_value=1, step=1,
                value=max(1, int(data.get("itens_conferidos") or 1)),
            )
            count = st.number_input(
                "Ajustes confirmados", min_value=0, step=1,
                value=verified_count if integrated else int(data.get("ajustes_confirmados") or verified_count),
                disabled=integrated,
            )
            note = st.text_input(
                "Observação", value=str(data.get("observacao") or ""),
            )
            validado = (st.checkbox(
                "Conferi este total no Analítico final: códigos distintos com saldo consolidado positivo no S2."
            ) if integrated else False)
            submit = st.form_submit_button("GRAVAR INDICADOR DE ACURÁCIA",
                                           type="primary")
        if submit:
            try:
                save_month(month, int(total), int(count), note, estoque_validado=validado)
                st.success("Indicador gravado. A Gestão Operacional lê a acurácia desta competência pelo Fechamento.")
                st.rerun()
            except Exception as exc:
                st.error("Indicador não gravado: " + str(exc))
