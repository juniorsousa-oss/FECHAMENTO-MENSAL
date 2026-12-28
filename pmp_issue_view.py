"""Conferência gerencial por OP + material, com universo definido pelo PMP."""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from math import ceil
import re
from uuid import uuid4

import pandas as pd
import pmp_browser_sources as browser
import streamlit as st

import central_fechamento_data as central
import issue_check as check
import master_plan
import movements as mv
import ops_lot_source
from period_access import is_admin, month_bounds
from op_products_table import render_products_table

ZERO = Decimal(0)
EPS = Decimal("0.000001")
EXCLUDED = {"010", "020", "040"}
KEYS = ("for001", "relatorio_geral", "ops")
# Invalida resultados quando a estrutura do leitor ou do cálculo mudar.
VIEW_SCHEMA = 14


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


def cost_column(cells):
    names = {col: ops_lot_source._header_token(name) for col, name in cells.items()}
    explicit = [col for col, name in names.items() if name in
                {"CUSTOTOTAL", "VALORTOTAL", "VALORTOTALBAIXA", "CUSTOREAL", "VALORMOVIMENTO"}]
    if explicit:
        return explicit[0] if len(explicit) == 1 else None
    candidates = [col for col, name in names.items() if name == "CUSTO"]
    if len(candidates) == 1:
        return candidates[0]
    # No OPS da Setta, o Custo logo após Custo Unitário é o total
    # com sinal. A última coluna, também Custo, pode ser absoluta.
    cols = sorted(names, key=lambda col: (len(col), col))
    adjacent = [col for i, col in enumerate(cols) if i and col in candidates
                and names[cols[i - 1]] in {"CUSTOUNITARIO", "CUSTOUNIT"}]
    return adjacent[0] if len(adjacent) == 1 else None


def parse_ops(rows, *, with_cost=False, with_movements=False, with_ledger=False):
    """Lê toda a fonte atual; a regra TES não depende da lista fechada de RE/DE."""
    columns = {}
    entries = []
    for sheet, line, cells, epoch in rows:
        header = ops_lot_source._detect_header(cells)
        if header is not None:
            if with_cost:
                header["custo_real"] = cost_column(cells)
            if with_movements:
                for role, aliases in (("descricao", {"DESCRICAO", "DESCRICAOPRODUTO"}),
                                      ("unidade", {"UM", "UNIDADE", "UNIDADEMEDIDA"})):
                    candidates = [col for col, value in cells.items()
                                  if ops_lot_source._header_token(value) in aliases]
                    if len(candidates) == 1:
                        header[role] = candidates[0]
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
        movement_day = ""
        if with_movements or with_ledger:
            raw_date = cells.get(col["data"])
            if raw_date not in (None, "", 0, "0", "0.0", "0,0"):
                try:
                    movement_day = mv._date(raw_date, epoch)
                except (TypeError, ValueError):
                    pass
        qty, cost, cost_missing = ZERO, None, False
        if tes not in EXCLUDED:
            raw_qty = cells.get(col["quantidade"])
            if not check.text(raw_qty):
                raise ValueError(f"OPS: quantidade ausente na linha {line}.")
            qty = mv.decimal(raw_qty)
            if with_cost:
                value = cells.get(col["custo_real"])
                if check.text(value):
                    try:
                        cost = mv.decimal(value)
                    except ValueError:
                        cost_missing = True
                elif qty:
                    cost_missing = True
        key = (op, code, check.text(cells.get(col.get("documento"))), movement_day,
               check.text(cells.get(col["movimento"])).upper(), tes,
               ops_lot_source.lot(cells.get(col["lote"])))
        entries.append((key, (qty, cost, cost_missing, check.text(cells.get(col.get("descricao"))),
                              check.text(cells.get(col.get("unidade"))))))
    if not columns or not entries:
        raise ValueError("OPS sem cabeçalho ou movimentos válidos.")
    return summarize_ops(entries, with_cost=with_cost, with_movements=with_movements,
                         with_ledger=with_ledger)


def summarize_ops(entries, *, with_cost=True, with_movements=True, with_ledger=True):
    amounts = defaultdict(Decimal)
    seen = set()
    lots = defaultdict(dict)
    costs = defaultdict(Decimal)
    missing_costs = defaultdict(int)
    movements = defaultdict(list)
    labels = defaultdict(dict)
    first_dates = {}
    for (op, code, doc, day, kind, tes, lot), (qty, cost, missing, description, unit) in entries:
        seen.add(op)
        if day and (op not in first_dates or day < first_dates[op]):
            first_dates[op] = day
        if tes in EXCLUDED:
            continue
        amounts[op, code] += qty
        if qty:
            by_lot = lots[op, code]
            by_lot[lot] = by_lot.get(lot, ZERO) + qty
            if with_movements:
                for field, label in (("descricao", description), ("unidade", unit)):
                    if label and field not in labels[op, code]:
                        labels[op, code][field] = label
                movements[op, code].append((display_day(day) if day else "", doc, kind, tes, lot, qty))
        if with_cost:
            if cost is not None:
                costs[op] += cost
            if missing:
                missing_costs[op] += 1
    result = amounts, seen, lots
    if with_cost:
        result += dict(costs), dict(missing_costs)
    if with_movements:
        result += movements, labels, first_dates
    if with_ledger:
        result += (entries,)
    return result


def merge_ops(central_ops, browser_ops):
    """Completa o histórico com o recorte local, sem reaplicar movimentos idênticos."""
    if len(central_ops) != 9 or len(browser_ops) != 9:
        raise ValueError("Recarregue a página para recuperar o OPS manual neste navegador.")
    base_entries, new_entries = central_ops[-1], browser_ops[-1]
    # Movimento = OP + material + documento + dia + tipo + TES + lote.
    # Mantém multiplicidade de linhas do mesmo lançamento no próprio arquivo.
    # Na mesma chave, o recorte local substitui o grupo em vez de somar de novo.
    # Sem documento ou data, uma chave coincidente não autoriza substituir
    # o histórico; o dado central prevalece nesse caso.
    central_keys = {key for key, _ in base_entries}
    overlay = [(key, value) for key, value in new_entries
               if (key[2] and key[3]) or key not in central_keys]
    replaced = {key for key, _ in overlay if key[2] and key[3]}
    merged = [(key, value) for key, value in base_entries if key not in replaced] + overlay
    return summarize_ops(merged)


def lot_evidence(confirmed, issued, has_ops):
    """Não rateia quantidade sem lote ou atribui baixas de um lote a outro."""
    ambiguous = "" in confirmed or "" in issued
    result = []
    for lot in sorted(set(confirmed) | set(issued), key=lambda lot: (not bool(lot), lot)):
        checked = confirmed.get(lot, ZERO)
        lowered = issued.get(lot, ZERO)
        delta = checked - lowered
        reliable = bool(lot) and has_ops and not ambiguous
        result.append((lot or "Não informado", float(checked),
                       float(lowered) if has_ops else None,
                       float(max(delta, ZERO)) if reliable else None,
                       float(max(-delta, ZERO)) if reliable else None))
    if not has_ops:
        note = "OP sem referência no OPS; falta por lote não apurada."
    elif ambiguous or not result:
        note = "Quantidade sem lote identificado; falta por lote não apurada."
    else:
        note = ""
    return tuple(result), note


def projected_cost(items, prices):
    total = ZERO
    covered = missing = 0
    for item in items.values():
        qty = item["necessaria"]
        if qty <= 0:
            continue
        price = prices.get(item["codigo"])
        if price is None:
            missing += 1
            continue
        total += qty * Decimal(str(price))
        covered += 1
    return (total if covered else None), missing


def movement_evidence(rows):
    return "; ".join(
        f"{day or 'Data não informada'} · {doc or 'sem doc.'} · {kind}/TES {tes} · "
        f"lote {lot or 'não informado'}: {_format_quantity(qty)}"
        for day, doc, kind, tes, lot, qty in rows
    )


