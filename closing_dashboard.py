"""Read-only presentation rules for Dashboard's distinct stock periods."""


def read_quality_rows(info, analysed_month, live_month, selected_context, central_context, historical_reader):
    """Look up errors in the same source as the displayed balance."""
    if info.get("manual_snapshot"):
        return list(selected_context.get("errors") or [])
    if info.get("preview") and analysed_month == live_month:
        return list(central_context.get("errors") or [])
    return list(historical_reader(analysed_month) or [])


def closing_status(*, saved, available, errors):
    if saved:
        return "Já encerrada"
    if not available:
        return "Sem base para fechar"
    if errors:
        return "Bloqueada por pendências"
    return "Pronta para conferência"


CLOSING_KEY_PREFIX = "fm_competencia_encerrada_v1:"


def _base_stamp(info):
    return str(info.get("importado_em") or "")


def valid_closing_base(info):
    """Só uma carga persistida, com linhas válidas, pode ser fechada."""
    return bool(
        not info.get("preview")
        and info.get("status") == "VALIDO"
        and int(info.get("linhas_validas") or 0) > 0
        and not int(info.get("linhas_invalidas") or 0)
        and _base_stamp(info)
    )


def official_closing_keys(imports, records):
    """Uma importação é evidência da base, não do comando de fechamento."""
    stamps = {
        str(row.get("competencia") or ""): _base_stamp(row)
        for row in imports if valid_closing_base(row)
    }
    return {
        key for key, stamp in stamps.items()
        if key and isinstance(records.get(key), dict)
        and records[key].get("modo") == "MANUAL"
        and records[key].get("importado_em") == stamp
    }


def close_selected_month(month, live_month, expected_base, confirmed, read_imports, read_records, write):
    """Confirma a versão que o operador conferiu, sem reimportar o Analítico."""
    if not confirmed or month >= live_month or month.day != 1:
        raise ValueError("Confirme uma competência anterior para gravar o fechamento.")
    key = month.isoformat()
    imports = read_imports()
    latest = next((row for row in imports if row.get("competencia") == key), {})
    if not valid_closing_base(latest) or _base_stamp(latest) != expected_base:
        raise ValueError("A base da competência mudou ou não é válida. Confira-a novamente.")
    if key in official_closing_keys(imports, read_records()):
        return
    write(key, {"modo": "MANUAL", "importado_em": expected_base})


def opening_stock_rows(live_month, imports, summaries, records):
    """Projeta só valores de abertura; nunca cria um mês navegável."""
    from datetime import timedelta

    prior_key = (live_month.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
    prior_imports = [entry for entry in imports if entry.get("competencia") == prior_key]
    if prior_key not in official_closing_keys(prior_imports, records):
        return []
    snapshot = [row for row in summaries if row.get("competencia") == prior_key]
    if not any(row.get("dimensao") == row.get("chave") == "TOTAL"
               and row.get("valor_total") is not None for row in snapshot):
        return []
    fields = ("competencia", "dimensao", "chave", "armz", "tp", "valor_total")
    return [{field: row.get(field) for field in fields} for row in snapshot
            if row.get("dimensao") in {"TOTAL", "ARMZ", "TP"}]
