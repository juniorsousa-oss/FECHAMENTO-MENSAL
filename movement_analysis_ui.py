"""Movement analysis using the Dashboard's shared SETTA layout."""
from __future__ import annotations

import hashlib
import json
import html
import math
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from period_access import business_today, is_admin
from ui import section_surface

import movement_store as store
import movements as mv
import kardex_history as history
import kardex_adjustments as adjustments
import kardex_group_config as groups
import kardex_conditions as conditions

AREAS = ["Visão geral", "Por OP", "Cadastros", "Fontes e relatórios"]
AREA_LABELS = {"Visão geral": "Resumo", "Por OP": "Consulta por OP",
               "Cadastros": "Cadastros", "Fontes e relatórios": "Fontes e relatórios"}
FILTER_AREAS = {"Por OP": "ops"}
FILTER_FIELDS = {"search": "Busca"}
MONEY_COLUMNS = {"valor_entrada": "Entrada (R$)", "valor_saida": "Saída (R$)", "liquido_valor": "Variação (R$)"}
NAMES = {"tes": "TES", "descricao_tes": "Descrição TES",
         "grupo_usuario": "Grupo", "subgrupo_usuario": "Subgrupo",
         "lancamentos": "Movimentos", "produtos": "Produtos", "tes_distintas": "TES distintas", "competencia": "Competência",
         "op_identificada": "OP", "documentos": "Documentos", "primeira_data": "Primeiro movimento", "ultima_data": "Último movimento",
         "enderecamentos": "Movimentos de endereço", **MONEY_COLUMNS}


def cash(value) -> str:
    text = f"{abs(float(value or 0)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {'-' if float(value or 0) < 0 else ''}{text}"


def count(value) -> str:
    return f"{int(value):,}".replace(",", ".")


def quantity(value) -> str:
    return format(mv.decimal(value), ",f").replace(",", "X").replace(".", ",").replace("X", ".")


def band(kicker, title, note=""):
    st.markdown(
        '<div class="section-band">'
        f'<div class="section-band-kicker">{html.escape(kicker)}</div>'
        f'<div class="section-band-title">{html.escape(title)}</div>'
        f'<div class="section-band-note">{html.escape(note)}</div></div>', unsafe_allow_html=True,
    )


def cards(items):
    cells = ['<div class="summary-grid">']
    for label, value in items:
        cells.append('<div class="summary-card">'
                     f'<div class="summary-card-label">{html.escape(label)}</div>'
                     f'<div class="summary-card-value">{html.escape(value)}</div></div>')
    st.markdown("".join(cells) + "</div>", unsafe_allow_html=True)


@st.cache_data(show_spinner=False, ttl=60)
def _imports():
    return store.list_imports()

@st.cache_data(show_spinner=False, ttl=30, max_entries=1)
def _groups_read() -> dict:
    return groups.load()


def _groups_commit(updated: dict, catalog: set[str]) -> None:
    groups.save(updated, known_tes=catalog)
    _groups_read.clear()