def full_duplicate_hint(need, checked, rows):
    # Apenas evidência de possível duplicidade. Não desconsidera baixas distintas
    # nem afirma erro do ERP sem confirmar estorno/substituição.
    return bool(
        len(rows) == 2 and checked > EPS and abs(need - checked) <= EPS
        and {(row[2], row[3]) for row in rows} == {("RE0", "520"), ("RE1", "999")}
        and all(row[0] and row[1] and row[4] and abs(row[5] - checked) <= EPS for row in rows)
        and rows[0][1] != rows[1][1]
    )


def monthly_issue_index(ledger):
    """Agrupa o custo real líquido pela emissão de cada movimento, não pela data da OP.

    Usa a mesma regra TES e o mesmo ledger conciliado das baixas acumuladas.
    Não atribui movimentos sem data a nenhuma competência.
    """
    months = defaultdict(lambda: defaultdict(dict))
    undated = defaultdict(int)
    for (op, code, _, day, _, tes, _), (qty, cost, missing, description, unit) in ledger or ():
        if tes in EXCLUDED or not (qty or cost or missing):
            continue
        if not day:
            undated[op] += 1
            continue
        item = months[op][day[:7]].setdefault(code, {
            "Código": code, "Material": description, "UM": unit,
            "Quantidade líquida": ZERO, "Valor real": ZERO, "Sem custo": 0,
        })
        item["Quantidade líquida"] += qty
        if cost is not None:
            item["Valor real"] += cost
        if missing or (qty and cost is None):
            item["Sem custo"] += 1
    return months, undated


def issue_month(period=()):
    """Competência inteira selecionada no filtro; padrão é o mês atual (BRT)."""
    if period and period[0].strftime("%Y-%m") == period[-1].strftime("%Y-%m"):
        return month_bounds(period[0])[0]
    return month_bounds()[0]


def select_issue_month(view, month):
    """Adiciona a visão mensal ao resultado sem alterar os saldos e divergências históricos."""
    result = view.copy()
    key = month.strftime("%Y-%m")
    costs, counts, items, notices = [], [], [], []
    for row in result.to_dict("records"):
        history = row.get("Baixas mensais")
        monthly = list((history or {}).get(key, {}).values()) if isinstance(history, dict) else []
        missing = sum(x["Sem custo"] for x in monthly)
        unknown = row.get("Movimentos sem data", 0)
        reliable = isinstance(history, dict) and not unknown and not missing
        costs.append(sum((x["Valor real"] for x in monthly), ZERO) if reliable else None)
        counts.append(len(monthly) if isinstance(history, dict) else None)
        items.append(monthly)
        notices.append("Movimentos sem data ou custo: valor mensal não apurado."
                       if unknown or missing else
                       "Sem referência no OPS." if not isinstance(history, dict) else "")
    result["Competência baixa"] = month.strftime("%m/%Y")
    result["Valor real mês"] = costs
    result["Materiais baixados mês"] = counts
    result["Itens baixa mês"] = items
    result["Aviso baixa mês"] = notices
    return result


def monthly_total(view):
    values = view["Valor real mês"]
    # A indicação de cobertura acompanha a soma de valores comprovados.
    return effective_total(values)


