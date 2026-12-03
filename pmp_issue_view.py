"""Conferência gerencial por OP + material, com universo definido pelo PMP."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

import pandas as pd
import streamlit as st

import central_fechamento_data as central
import issue_check as check
import master_plan
import movements as mv
import ops_lot_source

ZERO = Decimal(0)
EPS = Decimal("0.000001")
EXCLUDED = {"010", "020", "040"}
KEYS = ("for001", "relatorio_geral", "ops")


def parse_plan(matrix):
    records = {}
    dates = {}
    conflicts = set()
    header = False
    for cells in matrix:
        if len(cells) < 20:
            continue
        if "ORDEM PRODU" in mv.normalized(cells[0]):
            header = True
            if ("CLIENTE" not in mv.normalized(cells[2])
                    or "FAT" not in mv.normalized(cells[17])
                    or "CARREGAMENTO" not in mv.normalized(cells[18])):
                raise ValueError("Cabeçalho PAINEL incompatível com o PMP validado.")
            continue
        op = master_plan.op_key(cells[0])
        if not op:
            continue
        item = {
            "cliente": master_plan._text(cells[2]),
            "descricao": master_plan._text(cells[3]),
            "faturamento": master_plan._date(cells[17]),
            "carregamento": master_plan._date(cells[18]),
            "patio": master_plan._days(cells[19]),
        }
        recent = max((datetime.strptime(item[k], "%d/%m/%Y")
                      for k in ("faturamento", "carregamento") if item[k] != "NI"),
                     default=datetime.min)
        if op in records:
            if any(v != "NI" and records[op][k] not in ("NI", v)
                   for k, v in item.items()):
                conflicts.add(op)
            if recent >= dates[op]:
                records[op] = {k: v if v != "NI" else records[op][k] for k, v in item.items()}
                dates[op] = recent
            else:
                records[op] = {k: v if v != "NI" else item[k] for k, v in records[op].items()}
        else:
            records[op], dates[op] = item, recent
    if not header or not records:
        raise ValueError("PAINEL sem cabeçalho ou OPs válidas.")
    return records, conflicts


def parse_ops(rows):
    """Lê toda a fonte atual; a regra TES não depende da lista fechada de RE/DE."""
    columns = {}
    amounts = defaultdict(Decimal)
    seen = set()
    lots = defaultdict(set)
    for sheet, line, cells, epoch in rows:
        header = ops_lot_source._detect_header(cells)
        if header is not None:
            columns[sheet] = header
            continue
        if sheet not in columns:
            continue
        col = columns[sheet]
        raw_op = cells.get(col["op"])
        raw_code = cells.get(col["codigo"])
        raw_tes = cells.get(col["tes"])
        if not any(check.text(v) for v in (raw_op, raw_code, raw_tes)):
            continue
        op = check.op_number(raw_op)
        code = mv.identifier(raw_code, 8)
        tes = mv.identifier(raw_tes, 3)
        if not op or not code or len(code) != 8 or not code.isdigit() or not tes.isdigit() or len(tes) != 3:
            raise ValueError(f"OPS: OP, código ou TES inválido na linha {line}.")
        seen.add(op)
        if tes in EXCLUDED:
            continue
        raw_qty = cells.get(col["quantidade"])
        if not check.text(raw_qty):
            raise ValueError(f"OPS: quantidade ausente na linha {line}.")
        qty = mv.decimal(raw_qty)
        amounts[op, code] += qty
        lot = ops_lot_source.lot(cells.get(col["lote"]))
        if lot:
            lots[op, code].add(lot)
    if not columns or not seen:
        raise ValueError("OPS sem cabeçalho ou movimentos válidos.")
    return amounts, seen, lots


def calculate(plan, conflicts, general, amounts, ops_seen, ops_lots):
    demand = defaultdict(dict)
    for r in general:
        op, code = r["op"], r["codigo"]
        if op not in plan:
            continue
        key = code or f"SEM_CODIGO_{r['linha_origem']}"
        item = demand[op].setdefault(key, {
            "codigo": code, "descricao": r.get("descricao", ""),
            "necessaria": ZERO, "atendida": ZERO, "conferida": ZERO, "lotes": set(),
        })
        needed = r["necessaria"]
        attended = r["atendida"]
        item["necessaria"] += needed
        item["atendida"] += attended
        if r.get("conferencia"):
            item["conferida"] += min(needed, attended)
        if r.get("lote"):
            item["lotes"].add(r["lote"])
    only_ops = defaultdict(set)
    for op, code in amounts:
        if op in plan and code not in demand.get(op, {}):
            only_ops[op].add(code)

    summary, details = [], []
    for op, context in plan.items():
        items = demand.get(op, {})
        total = len(items)
        sep = conf = low = pending_sep = pending_conf = pending_low = 0
        alerts = set()
        discrepancies = 0
        if op in conflicts:
            alerts.add("Conflito no PMP")
        if not total:
            alerts.add("Sem referência no Geral")
        if op not in ops_seen:
            alerts.add("Sem referência no OPS")
        for key, r in items.items():
            need, attended, checked = (r[k] for k in ("necessaria", "atendida", "conferida"))
            qty = amounts.get((op, key), ZERO)
            valid = bool(r["codigo"]) and need > ZERO
            separated = valid and attended + EPS >= need
            confirmed = separated and checked + EPS >= need
            issued = valid and qty + EPS >= need
            sep += int(separated)
            conf += int(confirmed)
            low += int(issued)
            pending_sep += int(valid and not separated)
            pending_conf += int(separated and not confirmed)
            pending_low += int(confirmed and not issued)
            flags = []
            if not valid:
                flags.append("Material sem código ou necessidade válida")
            else:
                if not separated:
                    flags.append("Pendente de separação")
                elif not confirmed:
                    flags.append("Pendente de conferência")
                if confirmed and not issued:
                    flags.append("Pendente de baixa")
                if EPS < qty < need - EPS:
                    flags.append("Baixa parcial")
                if qty > need + EPS:
                    flags.append("Baixa excedente")
                if qty > EPS and not confirmed:
                    flags.append("Baixa sem conferência")
                if qty < -EPS:
                    flags.append("Quantidade baixada negativa")
            difference = checked - qty
            discrepancy = ""
            if valid and abs(difference) > EPS:
                discrepancies += 1
                discrepancy = ("Falta de baixa" if difference > ZERO else "Baixa acima da conferência")
                if op not in ops_seen:
                    discrepancy += " · OP sem referência no OPS"
            alerts.update(flags)
            details.append({
                "OP": op, "Código": r["codigo"], "Material": r["descricao"],
                "Necessário": float(need), "Atendido": float(attended),
                "Conferido (inferido)": float(checked), "Baixado": float(qty),
                "Diferença": float(difference) if valid else None,
                "Inconsistência": discrepancy,
                "Pendente baixa": float(max(need-qty, ZERO)) if confirmed else None,
                "Lotes Geral": ", ".join(sorted(r["lotes"])),
                "Lotes OPS": ", ".join(sorted(ops_lots.get((op, key), set()))),
                "Resultado": " | ".join(flags) or "Regularizado",
            })
        for code in sorted(only_ops[op]):
            qty = amounts[op, code]
            if not qty:
                continue
            alerts.add("Baixa sem referência no Geral")
            details.append({"OP": op, "Código": code, "Baixado": float(qty),
                            "Lotes OPS": ", ".join(sorted(ops_lots.get((op, code), set()))),
                            "Inconsistência": "Baixa sem referência no Geral",
                            "Resultado": "Baixa sem referência no Geral"})
        shipped = any(context[k] != "NI" for k in ("faturamento", "carregamento"))
        summary.append({
            "OP": op, "Cliente": context["cliente"], "Descrição": context["descricao"],
            "DT FAT.": context["faturamento"], "DT CARREGAMENTO": context["carregamento"],
            "Dias parado pátio": context["patio"],
            "Itens totais": total if total else None,
            "Separados": sep if total else None, "Conferidos": conf if total else None,
            "Baixados": low if total else None, "% baixa": round(100*low/total, 2) if total else None,
            "Pend. separação": pending_sep if total else None,
            "Pend. conferência": pending_conf if total else None,
            "Pend. baixa": pending_low if total else None,
            "Inconsistências": discrepancies,
            "Sem referência Geral": not bool(total),
            "Sem referência OPS": op not in ops_seen,
            "Prioridade": "ALTA" if shipped and (pending_low or (total and low < total)) else "",
            "Resultado": " | ".join(sorted(alerts)) or "Regularizado",
        })
    return pd.DataFrame(summary), pd.DataFrame(details, columns=[
        "OP", "Código", "Material", "Necessário", "Atendido", "Conferido (inferido)",
        "Baixado", "Diferença", "Inconsistência", "Pendente baixa", "Lotes Geral",
        "Lotes OPS", "Resultado",
    ])


def states(keys=KEYS):
    if not keys:
        return ()
    raw = central.api_call("bundle_state", {"source_keys": list(keys), "derived_keys": []},
                           timeout=30).get("data") or {}
    by_key = {r["source_key"]: r for r in raw.get("sources") or []}
    tokens = []
    for key in keys:
        row = by_key.get(key, {})
        if not row.get("available") or row.get("status") != "ATUALIZADO":
            raise RuntimeError(f"Fonte {key} indisponível ou sem atualização concluída.")
        tokens.append((key, int(row["version"]), str(row.get("last_update_at") or "")))
    return tuple(tokens)


def parse_payload(key, payload):
    if payload["normalized"]:
        pack = payload["pack"]
        if key == "for001":
            frame = central.normalized_frame(pack, sheet_name="PAINEL")
            return parse_plan(frame.itertuples(index=False, name=None))
        if key == "relatorio_geral":
            return check.parse_general(central.normalized_frame(pack, sheet_contains="Geral"))
        return parse_ops(mv.normalized_xml_rows(pack))
    raw = payload["raw"]
    if key == "for001":
        matrix = ([cells.get(chr(65+i)) for i in range(20)]
                  for sheet, row, cells, epoch in mv._xml_rows(raw)
                  if sheet.strip().upper() == "PAINEL")
        return parse_plan(matrix)
    if key == "relatorio_geral":
        return check.parse_raw(raw, key)
    return parse_ops(mv._xml_rows(raw))


@st.cache_resource(max_entries=6, show_spinner=False)
def load_central(key, version, updated):
    payload, meta = central.download_preferred_source(key)
    actual = meta.get("source_version", meta.get("version"))
    if actual is None or int(actual) != version:
        raise RuntimeError(f"A fonte {key} mudou durante a leitura. Atualize a tela.")
    try:
        return parse_payload(key, payload)
    except ValueError:
        if not payload["normalized"]:
            raise
        raw, raw_meta = central.download_source(key)
        raw_version = raw_meta.get("source_version", raw_meta.get("version"))
        if raw_version is None or int(raw_version) != version:
            raise RuntimeError(f"A fonte {key} mudou durante a leitura do arquivo original.")
        return parse_payload(key, {"normalized": False, "raw": raw})


def load(tokens):
    data = {key: load_central(key, version, updated) for key, version, updated in tokens}
    return calculate(*data["for001"], data["relatorio_geral"], *data["ops"])


LABELS = {"for001": "Plano Mestre de Produção", "relatorio_geral": "Relatório Geral",
          "ops": "Relatório de OPs"}
MANUAL_KEY = "fm_pmp_manual_sources"
GEN_KEY = "fm_pmp_upload_generation"


def source_controls():
    manual = st.session_state.get(MANUAL_KEY, {})
    with st.expander("ATUALIZAR BASES PARA RECONFERÊNCIA"):
        st.caption("Envie uma ou mais bases atualizadas. As demais continuam na versão vigente da Central. "
                   "A substituição é integral apenas nesta sessão; não grava na Central.")
        generation = st.session_state.get(GEN_KEY, 0)
        with st.form("fm_pmp_upload_form"):
            uploads = {key: st.file_uploader(LABELS[key], type=["xlsx", "xltx"],
                                           key=f"fm_pmp_upload_{key}_{generation}")
                       for key in KEYS}
            apply = st.form_submit_button("APLICAR BASES E RECONFERIR", type="primary")
        if apply:
            try:
                if not any(f is not None for f in uploads.values()):
                    raise ValueError("Selecione ao menos um arquivo atualizado.")
                staged = dict(manual)
                with st.spinner("Validando os arquivos enviados..."):
                    for key, file in uploads.items():
                        if file is not None:
                            parsed = parse_payload(key, {"normalized": False, "raw": file.getvalue()})
                            staged[key] = {"name": file.name, "data": parsed}
                st.session_state[MANUAL_KEY] = staged
                st.session_state[GEN_KEY] = generation + 1
                st.session_state["fm_pmp_upload_notice"] = "Bases validadas e aplicadas à reconferência."
                st.rerun()
            except Exception as exc:
                st.error("Nenhuma base manual foi substituída: " + str(exc))
        for key, entry in manual.items():
            st.caption(f"{LABELS[key]} · MANUAL · {entry['name']}")
        a, b = st.columns(2)
        if a.button("RELER BASES DA CENTRAL", key="fm_pmp_refresh"):
            load_central.clear()
            st.rerun()
        if b.button("RESTAURAR BASES DA CENTRAL", key="fm_pmp_reset", disabled=not bool(manual)):
            st.session_state.pop(MANUAL_KEY, None)
            st.session_state[GEN_KEY] = generation + 1
            load_central.clear()
            st.rerun()
    notice = st.session_state.pop("fm_pmp_upload_notice", None)
    if notice:
        st.success(notice)
    return st.session_state.get(MANUAL_KEY, {})


def render():
    st.markdown("#### CONFERÊNCIA DE BAIXAS POR OP")
    manual = source_controls()
    try:
        with st.spinner("Cruzando as três fontes..."):
            central_keys = tuple(key for key in KEYS if key not in manual)
            tokens = states(central_keys)
            data = {key: load_central(key, version, updated) for key, version, updated in tokens}
            data.update({key: entry["data"] for key, entry in manual.items()})
            summary, details = calculate(*data["for001"], data["relatorio_geral"], *data["ops"])
            if states(central_keys) != tokens:
                raise RuntimeError("Uma fonte foi atualizada durante a conferência. Recarregue a tela.")
    except Exception as exc:
        st.error(f"Não foi possível consolidar as bases: {exc}")
        return
    source_labels = [f"{LABELS[key]} V{version} · {central.format_dt(updated)}"
                     for key, version, updated in tokens]
    source_labels += [f"{LABELS[key]} · MANUAL: {entry['name']}" for key, entry in manual.items()]
    st.caption(" | ".join(source_labels))
    st.caption("Contagem de códigos distintos por OP, com atendimento integral para os indicadores. "
               "Conferência inferida pela data e pelo atendimento. OPS: TES diferentes de 010, 020 e 040.")
    a, b = st.columns([2, 1])
    query = a.text_input("Pesquisar OP, cliente ou descrição", key="fm_pmp_query").strip()
    mode = b.selectbox("Exibir OPs", ["Todas", "Com divergência de quantidade", "Sem divergência",
                                    "Sem referência nas bases"], key="fm_pmp_mode_v2")
    view = summary.copy()
    if query:
        match = view[["OP", "Cliente", "Descrição"]].astype(str).apply(
            lambda s: s.str.contains(query, case=False, regex=False)).any(axis=1)
        view = view[match]
    if mode == "Com divergência de quantidade":
        view = view[view["Inconsistências"] > 0]
    elif mode == "Sem divergência":
        view = view[(view["Inconsistências"] == 0) & ~view["Sem referência Geral"] & ~view["Sem referência OPS"]]
    elif mode == "Sem referência nas bases":
        view = view[view["Sem referência Geral"] | view["Sem referência OPS"]]
    c1, c2, c3, c4 = st.columns(4)
    for col, label, field in zip((c1, c2, c3, c4),
                                 ("SOLICITADOS", "SEPARADOS", "CONFERIDOS", "BAIXADOS"),
                                 ("Itens totais", "Separados", "Conferidos", "Baixados")):
        col.metric(label, f"{int(view[field].sum()):,}".replace(",", "."))
    st.caption(f"{len(view)} OPs exibidas · {int(view['Sem referência Geral'].sum())} sem referência no Geral "
               f"· {int(view['Sem referência OPS'].sum())} sem referência no OPS.")
    view = view.sort_values(["Prioridade", "Inconsistências", "OP"], ascending=[False, False, True])
    columns = ["OP", "Cliente", "Descrição", "DT FAT.", "DT CARREGAMENTO", "Dias parado pátio",
               "Itens totais", "Separados", "Conferidos", "Baixados", "Inconsistências"]
    display = view[columns].rename(columns={"Itens totais": "Solicitados"})
    st.dataframe(display, hide_index=True, use_container_width=True)
    st.download_button("BAIXAR RESUMO CSV", display.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       "conferencia_pmp.csv", "text/csv", key="fm_pmp_export")
    st.markdown("#### INCONSISTÊNCIAS · CONFERIDO X BAIXADO")
    selected = details[details["OP"].isin(view["OP"])].copy()
    issues = selected[selected["Diferença"].notna() & (selected["Diferença"].abs() > float(EPS))].copy()
    st.caption("Diferença = quantidade conferida − quantidade baixada. Positivo: falta de baixa; "
               "negativo: baixa acima da conferência. OP ausente no OPS exige verificação adicional.")
    only = st.checkbox("Ocultar diferenças de OPs sem referência no OPS", key="fm_pmp_hide_missing")
    if only:
        issues = issues[~issues["OP"].isin(view.loc[view["Sem referência OPS"], "OP"])]
    st.write(f"**{len(issues)} produtos por OP com diferença de quantidade.**")
    detail_cols = ["OP", "Código", "Material", "Necessário", "Atendido", "Conferido (inferido)",
                   "Baixado", "Diferença", "Inconsistência"]
    st.dataframe(issues[detail_cols], hide_index=True, use_container_width=True)
    st.download_button("BAIXAR INCONSISTÊNCIAS CSV",
                       issues[detail_cols].to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       "inconsistencias_conferido_baixado.csv", "text/csv", key="fm_pmp_issues_export")
    with st.expander("MATERIAIS SEM REFERÊNCIA NO RELATÓRIO GERAL"):
        unmatched = selected[selected["Inconsistência"] == "Baixa sem referência no Geral"]
        st.caption("Não entram no total solicitado nem na diferença de conferência: não há necessidade conhecida.")
        st.dataframe(unmatched[["OP", "Código", "Baixado", "Lotes OPS"]], hide_index=True, use_container_width=True)
    with st.expander("CONSULTAR TODOS OS MATERIAIS DE UMA OP"):
        if not view.empty:
            op = st.selectbox("OP", view["OP"].tolist(), key="fm_pmp_detail")
            st.dataframe(selected[selected["OP"] == op][detail_cols + ["Lotes Geral", "Lotes OPS"]],
                         hide_index=True, use_container_width=True)