def _br_date(value) -> str:
    """Saída para o usuário: DD/MM/AAAA; datas persistidas continuam ISO."""
    if value is None or str(value) in ("", "NaT", "None"):
        return "NI"
    if isinstance(value, (date, datetime)):
        return value.strftime("%d/%m/%Y")
    raw = str(value).strip()
    try:
        return date.fromisoformat(raw[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return raw


def _br_month(value) -> str:
    raw = str(value or "").strip()
    return raw[5:7] + "/" + raw[:4] if len(raw) == 7 and raw[4] == "-" else raw


def _display_dates(data: pd.DataFrame) -> pd.DataFrame:
    out = data.copy()
    for label in ("Primeiro movimento", "Último movimento", "Data"):
        if label in out:
            out[label] = out[label].map(_br_date)
    if "Competência" in out:
        out["Competência"] = out["Competência"].map(_br_month)
    return out


@st.cache_resource(show_spinner=False, ttl=600, max_entries=2)
def _model(tokens: tuple, version: str):
    del version
    entries = [{"chave": key, "atualizado_em": updated, "meta": meta} for key, updated, meta in tokens]
    return mv.build_model(store.load_history(entries))


@st.cache_data(show_spinner=False, ttl=600, max_entries=3)
def _purchase_summary(tokens: tuple, version: str):
    from closing_purchases import summarize_purchases
    return summarize_purchases(_model(tokens, version))



def _reload():
    _imports.clear()
    _model.clear()
    _purchase_summary.clear()
    _groups_read.clear()
    issue_ui = sys.modules.get("issue_check_ui")
    if issue_ui:
        for name in ("_imports", "_history", "_audit"):
            getattr(issue_ui, name).clear()


def _defaults():
    return {"search": ""}


def _filter_key(area, field):
    return f"fm_mov_{FILTER_AREAS[area]}_{field}"


def _values(area):
    return {**_defaults(), **st.session_state.get("fm_mov_local_filters", {}).get(area, {})}


def _set_filters(area, values):
    current = {**_defaults(), **values}
    state = dict(st.session_state.get("fm_mov_local_filters", {}))
    state[area] = current
    st.session_state.fm_mov_local_filters = state
    # Called before rendering or from callbacks, including widgets not rendered in this area.
    for field, value in current.items():
        st.session_state[_filter_key(area, field)] = value
    st.session_state.fm_mov_page = 1


def _remember_filter(area, field, key):
    values = _values(area)
    values[field] = st.session_state[key]
    state = dict(st.session_state.get("fm_mov_local_filters", {}))
    state[area] = values
    st.session_state.fm_mov_local_filters = state
    st.session_state.fm_mov_page = 1


def _area_changed(key):
    selected = st.session_state.get(key)
    if selected in AREAS:
        st.session_state.fm_mov_area = selected
    # The navigation reflects its destination, including changes made by table selections.
    st.session_state.pop(key, None)


def _clear_filters(area):
    _set_filters(area, {})


def _multiselect(label, options, key, format_func=None):
    if key in st.session_state:
        valid = [v for v in st.session_state[key] if v in options]
        if valid != st.session_state[key]:
            st.session_state[key] = valid
    args = {"format_func": format_func} if format_func else {}
    return st.multiselect(label, options, key=key, **args)


def _local_input(area, field, label, *, options=None, placeholder=None):
    key = _filter_key(area, field)
    value = _values(area)[field]
    if options is not None:
        valid = [v for v in value if v in options]
        if valid != value:
            state = dict(st.session_state.get("fm_mov_local_filters", {}))
            state[area] = {**_values(area), field: valid}
            st.session_state.fm_mov_local_filters = state
        value = valid
    if key not in st.session_state or st.session_state[key] != value:
        st.session_state[key] = value
    args = {"key": key, "on_change": _remember_filter, "args": (area, field, key)}
    if options is None:
        return st.text_input(label, placeholder=placeholder, **args)
    return st.multiselect(label, options, placeholder="Todos", **args)


def _apply_filters(frame, values):
    """A consulta por OP mantém apenas a busca, evitando filtros redundantes."""
    search = mv.normalized(values.get("search", ""))
    if not search:
        return frame.copy()
    return frame.loc[frame["_search"].str.contains(search, regex=False)].copy()


def _consultation_filters(frame, area):
    _local_input(area, "search", "Buscar OP ou material",
                 placeholder="Número da OP, código ou descrição do produto")
    values = _values(area)
    key = _filter_key(area, "search")
    if key in st.session_state:
        values["search"] = st.session_state[key]
    if values["search"]:
        st.button("LIMPAR CONSULTA", on_click=_clear_filters, args=(area,),
                  key="fm_mov_clear_ops")
    return _apply_filters(frame, values)


def _grid_height(rows: int, limit: int = 600) -> int:
    """Altura proporcional às linhas efetivas; não renderiza linhas fantasmas."""
    return min(limit, max(72, 39 + 35 * int(rows)))


def _table(data: pd.DataFrame, key=None, on_select=None, height=600):
    shown = _display_dates(data.rename(columns=NAMES))
    fmt = {label: cash for label in MONEY_COLUMNS.values() if label in shown.columns}
    styled = shown.style.format(fmt, na_rep="—") if fmt else shown
    args = {"key": key} if key else {}
    if on_select:
        args.update(on_select=on_select, selection_mode="single-row")
    return st.dataframe(styled, hide_index=True, width="stretch",
                        height=_grid_height(len(shown), height), **args)


def _picked_index(event, length: int):
    """Seleciona uma única linha; ignora seleções inválidas ou removidas."""
    if not event:
        return None
    selection = event.get("selection", {}) or {}
    rows = selection.get("rows", []) or []
    if not rows:
        return None
    index = int(rows[0])
    return index if 0 <= index < length else None


def _view_token(frame, extra=""):
    digest = hashlib.sha256()
    digest.update(mv.rules()["versao"].encode())
    digest.update(extra.encode())
    digest.update("|".join(frame["id_registro"].tolist()).encode())
    return digest.hexdigest()[:16]


@st.cache_data(show_spinner=False, max_entries=6)
def _parse_import(raw: bytes, name: str):
    return mv.parse_report(raw, name)


def _render_central_kardex(current_month, read_closed_months):
    """Prévia e confirmação únicas; nenhuma fonte OPS chega a esta aba."""
    import central_movement_feeds as central_feeds

    state = central_feeds.state_or_empty()
    keys = central_feeds.KARDEX_KEYS
    st.markdown("##### KARDEX CONSOLIDADO DA CENTRAL")
    st.caption("A carga mais recente substitui os movimentos do mesmo armazém e período aberto. Meses fechados permanecem intactos.")
    for key in keys:
        st.caption(central_feeds.describe(key, state.get(key, {})))
    ready = all(state.get(k, {}).get("current") for k in keys)
    preview_key = "fm_central_kardex_preview"
    if not ready:
        st.session_state.pop(preview_key, None)
        st.info("Aguardando Kardex S2, EP e E2. A Conferência de Baixas usa OPS separadamente.")
        return
    try:
        closed_months = {str(month)[:7] for month in read_closed_months()}
    except Exception:
        st.session_state.pop(preview_key, None)
        st.error("Não foi possível verificar quais competências estão abertas.")
        return
    year, month = map(int, current_month.split("-"))
    prior_month = f"{year - (month == 1):04d}-{(month - 2) % 12 + 1:02d}"
    choices = [current_month]
    if prior_month not in closed_months:
        choices.append(prior_month)
    period_key = f"fm_central_kardex_month_{current_month}"
    if period_key in st.session_state and st.session_state[period_key] not in choices:
        st.session_state[period_key] = current_month
    target_month = st.selectbox(
        "Competência da carga Kardex", choices, format_func=_br_month, key=period_key,
    )
    tokens = {k: state[k]["token"] for k in keys}
    previous = st.session_state.get(preview_key)
    if previous and (previous["tokens"] != tokens or previous.get("target") != target_month):
        st.session_state.pop(preview_key, None)
        previous = None
    if target_month in closed_months:
        st.session_state.pop(preview_key, None)
        st.warning("Esta competência já está encerrada.")
        return
    if st.button("Conferir Kardex consolidado", key="fm_preview_central_kardex"):
        try:
            with st.spinner("Unificando Kardex S2, EP e E2..."):
                parts = {k: central_feeds.load_parsed(k, tokens[k]) for k in keys}
                batch = history.merge_central_kardex(parts, tokens, current_month=target_month,
                                                      closed_months=closed_months)
            previous = {"tokens": tokens, "batch": batch, "target": target_month}
            st.session_state[preview_key] = previous
        except Exception as exc:
            st.session_state.pop(preview_key, None)
            st.error(f"Kardex não consolidado: {exc}")
            return
    if not previous:
        return
    batch = previous["batch"]
    meta = batch["meta"]
    if meta["competencias"] != [target_month]:
        st.warning("A competência mudou ou foi encerrada. Reabra a prévia.")
        return
    st.success(f"{len(batch['rows']):,} movimentos em uma base Kardex. Nenhuma base foi alterada.".replace(",", "."))
    recs = [{"Armazém": row["armazem"], "Registros": row["linhas"],
             "Período": row["inicio"] + " a " + row["fim"]}
            for row in meta["fontes_central"].values()]
    st.dataframe(pd.DataFrame(recs), width="stretch", hide_index=True)
    confirm = st.checkbox(
        "Confirmo a substituição apenas dos períodos acima, por armazém",
        key="fm_confirm_central_kardex_" + meta["import_id"],
    )
    if st.button("Aplicar Kardex consolidado", key="fm_apply_central_kardex", disabled=not confirm):
        try:
            with st.spinner("Gravando uma única base Kardex..."):
                for key in keys:
                    central_feeds.verify_current(key, tokens[key])
                if target_month in {str(month)[:7] for month in read_closed_months()}:
                    raise ValueError("A competência já está encerrada. A base anterior foi preservada.")
                store.save_import(batch)
                for key in keys:
                    central_feeds.mark_applied(key, state[key], meta["fontes_central"][key]["linhas"])
            st.session_state.pop(preview_key, None)
            _reload()
            st.session_state.fm_mov_flash = "Kardex consolidado aplicado à Análise de Movimentações."
            st.rerun()
        except Exception as exc:
            _reload()
            st.error(f"Não foi possível confirmar a aplicação: {exc}")


def _import_controls(imports, model=None):
    st.markdown("**01 · IMPORTAR OU ATUALIZAR KARDEX**")
    st.caption("Importe arquivos XLSX/XLTX ou uma base histórica ZIP consolidada. Cada atualização afeta somente os meses e armazéns informados no próprio arquivo: o histórico S2 e outros armazéns ficam preservados quando não fizerem parte da importação.")
    st.info("Para acrescentar EP, 20 e E2 de janeiro a outubro, envie a base histórica consolidada ZIP. O sistema identificará os três armazéns e suas competências automaticamente. Verifique a prévia e confirme a importação uma única vez.")
    epoch = st.session_state.get("fm_mov_upload_epoch", 0)
    with st.expander("CONTINGÊNCIA MANUAL", expanded=False):
        files = st.file_uploader("Relatórios KARDEX", type=["xlsx", "xltx", "zip"], accept_multiple_files=True,
                                 key=f"fm_mov_uploads_{epoch}")
    if files:
        try:
            parsed, preview, seen = [], [], set()
            for file in files:
                file_name = file.name
                item = _parse_import(file.getvalue(), file_name)
                meta = item["meta"]
                if meta["sha256"] in seen:
                    raise ValueError("O mesmo arquivo foi selecionado mais de uma vez. Mantenha apenas uma cópia.")
                seen.add(meta["sha256"])
                start = date.fromisoformat(meta["periodo_inicio"])
                if not meta.get("periodo_informado") and not meta.get("coberturas_arquivo"):
                    start = start.replace(day=1)
                end = date.fromisoformat(meta["periodo_fim"])
                with st.expander("CONFERIR PERÍODO · " + file_name):
                    st.caption("Confirme o período extraído no sistema. Os armazéns são identificados nos próprios registros.")
                    if meta.get("coberturas_arquivo"):
                        st.caption("Base consolidada com competências declaradas no manifesto. Meses sem lançamentos são preservados como cobertura com 0 registros. O período de cada armazém não será inferido a partir da data do último movimento.")
                    else:
                        a, b = st.columns(2)
                        with a:
                            start = st.date_input("Início do relatório completo", value=start, format="DD/MM/YYYY", key="fm_mov_from_" + meta["sha256"])
                        with b:
                            end = st.date_input("Dados até", value=end, format="DD/MM/YYYY", key="fm_mov_until_" + meta["sha256"])
                item = history.prepare_import(item, start.isoformat(), end.isoformat())
                parsed.append(item)
                scopes = {(s["competencia"], s["armazem"]) for s in item["meta"]["escopos"]}
                replaced = 0
                if model is not None and not model["frame"].empty:
                    replaced = sum((r.data[:7], r.armazem) in scopes for r in model["frame"].itertuples())
                preview.append({"Arquivo": file_name, "Armazéns": ", ".join(item["meta"]["armazens"]),
                                "Competências abrangidas": ", ".join(m[5:] + "/" + m[:4] for m in item["meta"]["competencias"]),
                                "Dados até": end.strftime("%d/%m/%Y"), "Novos registros": len(item["rows"]),
                                "Registros atuais no recorte": replaced})
            history.validate_batch(parsed)
            active_warehouses = sorted({warehouse for item in parsed for warehouse in item["meta"]["armazens"]})
            st.caption("Armazéns identificados nos novos arquivos: " + ", ".join(active_warehouses))
            if "S2" not in active_warehouses:
                st.caption("Preservação confirmada: o armazém S2 não faz parte desta substituição.")
        except Exception as exc:
            st.error(f"Confira os arquivos antes de importar: {exc}")
            return
        st.markdown("**PRÉVIA DA SUBSTITUIÇÃO**")
        st.dataframe(pd.DataFrame(preview), hide_index=True, width="stretch",
                     height=_grid_height(len(preview), 550))
        st.info("Cada mês e armazém da prévia passará a usar exclusivamente o novo KARDEX, inclusive quando um lançamento antigo não constar mais no arquivo. As versões anteriores ficam registradas no histórico.")
        if st.button("IMPORTAR E SUBSTITUIR PERÍODOS", type="primary", key="fm_mov_commit_import"):
            try:
                with st.spinner("Gravando e conferindo os arquivos KARDEX..."):
                    known = store.list_imports()
                    saved = unchanged = 0
                    for item in parsed:
                        result = store.save_import(item, known)
                        saved += result["saved"]; unchanged += not result["saved"]
                        known = [k for k in known if k["chave"] != result["key"]]
                        known.append({"chave": result["key"], "meta": result["meta"]})
                _reload()
                st.session_state.fm_mov_upload_epoch = epoch + 1
                st.session_state.fm_mov_flash = f"{saved} arquivo(s) gravado(s) e ativado(s); {unchanged} já eram a versão vigente."
                st.rerun()
            except Exception as exc:
                _reload()
                st.error(f"Não foi possível concluir a importação: {exc}. Os arquivos que concluíram a gravação permanecem registrados. Reenvie a seleção para concluir os demais sem duplicação.")


def _warehouse_registry_overview(model) -> pd.DataFrame:
    """Resumo de armazéns ativos e pendentes, sem confundir cobertura com movimento."""
    frame = model.get("frame", pd.DataFrame())
    coverage = model.get("coverage_metas") or []
    current = {str(item["armazem"]) for item in coverage}
    if not frame.empty:
        current.update(str(value) for value in frame["armazem"].unique() if value)
    expected = {"S2", "EP", "20", "E2"}
    order = {"S2": 0, "EP": 1, "20": 2, "E2": 3}
    result = []
    for warehouse in sorted(current | expected, key=lambda w: (order.get(w, 100), w)):
        months = {item["competencia"] for item in coverage if str(item["armazem"]) == warehouse}
        periods = [item for item in coverage if str(item["armazem"]) == warehouse]
        relevant = frame.loc[frame["armazem"] == warehouse] if not frame.empty else frame
        total = len(relevant)
        latest = relevant["data"].max() if total else None
        result.append({
            "Armazém": warehouse,
            "Situação": "ATIVO" if months else "PENDENTE DE IMPORTAÇÃO",
            "Competências registradas": len(months),
            "Cobertura até": date.fromisoformat(max(p["periodo_fim"] for p in periods)).strftime("%d/%m/%Y") if periods else "NI",
            "Última movimentação": date.fromisoformat(str(latest)).strftime("%d/%m/%Y") if latest is not None else "SEM MOVIMENTAÇÕES",
            "Registros vigentes": total,
        })
    return pd.DataFrame(result)


def _import_registry(model):
    st.markdown("**02 · SITUAÇÃO DOS ARMAZÉNS**")
    st.caption("A cobertura representa o período declarado no relatório; a última movimentação pode ser anterior sem indicar erro. Armazéns pendentes não são contados como saldo ou baixa zero.")
    warehouses = _warehouse_registry_overview(model)
    st.dataframe(warehouses, hide_index=True, width="stretch",
                 height=_grid_height(len(warehouses), 550))
    st.markdown("**03 · BASES VIGENTES POR MÊS E ARMAZÉM**")
    grouped = {}
    for meta in model.get("coverage_metas", []):
        grouped.setdefault((meta["competencia"], meta["armazem"]), []).append(meta)
    rows = []
    for (month, warehouse), sources in sorted(grouped.items(), key=lambda pair: (-int(pair[0][0].replace("-", "")), pair[0][1])):
        frame = model["frame"]
        amount = int(((frame["competencia"] == month) & (frame["armazem"] == warehouse)).sum()) if not frame.empty else 0
        periods = sorted({_br_date(m["periodo_inicio"]) + " a " + _br_date(m["periodo_fim"]) for m in sources})
        rows.append({"Competência": month[5:] + "/" + month[:4], "Armazém": warehouse,
                     "Registros vigentes": amount, "Cobertura declarada": " · ".join(periods),
                     "Arquivos em uso": " · ".join(dict.fromkeys(m["arquivo_nome"] for m in sources))})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                     height=_grid_height(len(rows), 550))
    with st.expander("04 · HISTÓRICO DE IMPORTAÇÕES E VERSÕES SUBSTITUÍDAS"):
        recorded = []
        for item in reversed(model.get("import_registry", [])):
            updated = item["importado_em"]
            if updated:
                updated = datetime.fromisoformat(updated.replace("Z", "+00:00")).astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y %H:%M")
            recorded.append({"Arquivo": item["arquivo"], "Situação": item["status"], "Armazéns": ", ".join(item["armazens"]),
                             "Competências": ", ".join(m[5:] + "/" + m[:4] for m in item["competencias"]),
                             "Registros no arquivo": item["lancamentos"], "Registros em uso": item["lancamentos_ativos"], "Importado em": updated})
        if recorded:
            st.dataframe(pd.DataFrame(recorded), hide_index=True, width="stretch",
                         height=_grid_height(len(recorded), 550))
        else:
            st.caption("Não há versões anteriores importadas.")
        st.caption("VIGENTE: arquivo em uso. PARCIALMENTE SUBSTITUÍDO: continua em uso em outros meses ou armazéns. SUBSTITUÍDO: registros fora da análise atual. Reimportar uma versão anterior a torna vigente novamente nos meses e armazéns da prévia.")


def _period_warehouses(frame, coverage, month, mode):
    """Warehouse 20 is optional; its past loads do not create a current pending item."""
    def in_scope(value):
        if mode == "TODO O HISTÓRICO":
            return True
        if mode == "ACUMULADO DO ANO":
            return month[:4] + "-01" <= value <= month
        return value == month
    warehouses = set(frame["armazem"].unique()) | {m["armazem"] for m in coverage or []}
    if "20" in warehouses:
        actual = any(in_scope(value) for value in frame.loc[frame["armazem"].eq("20"), "competencia"].unique())
        declared = any(m["armazem"] == "20" and in_scope(m["competencia"]) for m in coverage or [])
        if not actual and not declared:
            warehouses.remove("20")
    return sorted(warehouses)


def _context(frame, imports, coverage=None):
    current_month = business_today().strftime("%Y-%m")
    if not is_admin(st.session_state):
        frame = frame.loc[frame["competencia"].eq(current_month)]
        covered = [m for m in coverage or [] if m["competencia"] == current_month]
        warehouses = _period_warehouses(frame, covered, current_month, "MÊS SELECIONADO")
        st.caption(f"Mês atual · {current_month[5:]}/{current_month[:4]}")
        selected = _multiselect("Armazéns", warehouses, "fm_mov_public_wh") if len(warehouses) > 1 else warehouses
        return frame.loc[frame["armazem"].isin(selected)] if selected else frame
    months = sorted({current_month} | set(frame["competencia"].unique())
                    | {m["competencia"] for m in coverage or []})
    requested = str(st.query_params.get("mes") or "")
    if "fm_mov_month" not in st.session_state:
        st.session_state.fm_mov_month = requested if requested in months else current_month
    if st.session_state.fm_mov_month not in months:
        st.session_state.fm_mov_month = current_month
    mode = st.session_state.get("fm_mov_period", "MÊS SELECIONADO")
    month = st.session_state.fm_mov_month
    modes = {"MÊS SELECIONADO": "Mensal", "ACUMULADO DO ANO": "Acumulado do ano", "TODO O HISTÓRICO": "Todo o histórico"}
    selected_warehouses = [w for w in st.session_state.get("fm_mov_warehouses", [])
                           if w in _period_warehouses(frame, coverage, month, mode)]
    label = f"PERÍODO E ARMAZÉM · {month[5:]}/{month[:4]} · {modes[mode]}"
    if selected_warehouses:
        label += " · " + ", ".join(selected_warehouses)
    with st.expander(label):
        first, second, third = st.columns([1.05, 1.5, 1])
        with first:
            month = st.selectbox("Competência analisada", months, format_func=lambda m:m[5:]+"/"+m[:4], key="fm_mov_month")
        with second:
            mode = st.selectbox("Período da análise", list(modes), key="fm_mov_period")
        with third:
            warehouses = _period_warehouses(frame, coverage, month, mode)
            if len(warehouses) > 1:
                chosen = _multiselect("Armazéns", warehouses, "fm_mov_warehouses")
            else:
                chosen = warehouses
                st.markdown("**ARMAZÉM**")
                st.write(warehouses[0] if warehouses else "—")
    selected_date = date.fromisoformat(month+"-01")
    if mode == "MÊS SELECIONADO":
        view = frame.loc[frame["competencia"] == month]
    elif mode == "ACUMULADO DO ANO":
        view = frame.loc[frame["competencia"].between(month[:4]+"-01", month)]
    else:
        view = frame
    if str(st.query_params.get("mes") or "") != month:
        st.query_params["mes"] = month
    if chosen:
        view = view.loc[view["armazem"].isin(chosen)]
    coverage_end = max((str((i.get("meta") or {}).get("periodo_fim") or "") for i in imports), default="")
    if coverage is not None:
        covered = [m for m in coverage if mode == "TODO O HISTÓRICO" or
                   (m["competencia"] == month if mode == "MÊS SELECIONADO" else month[:4] + "-01" <= m["competencia"] <= month)]
        selected = chosen or warehouses
        ends = {warehouse: max((m["periodo_fim"] for m in covered if m["armazem"] == warehouse), default="") for warehouse in selected}
        coverage_end = min(ends.values(), default="")
        # A base legada pode não ter manifesto separado. Uma linha real no
        # recorte já comprova a presença da carga opcional.
        if "20" in ends and not ends["20"]:
            optional_rows = view.loc[view["armazem"].eq("20"), "data"]
            if not optional_rows.empty:
                ends["20"] = str(optional_rows.max())
        missing = [warehouse for warehouse, end in ends.items() if not end]
        if missing:
            st.warning("Sem fonte Kardex no recorte: " + ", ".join(missing) + ".")
        if covered:
            with st.expander("Cobertura das fontes"):
                for warehouse, end in ends.items():
                    st.caption(warehouse + ": " + (date.fromisoformat(end).strftime("até %d/%m/%Y")
                                                     if end else "sem arquivo no período"))
    if coverage_end and coverage_end[:7] == month and month != current_month:
        if selected_date.month == 12:
            next_month = date(selected_date.year+1, 1, 1)
        else:
            next_month = date(selected_date.year, selected_date.month+1, 1)
        from datetime import timedelta
        if coverage_end < (next_month - timedelta(days=1)).isoformat():
            st.caption(f"PERÍODO PARCIAL · histórico disponível até {date.fromisoformat(coverage_end).strftime('%d/%m/%Y')}.")

    return view.copy()


def _overview_group_totals(classified: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Exibe todos os grupos cadastrados, inclusive sem movimentos no período."""
    summary = mv.summarize(classified, ["grupo_usuario"]).rename(
        columns={"grupo_usuario": "Grupo"}
    )
    active = set(summary["Grupo"].tolist())
    missing = []
    for group in config.get("grupos", []):
        if group["nome"] not in active:
            missing.append({
                "Grupo": group["nome"], "tes_distintas": 0, "lancamentos": 0,
                "produtos": 0, "valor_entrada": 0.0, "valor_saida": 0.0,
                "liquido_valor": 0.0,
            })
    if missing:
        summary = pd.concat([summary, pd.DataFrame(missing)], ignore_index=True)
    order = {item["nome"]: index for index, item in enumerate(config.get("grupos", []))}
    order[groups.UNASSIGNED] = len(order)
    if not summary.empty:
        summary = (summary.assign(_order=summary["Grupo"].map(order).fillna(len(order)))
                   .sort_values(["_order", "Grupo"], kind="stable")
                   .drop(columns="_order").reset_index(drop=True))
    return summary


def _overview_movements(selected: pd.DataFrame, token: str, *,
                        heading: str = "04 · MOVIMENTAÇÕES DA TES") -> pd.DataFrame:
    """Detalhamento reutilizável na consulta hierárquica ou por OP."""
    ordered = selected.sort_values(
        ["data", "codigo", "linha_origem", "id_registro"],
        ascending=[False, True, True, True], kind="stable",
    )
    st.markdown("**" + heading + "**")
    size = 100
    pages = max(1, math.ceil(len(ordered) / size))
    if pages > 1:
        page = st.number_input("Página das movimentações", min_value=1, max_value=pages,
                               value=1, step=1, key="fm_mov_overview_page_" + token)
    else:
        page = 1
    visible = ordered.iloc[(page - 1) * size:page * size]
    shown = pd.DataFrame({
        "Data": pd.to_datetime(visible["data"]).dt.date,
        "Código": visible["codigo"], "Produto": visible["descricao"],
        "Armazém": visible["armazem"], "TES": visible["tes"],
        "Grupo": visible["grupo_usuario"], "Subgrupo": visible["subgrupo_usuario"],
        "Entrada (R$)": visible["valor_entrada"], "Saída (R$)": visible["valor_saida"],
        "AE original": visible["ae_original"], "Descrição TES": visible["descricao_tes"],
        "Tipo do material": visible["tipo_analise"], "Documento": visible["documento"],
    })
    event = st.dataframe(
        shown, hide_index=True, width="stretch",
        height=_grid_height(len(visible), 630),
        key=f"fm_mov_overview_mov_{token}_{page}",
        on_select="rerun", selection_mode="single-row",
        column_config={
            "Data": st.column_config.DateColumn(format="DD/MM/YYYY"),
            "Entrada (R$)": st.column_config.NumberColumn(format="%.2f"),
            "Saída (R$)": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    position = _picked_index(event, len(visible))
    if position is not None:
        with st.expander("DETALHAMENTO DO REGISTRO", expanded=True):
            _detail(visible.iloc[position])
        return visible.iloc[[position]].copy()
    return selected


def _overview_group_details(group_rows: pd.DataFrame, group_name: str,
                            token: str, group_index: int) -> tuple[pd.DataFrame, str]:
    st.markdown("**02 · SUBGRUPOS DE " + group_name + "**")
    subgroups = mv.summarize(group_rows, ["subgrupo_usuario"]).rename(
        columns={"subgrupo_usuario": "Subgrupo"}
    )
    sub_event = _table(
        subgroups[["Subgrupo", "tes_distintas", "lancamentos", "produtos",
                   "valor_entrada", "valor_saida", "liquido_valor"]],
        key=f"fm_mov_overview_subgroups_{token}_{group_index}",
        on_select="rerun", height=_grid_height(len(subgroups), 380),
    )
    sub_index = _picked_index(sub_event, len(subgroups))
    if sub_index is None:
        st.caption("Selecione um subgrupo para ver os lançamentos.")
        return group_rows, f"GRUPO: {group_name}"
    sub_name = str(subgroups.iloc[sub_index]["Subgrupo"])
    sub_rows = group_rows.loc[group_rows["subgrupo_usuario"] == sub_name]
    codes = sorted(sub_rows["tes"].unique())
    chosen_tes = st.selectbox("TES (opcional)", ["Todas"] + codes,
                              key=f"fm_mov_tes_filter_{token}_{group_index}_{sub_index}")
    selected = sub_rows if chosen_tes == "Todas" else sub_rows.loc[sub_rows["tes"] == chosen_tes]
    selected_records = _overview_movements(
        selected, f"{token}_{group_index}_{sub_index}_{chosen_tes}", heading="Lançamentos · " + sub_name
    )
    scope_label = f"{group_name} · {sub_name}"
    return selected_records, scope_label if chosen_tes == "Todas" else f"{scope_label} · TES {chosen_tes}"


def _overview_scope_cards(slot, frame: pd.DataFrame, scope_label: str) -> None:
    """Os cards refletem somente o nível mais profundo selecionado."""
    with slot.container():
        cards([
            ("ENTRADAS DO KARDEX", cash(frame["valor_entrada"].sum())),
            ("SAÍDAS DO KARDEX", cash(frame["valor_saida"].sum())),
            ("VARIAÇÃO DO PERÍODO", cash(frame["liquido_valor"].sum())),
        ])
        st.caption(
            f"{scope_label} · {count(len(frame))} movimentos · "
            f"{count(frame['codigo'].nunique())} produtos · "
            f"{count(frame['tes'].nunique())} TES distintas."
        )



def _show_missing_tes(frame: pd.DataFrame, token: str) -> None:
    unknown = frame["descricao_tes"].eq("NI - TES não localizada no cadastro")
    total = int(unknown.sum())
    if not total:
        return
    if not st.toggle(
        f"Ver {count(total)} movimentações com TES sem descrição",
        key=f"fm_mov_missing_tes_{token}",
    ):
        return
    st.caption("A descrição está ausente no cadastro. As movimentações continuam nos totais e grupos vigentes.")
    missing = frame.loc[unknown].sort_values("data", ascending=False, kind="stable")
    page_size = 100
    max_pages = max(1, (len(missing) + page_size - 1) // page_size)
    page = int(st.number_input("Página", min_value=1, max_value=max_pages, value=1, step=1,
                               key=f"fm_mov_missing_tes_page_{token}")) if max_pages > 1 else 1
    columns = {"data": "Data", "tes": "TES", "codigo": "Produto", "armazem": "Armazém",
               "documento": "Documento", "ae_original": "OP / AE original"}
    table = missing.iloc[(page - 1) * page_size:page * page_size][list(columns)].rename(columns=columns)
    table["Data"] = pd.to_datetime(table["Data"]).dt.date
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"Data": st.column_config.DateColumn(format="DD/MM/YYYY")})

def _overview(frame, token):
    # Reserva a posição dos cards antes das tabelas; preenche depois das
    # seleções para mostrar o recorte corrente no alto do Resumo.
    cards_slot = st.empty()
    scope_frame = frame
    scope_label = "TOTAL DO KARDEX"
    st.markdown("**Grupos**")
    try:
        config = _groups_read()
    except Exception as exc:
        _overview_scope_cards(cards_slot, frame, scope_label)
        st.error(f"Não foi possível carregar os grupos cadastrados: {exc}")
        return
    classified = conditions.classify(frame, config)
    # Ao alterar grupos/condições em Cadastros, descartar seleções antigas
    # para que os checkboxes jamais apontem para outro grupo por posição.
    selection_token = token + "_" + hashlib.sha256(
        json.dumps(config, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:10]
    summary = _overview_group_totals(classified, config)
    if summary.empty:
        _overview_scope_cards(cards_slot, frame, scope_label)
        st.info("Nenhum grupo com movimentações neste período.")
        return

    groups_table = summary[["Grupo", "tes_distintas", "lancamentos", "produtos",
                            "valor_entrada", "valor_saida", "liquido_valor"]]
    group_event = _table(groups_table, key=f"fm_mov_overview_groups_{selection_token}",
                         on_select="rerun", height=_grid_height(len(summary), 380))
    group_index = _picked_index(group_event, len(summary))
    if group_index is None:
        st.caption("Selecione um grupo acima para carregar os subgrupos.")
    else:
        group_name = str(summary.iloc[group_index]["Grupo"])
        group_rows = classified.loc[classified["grupo_usuario"] == group_name]
        scope_frame = group_rows
        scope_label = f"GRUPO: {group_name}"
        if group_rows.empty:
            st.info("Este grupo não possui movimentações no período selecionado.")
        else:
            scope_frame, scope_label = _overview_group_details(
                group_rows, group_name, selection_token, group_index
            )
    _overview_scope_cards(cards_slot, scope_frame, scope_label)
    if st.toggle("Detalhes do período", key=f"fm_mov_period_details_{token}"):
        _show_missing_tes(frame, token)
        monthly = mv.summarize(frame, ["competencia"]).sort_values("competencia")
        _table(monthly[["competencia", "lancamentos", "valor_entrada",
                        "valor_saida", "liquido_valor"]])


def _ops(frame, token):
    """Todas as OPs identificadas, com as movimentações abertas na mesma aba."""
    summary = mv.summarize_ops(frame)
    linked = frame.loc[frame["op_identificada"] != ""]
    cards([("OPS IDENTIFICADAS", count(len(summary))),
           ("MOVIMENTOS COM OP", count(len(linked))),
           ("SAÍDAS KARDEX COM OP", cash(linked["valor_saida"].sum()))])
    if summary.empty:
        st.info("Nenhuma movimentação com OP no recorte selecionado.")
        return
    key = "fm_mov_op_table_" + token
    selected = _table(summary[[
        "op_identificada", "lancamentos", "produtos", "documentos",
        "primeira_data", "ultima_data", "valor_entrada", "valor_saida",
    ]], key=key, on_select="rerun", height=650)
    index = _picked_index(selected, len(summary))
    if index is None:
        st.caption("Selecione uma OP na tabela para visualizar suas movimentações e baixas.")
        return
    chosen_op = str(summary.iloc[index]["op_identificada"])
    subset = linked.loc[linked["op_identificada"] == chosen_op]
    try:
        classified = conditions.classify(subset, _groups_read())
    except Exception as exc:
        st.error(f"Não foi possível classificar os registros da OP: {exc}")
        return
    _overview_movements(
        classified, token + "_" + hashlib.sha256(chosen_op.encode("utf-8")).hexdigest()[:10],
        heading="MOVIMENTAÇÕES DA OP " + chosen_op,
    )


def _detail(row):
    band("REGISTRO ORIGINAL", row["codigo"] + " · " + row["descricao"],
         "Rastreabilidade das informações existentes no KARDEX, sem classificação gerencial.")
    a, b, c = st.columns(3)
    with a:
        st.write("**DATA:** " + date.fromisoformat(row["data"]).strftime("%d/%m/%Y"))
        st.write("**TES:** " + row["tes"])
        st.write("**DESCRIÇÃO TES:** " + row["descricao_tes"])
        st.write("**DOCUMENTO:** " + row["documento"])
    with b:
        st.write("**ARMAZÉM:** " + row["armazem"])
        st.write("**TIPO DO MATERIAL (ANÁLISE):** " + row.get("tipo_analise", row["tipo"]))
        if row.get("tipo_analise", row["tipo"]) != row["tipo"]:
            st.caption("Tipo original do KARDEX: " + row["tipo"] + " · reclassificado como II apenas nesta análise.")
        st.write("**GRUPO:** " + row.get("grupo_usuario", groups.UNASSIGNED))
        st.write("**SUBGRUPO:** " + row.get("subgrupo_usuario", groups.UNASSIGNED))
        st.write("**CC / CR:** " + (row["cc_identificado"] or "—"))
    with c:
        st.write("**AE ORIGINAL:**")
        st.code(row["ae_original"], language=None)
        st.write("**OP:** " + (row["op_identificada"] or "—"))
    st.write(f"**ENTRADA:** {quantity(row['qtd_entrada'])} {row['um']} · {cash(row['valor_entrada'])}")
    st.write(f"**SAÍDA:** {quantity(row['qtd_saida'])} {row['um']} · {cash(row['valor_saida'])}")
    st.caption(f"Arquivo: {row['arquivo_origem']} · linha {int(row['linha_origem'])}.")


def _catalog_saved(message):
    st.session_state.fm_mov_catalog_flash = message
    st.rerun()


def _catalog(frame):
    """Cadastros persistidos: grupos e TES, condições futuras, catálogo original."""
    catalog = mv.rules()["tes"]
    available = set(catalog) | set(str(code) for code in frame["tes"].unique())
    try:
        config = _groups_read()
        config = groups.validated(config, available)
    except Exception as exc:
        st.error(f"Não foi possível acessar as configurações dos grupos: {exc}. Nenhuma alteração foi realizada.")
        return

    flash = st.session_state.pop("fm_mov_catalog_flash", None)
    if flash:
        st.success(flash)

    st.markdown("**Criar grupo de TES**")
    st.caption("Cada TES pertence a um único grupo; a mesma movimentação nunca é somada em dois grupos.")
    create_revision = st.session_state.get("fm_mov_group_create_revision", 0)
    with st.form(f"fm_mov_group_create_{create_revision}"):
        name = st.text_input("Nome do novo grupo", placeholder="Ex.: Produção, devoluções, compras")
        if st.form_submit_button("Criar grupo", type="primary"):
            try:
                _groups_commit(groups.create_group(config, name, known_tes=available), available)
            except Exception as exc:
                st.error(f"Não foi possível criar o grupo: {exc}")
            else:
                st.session_state.fm_mov_group_create_revision = create_revision + 1
                _catalog_saved("Grupo criado.")

    st.markdown("**Grupos cadastrados**")
    if not config["grupos"]:
        st.info("Nenhum grupo cadastrado. Crie o primeiro grupo e selecione as TES que o compõem.")
    owner = {code: group["id"] for group in config["grupos"] for code in group["tes"]}
    for group in config["grupos"]:
        group_id = group["id"]
        expanded_label = f"{group['nome']} · {len(group['tes'])} TES"
        with st.expander(expanded_label):
            others = {code for code, assigned in owner.items() if assigned != group_id}
            options = sorted(available - others)
            with st.form("fm_mov_group_edit_" + group_id):
                rename = st.text_input("Nome do grupo", value=group["nome"], key="fm_mov_group_name_" + group_id)
                selected = st.multiselect(
                    "TES vinculadas", options, default=group["tes"],
                    format_func=lambda code: code + " | " + catalog.get(code, {}).get("descricao", "NI"),
                    key="fm_mov_group_tes_" + group_id,
                )
                if st.form_submit_button("Salvar grupo", type="primary"):
                    try:
                        updated = groups.assign_group(config, group_id, selected,
                                                       name=rename, known_tes=available)
                        _groups_commit(updated, available)
                        _catalog_saved("Grupo e TES salvos.")
                    except Exception as exc:
                        st.error(f"Não foi possível salvar o grupo: {exc}")
            st.caption("Para excluir, confirme abaixo. As TES serão liberadas para outro grupo e nenhum registro será removido.")
            confirm = st.checkbox("Confirmar exclusão do grupo", key="fm_mov_group_confirm_" + group_id)
            if st.button("Excluir grupo", disabled=not confirm,
                         key="fm_mov_group_delete_" + group_id):
                try:
                    updated = groups.delete_group(config, group_id, known_tes=available)
                    _groups_commit(updated, available)
                    _catalog_saved("Grupo excluído. As TES permanecem no Kardex.")
                except Exception as exc:
                    st.error(f"Não foi possível excluir o grupo: {exc}")

    st.markdown("**Prioridade das condições**")
    st.caption("A primeira condição atendida define o subgrupo.")
    from kardex_conditions import SETTA_TEMPLATES, TEMPLATES, TEMPLATE_BY_RULE
    profile = config.get("planilha_setta")
    templates = SETTA_TEMPLATES if profile else TEMPLATES
    if profile:
        st.caption(f"Regras da planilha desde {_br_date(profile['inicio'])} · "
                   f"{len(profile['codigos_consumo'])} produtos marcados como consumo para 520/550.")
        st.caption("Prioridade fixa a partir de 01/12/2026: saídas TES 520/550/699/999 "
                   "com OP na AE → CONSUMO DE OP. TES 499 e 699/999 sem saída vinculada a OP "
                   "→ INVENTÁRIO (FLUXO DE ESTOQUE). Exceção: barras de cobre eletrolítico 520 "
                   "também são CONSUMO DE OP sem número de OP na AE.")
        st.caption("Adequações de dezembro: 35 códigos de consumo (TES 520/S2/CC600307); "
                   "020 tipo II/S2/CC600307 → MATERIAL DE CONSUMO; "
                   "040 PA/PI no S2 → PRODUÇÃO INTERNA; 564 tipo EP no armazém EP → CONSUMO DE EPI. "
                   "AJUSTE DE ESTOQUE apenas no S2; demais armazéns → DEMAIS AJUSTES.")
    unregistered = [
        item for item in templates
        if item["id"] not in {condition["id"] for condition in config["condicoes"]}
    ]
    if unregistered:
        with st.form("fm_mov_condition_restore"):
            rule_id = st.selectbox(
                "Reativar condição predefinida",
                [item["id"] for item in unregistered],
                format_func=lambda key: next(x["nome"] for x in unregistered if x["id"] == key)
            )
            if st.form_submit_button("Incluir regra", type="primary"):
                try:
                    updated = groups.add_predefined_condition(
                        config, rule_id, known_tes=available
                    )
                    _groups_commit(updated, available)
                    _catalog_saved("Regra incluída na fila.")
                except Exception as exc:
                    st.error(f"Não foi possível incluir a regra: {exc}")
    for priority, condition in enumerate(config["condicoes"], 1):
        template = TEMPLATE_BY_RULE.get(condition.get("regra", ""))
        with st.container(key="fm_mov_condition_row_" + condition["id"], border=True):
            info, up, down, delete = st.columns([6, 1, 1, 1.6], gap="small")
            with info:
                st.markdown(f"**{priority:02d} · {condition['nome']}**")
                st.caption(
                    template["criterio"] if template else
                    "Condição descritiva; critério automático ainda não definido"
                )
            with up:
                if st.button("↑", key="fm_mov_condition_up_" + condition["id"],
                             disabled=priority == 1, help="Subir prioridade"):
                    try:
                        _groups_commit(groups.move_condition(
                            config, condition["id"], -1, known_tes=available
                        ), available)
                        _catalog_saved("Prioridade atualizada.")
                    except Exception as exc:
                        st.error(f"Erro ao alterar a prioridade: {exc}")
            with down:
                if st.button("↓", key="fm_mov_condition_down_" + condition["id"],
                             disabled=priority == len(config["condicoes"]), help="Descer prioridade"):
                    try:
                        _groups_commit(groups.move_condition(
                            config, condition["id"], 1, known_tes=available
                        ), available)
                        _catalog_saved("Prioridade atualizada.")
                    except Exception as exc:
                        st.error(f"Erro ao alterar a prioridade: {exc}")
            with delete:
                with st.popover("Excluir"):
                    st.caption("Excluir esta condição interrompe sua aplicação, sem apagar movimentos.")
                    if st.button("Confirmar exclusão",
                                 key="fm_mov_condition_delete_" + condition["id"]):
                        try:
                            _groups_commit(groups.delete_condition(
                                config, condition["id"], known_tes=available
                            ), available)
                            _catalog_saved("Condição excluída.")
                        except Exception as exc:
                            st.error(f"Não foi possível excluir a condição: {exc}")
    with st.expander("Adicionar condição personalizada"):
        condition_revision = st.session_state.get("fm_mov_condition_create_revision", 0)
        with st.form(f"fm_mov_condition_create_{condition_revision}"):
            condition_name = st.text_input("Nome da nova condição")
            if st.form_submit_button("Cadastrar condição", type="primary"):
                try:
                    updated = groups.create_condition(
                        config, condition_name, known_tes=available
                    )
                    _groups_commit(updated, available)
                except Exception as exc:
                    st.error(f"Não foi possível cadastrar a condição: {exc}")
                else:
                    st.session_state.fm_mov_condition_create_revision = condition_revision + 1
                    _catalog_saved("Condição cadastrada.")

    with st.expander("Consultar catálogo de TES"):
        movements_by_code = frame.groupby("tes", sort=False).size().to_dict()
        rows = [
            {"TES": code, "Descrição TES": data["descricao"],
             "Grupo": groups.group_owner(config).get(code, groups.UNASSIGNED),
             "Movimentos": int(movements_by_code.get(code, 0))}
            for code, data in catalog.items()
        ]
        for code in sorted(available - set(catalog)):
            rows.append({"TES": code, "Descrição TES": "NI - TES não localizada no cadastro",
                         "Grupo": groups.group_owner(config).get(code, groups.UNASSIGNED),
                         "Movimentos": int(movements_by_code.get(code, 0))})
        st.dataframe(pd.DataFrame(rows).sort_values("TES", kind="stable"),
                     hide_index=True, width="stretch",
                     height=_grid_height(len(rows), 550))

def _exports(frame, model, token, *, include_history=True):
    if not is_admin(st.session_state):
        include_history = False
        month = business_today().strftime("%Y-%m")
        frame = frame.loc[frame["competencia"].eq(month)]
        token = _view_token(frame, "public-" + month)
    title = "EXPORTAR RELATÓRIOS" if include_history else "EXPORTAR REGISTROS DESTA CONSULTA"
    try:
        group_config = _groups_read()
        group_token = hashlib.sha256(json.dumps(
            group_config, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")).hexdigest()[:12]
    except Exception as exc:
        st.error(f"Não foi possível carregar os grupos cadastrados para exportação: {exc}")
        return
    excel_token = token + "_" + group_token
    with st.expander(title, expanded=include_history):
        columns = st.columns(2) if include_history else [st.container()]
        with columns[0]:
            st.markdown("**EXCEL DO PERÍODO**" if include_history else "**EXCEL DOS REGISTROS FILTRADOS**")
            st.caption(
                f"{count(len(frame))} registros · Grupos e TES (expansíveis) · "
                "Por OP (baixas expansíveis) · Movimentações (coluna Grupo incluída)."
            )
            if st.button("PREPARAR EXCEL DO RECORTE", key="fm_mov_prepare_excel"):
                with st.spinner("Preparando Excel com grupos, OPs e movimentações..."):
                    st.session_state.fm_mov_excel = (
                        excel_token, mv.export_excel(frame, group_config=group_config)
                    )
            prepared = st.session_state.get("fm_mov_excel")
            if prepared and prepared[0] == excel_token:
                st.download_button("BAIXAR EXCEL DO RECORTE", prepared[1],
                                   file_name="KARDEX_SETTA_Grupos_OP_Movimentacoes.xlsx",
                                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                   key="fm_mov_download_excel")
        if include_history:
            with columns[1]:
                st.markdown("**BASE HISTÓRICA COMPLETA**")
                st.caption("Base consolidada vigente, com os períodos e armazéns em uso, para backup ou reimportação.")
                if st.button("PREPARAR BASE HISTÓRICA COMPLETA", key="fm_mov_prepare_history"):
                    with st.spinner("Preparando a base histórica completa..."):
                        st.session_state.fm_mov_history = (model["token"], mv.export_history(model))
                prepared = st.session_state.get("fm_mov_history")
                if prepared and prepared[0] == model["token"]:
                    st.download_button("BAIXAR BASE HISTÓRICA", prepared[1], file_name="Base_Historica_KARDEX.zip",
                                       mime="application/zip", key="fm_mov_download_history")
            st.caption("O Excel contém os detalhes de todas as TES, OPs e movimentações do período e armazéns selecionados.")


def render_results(model, imports):
    scope = _context(model["frame"], imports, model.get("coverage_metas"))
    admin = is_admin(st.session_state)
    areas = AREAS if admin else [name for name in AREAS if name != "Cadastros"]
    area = st.session_state.get("fm_mov_area")
    # Reaproveita sessões antigas sem reabrir os menus descontinuados.
    area = {
        "Grupos e TES": "Visão geral",
        "TES e descrições": "Visão geral",
        "Movimentações": "Visão geral",
        "Classificação": "Cadastros",
        "Cadastro TES": "Cadastros",
    }.get(area, area)
    if area not in areas:
        area = areas[0]
    st.session_state.fm_mov_area = area
    navigation_key = "fm_mov_nav_area_" + str(AREAS.index(area))
    with st.container(key="fm_mov_navigation"):
        st.segmented_control("Funções da análise", areas, key=navigation_key, selection_mode="single",
                             default=area, required=True, on_change=_area_changed, args=(navigation_key,),
                             format_func=lambda value: AREA_LABELS.get(value, value),
                             label_visibility="collapsed", width="stretch")
    with section_surface("kardex", area):
        headers = {
            "Visão geral": ("01 · RESUMO", "RESULTADO POR GRUPOS TES",
                           "Grupos, subgrupos, TES e movimentações em uma única consulta."),
            "Por OP": ("02 · ORDENS DE PRODUÇÃO", "CONSULTA POR OP",
                       "Localize uma OP e consulte suas movimentações na própria tela."),
            "Cadastros": ("03 · CADASTROS", "GRUPOS, TES E SUBGRUPOS",
                          "Gerencie as TES e a fila de condições que define os subgrupos."),
            "Fontes e relatórios": ("04 · FONTES E RELATÓRIOS",
                                   "HISTÓRICO E EXPORTAÇÃO",
                                   "Registros originais, histórico de importações e relatórios completos."),
        }
        if area != "Visão geral":
            band(*headers[area])
        if area == "Fontes e relatórios":
            if admin:
                _import_registry(model)
            _exports(scope, model, _view_token(scope), include_history=admin)
            if admin and model["duplicates"]:
                st.caption(f"Importações sobrepostas: {count(model['duplicates'])} repetições reconhecidas, sem soma em duplicidade.")
            return
        view = _consultation_filters(scope, area) if area in FILTER_AREAS else scope
        if view.empty and area != "Cadastros":
            st.info("Nenhuma movimentação corresponde a esta consulta. Ajuste os filtros ou o período da análise.")
            return
        token = _view_token(view, area)
        if area == "Visão geral":
            _overview(view, token)
        elif area == "Por OP":
            _ops(view, token)
        elif area == "Cadastros":
            with st.container(key="fm_mov_catalog"):
                _catalog(view)


@st.fragment
def render_movement_analysis():
    """Filtros e seleção de linhas atualizam só o KARDEX, não o shell do app."""
    flash = st.session_state.pop("fm_mov_flash", None)
    if flash:
        st.success(flash)
    try:
        imports = _imports()
    except Exception as exc:
        st.error(f"Não foi possível carregar o histórico de movimentações: {exc}")
        st.button("RECARREGAR HISTÓRICO", key="fm_mov_retry", on_click=_reload)
        return
    if not imports:
        st.info("Para iniciar a análise, importe os relatórios KARDEX em CONFIGURAÇÕES → ALIMENTADORES → KARDEX.")
        return
    try:
        with st.spinner("Carregando o histórico de movimentações..."):
            tokens = tuple((i["chave"], i.get("atualizado_em", ""), i.get("meta") or {}) for i in imports)
            model = _model(tokens, mv.rules()["versao"] + history.VERSION)
    except Exception as exc:
        st.error(f"Não foi possível conferir os registros do histórico: {exc}")
        st.button("RECARREGAR HISTÓRICO", key="fm_mov_model_retry", on_click=_reload)
        return
    frame = model["frame"]
    if frame.empty:
        st.info("O histórico não possui movimentações.")
        if is_admin(st.session_state):
            _import_registry(model)
        return
    render_results(model, imports)


def render_kardex_feeder(*, current_month, read_closed_months):
    """Única tela de importação KARDEX, disponível em Configurações/Alimentadores."""
    band("ALIMENTADORES", "KARDEX",
         "Importação e substituição controlada por competência e armazém.")
    try:
        imports = _imports()
    except Exception as exc:
        st.error(f"Não foi possível consultar o histórico do KARDEX: {exc}")
        return
    model = None
    if imports:
        try:
            tokens = tuple((i["chave"], i.get("atualizado_em", ""),
                            i.get("meta") or {}) for i in imports)
            model = _model(tokens, mv.rules()["versao"] + history.VERSION)
        except Exception as exc:
            st.warning(f"Prévia de sobreposição indisponível: {exc}")
    _render_central_kardex(current_month, read_closed_months)
    _import_controls(imports, model)
    if model is not None:
        _import_registry(model)


def render_adjustments_feeder():
    """Valida Excel com marcação laranja e persiste as competências aprovadas."""
    band("ALIMENTADORES", "AJUSTES DE ESTOQUE CONFIRMADOS",
         "Somente os movimentos destacados em laranja entram na acurácia.")
    try:
        registry = adjustments.load_registry()
    except Exception as exc:
        st.error(f"Não foi possível carregar os ajustes confirmados: {exc}")
        return

    months = registry.get("meses") or {}
    if months:
        st.dataframe(
            pd.DataFrame([
                {"Competência": _br_month(month), "Ajustes confirmados": len(keys)}
                for month, keys in sorted(months.items(), reverse=True)
            ]),
            hide_index=True, use_container_width=True,
        )
    else:
        st.info("Ainda não existe competência com ajustes confirmados.")

    st.caption(
        "Use o Excel exportado em ANÁLISE DE MOVIMENTAÇÕES, aba Movimentações. "
        "Somente linhas com a célula G (Subgrupo = AJUSTE DE ESTOQUE) "
        "preenchida em laranja serão consideradas ajustes reais."
    )
    upload = st.file_uploader(
        "Relatório KARDEX com marcações laranja",
        type=["xlsx", "xltx"],
        key="fm_kardex_adjustment_upload",
    )
    if upload is None:
        return
    try:
        marked = adjustments.parse_orange_marked_excel(upload.getvalue())
        by_month = adjustments.group_by_month(marked)
    except Exception as exc:
        st.error(f"Não foi possível validar as marcações: {exc}")
        return
    if not marked:
        st.warning("O arquivo não contém movimentos de AJUSTE DE ESTOQUE em laranja.")
        return

    st.metric("Ajustes confirmados no Excel", len(marked))
    st.dataframe(
        pd.DataFrame(marked)[["data", "codigo", "armazem", "tes", "documento", "entrada", "saida"]].rename(
            columns={"data": "Data", "codigo": "Código", "armazem": "Armazém",
                     "tes": "TES", "documento": "Documento", "entrada": "Entrada (R$)",
                     "saida": "Saída (R$)"}
        ),
        hide_index=True, use_container_width=True, height=350,
    )
    try:
        imports = _imports()
        tokens = tuple((i["chave"], i.get("atualizado_em", ""),
                        i.get("meta") or {}) for i in imports)
        model = _model(tokens, mv.rules()["versao"] + history.VERSION)
        available = {
            adjustments.row_key(r.data, r.codigo, r.armazem, r.tes, r.documento)
            for r in model["frame"].itertuples(index=False)
        }
        missing = sorted(set(item["chave"] for item in marked) - available)
    except Exception as exc:
        st.error("A base KARDEX vigente não pôde ser conferida: " + str(exc))
        return
    if missing:
        st.error(
            f"{len(missing)} movimento(s) laranja não constam do KARDEX vigente. "
            "Atualize o alimentador KARDEX ou confira os documentos. "
            "Nenhuma confirmação será gravada."
        )
        st.dataframe(pd.DataFrame({"Movimentos sem correspondência": missing[:100]}),
                     hide_index=True)
        return
    scope = ", ".join(_br_month(month) + f" ({len(keys)})"
                      for month, keys in sorted(by_month.items()))
    st.warning(
        "A gravação substituirá apenas as confirmações das competências "
        + scope + ". Não altera movimentos originais nem períodos diferentes."
    )
    approved = st.checkbox(
        "CONFIRMO QUE AS CÉLULAS LARANJA INDICAM OS AJUSTES FÍSICOS REAIS",
        key="fm_confirm_orange_stock_adjustments",
    )
    if st.button(
        "GRAVAR AJUSTES CONFIRMADOS", type="primary",
        disabled=not approved, key="fm_save_orange_adjustments",
    ):
        try:
            saved = adjustments.save_registry(by_month)
            _groups_read.clear()
            st.session_state["fm_mov_flash"] = (
                f"Ajustes confirmados gravados para {len(by_month)} competência(s), "
                f"{sum(len(saved['meses'][m]) for m in by_month)} movimentos."
            )
            st.rerun()
        except Exception as exc:
            st.error("Falha ao confirmar os ajustes: " + str(exc))
