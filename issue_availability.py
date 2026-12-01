"""Distribuição virtual do saldo líquido de produção na ordem do Relatório Geral."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

import movements as mv
from ops_lot_source import lot

ZERO = Decimal(0)
PRODUCTION = "G9-PROD"


@dataclass(frozen=True)
class ProductionBalance:
    physical: Decimal = ZERO
    committed: Decimal = ZERO
    free: Decimal = ZERO


@dataclass(frozen=True)
class Allocation:
    before: Decimal
    reserved: Decimal
    after: Decimal


def balances(stock):
    """Agregar saldo e empenho por endereço/lote/armazém antes de limitar a zero.

    Empenho excedente de um endereço/armazém não toma estoque de outro.
    Os saldos físicos de origem permanecem intocados.
    """
    grouped = defaultdict(lambda: [ZERO, ZERO])
    for row in stock:
        code = str(row.get("codigo") or "").strip()
        batch = lot(row.get("lote"))
        if not code or not batch:
            continue
        wh = str(row.get("armazem") or "").strip()
        addr = str(row.get("endereco") or "").strip().upper()
        grouped[code, batch, wh, addr][0] += mv.decimal(row.get("saldo"))
        grouped[code, batch, wh, addr][1] += mv.decimal(row.get("empenho"))

    production = defaultdict(ProductionBalance)
    other_addresses = defaultdict(list)
    for (code, batch, wh, addr), (physical, committed) in grouped.items():
        # Empenho negativo não pode fabricar saldo acima do físico.
        committed = max(committed, ZERO)
        free = max(physical - committed, ZERO)
        key = code, batch
        if addr == PRODUCTION:
            prev = production[key]
            production[key] = ProductionBalance(
                prev.physical + physical, prev.committed + committed, prev.free + free
            )
        elif free > ZERO:
            other_addresses[key].append(
                {"armazem": wh, "endereco": addr, "lote": batch, "saldo": free}
            )
    return production, other_addresses


def allocate(production, confirmed_rows, requests):
    """Consumir somente pendência comprovada, nunca baixa já efetuada.

    As linhas repetidas da mesma OP + produto + lote podem estar intercaladas
    com outras OPs. Desconta primeiro a parte já baixada nas linhas daquela OP;
    depois distribui a pendência na ordem original, antes de filtros/exportação.
    """
    confirmed = defaultdict(Decimal)
    for key, qty in confirmed_rows:
        if key in requests:
            confirmed[key] += qty
    credit = {key: max(confirmed[key] - qty, ZERO) for key, qty in requests.items()}
    pending = dict(requests)
    pool = {key: balance.free for key, balance in production.items()}
    result = {}
    for key, confirmed_qty in confirmed_rows:
        if pending.get(key, ZERO) <= ZERO:
            continue
        covered = min(credit[key], confirmed_qty)
        credit[key] -= covered
        demand = min(confirmed_qty - covered, pending[key])
        if demand <= ZERO:
            continue
        pending[key] -= demand
        stock_key = key[1:]
        before = pool.get(stock_key, ZERO)
        reserved = min(before, demand)
        after = before - reserved
        pool[stock_key] = after
        previous = result.get(key)
        result[key] = Allocation(
            previous.before if previous else before,
            (previous.reserved if previous else ZERO) + reserved,
            after,
        )
    return result
