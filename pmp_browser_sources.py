"""Ponte confiável para a cópia das bases manuais no navegador do usuário."""
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path

import streamlit as st

KEYS = ("for001", "relatorio_geral", "ops")
MAX_RAW = 48 * 1024 * 1024
MAX_ENCODED = 64 * 1024 * 1024
BRIDGE = st.components.v2.component(
    "setta_baixas_browser_sources",
    js=(Path(__file__).resolve().parent / "assets/setta-baixas-storage.js").read_text(),
)


def mount(command):
    result = BRIDGE(key="fm_pmp_local_storage", data=command, height=0,
                    on_receipt_change=lambda: None)
    return result.get("receipt")


def pack_uploaded(uploads, parse_payload):
    files, staged = {}, {}
    total = 0
    for key, file in uploads.items():
        if key not in KEYS or file is None:
            continue
        raw = file.getvalue()
        total += len(raw)
        if total > MAX_RAW:
            raise ValueError("As bases manuais ultrapassam 48 MB. Use a Central para arquivos maiores.")
        parsed = parse_payload(key, {"normalized": False, "raw": raw})
        name = Path(file.name).name[:150]
        files[key] = {"name": name, "raw": b64encode(raw).decode("ascii"),
                      "sha256": sha256(raw).hexdigest()}
        staged[key] = {"name": name, "data": parsed, "sha256": files[key]["sha256"]}
    if not files:
        raise ValueError("Selecione ao menos um arquivo atualizado.")
    return files, staged


def restore_files(files, parse_payload):
    if not isinstance(files, dict) or any(key not in KEYS for key in files):
        raise ValueError("Cópia local inválida.")
    total = 0
    manual = {}
    for key, file in files.items():
        if not isinstance(file, dict) or not isinstance(file.get("raw"), str):
            raise ValueError("Cópia local inválida.")
        total += len(file["raw"])
        if total > MAX_ENCODED:
            raise ValueError("Cópia local acima do limite.")
        raw = b64decode(file["raw"], validate=True)
        digest = sha256(raw).hexdigest()
        if digest != file.get("sha256"):
            raise ValueError("Arquivo salvo com integridade inválida.")
        manual[key] = {"name": Path(str(file.get("name") or "")).name[:150],
                       "sha256": digest,
                       "data": parse_payload(key, {"normalized": False, "raw": raw})}
    return manual