def calculate(plan, conflicts, general, amounts, ops_seen, ops_lots, actual_costs=None,
              missing_costs=None, ops_movements=None, ops_labels=None, ops_first_dates=None, ops_ledger=None, *, prices=None):
    prices = prices or {}
    monthly, undated = monthly_issue_index(ops_ledger)
    missing_costs = missing_costs or {}
    ops_movements = ops_movements or {}
    ops_labels = ops_labels or {}
    # RE1/999 positivo evidencia reporte de produção da OP. Não prova que
    # os demais materiais foram reportados nem a quantidade de cada um.
    erp_reported_ops = {op for (op, _), rows in ops_movements.items()
                        if any(kind == "RE1" and tes == "999" and qty > EPS
                               for _, _, kind, tes, _, qty in rows)}
    demand = defaultdict(dict)
    ops_first_dates = ops_first_dates or {}
    for r in general:
        op, code = r["op"], r["codigo"]
        if op not in plan:
            continue
        key = code or f"SEM_CODIGO_{r['linha_origem']}"
        item = demand[op].setdefault(key, {
            "codigo": code, "descricao": r.get("descricao", ""),
            "necessaria": ZERO, "atendida": ZERO, "conferida": ZERO, "lotes": set(),
            "reportados_por_lote": {}, "conferidos_por_lote": {}, "reportada": ZERO,
        })
        needed = r["necessaria"]
        attended = r["atendida"]
        item["necessaria"] += needed
        item["atendida"] += attended
        lot = ops_lot_source.lot(r.get("lote"))
        if r.get("conferencia"):
            verified = min(needed, attended)
            item["conferida"] += verified
            if verified > ZERO:
                lots_checked = item["conferidos_por_lote"]
                lots_checked[lot] = lots_checked.get(lot, ZERO) + verified
            if verified and (r.get("reporte") or str(r.get("reportado") or "").strip().upper()
                             in {"SIM", "S", "TRUE", "YES", "1", "REPORTADO"}):
                item["reportada"] += verified
                by_lot = item["reportados_por_lote"]
                by_lot[lot] = by_lot.get(lot, ZERO) + verified
        if lot:
            item["lotes"].add(lot)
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
        discrepancies = excess_issues = 0
        report_reviews = 0
        issues_without_check = 0
        has_open_demand = False
        unmatched_issues = 0
        has_reported = False
        separation_estimate = None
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
            reported = r["reportada"]
            has_report = valid and reported > EPS
            # Quantidade já baixada dentro da necessidade, mas ainda sem
            # registro equivalente de conferência: divergência de etapa.
            partial_check = (valid and op in ops_seen and checked > EPS
                             and checked + EPS < qty <= need + EPS)
            # Sem o reporte por material, a conferência comprova a referência
            # para excesso em OP já reportada, mas não autoriza apontar falta.
            checked_excess = (valid and not has_report and op in erp_reported_ops
                              and op in ops_seen and checked > EPS and qty - checked > EPS)
            compare_issue = (has_report or checked_excess) and not partial_check
            has_reported |= has_report
            reference = checked if checked_excess else reported
            difference = reference - qty if compare_issue else None
            separated = valid and attended + EPS >= need
            confirmed = separated and checked + EPS >= need
            issued = valid and qty + EPS >= need
            sep += int(separated)
            conf += int(confirmed)
            low += int(issued)
            pending_sep += int(valid and not separated)
            pending_conf += int(separated and not confirmed)
            pending_low += int(compare_issue and difference > EPS)
            flags = []
            if not valid:
                flags.append("Material sem código ou necessidade válida")
            else:
                if not separated:
                    flags.append("Pendente de separação")
                elif not confirmed:
                    flags.append("Pendente de conferência")
                if compare_issue:
                    if difference > EPS:
                        flags.append("Pendente de baixa")
                        if qty > EPS:
                            flags.append("Baixa parcial")
                    if difference < -EPS:
                        flags.append("Baixa excedente")
                    if qty < -EPS:
                        flags.append("Quantidade baixada negativa")
            discrepancy = ""
            report_review = ""
            issue_without_check = ""
            if partial_check:
                issue_without_check = ("Baixa registrada com conferência parcial · "
                                       f"{_format_quantity(qty - checked)} sem conferência registrada. "
                                       "Conferir o registro no Geral; não baixar novamente.")
            elif valid and op in ops_seen and not has_report and checked <= EPS and qty > EPS:
                missing = ("separação e conferência" if attended <= EPS else "conferência")
                issue_without_check = f"Baixa registrada sem {missing} · Conferir o registro no Geral; não baixar novamente."
            if issue_without_check:
                issues_without_check += 1
                flags.append("Baixa sem separação/conferência")
            possible_gap = None
            if (valid and not issue_without_check and not compare_issue and op in erp_reported_ops
                    and abs(checked - qty) > EPS):
                possible_gap = checked - qty
                report_reviews += 1
                if possible_gap > ZERO:
                    label = f"Possível falta: {_format_quantity(possible_gap)}"
                else:
                    label = f"Possível excesso: {_format_quantity(-possible_gap)}"
                report_review = ("Validar reporte/baixa · " + label
                                 + " · Sem quantidade reportada no Geral; não lançar.")
                flags.append("Validar reporte/baixa")
            movement_rows = ()
            observation = ""
            issued_lots = ops_lots.get((op, key), {})
            lot_rows, lot_note = (), ""
            if compare_issue and abs(difference) > EPS:
                discrepancies += 1
                excess_issues += int(difference < -EPS)
                lot_rows, lot_note = lot_evidence(
                    r["conferidos_por_lote"] if checked_excess else r["reportados_por_lote"],
                    issued_lots, op in ops_seen,
                )
                discrepancy = ("Falta de baixa" if difference > ZERO else "Baixa acima do reporte")
                if checked_excess:
                    discrepancy = "Baixa acima do conferido"
                movement_rows = ops_movements.get((op, key), ())
                if difference < -EPS and full_duplicate_hint(need, reference, movement_rows):
                    observation = "Possível duplicidade: conferir lançamentos e estornos no Kardex"
                if checked_excess:
                    evidence_note = "Referência: quantidade conferida; reporte do material não informado no Geral"
                    observation = " · ".join(filter(None, (observation, evidence_note)))
                if op not in ops_seen:
                    discrepancy += " · OP sem referência no OPS"
            elif compare_issue and op in ops_seen:
                checked_lots = r["reportados_por_lote"]
                if (checked_lots and issued_lots and "" not in checked_lots and "" not in issued_lots
                        and any(abs(checked_lots.get(lot, ZERO) - issued_lots.get(lot, ZERO)) > EPS
                                for lot in checked_lots.keys() | issued_lots.keys())):
                    observation = "Lote divergente: a quantidade baixada confere"
            separation_gap = max(need - attended, ZERO)
            confirmation_gap = max(min(need, attended) - checked, ZERO)
            pending_steps = []
            if valid and not issue_without_check and separation_gap > EPS:
                pending_steps.append(f"Separar {_format_quantity(separation_gap)}")
                price = prices.get(r["codigo"])
                if price is not None:
                    # Usa a falta deste material, não o saldo total da OP
                    # nem a quantidade que falta conferir ou baixar.
                    subtotal = separation_gap * Decimal(str(price))
                    separation_estimate = (separation_estimate or ZERO) + subtotal
            if valid and not issue_without_check and confirmation_gap > EPS:
                pending_steps.append(f"Conferir {_format_quantity(confirmation_gap)}")
            has_open_demand |= bool(pending_steps)
            alerts.update(flags)
            details.append({
                "OP": op, "Código": r["codigo"],
                "Material": r["descricao"] or ops_labels.get((op, key), {}).get("descricao"),
                "Unidade": ops_labels.get((op, key), {}).get("unidade"),
                "Necessário": float(need), "Atendido": float(attended),
                "Conferido (inferido)": float(checked), "Reportado (inferido)": float(reported) if valid else None,
                "Baixado": float(qty),
                "Diferença": float(difference) if compare_issue else None,
                "Inconsistência": discrepancy,
                "Revisão de reporte": report_review,
                "Baixa sem etapa": issue_without_check,
                "Quantidade a validar": float(abs(possible_gap)) if possible_gap is not None else None,
                "Pendente baixa": float(max(difference, ZERO)) if compare_issue else None,
                "Lotes Geral": ", ".join(sorted(r["lotes"])),
                "Lotes OPS": ", ".join(sorted(lot for lot in issued_lots if lot)),
                "Detalhes por lote": lot_rows, "Nota de lote": lot_note,
                "Movimentos OPS": movement_evidence(movement_rows),
                "Observação OPS": observation,
                "Pendência da demanda": " · ".join(pending_steps),
                "Resultado": " | ".join(flags) or "Regularizado",
            })
        for code in sorted(only_ops[op]):
            qty = amounts[op, code]
            if not qty:
                continue
            unmatched_issues += 1
            alerts.add("Baixa sem referência no Geral")
            label = ops_labels.get((op, code), {})
            details.append({"OP": op, "Código": code, "Material": label.get("descricao"),
                            "Unidade": label.get("unidade"), "Baixado": float(qty),
                            "Lotes OPS": ", ".join(sorted(lot for lot in ops_lots.get((op, code), {}) if lot)),
                            "Movimentos OPS": movement_evidence(ops_movements.get((op, code), ())),
                            "Inconsistência": "Baixa sem referência no Geral",
                            "Resultado": "Baixa sem referência no Geral"})
        forecast, unpriced = projected_cost(items, prices)
        cost_gaps = missing_costs.get(op, 0)
        actual = (actual_costs.get(op, ZERO if not cost_gaps else None)
                  if actual_costs is not None and op in ops_seen else None)
        shipped = any(context[k] != "NI" for k in ("faturamento", "carregamento"))
        summary.append({
            "OP": op, "Cliente": context["cliente"], "Descrição": context["descricao"],
            "DT FAT.": context["faturamento"], "DT CARREGAMENTO": context["carregamento"],
            "Dias parado pátio": context["patio"],
            "Data de reporte": ops_first_dates.get(op, ""),
            "Valor previsto": forecast, "Materiais sem preço": unpriced,
            "Valor real": actual, "Movimentos sem custo": cost_gaps,
            "Baixas mensais": dict(monthly.get(op, {})) if ops_ledger is not None and op in ops_seen else None,
            "Movimentos sem data": undated.get(op, 0),
            "Valor previsto a separar": separation_estimate,
            "Itens totais": total if total else None,
            "Separados": sep if total else None, "Conferidos": conf if total else None,
            "Baixados": low if total else None, "% baixa": round(100*low/total, 2) if total else None,
            "Pend. separação": pending_sep if total else None,
            "Pend. conferência": pending_conf if total else None,
            "Pend. baixa": pending_low if total else None,
            "Inconsistências": discrepancies,
            "Baixas a maior": excess_issues,
            "Validações de reporte": report_reviews,
            "Baixas sem etapa": issues_without_check,
            "Materiais sem referência no Geral": unmatched_issues,
            "Demanda em aberto": has_open_demand,
            "Sem referência Geral": not bool(total),
            "Sem referência OPS": op not in ops_seen,
            "Tem material reportado": has_reported,
            "Prioridade": "ALTA" if shipped and (pending_low or pending_sep or pending_conf) else "",
            "Resultado": " | ".join(sorted(alerts)) or "Regularizado",
        })
    return pd.DataFrame(summary), pd.DataFrame(details, columns=[
        "OP", "Código", "Material", "Necessário", "Atendido", "Conferido (inferido)",
        "Reportado (inferido)", "Baixado", "Diferença", "Inconsistência", "Pendente baixa", "Lotes Geral",
        "Revisão de reporte", "Quantidade a validar", "Baixa sem etapa",
        "Lotes OPS", "Detalhes por lote", "Nota de lote", "Pendência da demanda", "Resultado",
        "Movimentos OPS", "Observação OPS", "Unidade",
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
        return parse_ops(mv.normalized_xml_rows(pack), with_cost=True, with_movements=True, with_ledger=True)
    raw = payload["raw"]
    if key == "for001":
        matrix = ([cells.get(chr(65+i)) for i in range(20)]
                  for sheet, row, cells, epoch in mv._xml_rows(raw)
                  if sheet.strip().upper() == "PAINEL")
        return parse_plan(matrix)
    if key == "relatorio_geral":
        return check.parse_raw(raw, key)
    return parse_ops(mv._xml_rows(raw), with_cost=True, with_movements=True, with_ledger=True)


@st.cache_resource(max_entries=3, show_spinner=False)
def load_central(key, version, updated, schema):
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


def catalog_prices():
    """Usa a mesma coluna ÚLT. PREÇO já validada no Fechamento."""
    try:
        from issue_check_ui import _catalog_price_records
        state = central.source_state_for("cadastros")
        if not state or state.get("status") != "ATUALIZADO" or not state.get("available"):
            return None, {}
        token = (int(state["version"]), str(state.get("last_update_at") or ""))
        prices, _ = _catalog_price_records(*token)
        return token, prices
    except Exception:
        # A origem auxiliar não pode derrubar a conferência.
        return None, {}


@st.cache_resource(max_entries=1, show_spinner=False)
def load(tokens, schema, catalog_token=None, _prices=None):
    data = {key: load_central(key, version, updated, schema) for key, version, updated in tokens}
    return prepare_view(calculate(*data["for001"], data["relatorio_geral"], *data["ops"], prices=_prices))


LABELS = {"for001": "Plano Mestre de Produção", "relatorio_geral": "Relatório Geral",
          "ops": "Relatório de OPs"}
MANUAL_KEY = "fm_pmp_manual_sources"
GEN_KEY = "fm_pmp_upload_generation"


BROWSER_JOB = "fm_pmp_browser_job"
BROWSER_READY = "fm_pmp_browser_ready"


def request_browser_action(action, *, files=None, staged=None):
    st.session_state[BROWSER_JOB] = {
        "command": {"id": uuid4().hex, "action": action, "files": files or {}},
        "staged": staged or {},
    }


def sync_browser_storage():
    if not st.session_state.get(BROWSER_READY) and BROWSER_JOB not in st.session_state:
        request_browser_action("restore")
    job = st.session_state.get(BROWSER_JOB)
    receipt = browser.mount(job["command"] if job else None)
    if not job or not receipt or receipt.get("id") != job["command"]["id"]:
        return
    action = job["command"]["action"]
    st.session_state.pop(BROWSER_JOB, None)
    st.session_state[BROWSER_READY] = True
    try:
        if not receipt.get("ok"):
            raise ValueError("Armazenamento indisponível ou limite de espaço atingido.")
        if action == "restore":
            stage = browser.restore_files(receipt.get("files") or {}, parse_payload)
        elif action == "save":
            stage = {**st.session_state.get(MANUAL_KEY, {}), **job["staged"]}
        else:
            stage = {}
        st.session_state[MANUAL_KEY] = stage
        st.session_state.pop("fm_pmp_manual_snapshot", None)
        st.session_state[GEN_KEY] = st.session_state.get(GEN_KEY, 0) + 1
        if action == "save":
            st.session_state["fm_pmp_upload_notice"] = "Bases salvas neste navegador e aplicadas à reconferência."
        elif action == "clear":
            st.session_state["fm_pmp_upload_notice"] = "Bases manuais removidas deste navegador."
    except Exception as exc:
        st.session_state["fm_pmp_upload_error"] = (
            ("Não foi possível recuperar a cópia local. " if action == "restore" else
             "A cópia local não foi alterada. ") + str(exc)
        )


def source_controls(tokens=(), price_token=None, *, admin=True):
    manual = st.session_state.get(MANUAL_KEY, {})
    pending = bool(st.session_state.get(BROWSER_JOB))
    with st.expander("Atualizar bases"):
        for key, version, updated in tokens:
            st.caption(f"{LABELS[key]} V{version} · {central.format_dt(updated)}")
        if price_token:
            version, updated = price_token
            st.caption(f"Cadastros · último preço de compra V{version} · {central.format_dt(updated)}")
        else:
            st.caption("Cadastros · preço de compra indisponível.")
        if not admin:
            if st.button("RELER BASES DA CENTRAL", key="fm_pmp_refresh"):
                load_central.clear()
                load.clear()
                st.rerun()
            return
        for key, entry in manual.items():
            action = "COMPLEMENTO SALVO NESTE NAVEGADOR" if key == "ops" else "SALVO NESTE NAVEGADOR"
            st.caption(f"{LABELS[key]} · {action}: {entry['name']}")
        st.caption("Arquivos manuais permanecem após recarregar neste navegador. "
                   "Para todos os dispositivos, publique a base no Monitor de APIs.")
        if pending:
            st.info("Aguardando a confirmação da cópia no navegador…")
        generation = st.session_state.get(GEN_KEY, 0)
        with st.form("fm_pmp_upload_form"):
            uploads = {key: st.file_uploader(LABELS[key], type=["xlsx", "xltx"],
                                           key=f"fm_pmp_upload_{key}_{generation}")
                       for key in KEYS}
            apply = st.form_submit_button("APLICAR BASES E RECONFERIR", type="primary", disabled=pending)
        if apply:
            try:
                with st.spinner("Validando os arquivos enviados..."):
                    files, staged = browser.pack_uploaded(uploads, parse_payload)
            except Exception as exc:
                st.error("Nenhuma base manual foi substituída: " + str(exc))
            else:
                request_browser_action("save", files=files, staged=staged)
                st.rerun()
        a, b = st.columns(2)
        if a.button("RELER BASES DA CENTRAL", key="fm_pmp_refresh", disabled=pending):
            load_central.clear()
            load.clear()
            st.session_state.pop("fm_pmp_manual_snapshot", None)
            st.rerun()
        if b.button("RESTAURAR BASES DA CENTRAL", key="fm_pmp_reset", disabled=pending):
            request_browser_action("clear")
            st.rerun()
    error = st.session_state.pop("fm_pmp_upload_error", None)
    if error:
        st.error(error)
    notice = st.session_state.pop("fm_pmp_upload_notice", None)
    if notice:
        st.success(notice)


PAGE_SIZE = 12
OP_TABLE_COLUMNS = ["Código", "Material", "Solicitado", "Separado",
                    "Conferido", "Baixado", "Conclusão"]
METRICS = (("Solicitados", "Itens totais"), ("Separados", "Separados"),
           ("Conferidos", "Conferidos"), ("Baixados", "Baixados"))
OPEN_CARD = "fm_pmp_open_op"
EXACT_OP_RESULT = "fm_pmp_exact_op_result"


def prepare_view(result):
    summary, details = result
    # Índice só de posições: não mantém outro DataFrame por OP.
    return summary, details, details.groupby("OP", sort=False).indices


def differences(rows):
    return rows.loc[pd.to_numeric(rows["Diferença"], errors="coerce").abs().gt(float(EPS))]


def display_day(value):
    return date.fromisoformat(value).strftime("%d/%m/%Y") if value else "Não informada"


ORDER_MODE_ALL = "Todas"
ORDER_MODE_KEY = "fm_pmp_mode_v2"


def order_status_masks(view):
    absent = view["Sem referência Geral"] | view["Sem referência OPS"]
    zero = pd.Series(0, index=view.index)
    unmatched = view.get("Materiais sem referência no Geral", zero).gt(0)
    to_verify = view.get("Validações de reporte", zero).gt(0)
    without_check = view.get("Baixas sem etapa", zero).gt(0)
    pending = pd.to_numeric(view.get("Pend. baixa", zero), errors="coerce").gt(0)
    open_demand = view["Demanda em aberto"]
    discrepancy = view["Inconsistências"].gt(0)
    return {
        "Pendência de baixa": pending & ~view["Sem referência OPS"],
        "Baixa a maior": view.get("Baixas a maior", zero).gt(0),
        "Baixa fora da OP": unmatched,
        "Baixa sem separação/conferência": without_check,
        "Demanda em aberto": open_demand,
        "Sem divergência": ~discrepancy & ~to_verify & ~without_check & ~absent & ~unmatched & ~open_demand,
        "Sem referência nas bases": absent,
        "Validar reporte/baixa": to_verify,
    }


def order_period_scope(view, billing_range=(), *, report_range=(), either_date=False):
    matches = []
    for period, column, fmt in ((billing_range, "DT FAT.", "%d/%m/%Y"),
                                (report_range, "Data de reporte", "%Y-%m-%d")):
        if period:
            start, end = (pd.Timestamp(period[0]), pd.Timestamp(period[-1]))
            days = pd.to_datetime(view[column], format=fmt, errors="coerce")
            matches.append(days.between(start, end))
    if matches:
        mask = matches[0]
        for other in matches[1:]:
            mask = (mask | other) if either_date else (mask & other)
        view = view.loc[mask]
    return view


def render_order_mode(control, scoped, *, period_selected):
    options = [ORDER_MODE_ALL] + [
        status for status, mask in order_status_masks(scoped).items()
        if not period_selected or mask.any()
    ]
    if st.session_state.get(ORDER_MODE_KEY) not in (None, *options):
        st.session_state[ORDER_MODE_KEY] = ORDER_MODE_ALL
    return control.selectbox("Exibir OPs", options, key=ORDER_MODE_KEY)


def filter_orders(summary, query, mode, billing_range=(), *, report_range=(), either_date=False):
    view = order_period_scope(summary, billing_range, report_range=report_range,
                              either_date=either_date)
    if query:
        match = view[["OP", "Cliente", "Descrição"]].astype(str).apply(
            lambda s: s.str.contains(query, case=False, regex=False)).any(axis=1)
        view = view.loc[match]
    if mode != ORDER_MODE_ALL:
        mask = order_status_masks(view).get(mode)
        if mask is not None:
            view = view.loc[mask]
    return view.sort_values(["Prioridade", "Inconsistências", "OP"],
                            ascending=[False, False, True])


def paged_orders(view, requested):
    pages = max(1, ceil(len(view) / PAGE_SIZE))
    page = max(1, min(pages, int(requested)))
    return view.iloc[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], page, pages


def card_statuses(row):
    absent = row["Sem referência Geral"] or row["Sem referência OPS"]
    pending = row.get("Pend. baixa", 0)
    excess = row.get("Baixas a maior", 0)
    outside = row.get("Materiais sem referência no Geral", 0)
    badges = []
    if pd.notna(pending) and pending > 0 and not row["Sem referência OPS"]:
        badges.append(("warning", f"Pendência de baixa: {int(pending)}"))
    if pd.notna(excess) and excess > 0:
        badges.append(("danger", f"Baixa a maior: {int(excess)}"))
    if pd.notna(outside) and outside > 0:
        badges.append(("outside", f"Baixa fora da OP: {int(outside)}"))
    if row.get("Baixas sem etapa", 0):
        badges.append(("warning", f"Baixa sem separação/conferência: {int(row['Baixas sem etapa'])}"))
    if row.get("Validações de reporte", 0):
        badges.append(("warning", "Validar reporte/baixa"))
    if row.get("Demanda em aberto", False):
        if not badges and absent and row.get("Tem material reportado", True):
            badges.append(("warning", "Sem referência"))
        badges.append(("warning", "Demanda em aberto"))
    if badges:
        return badges
    if absent:
        return [("warning", "Sem referência")]
    return [("ok", "Sem divergência")]


def card_status(row):
    return card_statuses(row)[0]


def format_count(value):
    return "—" if pd.isna(value) or value == "NI" else f"{int(value):,}".replace(",", ".")


def plain(value):
    return "—" if pd.isna(value) or value == "NI" else str(value)


def _toggle_card(op):
    st.session_state[OPEN_CARD] = None if st.session_state.get(OPEN_CARD) == op else op


def _format_quantity(value):
    return f"{value:,.6f}".rstrip("0").rstrip(".").translate(str.maketrans(".,", ",."))


def issue_conclusion(issue, has_ops):
    label = str(issue["Inconsistência"]) if has_ops else "Baixa não apurada"
    delta = issue["Diferença"]
    if not has_ops:
        return label
    if label == "Baixa sem referência no Geral":
        label = "Baixa fora da OP (sem referência no Geral)"
    lots = issue.get("Detalhes por lote")
    note = issue.get("Nota de lote")
    lots = lots if isinstance(lots, tuple) else ()
    if has_ops and pd.notna(delta) and len(lots) == 1:
        lot, _, _, missing, excess = lots[0]
        if missing and abs(float(delta) - missing) <= float(EPS):
            return f"Lote {lot}: falta {_format_quantity(missing)}"
    if pd.notna(delta):
        if delta > 0:
            label = f"Falta de baixa: {_format_quantity(delta)}"
        elif delta < 0:
            label = f"Excesso líquido: {_format_quantity(-delta)}"
    chunks = []
    for lot, _, _, missing, excess in lots:
        if missing is not None and missing > float(EPS):
            chunks.append(f"{lot} (falta {_format_quantity(missing)})")
        elif excess is not None and excess > float(EPS):
            chunks.append(f"{lot} ({_format_quantity(excess)} a mais)")
        elif len(lots) == 1 or missing is None:
            chunks.append(lot)
    result = [label]
    if chunks:
        result.append("Lote(s): " + "; ".join(chunks))
    elif pd.notna(issue.get("Lotes OPS")) and issue.get("Lotes OPS"):
        result.append(f"Lote(s) OPS: {issue['Lotes OPS']}")
    if isinstance(note, str) and note and note not in label:
        result.append(note)
    observation = issue.get("Observação OPS")
    if isinstance(observation, str) and observation:
        result.append(observation)
    return " · ".join(result)


def material_conclusion(issue, has_ops):
    inconsistency = issue.get("Inconsistência")
    observation = issue.get("Observação OPS")
    pending = issue.get("Pendência da demanda")
    if isinstance(inconsistency, str) and inconsistency:
        result = issue_conclusion(issue, has_ops)
        if isinstance(pending, str) and pending:
            result += f" · Pendência apontada no Geral: {pending}"
        return result
    step = issue.get("Baixa sem etapa")
    if isinstance(step, str) and step:
        lots = issue.get("Lotes OPS")
        return step + (f" · Lote(s) OPS: {lots}" if isinstance(lots, str) and lots else "")
    parts = []
    review = issue.get("Revisão de reporte")
    if isinstance(review, str) and review:
        parts.append(review)
    if isinstance(pending, str) and pending:
        parts.append(pending)
    if isinstance(observation, str) and observation:
        parts.append(observation)
    return " · ".join(parts) or "Sem divergência"


def order_issue_rows(rows):
    needs_review = (pd.to_numeric(rows["Diferença"], errors="coerce").abs().gt(float(EPS))
                    | rows["Inconsistência"].eq("Baixa sem referência no Geral"))
    pending = rows.get("Pendência da demanda", pd.Series("", index=rows.index)).fillna("").ne("")
    observation = rows.get("Observação OPS", pd.Series("", index=rows.index)).fillna("").ne("")
    report_review = rows.get("Revisão de reporte", pd.Series("", index=rows.index)).fillna("").ne("")
    step = rows.get("Baixa sem etapa", pd.Series("", index=rows.index)).fillna("").ne("")
    needs_review |= pending | observation | report_review | step
    has_code = rows["Código"].astype("string").fillna("").str.strip().ne("")
    return rows.loc[needs_review & has_code]


def issue_count_label(rows):
    """Conta cada material exibido uma vez, pelo principal motivo da exibição."""
    groups = (
        ("pendência de baixa", "pendências de baixa"),
        ("baixa a maior", "baixas a maior"),
        ("baixa fora da OP", "baixas fora da OP"),
        ("revisão de reporte/baixa", "revisões de reporte/baixa"),
        ("material a separar", "materiais a separar"),
        ("material a conferir", "materiais a conferir"),
        ("observação", "observações"),
        ("baixa sem etapa registrada", "baixas sem etapa registrada"),
    )
    counts = [0] * len(groups)
    for issue in order_issue_rows(rows).to_dict("records"):
        pending = str(issue.get("Pendência da demanda", "")).split(" · ")
        review = issue.get("Revisão de reporte")
        inconsistency = str(issue.get("Inconsistência", ""))
        delta = issue["Diferença"]
        if inconsistency == "Baixa sem referência no Geral":
            kind = 2
        elif issue.get("Baixa sem etapa"):
            kind = 7
        elif "OP sem referência no OPS" in inconsistency or (isinstance(review, str) and review):
            kind = 3
        elif pd.notna(delta) and delta > float(EPS):
            kind = 0
        elif pd.notna(delta) and delta < -float(EPS):
            kind = 1
        elif any(step.startswith("Separar ") for step in pending):
            kind = 4
        elif any(step.startswith("Conferir ") for step in pending):
            kind = 5
        else:
            kind = 6
        counts[kind] += 1
    return " · ".join(
        f"{count} {labels[0 if count == 1 else 1]}" for labels, count in zip(groups, counts) if count
    )


def order_issue_table(rows, has_ops, demand_open=False):
    issues = order_issue_rows(rows)
    records = []
    for _, issue in issues.iterrows():
        records.append({
            "Código": issue["Código"], "Material": issue.get("Material"),
            "Solicitado": issue.get("Necessário"),
            "Separado": issue.get("Atendido"),
            "Conferido": issue.get("Conferido (inferido)"),
            "Baixado": issue["Baixado"] if has_ops else None,
            "Conclusão": material_conclusion(issue, has_ops),
        })
    return pd.DataFrame(records, columns=OP_TABLE_COLUMNS)


def money_text(value):
    if pd.isna(value):
        return "—"
    rounded = Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return "R$ " + f"{rounded:,.2f}".translate(str.maketrans(".,", ",."))


def effective_total(values):
    available = [value for value in values if pd.notna(value)]
    return sum(available, ZERO) if available else None


def cost_summary(row):
    values = []
    for label, field, hint in (
        ("Baixa prevista", "Valor previsto", "Soma dos materiais com preço no Cadastro."),
        ("Baixa real acumulada", "Valor real", "Soma dos valores de baixa registrados no OPS em todos os meses."),
        ("Baixa real " + str(row.get("Competência baixa", "mês atual")), "Valor real mês",
         "Valor líquido dos movimentos do OPS emitidos na competência indicada."),
    ):
        cents = money_text(row.get(field))
        kind = "real" if field == "Valor real mês" else "planned"
        hint = str(row.get("Aviso baixa mês") or hint) if field == "Valor real mês" else hint
        values.append(f'<div class="fm-op-cost-{kind}" title="{escape(hint)}">'
                      f'<small>{escape(label)}</small><strong>{cents}</strong></div>')
    pending = row.get("Pend. separação")
    if pd.notna(pending) and pending > 0:
        cents = money_text(row.get("Valor previsto a separar"))
        values.append(
            '<div class="fm-op-cost-pending" title="Quantidade ainda não separada por material, '
            'pelo último preço de compra do Cadastro.">'
            f'<small>Pendente separar</small><strong>{cents}</strong></div>'
        )
    return '<div class="fm-op-costs" aria-label="Valores da OP">' + "".join(values) + '</div>'


def render_card(row, details, positions):
    op = row["OP"]
    statuses = card_statuses(row)
    badges = "".join(
        f'<span class="fm-op-badge fm-op-{status}">{escape(badge)}</span>'
        for status, badge in statuses
    )
    is_open = st.session_state.get(OPEN_CARD) == op
    demand_open = statuses == [("warning", "Demanda em aberto")]
    with st.container(border=True, key=f"fm_issue_card_{op}"):
        counters = "".join(
            f'<span><strong>{format_count(row[key])}</strong><small>{label}</small></span>'
            for label, key in METRICS
        )
        st.markdown(
            f'<div class="fm-op-card"><div class="fm-op-top"><div><div class="fm-op-heading">'
            f'<strong>OP {escape(str(op))}</strong>'
            f'{badges}</div>'
            f'<div class="fm-op-client">{escape(plain(row["Cliente"]))} · '
            f'{escape(plain(row["Descrição"]))}</div>'
            f'<div class="fm-op-report" title="Primeira data de emissão da OP no Relatório de OPs.">Reporte: '
            f'{escape(display_day(row.get("Data de reporte", "")))}</div></div>'
            f'{cost_summary(row)}</div></div>', unsafe_allow_html=True,
        )
        with st.container(key=f"fm_issue_row_{op}"):
            counts, action = st.columns([4, 1.55], vertical_alignment="center")
            counts.markdown(f'<div class="fm-op-counts">{counters}</div>', unsafe_allow_html=True)
            closed_label = "▾ Ver demanda" if demand_open else "▾ Ver inconsistências"
            action.button(
                "▴ Recolher" if is_open else closed_label,
                key=f"fm_pmp_expand_{op}", on_click=_toggle_card, args=(op,),
            )
        if not is_open:
            return
        st.caption(f'Faturamento: {plain(row["DT FAT."])}  |  '
                   f'Carregamento: {plain(row["DT CARREGAMENTO"])}  |  '
                   f'Pátio (dias): {plain(row["Dias parado pátio"])}')
        rows = details.iloc[positions.get(op, [])]
        table = order_issue_table(rows, not row["Sem referência OPS"], demand_open)
        if not table.empty:
            st.html(render_products_table(table, count_label=issue_count_label(rows)))
        elif row["Sem referência Geral"] or row["Sem referência OPS"]:
            missing = " e ".join(
                name for absent, name in (
                    (row["Sem referência Geral"], "Relatório Geral"),
                    (row["Sem referência OPS"], "Relatório de OPs"),
                ) if absent
            )
            st.warning(f"Sem referência no {missing}.")
        else:
            st.info("Nenhuma pendência ou diferença entre conferido e baixado.")
        monthly_items = row.get("Itens baixa mês")
        if isinstance(monthly_items, list) and monthly_items:
            st.caption(f'Baixas reais de {row["Competência baixa"]} · quantidades líquidas por material')
            st.dataframe(pd.DataFrame([{
                "Código": item["Código"], "Material": item["Material"], "UM": item["UM"],
                "Quantidade líquida": float(item["Quantidade líquida"]),
                "Valor real": (float(item["Valor real"]) if not item["Sem custo"] else None),
            } for item in monthly_items]), hide_index=True, width="stretch",
                column_config={"Valor real": st.column_config.NumberColumn("Valor real (R$)", format="R$ %.2f")})


def exports(view, details, *, tokens=(), price_token=None, manual=None):
    from ops_conferencia_export import FILENAME, MIME, export_workbook

    with st.expander("Exportar relatório"):
        st.caption(f"{len(view)} OPs dos filtros aplicados, em todas as páginas. "
                   "Materiais mostra só itens que exigem ação ou revisão. Use o OPS mais recente e confirme o saldo no MES antes de lançar.")
        if st.button("Preparar Excel", key="fm_pmp_prepare_export", disabled=view.empty):
            source_versions = [f"{LABELS[key]} v{version}" for key, version, _ in tokens]
            source_versions += [f"{LABELS[key]} manual: {entry['name']}"
                                for key, entry in (manual or {}).items()]
            if price_token:
                source_versions.append(f"Cadastros v{price_token[0]}")
            with st.spinner("Preparando o Excel de conferência..."):
                file_data = export_workbook(
                    view, details, card_status=card_status, material_conclusion=material_conclusion,
                    context=" · ".join(source_versions),
                    issue_month_label=str(view["Competência baixa"].iloc[0]) if not view.empty and "Competência baixa" in view else "",
                    public_period=None if is_admin(st.session_state) else month_bounds(),
                )
            st.download_button("Baixar Excel", file_data, FILENAME, MIME,
                               key="fm_pmp_export_file", on_click="ignore")


CARD_STYLE = """
<style>
.st-key-fm_issue_summary, [class*="st-key-fm_issue_card_"] {
 background:#fff;border:1px solid #aeb7be;border-radius:12px;
 box-shadow:0 2px 5px #19273612;
}
/* Resumo independente dos cards de OP: quatro indicadores e dois valores. */
.st-key-fm_issue_summary,[class*="st-key-fm_issue_card_"]{
 container-type:inline-size;--fm-op-grid-gap:.55rem;
}
[class*="st-key-fm_issue_card_"]{--fm-op-action-width:13rem}
.st-key-fm_issue_summary [data-testid="stHorizontalBlock"]{
 display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr)) repeat(2,minmax(0,1.75fr));
 gap:var(--fm-op-grid-gap)!important;align-items:start;
}
[class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]{
 display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr)) minmax(0,1.55fr);
 gap:var(--fm-op-grid-gap)!important;
}
.st-key-fm_issue_summary [data-testid="stHorizontalBlock"]>[data-testid="stColumn"],
[class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]{
 min-width:0!important;width:auto!important;
}
.st-key-fm_issue_summary [data-testid="stMetric"]{
 min-width:0;text-align:left;box-sizing:border-box;padding-inline:.25rem;
}
.st-key-fm_issue_summary [data-testid="stMetricValue"]{
 font-size:clamp(1.05rem,2cqw,1.6rem);white-space:normal;overflow-wrap:anywhere;
 font-variant-numeric:tabular-nums;
}
/* Os dois valores permanecem lado a lado, com a mesma hierarquia visual. */
.st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetric"]{
 padding-inline-end:0;text-align:right;
}
.st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetricLabel"]{
 display:flex;width:100%;justify-content:flex-end;gap:.25rem;
}
.st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetricValue"]{
 width:100%;text-align:right;justify-content:flex-end;
 font-size:clamp(.95rem,1.82cqw,1.6rem);white-space:nowrap;overflow-wrap:normal;
}
[class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]:first-child{
 grid-column:span 4;
}
[class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]{align-items:center}
/* A margem negativa do Markdown global não pode reduzir a altura da grade. */
[class*="st-key-fm_issue_row_"] [data-testid="stMarkdownContainer"]{margin-bottom:0!important}
[class*="st-key-fm_issue_row_"] [data-testid="stColumn"]:last-child [data-testid="stElementContainer"]{
 width:100%!important;
}
[class*="st-key-fm_issue_row_"] [data-testid="stButton"]{
 width:100%;display:flex;justify-content:flex-start;
}
[class*="st-key-fm_issue_row_"] button{
 width:min(100%,var(--fm-op-action-width));min-height:2.5rem;height:auto;white-space:normal;overflow-wrap:anywhere;
}
/* Telas intermediárias: quatro contagens em cima, dois valores embaixo. */
@container (max-width:1100px){
 .st-key-fm_issue_summary [data-testid="stHorizontalBlock"]{
  grid-template-columns:repeat(4,minmax(0,1fr));
 }
 .st-key-fm_issue_summary [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]:nth-last-child(-n+2){
  grid-column:span 2;
 }
 .st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetric"]{
  text-align:left;padding-top:.35rem;border-top:1px solid #e0e5e8;
 }
 .st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetricLabel"],
 .st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetricValue"]{
  text-align:left;justify-content:flex-start;
 }
 .st-key-fm_issue_summary [data-testid="stColumn"]:nth-last-child(-n+2) [data-testid="stMetricValue"]{
  font-size:clamp(.95rem,3.3cqw,1.6rem);
 }
}
@container (width > 740px){
 [class*="st-key-fm_issue_row_"] button{width:100%}
}
@container (max-width:740px){
 .st-key-fm_issue_summary [data-testid="stHorizontalBlock"]{
  grid-template-columns:repeat(2,minmax(0,1fr));
 }
 .st-key-fm_issue_summary [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]:nth-last-child(-n+2){
  grid-column:span 1;
 }
 [class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]{
  grid-template-columns:minmax(0,1fr);
 }
 [class*="st-key-fm_issue_row_"] [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]:first-child{
  grid-column:1;
 }
 .fm-op-counts{grid-template-columns:repeat(2,minmax(0,1fr))!important}
 [class*="st-key-fm_issue_row_"] [data-testid="stButton"]{justify-content:flex-end}
}
@container (max-width:360px){
 .st-key-fm_issue_summary [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]:nth-last-child(-n+2){
  grid-column:1/-1;
 }
}
@container (max-width:540px){
 [class*="st-key-fm_issue_row_"] button{width:100%}
}
.fm-prod-top{flex-wrap:wrap}
.fm-op-card{color:#222932}
.fm-op-card .fm-op-heading strong{color:#151a20}
.fm-op-top{display:grid;grid-template-columns:minmax(0,1fr) fit-content(62%);gap:.85rem;align-items:start}

.fm-op-costs{display:flex;flex-wrap:wrap;gap:.48rem;text-align:right;justify-content:flex-end}
.fm-op-costs>div{min-width:7.2rem;padding:.39rem .62rem;border:1px solid #bdc7ce;border-radius:8px;background:#eef1f4}
.fm-op-costs>.fm-op-cost-real{background:#292e35;border-color:#292e35;color:#fff}
.fm-op-costs>.fm-op-cost-pending{background:#fff4d3;border-color:#eacb6b;color:#5d4305}
.fm-op-costs small,.fm-op-costs span{display:block;font-size:.75rem;font-weight:650}
.fm-op-costs strong{display:block;font-size:.96rem;font-variant-numeric:tabular-nums;white-space:nowrap}
.fm-op-costs>.fm-op-cost-real strong{font-size:1.08rem}
.fm-op-costs span{padding-top:.12rem}
@media(max-width:750px){.fm-op-top{grid-template-columns:minmax(0,1fr)}
 .fm-op-costs{justify-content:flex-start;text-align:left;margin-bottom:.55rem}}

.fm-op-heading{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap}
.fm-op-heading strong{font-size:1.18rem;font-weight:750;letter-spacing:.015em}
.fm-op-client{font-size:.85rem;margin:.25rem 0 .55rem;overflow-wrap:anywhere}
.fm-op-badge{border:1px solid currentColor;border-radius:999px;padding:.16rem .55rem;font-weight:700;font-size:.76rem}
.fm-op-danger{background:#fff0ec;color:#942e23}
.fm-op-warning{background:#fff3d1;color:#745100}
.fm-op-outside{background:#e9f2ff;color:#234e85}
.fm-op-ok{background:#e7f6ed;color:#215e46}
.fm-op-page{text-align:center;font-size:.85rem}
.fm-op-report{font-size:.82rem;font-weight:650;margin:.15rem 0 0}
.fm-op-counts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.55rem}
.fm-op-counts span{border-top:1px solid #bdc7ce;padding:.4rem .5rem .34rem;background:#f2f4f6;border-radius:0 0 6px 6px}
.fm-op-counts strong{color:#18212a;font-size:1.04rem;font-variant-numeric:tabular-nums}
.fm-op-counts small{display:block;font-size:.75rem;color:#39434e}
</style>
"""


def change_page(page):
    st.session_state["fm_pmp_page"] = page
    st.session_state[OPEN_CARD] = None


@st.fragment
def render_cards(view, details, positions):
    # Ações dos cards e da paginação não reconsultam a Central.
    cards, page, pages = paged_orders(view, st.session_state.get("fm_pmp_page", 1))
    with st.container(key="fm_issue_accordion"):
        for _, row in cards.iterrows():
            render_card(row, details, positions)
        with st.container(key="fm_issue_pager"):
            prev, label, nxt = st.columns([1, 4, 1], vertical_alignment="center")
            prev.button("‹", key="fm_pmp_previous", help="Página anterior",
                        disabled=page <= 1, on_click=change_page, args=(page - 1,),
                        use_container_width=True)
            label.markdown(f'<div class="fm-op-page">Página <strong>{page}/{pages}</strong>'
                           f' · OPs {(page - 1) * PAGE_SIZE + 1} a '
                           f'{(page - 1) * PAGE_SIZE + len(cards)} de {len(view)}</div>',
                           unsafe_allow_html=True)
            nxt.button("›", key="fm_pmp_next", help="Próxima página",
                       disabled=page >= pages, on_click=change_page, args=(page + 1,),
                       use_container_width=True)
        active = escape(str(st.session_state.get(OPEN_CARD) or ""), quote=True)
        st.html(f'<span class="setta-ready-marker" data-setta-op-pronta="{active}"></span>')


def exact_order(summary, query):
    # Uma consulta pontual não aceita busca parcial, nomes nem listas de OPs.
    if not re.fullmatch(r"[0-9]{11}", query):
        return summary.iloc[:0]
    selected = summary.loc[summary["OP"].eq(query)]
    return selected if len(selected) == 1 else summary.iloc[:0]


def render_exact_op(summary, details, positions):
    if EXACT_OP_RESULT not in st.session_state:
        with st.expander("Consultar uma OP de qualquer período"):
            with st.form("fm_pmp_exact_op", clear_on_submit=True, border=False):
                query = st.text_input("Número completo da OP", key="fm_pmp_exact_op_number",
                                      placeholder="Digite os 11 dígitos").strip()
                submit = st.form_submit_button("Consultar OP")
        if not submit:
            return False
        st.session_state[EXACT_OP_RESULT] = query
        st.session_state[OPEN_CARD] = None
    query = st.session_state[EXACT_OP_RESULT]
    if st.button("Voltar às OPs do mês", key="fm_pmp_exact_op_back"):
        st.session_state.pop(EXACT_OP_RESULT, None)
        st.session_state[OPEN_CARD] = None
        st.rerun()
    view = exact_order(summary, query)
    if not re.fullmatch(r"[0-9]{11}", query):
        st.info("Informe o número completo da OP, com 11 dígitos.")
    elif view.empty:
        st.info("Não foi possível localizar essa OP nas bases disponíveis.")
    else:
        st.caption("Consulta individual · somente a OP informada")
        st.html(CARD_STYLE)
        render_card(select_issue_month(view, issue_month()).iloc[0], details, positions)
    # Nunca encaminhar esta consulta para a listagem, indicadores ou Excel.
    return True


def render():
    with st.container(key="fm_pmp_flow"):
        render_view()


def render_view():
    admin = is_admin(st.session_state)
    if admin:
        sync_browser_storage()
    if admin and not st.session_state.get(BROWSER_READY):
        st.caption("Verificando se há bases salvas neste navegador…")
        return
    manual = st.session_state.get(MANUAL_KEY, {}) if admin else {}
    tokens = ()
    price_token = None
    try:
        central_keys = tuple(key for key in KEYS if key not in manual or key == "ops")
        tokens = states(central_keys)
        with st.spinner("Conferindo as bases..."):
            price_token, prices = catalog_prices()
            if manual:
                generation = st.session_state.get(GEN_KEY, 0)
                stamp = (tokens, generation, VIEW_SCHEMA, price_token)
                snapshot = st.session_state.get("fm_pmp_manual_snapshot")
                if snapshot is None or snapshot[0] != stamp:
                    data = {key: load_central(key, version, updated, VIEW_SCHEMA)
                            for key, version, updated in tokens}
                    data.update({key: entry["data"] for key, entry in manual.items() if key != "ops"})
                    if "ops" in manual:
                        data["ops"] = merge_ops(data["ops"], manual["ops"]["data"])
                    snapshot = (stamp, prepare_view(calculate(
                        *data["for001"], data["relatorio_geral"], *data["ops"], prices=prices)))
                    if states(central_keys) != tokens:
                        raise RuntimeError("Uma fonte mudou. Recarregue a tela.")
                    st.session_state["fm_pmp_manual_snapshot"] = snapshot
                summary, details, positions = snapshot[1]
            else:
                summary, details, positions = load(tokens, VIEW_SCHEMA, price_token, prices)
                if states(central_keys) != tokens:
                    raise RuntimeError("Uma fonte mudou. Recarregue a tela.")
    except central.CentralUnavailable as exc:
        st.warning(
            f"{exc} A conferência não foi calculada com bases incompletas. "
            "Quando a conexão voltar, use Atualizar bases → Reler bases da Central."
        )
        source_controls(tokens, price_token, admin=admin)
        return
    except Exception as exc:
        st.error(f"Não foi possível consolidar as bases: {exc}")
        source_controls(tokens, price_token, admin=admin)
        return
    if not admin and render_exact_op(summary, details, positions):
        return
    with st.expander("Filtros", expanded=False):
        a, b = st.columns([2, 1])
        query = a.text_input("Pesquisar OP, cliente ou descrição", key="fm_pmp_query").strip()
        type_control, period_control = st.columns([1, 1])
        date_mode = type_control.radio(
            "Filtrar período por", ("Reporte", "Faturamento", "Ambos"),
            index=1 if admin else 2, horizontal=True, key="fm_pmp_period_mode",
        )
        if admin:
            period = period_control.date_input(
                "Período", value=(), format="DD/MM/YYYY", key="fm_pmp_period",
                help="Reporte usa a primeira data da OP no Relatório de OPs. Em Ambos, entra a OP se o reporte ou o faturamento estiver no período. A baixa mensal usa o mês inteiro se o período estiver em uma única competência; caso contrário, usa o mês atual."
            )
        else:
            period = month_bounds()
            period_control.caption(f"Mês atual · {period[0]:%m/%Y}")
        scoped = order_period_scope(
            summary, billing_range=period if date_mode != "Reporte" else (),
            report_range=period if date_mode != "Faturamento" else (),
            either_date=date_mode == "Ambos",
        )
        mode = render_order_mode(b, scoped, period_selected=bool(period))
    month = issue_month(period)
    view = select_issue_month(filter_orders(scoped, query, mode), month)
    filter_state = (query, mode, period, date_mode if period else None, tokens, admin)
    if st.session_state.get("fm_pmp_page_filters") != filter_state:
        st.session_state["fm_pmp_page_filters"] = filter_state
        st.session_state["fm_pmp_page"] = 1
        st.session_state[OPEN_CARD] = None
    st.html(CARD_STYLE)
    with st.container(border=True, key="fm_issue_summary"):
        cols = st.columns([1, 1, 1, 1, 1.75, 1.75])
        for col, (label, field) in zip(cols[:4], METRICS):
            col.metric(label, format_count(view[field].sum()))
        cols[-2].metric("Baixa efetiva total", money_text(effective_total(view["Valor real"])),
                        help="Baixa acumulada dos filtros aplicados, incluindo outros meses.")
        unavailable = int(view["Valor real mês"].isna().sum())
        monthly_label = f"Baixa real {month:%m/%Y}" + (" (parcial)" if unavailable else "")
        cols[-1].metric(monthly_label, money_text(monthly_total(view)),
                        help="Soma dos movimentos com emissão na competência indicada, para as OPs dos filtros. "
                             f"{unavailable} OP(s) sem valor mensal apurado não entram na soma.")
    if view.empty:
        st.info("Nenhuma OP corresponde aos filtros.")
        source_controls(tokens, price_token, admin=admin)
        exports(view, details, tokens=tokens, price_token=price_token, manual=manual)
        return
    render_cards(view, details, positions)
    source_controls(tokens, price_token, admin=admin)
    exports(view, details, tokens=tokens, price_token=price_token, manual=manual)
