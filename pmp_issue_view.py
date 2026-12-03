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
            alerts.update(flags)
            details.append({
                "OP": op, "Código": r["codigo"], "Material": r["descricao"],
                "Necessário": float(need), "Atendido": float(attended),
                "Conferido (inferido)": float(checked), "Baixado": float(qty),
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
            "Prioridade": "ALTA" if shipped and (pending_low or (total and low < total)) else "",
            "Resultado": " | ".join(sorted(alerts)) or "Regularizado",
        })
    return pd.DataFrame(summary), pd.DataFrame(details)


def states():
    raw = central.api_call("bundle_state", {"source_keys": list(KEYS), "derived_keys": []},
                           timeout=30).get("data") or {}
    by_key = {r["source_key"]: r for r in raw.get("sources") or []}
    tokens = []
    for key in KEYS:
        row = by_key.get(key, {})
        if not row.get("available") or row.get("status") != "ATUALIZADO":
            raise RuntimeError(f"Fonte {key} indisponível ou sem atualização concluída.")
        tokens.append((key, int(row["version"]), str(row.get("last_update_at") or "")))
    return tuple(tokens)


@st.cache_resource(max_entries=2, show_spinner=False)
def load(tokens):
    data = {}
    for key, version, updated in tokens:
        payload, meta = central.download_preferred_source(key)
        actual = meta.get("source_version", meta.get("version"))
        if actual is None or int(actual) != version:
            raise RuntimeError(f"A fonte {key} mudou durante a leitura. Atualize a tela.")
        if payload["normalized"]:
            pack = payload["pack"]
            if key == "for001":
                frame = central.normalized_frame(pack, sheet_name="PAINEL")
                data[key] = parse_plan(frame.itertuples(index=False, name=None))
            elif key == "relatorio_geral":
                data[key] = check.parse_general(central.normalized_frame(pack, sheet_contains="Geral"))
            else:
                data[key] = parse_ops(mv.normalized_xml_rows(pack))
        elif key == "for001":
            matrix = ([cells.get(chr(65+i)) for i in range(20)]
                      for sheet, row, cells, epoch in mv._xml_rows(payload["raw"])
                      if sheet.strip().upper() == "PAINEL")
            data[key] = parse_plan(matrix)
        elif key == "relatorio_geral":
            data[key] = check.parse_raw(payload["raw"], key)
        else:
            data[key] = parse_ops(mv._xml_rows(payload["raw"]))
    return calculate(*data["for001"], data["relatorio_geral"], *data["ops"])


def render():
    st.markdown("#### CONFERÊNCIA POR OP · PLANO MESTRE DE PRODUÇÃO")
    st.caption("Contagem por código distinto · TES diferentes de 010, 020 e 040 · fonte OPS vigente da Central.")
    if st.button("ATUALIZAR BASES", key="fm_pmp_refresh"):
        load.clear()
        st.rerun()
    try:
        with st.spinner("Cruzando as três fontes..."):
            tokens = states()
            summary, details = load(tokens)
            if states() != tokens:
                raise RuntimeError("Uma fonte foi atualizada durante a conferência. Recarregue a tela.")
    except Exception as exc:
        st.error(f"Não foi possível consolidar as bases: {exc}")
        return
    st.caption(" | ".join(f"{key.upper()} V{version} · {central.format_dt(updated)}"
                          for key, version, updated in tokens))
    st.caption("Conferência inferida pela data e quantidade atendida; ausência de OP na fonte não comprova baixa. "
               "A cobertura é limitada ao relatório OPS vigente, não ao histórico acumulado.")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("OPs PMP", len(summary))
    c2.metric("ITENS TOTAIS", int(summary["Itens totais"].sum()))
    c3.metric("ITENS BAIXADOS", int(summary["Baixados"].sum()))
    c4.metric("OPs PRIORIDADE ALTA", int((summary["Prioridade"] == "ALTA").sum()))
    a, b = st.columns([2, 1])
    query = a.text_input("Pesquisar OP, cliente ou descrição", key="fm_pmp_query").strip()
    mode = b.selectbox("Situação", ["Todas", "Com alertas", "Regularizado", "Prioridade alta",
                                   "Pendente de baixa", "Sem referência"], key="fm_pmp_mode")
    view = summary.copy()
    if query:
        match = view[["OP", "Cliente", "Descrição"]].astype(str).apply(
            lambda s: s.str.contains(query, case=False, regex=False)).any(axis=1)
        view = view[match]
    if mode == "Com alertas":
        view = view[view["Resultado"] != "Regularizado"]
    elif mode == "Regularizado":
        view = view[view["Resultado"] == "Regularizado"]
    elif mode == "Prioridade alta":
        view = view[view["Prioridade"] == "ALTA"]
    elif mode != "Todas":
        view = view[view["Resultado"].str.contains(mode, regex=False)]
    view = view.sort_values(["Prioridade", "Pend. baixa", "OP"], ascending=[False, False, True])
    st.dataframe(view, hide_index=True, use_container_width=True)
    st.download_button("BAIXAR RESUMO CSV", view.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       "conferencia_pmp.csv", "text/csv", key="fm_pmp_export")
    if not view.empty and not details.empty:
        op = st.selectbox("Detalhar materiais da OP", view["OP"].tolist(), key="fm_pmp_detail")
        selected = details[details["OP"] == op]
        if selected.empty:
            st.info("OP sem materiais disponíveis nas fontes complementares.")
        else:
            st.dataframe(selected, hide_index=True, use_container_width=True)
            st.download_button("BAIXAR DETALHAMENTO CSV",
                               selected.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                               f"materiais_{op}.csv", "text/csv", key="fm_pmp_detail_export")
