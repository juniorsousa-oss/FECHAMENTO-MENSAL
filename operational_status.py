"""Status operacional de OP e resultados por material, em ordem de prioridade.

A análise de saldo e o KARDEX são somente evidências; o estado operacional
define se uma divergência representa alerta para a OP.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from collections import defaultdict
import re

import pandas as pd

VERSION = "2026-11-30.1-CONSUMO-CHAPA-XADREZ"
EPS = Decimal("0.000001")
ZERO = Decimal(0)

FINALIZADO_PATIO = "FINALIZADO EM PÁTIO"
FINALIZADO_ENTREGUE = "FINALIZADO E ENTREGUE"
NF_EMITIDA = "NF EMITIDA"
FINALIZADO = "FINALIZADO"
REPORTADO = "REPORTADO"
EM_CONFERENCIA = "EM CONFERÊNCIA"
EM_SEPARACAO = "EM SEPARAÇÃO"
AGUARDANDO_INICIO = "AGUARDANDO INÍCIO"

PRODUTO_CONSUMIDO = "PRODUTO CONSUMIDO"
NAO_CONSUMIDO_G9 = "PRODUTO NÃO CONSUMIDO COM SALDO NA PRODUÇÃO"
NAO_CONSUMIDO_OUTRO = "PRODUTO NÃO CONSUMIDO COM SALDO EM ENDEREÇOS DIFERENTES DE PRODUÇÃO"
NAO_CONSUMIDO_SEM = "PRODUTO NÃO CONSUMIDO SEM SALDO PARA CONSUMO"
SEPARADO_SEM_CONFERENCIA = "PRODUTO SEPARADO AGUARDANDO CONFERÊNCIA"
AGUARDANDO_SEPARACAO = "PRODUTO AGUARDANDO SEPARAÇÃO"
CONFERIDO_AGUARDANDO_REPORTE = "PRODUTO CONFERIDO AGUARDANDO REPORTE"
AGUARDANDO_KARDEX = "AGUARDANDO KARDEX"
AGUARDANDO_OPS = "AGUARDANDO RELATÓRIO OPS"
BAIXA_LOTE_DIVERGENTE = "BAIXA REALIZADA EM LOTE DIFERENTE DO CONFERIDO"
LOTE_AUSENTE_GERAL = "LOTE NÃO INFORMADO NO RELATÓRIO GERAL"
LOTE_AUSENTE_OPS = "BAIXA SEM LOTE NO RELATÓRIO OPS"
BAIXA_ACIMA_NECESSIDADE = "PRODUTO COM BAIXA MAIOR QUE A NECESSIDADE"
MATERIAL_CONSUMO = "MATERIAL DE CONSUMO"
FLUXO_BARRAS = "FLUXO DE BARRAS"

# Exceção aprovada exclusivamente para a conferência de baixas e seus
# relatórios. Não altera CADASTROS, o tipo original, nem regras do Kardex.
ISSUE_CONSUMABLE_CODES = frozenset({"06000055"})

FINAL_STAGES = frozenset({FINALIZADO_PATIO, FINALIZADO_ENTREGUE, NF_EMITIDA, FINALIZADO, REPORTADO})
ALERT_RESULTS = frozenset({
    NAO_CONSUMIDO_G9, NAO_CONSUMIDO_OUTRO, NAO_CONSUMIDO_SEM,
    SEPARADO_SEM_CONFERENCIA, AGUARDANDO_SEPARACAO,
    BAIXA_ACIMA_NECESSIDADE,
    BAIXA_LOTE_DIVERGENTE, LOTE_AUSENTE_GERAL, LOTE_AUSENTE_OPS,
})


def _text(value) -> str:
    try:
        if value is None or bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _normalized(value) -> str:
    import unicodedata
    raw = unicodedata.normalize("NFKD", _text(value))
    return " ".join("".join(c for c in raw if not unicodedata.combining(c)).upper().split())


def _present(value) -> bool:
    return _normalized(value) not in ("", "NI", "N/I", "N/A", "NONE", "NULL", "NAN", "-", "NAT")


def decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(_text(value).replace(",", ".") or "0")
    except (InvalidOperation, ValueError):
        return ZERO


def has_patios_days(value) -> bool:
    raw = _text(value)
    if not _present(raw):
        return False
    try:
        candidate = Decimal(raw.replace(",", "."))
        return candidate.is_finite() and candidate >= 0
    except InvalidOperation:
        return False


def missing_consumption_is_alert(stage: str, *, confirmed: Decimal,
                                 missing: Decimal, saldo_prod: Decimal) -> bool:
    """A falta de baixa só vira alerta antes do reporte se o lote foi
    conferido e não possui saldo disponível em G9-PROD.

    Após reporte, finalização ou faturamento, a baixa pendente exige
    tratamento mesmo quando ainda há saldo na produção.
    """
    if missing <= EPS:
        return False
    return (stage in FINAL_STAGES
            or (confirmed > EPS and saldo_prod <= EPS))


def has_consumption(item) -> bool:
    """Somente consumo líquido positivo identificado no KARDEX da OP/produto."""
    return decimal(item.get("baixada")) > EPS


def op_status(info: dict, *, has_issue: bool, has_conference: bool, has_separation: bool) -> str:
    patios = info.get("dias_patio")
    if has_patios_days(patios):
        return FINALIZADO_PATIO
    if _normalized(patios) == _normalized(FINALIZADO_ENTREGUE):
        return FINALIZADO_ENTREGUE
    if _present(info.get("nota_fiscal")) or _present(info.get("data_faturamento")):
        return NF_EMITIDA
    if _normalized(info.get("condicao")) == FINALIZADO:
        return FINALIZADO
    if has_issue:
        return REPORTADO
    if has_conference:
        return EM_CONFERENCIA
    if has_separation:
        return EM_SEPARACAO
    return AGUARDANDO_INICIO


def _stock_by_lot(model: dict):
    amounts = defaultdict(lambda: ZERO)
    for raw in model.get("stock") or ():
        code, lot = _text(raw.get("codigo")), _text(raw.get("lote"))
        addr, wh = _normalized(raw.get("endereco")), _text(raw.get("armazem"))
        if code and lot:
            amounts[(code, lot, wh, addr)] += decimal(raw.get("saldo"))
    return amounts


def _item_lots(model: dict):
    # Só admite endereços de lotes conferidos; o consumo KARDEX sem lote
    # continua sendo atribuído apenas no agregado da OP/produto.
    lots = defaultdict(set)
    for row in model.get("general") or ():
        if (row.get("responsavel_conferencia") or row.get("conferencia")) and _text(row.get("lote")):
            lots[row.get("item_id")].add(_text(row.get("lote")))
    return lots


def apply(model: dict, master_records: dict[str, dict] | None = None,
          catalog_types: dict[str, str] | None = None) -> dict:
    """Modelo final independente do cache: recalcula OPs, produtos e alertas.

    Chamar após reconciliar MES/KARDEX e obter os dados complementares FOR001.
    Não altera as evidências de movimento nem o modelo original cacheado.
    """
    import master_plan
    records = master_records or {}
    types = catalog_types or {}
    result = dict(model)
    ops = master_plan.enrich_ops(model["ops"], records)
    products = model["items"].copy(deep=True)
    if ops.empty or products.empty:
        result["ops"], result["items"] = ops, products
        result["status_version"] = VERSION
        return result

    amounts = _stock_by_lot(model)
    lots = _item_lots(model)
    # Índice de endereços por produto/lote: evita procurar os mesmos 10 mil
    # endereços para cada um dos ~27 mil registros do Relatório Geral.
    addresses_by_lot = defaultdict(list)
    g9_by_lot = defaultdict(lambda: ZERO)
    for (code, lot, wh, addr), qty in amounts.items():
        if addr == "G9-PROD":
            g9_by_lot[(code, lot)] += qty
        elif qty > EPS:
            addresses_by_lot[(code, lot)].append(
                {"armazem": wh, "endereco": addr, "lote": lot, "saldo": qty}
            )
    by_op = products.groupby("op", sort=False)
    # O KARDEX pode trazer consumo da OP em materiais que não constam na
    # fotografia atual do MES. Esse consumo também avança a OP para REPORTADO.
    by_op_code = defaultdict(lambda: [ZERO, ZERO])
    for movement in model.get("movements") or ():
        if movement.get("natureza") not in ("BAIXA / DEVOLUÇÃO", "CONSUMO DE OP"):
            continue
        key = (_text(movement.get("op")), _text(movement.get("codigo")))
        by_op_code[key][0] += decimal(movement.get("qtd_saida"))
        by_op_code[key][1] += decimal(movement.get("qtd_entrada"))
    op_consumed = {
        op for (op, _), (outgoing, incoming) in by_op_code.items()
        if outgoing - incoming > EPS
    }
    # O MES registra a data/indicador de reporte. Essa evidência é
    # independente da baixa OPS: uma OP já reportada pode ter 0 baixas,
    # exatamente a divergência que precisamos identificar.
    op_reported = {
        _text(row.get("op")) for row in model.get("general") or ()
        if _text(row.get("reporte"))
        or _normalized(row.get("reportado")) in {
            "SIM", "S", "TRUE", "YES", "1", "REPORTADO"
        }
    }
    op_info = {}
    for row in ops.to_dict("records"):
        op = row["op"]
        group = by_op.get_group(op)
        has_issue = (op in op_consumed or
                     any(has_consumption(item) for item in group.to_dict("records")))
        stage = op_status(
            row,
            has_issue=has_issue or op in op_reported,
            has_conference=bool(int(row.get("conferidos") or 0)),
            has_separation=bool(int(row.get("separados") or 0)),
        )
        op_info[op] = {"status": stage, "possui_consumo": has_issue,
                       "exige_baixa": stage in FINAL_STAGES or has_issue}

    # Calcular em listas e atribuir colunas uma vez é muito mais rápido do que
    # escrever ~8 células por produto via DataFrame.at em milhares de linhas.
    computed = {key: [] for key in (
        "enderecos_alternativos", "outros_enderecos", "tipo_material",
        "qtd_necessaria_baixa", "qtd_faltante_operacional", "status_op",
        "op_possui_baixa", "status", "alertas", "divergente",
    )}
    # Define o resultado para cada produto SEM usar alertas do reconciliador antigo.
    for item in products.to_dict("records"):
        group = op_info[item["op"]]
        separated, confirmed = decimal(item.get("separada")), decimal(item.get("conferida"))
        # Conferência sem separação registrada indica avanço operacional.
        # Conserva a quantidade original em "separada" para auditoria;
        # usa evidência inferida apenas para avaliar o estágio/status.
        separated_operational = max(separated, confirmed)
        net = max(decimal(item.get("baixada")), ZERO)
        expected = separated_operational
        outstanding = (
            max(decimal(item.get("pendente")), ZERO)
            if model.get("baixas_fonte") == "OPS" and model.get("history_available")
            else max(expected - net, ZERO)
        )
        product_code = _text(item.get("codigo"))
        tipo = ("II" if product_code in ISSUE_CONSUMABLE_CODES
                else _normalized(types.get(product_code, "NI")))
        item_lots = lots.get(item["item_id"], set())
        # Endereços alternativos só aparecem quando o G9-PROD não consegue
        # atender toda a quantidade SEPARADA, nunca apenas por saldo positivo.
        lot_prod = sum(
            (g9_by_lot[(item.get("codigo"), lot)] for lot in item_lots), ZERO
        )
        faltante_endereco = max(separated_operational - max(lot_prod, ZERO), ZERO)
        critical_pending = (
            bool(model.get("history_available"))
            and missing_consumption_is_alert(
                group["status"], confirmed=confirmed,
                missing=outstanding, saldo_prod=lot_prod,
            )
        )
        alternatives = []
        if (separated_operational > EPS and confirmed > EPS and outstanding > EPS
                and faltante_endereco > EPS and critical_pending):
            for lot in item_lots:
                alternatives.extend(addresses_by_lot.get((item.get("codigo"), lot), ()))
            alternatives.sort(key=lambda r: (
                r["saldo"] + EPS < faltante_endereco,
                abs(r["saldo"] - faltante_endereco),
                -r["saldo"], r["armazem"], r["endereco"], r["lote"],
            ))
        computed["enderecos_alternativos"].append(alternatives)
        computed["outros_enderecos"].append(" | ".join(
            f"{entry['armazem']}/{entry['endereco']} · lote {entry['lote']}: {entry['saldo']}"
            for entry in alternatives
        ))
        computed["tipo_material"].append(tipo or "NI")
        computed["qtd_necessaria_baixa"].append(expected)
        computed["qtd_faltante_operacional"].append(outstanding)
        computed["status_op"].append(group["status"])
        computed["op_possui_baixa"].append(group["possui_consumo"])

        # Tipo II nunca gera alerta: seu processo de consumo não depende
        # da separação nas listas. Baixa de item com necessidade zero
        # é fluxo de barras, não excesso a investigar.
        necessidade = decimal(item.get("necessaria"))
        if tipo == "II":
            status, alert = MATERIAL_CONSUMO, False
        elif necessidade <= EPS and net > EPS:
            status, alert = FLUXO_BARRAS, False
        elif separated_operational <= EPS:
            status, alert = AGUARDANDO_SEPARACAO, False
        elif not model.get("history_available"):
            # Ausência de OPS não é evidência de consumo zero.
            status = AGUARDANDO_OPS if model.get("baixas_fonte") == "OPS" else AGUARDANDO_KARDEX
            alert = False
        elif not group["exige_baixa"] and not critical_pending:
            # Durante a conferência, saldo em produção significa material
            # aguardando o reporte, não erro de consumo.
            if confirmed > EPS:
                status = CONFERIDO_AGUARDANDO_REPORTE
            elif separated_operational > EPS:
                status = SEPARADO_SEM_CONFERENCIA
            else:
                status = AGUARDANDO_SEPARACAO
            alert = False
        elif net - necessidade > EPS:
            status, alert = BAIXA_ACIMA_NECESSIDADE, True
        elif (model.get("baixas_fonte") == "OPS"
              and confirmed > EPS and model.get("history_available")
              and bool(item.get("lote_nao_informado_geral"))):
            status, alert = LOTE_AUSENTE_GERAL, True
        elif (model.get("baixas_fonte") == "OPS"
              and confirmed > EPS and model.get("history_available")
              and decimal(item.get("baixa_outros_lotes")) > EPS):
            # Movimentos em outro lote identificado prevalecem sobre a
            # presença simultânea de lançamentos sem lote.
            status, alert = BAIXA_LOTE_DIVERGENTE, True
        elif (model.get("baixas_fonte") == "OPS"
              and confirmed > EPS and model.get("history_available")
              and decimal(item.get("baixa_sem_lote")) > EPS):
            status, alert = LOTE_AUSENTE_OPS, True
        elif (model.get("baixas_fonte") == "OPS"
              and bool(item.get("divergencia_lotes"))
              and confirmed > EPS and model.get("history_available")):
            # O total confere, mas o consumo de um lote pode estar lançado
            # no outro. Não converter inconsistência de lote em falta geral.
            status, alert = BAIXA_LOTE_DIVERGENTE, True
        elif confirmed <= EPS:
            status = SEPARADO_SEM_CONFERENCIA if separated_operational > EPS else AGUARDANDO_SEPARACAO
            alert = True
        elif (model.get("baixas_fonte") == "OPS"
              and outstanding > EPS
              and bool(item.get("lote_nao_informado_geral"))):
            # O Relatório Geral não tem lote: não afirmar consumo errado.
            status, alert = LOTE_AUSENTE_GERAL, True
        elif (model.get("baixas_fonte") == "OPS"
              and outstanding > EPS
              and decimal(item.get("baixa_outros_lotes")) > EPS):
            # Quando há falta de lote e lote comprovadamente diferente,
            # priorizar o lote divergente; ambas as evidências permanecem.
            status, alert = BAIXA_LOTE_DIVERGENTE, True
        elif (model.get("baixas_fonte") == "OPS"
              and outstanding > EPS
              and decimal(item.get("baixa_sem_lote")) > EPS):
            # A OP tem consumo, mas o arquivo OPS não identifica o lote.
            status, alert = LOTE_AUSENTE_OPS, True
        elif outstanding <= EPS:
            status, alert = PRODUTO_CONSUMIDO, False
        else:
            # Positivo no G9-PROD identifica material em produção mesmo quando
            # o saldo não cobre toda a quantidade faltante.
            if lot_prod > EPS:
                status = NAO_CONSUMIDO_G9
            elif any(entry["saldo"] + EPS >= outstanding for entry in alternatives):
                status = NAO_CONSUMIDO_OUTRO
            else:
                status = NAO_CONSUMIDO_SEM
            alert = True

        computed["status"].append(status)
        computed["alertas"].append([status] if alert else [])
        computed["divergente"].append(alert)

    for key, values in computed.items():
        products[key] = values

    counted = products.groupby("op", sort=False)
    ops["status_op"] = ops["op"].map(lambda op: op_info[op]["status"])
    ops["possui_consumo"] = ops["op"].map(lambda op: op_info[op]["possui_consumo"])
    ops["exige_baixa"] = ops["op"].map(lambda op: op_info[op]["exige_baixa"])
    ops["divergencias"] = ops["op"].map(
        lambda op: int(counted.get_group(op)["divergente"].sum()))
    ops["baixados"] = ops["op"].map(
        lambda op: int(sum(
            item["status"] == PRODUTO_CONSUMIDO
            for item in counted.get_group(op).to_dict("records")
        )))
    result["items"], result["ops"] = products, ops
    if model.get("baixas_fonte") == "OPS":
        # A análise de produto continua disponível para os outros módulos.
        # A grade operacional e o Excel usam linhas distintas por LOTE.
        import lot_conference
        lot_items, lot_ops = lot_conference.build(result)
        result["lot_items"], result["lot_ops"] = lot_items, lot_ops
        result["lot_view_version"] = lot_conference.VERSION
    result["status_version"] = VERSION
    return result
