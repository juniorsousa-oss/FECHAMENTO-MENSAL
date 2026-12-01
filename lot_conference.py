"""Linhas da Conferência de Baixas por OP + produto + lote (MES x OPS).

Preserva os dados do MES, separa as diferenças de lançamento de lote da
pendência QUANTITATIVA do produto e não atribui arbitrariamente uma falta
residual quando múltiplos lotes são candidatos.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import hashlib
import json

import pandas as pd

import issue_availability as availability
import movements as mv
import ops_lot_source as ops_source
import operational_status as status

ZERO = Decimal("0")
EPS = Decimal("0.000001")
VERSION = "2026-12-01.1-SALDO-LIQUIDO-SEQUENCIAL"

LOT_SWAP_OK = "TROCA DE LOTE · TOTAL ATENDIDO"
LOT_SWAP_CONFIRMED = "TROCA DE LOTE · CONFERIDO BAIXADO"
CONFERENCE_NOTE = "BAIXA ACIMA DA CONFERÊNCIA · TOTAL ATENDIDO"
OPS_ONLY = "BAIXA EM LOTE NÃO PREVISTO"
OPS_WITHOUT_LOT = "BAIXA SEM LOTE NO OPS"
NET_RETURN = "DEVOLUÇÃO SUPERIOR À BAIXA NO LOTE"
TOTAL_EXCESS = "BAIXA TOTAL ACIMA DA NECESSIDADE"
CONFIRMED_DUPLICATE = "BAIXA DUPLICADA CONFIRMADA · OBSERVAÇÃO"

# Revisão de novembro aprovada em 30/11/2026: OP 26017801003 e item
# 00702282 da OP 26025402003. Aprovação vinculada à evidência exata
# e à necessidade do MES, não à OP em si. Alteração de lote, documento,
# quantidade, movimento ou demanda exige nova revisão.
_REVIEWED_OPS = frozenset({"26017801003", "26025402003"})
_REVIEWED_DUPLICATES = frozenset({
    "e6c112050372b4f7293acfb87be19ca6f0b4982268505986e31ae2fdcf5cd789",
    "07c0b88bbbdc8145bba2c200f414f377d02b35d168de80185fb2d0116a3bb438",
    "ee77082b63ec83db98e82ef0e8be6fb1f382b3f916c2879e32d29b0ab1b0d8e1",
    "51b02a15290e02c2762fd58d3e5da90a7c5cb90251c0686d34c569bd030ab27e",
    "9dbf4f16308ec9dcea32bcf48bcd6c98cc5e70576c451c225d5a405fc28a994d",
    "3b7c7837dd45788b7b2af141d49c5f3a3539270e65a90e3e80acbec92bbec23b",
    "c4b596cc24e5fcaedff3edc72fc02ec44da195103e45affb9b3944702e701415",
    "8d072f4c35e1020bf339c076bdec1855b4e71879fa9565161f0e59e90edeebfa",
    "351144f21be64c7b29aa1363594cd5d5155a1c623429f5c13db0121a17f410e8",
    "7fd7c3eb93bd59a236cf7f67530b2ca4de1011cb0ba9472ed459aa7394c608a5",
    "0b2dd1744c2018954c61fed6553dda4a4befa38ef748df3d83bfe76f4a77261d",
    "afca6a9468351d124dee9cf8e6fd398aa43fcf62f251c5cf7b5f508ad6512775",
    "a468b16e6dfe2d496d9066f6f0c1b4006e8212c90152e3235ffb699284cdeb3c",
    "a580d84977bfe03335a79eabb76d4879f2fb36631d574993a77129042564df2e",
    "57e23af426e87b64bc03a3d5a4c99d4dfea751848d3d2b0eacfc8c6fa88d0f27",
    "16ccd04902ad603a39dfa21344519b6725cf30397e1d9a2aa2290a893009c654",
    "c4fb3af2986cb274a6ef355125dcc566977fca79319baedff27dc787a32831c8",
    "5f0895202b54fe3230f502f11d8ffbef1386df0be1766c0971f9e318e5f84bd1",
    "acc231b93b6344f0413290f4099511417bc6842feb1a4bb243b394446c26df14",
    "cb2839e9f221f6115d7aec058cb29e20554da561aaad3b298cab54c0cc9d4c49",
    "1bb465d290a4834ced3e2c94eaf860fbdf668c341352f9e67440e5a8b5d9549a",
    "2082aa94aa2259453572869ba20585fa2c2be18db6ccae89514de55830765ba6",
    "c99032ad8771af3ae11d9b8c9ea400ba75f7cd3e2f7a2200a31c3b0a3e45fae3",
    "4cf8c808698b5da5134eca27270773314f565ea4eff3c72bb7cd42aa87c7ceb7",
    "3451cfd53bbb2e9557a786ec4cf3275f35e83a8b6c61c266a56e11b0137b25cf",
    "01498ac0dc073cdcc6f35b5b6227249586c413af41fb7e1c888841203f0b69c1",
    "2b6a5653889df3eeb08bd68515e469320a8709f80c8c38d832921bc11761ec13",
    "24bb9327526c5ada91ae02d41d0d99a7be7ee5ca9c6566b39e950bfd828d00e7",
    "71d89cf13c943f56258f63202ec49e081735267da1658594fbd0c5b07c0f4112",
    "b2b3aba5e357ffde6cd348693209743609b4eed8e7096d551ee89942dc00bbc7",
    "ad7265ffc802c5b22c228484adcf6ff322b49a22dd839ae22f47af1b60f76f61",
    "d52136f31079177d77399bab37572ff9508d7c4b436ce63ca95350c6d0d93416",
    "6f777221c9c22a1b48a6ee09265a61e6c70fe8ff266abcc447c39da76e68e5c1",
    "a7cffc8abe9b58e04ec33e888d9c0ee9f7f8642229ca9670d0ab3ed23cfcfda3",
    "1866cdc5a7fc2714b5255832ad64f9b6384e8c877fce6a9e06b5b8dc3b08551d",
    "473f54fc32b08dcc71b8fd7378c085adf0e6be8e5b3d3d8232d617496a619dad",
    "57acd3f3b890cb2bca349c2cc6d3950b792372e7d5ee49ef4dbbf5d3dca5cb64",
    "d8892ab57865d0058dda20fe304e8093a9de34ace12156283af48a3cf58b4deb",
    "97f6b77e1baed292c078da165c3e14d5467701ac9599ccaaacbed993bbafa57f",
    "a94e92319748cf5ded1b5e0fe561a5e5e6242c2f486e45f2fcee3e32c6928561",
    "084d3e8ed4d7d70213c49aa8ba5451d922d34c36cfb197271458d187a15448af",
    "6703d2390801c85a77f11c7511eb49cf850fad42202c5547fd608a5797bf08ee",
    "7578b9b9dee4fed426187ffa690db88ef89b48ce1deeebfdde9b445f8940c93a",
    "3fd35fbc4c66ae2ae3b449944fdb246b5df7f361d997e20ed76a95c5f5b59c28",
    "ec7bb1cb35ad982a96a4ba8a338a5a80d0d4dec6e851e426ea4084ab9f2718d4",
    "4817540f0fc61ea78b13a15dccd4362f8793f17b47507f1c27bb3de31ef83622",
    "5341746b3912b5f2e6a4e7b5169bb7e1eaf8ed433e77b3253f191844291a15c5",
    "7bab2c4ab5ccb17f6a94a90bca2deefa07e851fcd86f57898e80d6e7ceea5775",
    "9f6e1fc732a4a960b215584b0b4c7c796c44936230135c303418acac07fd89ff",
    "8dcfb1e3e3c05a44800ec3faa234695b560f4a5ebf804ad928850490b2902c47",
    "8241870fba16d57d58887e73652757793ba9c1f14230f3b120b6e5ed40cdffbd",
    "ac112f87c94cca2a6ce60f62503ec33d56048bd2c953dbd8a542d4d0a6cebcde",
    "d9c8d36fae73abe0d6f4f42db0ee6b74b9f4508e77c0db5b5351d51a518e663a",
    "f1a8c245ec63a8b8c85cf8d138233b509c26873e812f026724e016cbc294cf59",
    "5d89ce8ebe6644af1c5859a0a99a20338980a5e7ea1f4fb9c760901808634d9c",
    "c64fa97e75e16ea392e4a196b8b0ecfc63293bfec6e69c8979d0f3bdea1808bf",
    "e2531474787d2b9fac0522ecfcd81e382b8dc5ab1dc6e0a19ffa9a7843165519",
    "e8c6ee368234e7c810f92109c70625d0668a0dfb9bfb57761fae55502b345772",
})


def _movement_evidence(movement, quantity):
    return (
        _lot(movement.get("lote")),
        str(movement.get("data") or ""),
        str(movement.get("tipo_movimento") or ""),
        str(movement.get("tes") or ""),
        str(movement.get("documento") or ""),
        format(quantity.normalize(), "f"),
    )


def _review_signature(op, code, required, evidence):
    body = [op, code, format(required.normalize(), "f"), sorted(evidence)]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


# As mesmas categorias recebem atenção âmbar na tela e na exportação.
# Não usar quantidade ou status de alerta para decidir a cor desses resultados.
ATTENTION_RESULTS = frozenset({
    status.AGUARDANDO_SEPARACAO,
    status.SEPARADO_SEM_CONFERENCIA,
    "BAIXA A MAIOR NESTE LOTE",
    "BAIXA A MENOR NESTE LOTE",
    "DIVERGÊNCIA DE LOTE",
    LOT_SWAP_OK, LOT_SWAP_CONFIRMED, CONFERENCE_NOTE, CONFIRMED_DUPLICATE,
})
LOT_RESULT_CATEGORIES = frozenset({
    "BAIXA A MAIOR NESTE LOTE",
    "BAIXA A MENOR NESTE LOTE",
    "DIVERGÊNCIA DE LOTE",
})


def is_attention_result(result: str) -> bool:
    return str(result or "").strip() in ATTENTION_RESULTS



def _positive(value: Decimal) -> Decimal:
    return max(value, ZERO)


def _lot(value) -> str:
    return ops_source.lot(value)


def _confirmed(row: dict) -> bool:
    return bool(str(row.get("responsavel_conferencia") or "").strip())


def _valid_qty(value) -> Decimal:
    return mv.decimal(value)


def _lot_status(*, material: dict, required: Decimal, separated: Decimal,
                confirmed: Decimal, issued: Decimal | None,
                missing: Decimal | None, gross_missing: Decimal,
                gross_excess: Decimal, wrong_lots: str, ambiguity: bool,
                saldo_prod: Decimal, saldo: Decimal) -> tuple[str, str, bool]:
    """Retorna status canônico, resultado explicativo por lote e alerta."""
    code_type = str(material.get("tipo_material") or "").strip().upper()
    if code_type == "II":
        return status.MATERIAL_CONSUMO, status.MATERIAL_CONSUMO, False
    if issued is None:
        return status.AGUARDANDO_OPS, status.AGUARDANDO_OPS, False

    # Linha do Geral sem demanda, separação, conferência ou baixa OPS não
    # pode herdar alerta do lote de outra linha do mesmo produto. A linha
    # permanece consultável para investigar sua origem, mas é neutra.
    if (required <= EPS and separated <= EPS and confirmed <= EPS
            and abs(issued) <= EPS):
        result = "SEM DEMANDA OU MOVIMENTAÇÃO NO LOTE"
        return result, result, False

    # Enquanto a OP ainda está em conferência/separação, não tratar
    # conferidos aguardando consumo como erro se houver saldo G9-PROD.
    # O alerta antes do reporte só se aplica ao lote já conferido SEM
    # estoque em produção; após o reporte, falta de consumo gera alerta.
    stage = str(material.get("status_op") or "")
    if stage and stage not in status.FINAL_STAGES:
        if confirmed <= EPS and issued <= EPS:
            if separated > EPS:
                return (status.SEPARADO_SEM_CONFERENCIA,
                        status.SEPARADO_SEM_CONFERENCIA, False)
            return status.AGUARDANDO_SEPARACAO, status.AGUARDANDO_SEPARACAO, False
        if confirmed > EPS and gross_missing > EPS and saldo_prod > EPS and issued <= EPS:
            return (status.CONFERIDO_AGUARDANDO_REPORTE,
                    status.CONFERIDO_AGUARDANDO_REPORTE, False)

    if ambiguity:
        return (
            status.BAIXA_LOTE_DIVERGENTE,
            "BAIXAS EM LOTES DIVERGENTES; HÁ PENDÊNCIA QUANTITATIVA REAL, "
            "MAS SUA DISTRIBUIÇÃO ENTRE LOTES NÃO PODE SER COMPROVADA. "
            f"FALTA BRUTA NESTE LOTE: {gross_missing}",
            True,
        )
    if wrong_lots:
        if gross_missing > EPS:
            if missing is not None and missing > EPS:
                return (status.BAIXA_LOTE_DIVERGENTE,
                        f"BAIXA A MENOR NESTE LOTE ({gross_missing}); "
                        f"PENDÊNCIA REAL {missing}; {wrong_lots}", True)
            return (status.BAIXA_LOTE_DIVERGENTE,
                    f"BAIXA A MENOR NESTE LOTE ({gross_missing}), "
                    f"COMPENSADA EM OUTRO LOTE; PENDÊNCIA TOTAL ZERO; {wrong_lots}", True)
        if gross_excess > EPS:
            return (status.BAIXA_LOTE_DIVERGENTE,
                    f"BAIXA A MAIOR NESTE LOTE ({gross_excess}); {wrong_lots}", True)
        return (status.BAIXA_LOTE_DIVERGENTE, wrong_lots, True)

    if gross_excess > EPS:
        return (status.BAIXA_ACIMA_NECESSIDADE,
                f"BAIXA A MAIOR NESTE LOTE ({gross_excess})", True)
    if missing is not None and missing > EPS:
        if confirmed <= EPS:
            return (status.SEPARADO_SEM_CONFERENCIA,
                    "BAIXA A CONFERIR — SEM CONFERENTE REGISTRADO",
                    stage in status.FINAL_STAGES)
        if saldo_prod > EPS:
            canonical = status.NAO_CONSUMIDO_G9
        elif saldo > EPS:
            canonical = status.NAO_CONSUMIDO_OUTRO
        else:
            canonical = status.NAO_CONSUMIDO_SEM
        return (canonical, f"{canonical} — FALTAM {missing} NESTE LOTE", True)
    if confirmed <= EPS:
        if issued > EPS:
            return (status.BAIXA_LOTE_DIVERGENTE,
                    "BAIXA SEM CONFERENTE REGISTRADO NESTE LOTE", True)
        if separated > EPS:
            return (status.SEPARADO_SEM_CONFERENCIA,
                    status.SEPARADO_SEM_CONFERENCIA,
                    stage in status.FINAL_STAGES)
        return status.AGUARDANDO_SEPARACAO, status.AGUARDANDO_SEPARACAO, False
    return status.PRODUTO_CONSUMIDO, status.PRODUTO_CONSUMIDO, False


def _result_category(canonical: str, detail: str, *,
                     gross_missing: Decimal, gross_excess: Decimal,
                     wrong_lots: str, ambiguity: bool) -> str:
    """Categoria fixa para tela e filtro do Excel, sem valores variáveis.

    Preserva a explicação completa separadamente em detalhe_resultado_lote
    para auditoria e evidência. A classificação e os cálculos não mudam.
    """
    if canonical in ("SEM DEMANDA OU MOVIMENTAÇÃO NO LOTE", status.MATERIAL_CONSUMO):
        # Uma linha neutra ou de consumo não herda alerta de outro lote.
        return canonical
    if ambiguity:
        return "DIVERGÊNCIA DE LOTES — PENDÊNCIA A APURAR"
    if gross_missing > EPS and wrong_lots:
        return "BAIXA A MENOR NESTE LOTE"
    if gross_excess > EPS:
        return "BAIXA A MAIOR NESTE LOTE"
    if wrong_lots:
        return "DIVERGÊNCIA DE LOTE"
    if canonical == status.BAIXA_LOTE_DIVERGENTE:
        if "SEM CONFERENTE" in detail:
            return "BAIXA SEM CONFERENTE REGISTRADO"
        return "DIVERGÊNCIA DE LOTE"
    return canonical


def build(model: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Gera grade de lotes e cabeçalhos coerentes, sem alterar o modelo original.

    REGRAS:
    - chave exata (OP, código, lote), consolidando linhas MES repetidas;
    - baixa líquida OPS agrupada por lote, somando todas as datas;
    - pendência de produto = max(conferido total - baixado total, 0);
    - faltas e excessos por lote continuam sinalizados;
    - compensações de lote só podem eliminar a *quantidade* pendente;
    - se faltam unidades e há vários lotes candidatos com compensação
      parcial, não é possível atribuir a falta real a um lote com certeza.
    """
    original = model.get("items")
    headers = model.get("ops")
    if original is None or headers is None:
        return pd.DataFrame(), pd.DataFrame()
    general = model.get("general") or []
    if not general:
        return original.copy(), headers.copy()

    parent = {(str(r["op"]), str(r["codigo"])): r
              for r in original.to_dict("records")}
    by_key = {}
    key_order = []
    confirmed_rows = []
    for source in general:
        op = str(source.get("op") or "")
        code = str(source.get("codigo") or "")
        lot = _lot(source.get("lote"))
        if not op or not code:
            continue
        key = op, code, lot
        if key not in by_key:
            by_key[key] = {
                "necessaria": ZERO, "separada": ZERO,
                "conferida": ZERO, "descricao": source.get("descricao") or "",
            }
            key_order.append(key)
        info = by_key[key]
        info["necessaria"] += _valid_qty(source.get("necessaria"))
        info["separada"] += _valid_qty(source.get("atendida"))
        if _confirmed(source):
            qty = _valid_qty(source.get("atendida"))
            info["conferida"] += qty
            if lot and qty > EPS:
                confirmed_rows.append((key, qty))

    stock_lots = {
        (str(r.get("op") or ""), str(r.get("codigo") or ""),
         _lot(r.get("lote"))): r
        for r in model.get("lots", pd.DataFrame()).to_dict("records")
    }
    known = bool(model.get("history_available"))
    by_issued = defaultdict(lambda: ZERO)
    review_evidence = defaultdict(list)
    review_ops = _REVIEWED_OPS if model.get("baixas_fonte") == "OPS" else ()
    if known:
        for movement in model.get("movements") or []:
            if movement.get("natureza") not in (
                "BAIXA / DEVOLUÇÃO", "CONSUMO DE OP",
            ):
                continue
            key = (str(movement.get("op") or ""),
                   str(movement.get("codigo") or ""),
                   _lot(movement.get("lote")))
            if key[0] and key[1]:
                qty = (_valid_qty(movement.get("qtd_saida"))
                       - _valid_qty(movement.get("qtd_entrada")))
                by_issued[key] += qty
                if key[0] in review_ops:
                    review_evidence[key[:2]].append(_movement_evidence(movement, qty))

    grouped = defaultdict(list)
    for key in key_order:
        grouped[key[:2]].append(key)

    # Indexar OPS uma única vez por OP + produto. A implementação anterior
    # percorria TODAS as baixas a cada produto (O(produtos × baixas)),
    # congelando o Streamlit ao reprocessar >100 mil movimentos.
    issued_index = defaultdict(dict)
    for (op, code, lot), qty in by_issued.items():
        issued_index[(op, code)][lot] = qty

    contexts = []
    requests = {}
    for product, keys in grouped.items():
        op, code = product
        main = parent.get(product, {})
        if not main:
            continue

        confirmed_total = sum((by_key[k]["conferida"] for k in keys), ZERO)
        required_total = sum((by_key[k]["necessaria"] for k in keys), ZERO)
        issued_for_product = issued_index.get(product, {})
        issued_total = sum(issued_for_product.values(), ZERO)
        pending_total = _positive(confirmed_total - issued_total) if known else None
        # Alertas por LOTE dependem da demanda TOTAL da OP + produto,
        # não apenas do lote individual e nem só do conferido.
        remaining_demand = _positive(required_total - issued_total) if known else None

        raw_short = {}
        raw_excess = {}
        for key in keys:
            c = by_key[key]["conferida"]
            b = by_issued[key]
            raw_short[key] = _positive(c - b)
            raw_excess[key] = _positive(b - c)
        deficit_keys = [key for key in keys if raw_short[key] > EPS]
        shortage_sum = sum(raw_short.values(), ZERO)
        offset = _positive(shortage_sum - (pending_total or ZERO))
        # Se há um único lote com falta, o excesso de outro lote só
        # compensa essa falta; se há vários candidatos e crédito parcial,
        # a atribuição é indeterminada sem evidência do operador.
        ambiguity = (
            known and len(deficit_keys) > 1
            and EPS < offset < shortage_sum - EPS
        )

        real_pending = {key: ZERO for key in keys}
        if known and not ambiguity:
            if len(deficit_keys) == 1:
                only = deficit_keys[0]
                real_pending[only] = min(raw_short[only], pending_total)
            elif offset <= EPS:
                real_pending = {key: raw_short[key] for key in keys}
            elif offset >= shortage_sum - EPS:
                real_pending = {key: ZERO for key in keys}
        extra_lots = sorted(
            lot for lot, qty in issued_for_product.items()
            if abs(qty) > EPS and (op, code, lot) not in by_key
        )
        lot_note = " | ".join(
            f"LOTE SOMENTE NO OPS {lot or '(SEM LOTE)'}: {issued_for_product[lot]}"
            for lot in extra_lots
        )
        product_has_mismatch = any(issued_for_product[lot] > EPS for lot in extra_lots) or any(
            raw_excess[k] > EPS for k in keys
        )
        quantity_met = known and abs(required_total - issued_total) <= EPS
        # Se a baixa de lotes informados cobre tudo o que foi conferido,
        # uma falta adicional de demanda é independente da troca de lote.
        confirmed_issued = (
            known and confirmed_total > EPS and abs(confirmed_total - issued_total) <= EPS
            and remaining_demand > EPS and not ambiguity
            and all(key[2] for key in keys if by_key[key]["conferida"] > EPS)
            and all(lot for lot, qty in issued_for_product.items() if abs(qty) > EPS)
            and all(qty >= -EPS for qty in issued_for_product.values())
        )
        total_excess = known and issued_total - required_total > EPS
        evidence = review_evidence.get(product)
        reviewed_duplicate = bool(
            total_excess and pending_total == ZERO and evidence
            and _review_signature(op, code, required_total, evidence) in _REVIEWED_DUPLICATES
        )
        for key in keys + [(op, code, lot) for lot in extra_lots]:
            _, _, lot = key
            ops_only = key not in by_key
            info = by_key.get(key) or dict.fromkeys(
                ("necessaria", "separada", "conferida"), ZERO
            )
            stock = stock_lots.get(key, {})
            qty_issued = by_issued[key] if known else None
            shortage = raw_short.get(key, ZERO)
            excess = raw_excess.get(key, _positive(qty_issued or ZERO))
            has_cross_lot = known and product_has_mismatch and (
                shortage > EPS or excess > EPS
            )
            note = ""
            if has_cross_lot:
                note = "DIVERGÊNCIA DE LOTE"
                if lot_note:
                    note += "; " + lot_note

            pending = (
                None if not known or (ambiguity and shortage > EPS)
                else real_pending.get(key, ZERO)
            )
            contexts.append((
                key, main, info, stock, qty_issued, shortage, excess, note, pending,
                ambiguity, ops_only, has_cross_lot, remaining_demand, confirmed_issued,
                total_excess, reviewed_duplicate, quantity_met, issued_total,
                required_total, confirmed_total, pending_total,
            ))
            if (lot and pending is not None and pending > EPS and not ops_only
                    and str(main.get("tipo_material") or "").strip().upper() != "II"):
                requests[key] = pending

    prod_balances, other_addresses = availability.balances(model.get("stock") or ())
    allocations = availability.allocate(prod_balances, confirmed_rows, requests)
    view_rows = []
    for (
        key, main, info, stock, qty_issued, shortage, excess, note, pending,
        ambiguity, ops_only, has_cross_lot, remaining_demand, confirmed_issued,
        total_excess, reviewed_duplicate, quantity_met, issued_total,
        required_total, confirmed_total, pending_total,
    ) in contexts:
        op, code, lot = key
        balance = prod_balances.get((code, lot), availability.ProductionBalance())
        allocation = allocations.get(key)
        reserved = allocation.reserved if allocation else ZERO
        uncovered = _positive(pending - reserved) if allocation and pending is not None else None
        alternatives = list(other_addresses.get((code, lot), ())) if uncovered else []
        alternatives.sort(key=lambda row: (
            row["saldo"] + EPS < uncovered, abs(row["saldo"] - uncovered),
            -row["saldo"], row["armazem"], row["endereco"],
        ))
        canonical, detail, divergent = _lot_status(
            material=main,
            required=info["necessaria"],
            separated=info["separada"], confirmed=info["conferida"],
            issued=qty_issued, missing=pending,
            gross_missing=shortage, gross_excess=excess,
            wrong_lots=note, ambiguity=bool(ambiguity and shortage > EPS),
            saldo_prod=reserved,
            saldo=sum((row["saldo"] for row in alternatives), ZERO),
        )
        outcome = _result_category(
            canonical, detail, gross_missing=shortage,
            gross_excess=excess, wrong_lots=note,
            ambiguity=bool(ambiguity and shortage > EPS),
        )
        lot_difference = outcome in LOT_RESULT_CATEGORIES or (
            ambiguity and shortage > EPS
        )
        if lot_difference and remaining_demand is not None:
            divergent = remaining_demand > EPS
        if known and str(main.get("tipo_material") or "").strip().upper() != "II":
            if qty_issued < -EPS:
                canonical = outcome = NET_RETURN
                detail = f"{NET_RETURN}: {qty_issued}."
                divergent = True
                lot_difference = False
            elif total_excess and excess > EPS:
                canonical = status.BAIXA_ACIMA_NECESSIDADE
                outcome = TOTAL_EXCESS
                detail = (f"{TOTAL_EXCESS}: {issued_total} baixado para "
                          f"{required_total} necessário na OP/produto. {detail}")
                divergent = True
                lot_difference = False
                if reviewed_duplicate:
                    canonical = outcome = CONFIRMED_DUPLICATE
                    detail = (f"{CONFIRMED_DUPLICATE}: {issued_total} baixado para "
                              f"{required_total} necessário na OP/produto. "
                              "Quantidades originais mantidas; não gera nova baixa.")
                    divergent = False
            elif has_cross_lot and confirmed_issued:
                outcome = LOT_SWAP_CONFIRMED
                detail = (f"{outcome}: {issued_total} baixado para {confirmed_total} conferido. "
                          f"Demanda ainda não atendida na OP/produto: {remaining_demand}. {detail}")
                divergent = False
                lot_difference = True
            elif has_cross_lot and quantity_met:
                if lot and qty_issued > info["conferida"] + EPS and abs(
                    qty_issued - info["necessaria"]
                ) <= EPS:
                    outcome = CONFERENCE_NOTE
                    detail = f"Conferido: {info['conferida']}; baixado: {qty_issued}."
                else:
                    outcome = LOT_SWAP_OK
                detail = (f"{outcome}: total líquido de {issued_total} "
                          f"para {required_total} necessário. {detail}")
                divergent = False
                lot_difference = True
            elif ops_only or (not lot and qty_issued > EPS):
                # Só os lotes efetivamente movimentados, sem inventar
                # necessidade, conferência ou pendência nas linhas OPS.
                outcome = OPS_ONLY if lot else OPS_WITHOUT_LOT
                detail = f"{outcome}: {qty_issued}."
                divergent = remaining_demand > EPS
                lot_difference = True
        if allocation and pending is not None and EPS < reserved < pending - EPS:
            detail += f" · G9-PROD cobre {reserved}; faltam {uncovered} na produção."
        informative_lot_difference = lot_difference and not divergent
        row = dict(main)
        row.update({
            "op": op, "codigo": code, "lote": lot, "lotes": lot,
            "descricao": info.get("descricao") or main.get("descricao") or "",
            "necessaria": info["necessaria"],
            "separada": info["separada"],
            "conferida": info["conferida"],
            "baixada": qty_issued,
            "pendente": pending,
            "saldo": _valid_qty(stock.get("saldo")),
            "saldo_g9_prod": balance.physical if lot else None,
            "empenho_g9_prod": balance.committed if lot else None,
            "disponivel_g9_prod": allocation.before if allocation else None,
            "alocado_g9_prod": allocation.reserved if allocation else None,
            "restante_g9_prod": allocation.after if allocation else None,
            "falta_g9_prod": uncovered,
            "outros_enderecos": " | ".join(
                str(entry.get("armazem") or "") + "/" +
                str(entry.get("endereco") or "") + " · lote " +
                str(entry.get("lote") or "") + ": " +
                str(entry.get("saldo") or "")
                for entry in alternatives
            ),
            "status": canonical,
            "resultado_lote": outcome,
            "detalhe_resultado_lote": detail,
            "divergente": divergent,
            "falta_bruta_lote": shortage if known else None,
            "excesso_lote": excess if known else None,
            "pendente_total_produto": pending_total,
            "pendente_demanda_produto": remaining_demand,
            "divergencia_lote_informativa": informative_lot_difference,
            "pendencia_indeterminada": ambiguity and shortage > EPS,
            "lote_somente_ops": ops_only,
            "item_id": f"{op}:{code}:{lot}",
            "item_id_produto": main.get("item_id"),
            "alertas": [outcome] if divergent else [],
        })
        view_rows.append(row)

    lot_frame = pd.DataFrame(view_rows)
    headers_frame = headers.copy()
    if lot_frame.empty:
        return lot_frame, headers_frame
    counts = defaultdict(list)
    for record in view_rows:
        counts[record["op"]].append(record)
    for idx, header in headers_frame.iterrows():
        lines = counts.get(str(header["op"]), [])
        if not lines:
            continue
        headers_frame.at[idx, "itens"] = len(lines)
        headers_frame.at[idx, "produtos"] = len(lines)
        headers_frame.at[idx, "separados"] = sum(
            _valid_qty(line["separada"]) > EPS for line in lines
        )
        headers_frame.at[idx, "conferidos"] = sum(
            _valid_qty(line["conferida"]) > EPS for line in lines
        )
        headers_frame.at[idx, "baixados"] = sum(
            line["status"] == status.PRODUTO_CONSUMIDO for line in lines
        )
        headers_frame.at[idx, "divergencias"] = sum(
            bool(line["divergente"]) for line in lines
        )
    return lot_frame, headers_frame
