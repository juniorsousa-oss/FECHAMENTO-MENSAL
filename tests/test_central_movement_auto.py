from datetime import date
from unittest import TestCase
from unittest.mock import patch

import central_movement_auto as a

def allow():
    return True


TODAY = date(2026, 12, 11)
KEYS = a.feeds.KARDEX_KEYS


def _row(day, warehouse="S2", code="00000001", q="1"):
    return {"data": day, "armazem": warehouse, "codigo": code, "qtd_entrada": q}


def _parsed(rows, *, ops=False):
    days = [r["data"] for r in rows]
    return {"meta": {"sha256": "a" * 64, "arquivo_nome": "arquivo.xltx",
                     "periodo_inicio": min(days), "periodo_fim": max(days),
                     "versao": a.ops.VERSION if ops else ""}, "rows": rows}


def _state(applied=()):
    return {k: {"token": "t" + k, "meta": {}, "current": True, "applied": k in applied}
            for k in (*KEYS, "ops")}


def _ka_parts():
    return {k: _parsed([_row("2026-11-28", w), _row("2026-12-01", w),
                         _row("2026-12-11", w, "00000002")])
            for k, w in zip(KEYS, ("S2", "EP", "E2"))}


def _oprow(day, q="1", op="123"):
    return {"data": day, "op": op, "codigo": "00000001", "lote": "000000000",
            "tipo_movimento": "RE0", "tes": "520", "quantidade": q, "documento": "001",
            "linha_origem": 2}


class TestAutomaticMovementRefresh(TestCase):
    def test_scope_only_current_month_and_refuses_future_or_retro_only(self):
        current = a._current_subset(_parsed([_row("2026-11-26"), _row("2026-12-02")]), TODAY)
        self.assertEqual([r["data"] for r in current["rows"]], ["2026-12-02"])
        self.assertEqual(current["meta"]["periodo_inicio"], "2026-12-02")
        self.assertFalse(current["meta"]["periodo_informado"])
        with self.assertRaisesRegex(ValueError, "Sem movimentos"):
            a._current_subset(_parsed([_row("2026-11-26")]), TODAY)
        with self.assertRaisesRegex(ValueError, "data futura"):
            a._current_subset(_parsed([_row("2026-12-12")]), TODAY)

    def test_exact_multiset_never_deletes_changes_or_deduplicates_implicitly(self):
        r1 = _row("2026-12-02")
        r2 = _row("2026-12-02", code="00000002")
        self.assertEqual(a._prove_additive([r1, r2], [{**r1, "qtd_entrada": "1.0"}], a._kardex_key), 1)
        self.assertEqual(a._prove_additive([r1], [r1], a._kardex_key), 0)
        with self.assertRaisesRegex(ValueError, "ausentes ou modificados"):
            a._prove_additive([r1], [r1, r1], a._kardex_key)
        with self.assertRaisesRegex(ValueError, "ausentes ou modificados"):
            a._prove_additive([r1], [{**r1, "qtd_entrada": "2"}], a._kardex_key)
        with self.assertRaisesRegex(ValueError, "identidade repetida"):
            a._prove_additive([r1, r1], [r1], a._kardex_key)

    def test_kardex_has_single_persisted_cohort_and_no_closed_history_scope(self):
        parts = _ka_parts()
        current = [_row("2026-12-01", w) for w in ("S2", "EP", "E2")]
        with patch.object(a.feeds, "parse_current_source", side_effect=lambda k, _: parts[k]), \
             patch.object(a, "_active_kardex", return_value=current), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import") as save, \
             patch.object(a.feeds, "verify_current") as verify, \
             patch.object(a.feeds, "mark_applied") as mark:
            result = a._sync_kardex(_state(), TODAY, lambda: ["2026-11-01"], allow)
            self.assertIn("3 movimentos novos", result)
            self.assertEqual(save.call_count, 1)
            self.assertEqual(mark.call_count, 3)
            self.assertEqual(verify.call_count, 3)
            batch = save.call_args.args[0]
            self.assertEqual({r["data"][:7] for r in batch["rows"]}, {"2026-12"})
            self.assertEqual({s["armazem"] for s in batch["meta"]["escopos"]}, {"S2", "EP", "E2"})

    def test_kardex_omission_in_one_warehouse_protects_all_three(self):
        parts = _ka_parts()
        current = [_row("2026-12-09", "E2", "99999999")]
        with patch.object(a.feeds, "parse_current_source", side_effect=lambda k, _: parts[k]), \
             patch.object(a, "_active_kardex", return_value=current), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import") as save, \
             patch.object(a.feeds, "mark_applied") as mark:
            with self.assertRaisesRegex(ValueError, "E2.*ausentes"):
                a._sync_kardex(_state(), TODAY, lambda: [], allow)
            self.assertFalse(save.called)
            self.assertFalse(mark.called)

    def test_mixed_ops_ignores_closed_and_retroactive_changes(self):
        old_closed, tail = _oprow("2026-11-29"), _oprow("2026-12-10")
        old_open = _oprow("2026-12-03")
        prev = _parsed([old_closed, tail, old_open], ops=True)
        incoming = _parsed([_oprow("2026-11-29", "200"), old_open, _oprow("2026-12-04")], ops=True)
        with patch.object(a.feeds, "parse_current_source", return_value=incoming), \
             patch.object(a.ops, "load", return_value=prev), \
             patch.object(a.ops, "save") as save, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            self.assertIn("1 movimentos novos", a._sync_ops(_state()["ops"], TODAY, lambda: ["2026-11"], allow))
            candidate = save.call_args.args[0]
            self.assertEqual({r["data"] for r in candidate["rows"]}, {"2026-12-03", "2026-12-04"})
            stored = a.ops.plan_period_replace(candidate, prev)["candidate"]["rows"]
            self.assertIn(old_closed, stored)
            self.assertIn(tail, stored)
            self.assertEqual(mark.call_args.args[2], 2)

    def test_ops_identical_does_not_resave_even_if_export_line_numbers_moved(self):
        old = _oprow("2026-12-03")
        prev = _parsed([old], ops=True)
        incoming = _parsed([{**old, "linha_origem": 92}], ops=True)
        with patch.object(a.feeds, "parse_current_source", return_value=incoming), \
             patch.object(a.ops, "load", return_value=prev), \
             patch.object(a.ops, "read_meta", return_value=prev["meta"]), \
             patch.object(a.ops, "save") as save, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            self.assertIn("0 movimentos novos", a._sync_ops(_state()["ops"], TODAY, lambda: [], allow))
            self.assertFalse(save.called)
            self.assertTrue(mark.called)

    def test_operator_refresh_continues_independently_and_skips_already_applied(self):
        state = _state(applied=KEYS)
        with patch.object(a.feeds, "feed_state", return_value=state), \
             patch.object(a, "_sync_kardex") as ka, \
             patch.object(a, "_sync_ops", side_effect=a.ReviewRequired("Recorte incompatível")):
            result = a.refresh_open_movements(TODAY, lambda: [], can_write=allow)
            self.assertFalse(ka.called)
            self.assertIn("Recorte incompatível", result["warning"][0])

    def test_competence_closed_while_validating_blocks_write(self):
        incoming = _parsed([_oprow("2026-12-03")], ops=True)
        with patch.object(a.feeds, "parse_current_source", return_value=incoming), \
             patch.object(a.ops, "load", return_value={}), \
             patch.object(a.ops, "save") as save, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            with self.assertRaisesRegex(ValueError, "já está encerrada|está encerrada"):
                a._sync_ops(_state()["ops"], TODAY, iter(([], ["2026-12-01"])).__next__, allow)
            self.assertFalse(save.called)
            self.assertFalse(mark.called)


    def test_public_refresh_and_expired_admin_do_not_call_sources(self):
        from period_access import ADMIN_KEY
        session = {}
        self.assertFalse(a.request_admin_refresh(session))
        self.assertFalse(a.pending_admin_refresh(session))
        session[ADMIN_KEY] = ("adm", float("inf"))
        a.request_admin_refresh(session)
        session[ADMIN_KEY] = ("adm", 0)
        self.assertFalse(a.pending_admin_refresh(session))
        with patch.object(a.feeds, "feed_state") as state:
            self.assertEqual(a.refresh_open_movements(TODAY, lambda: [], can_write=lambda: False),
                             {"warning": [], "success": []})
            self.assertFalse(state.called)

    def test_private_error_details_not_returned(self):
        with patch.object(a.feeds, "feed_state", side_effect=RuntimeError("Dados sensíveis de storage")):
            result = a.refresh_open_movements(TODAY, lambda: [], can_write=allow)
        self.assertTrue(result["warning"])
        self.assertNotIn("sensíveis", str(result))


    def test_expired_admin_between_preview_and_commit_does_not_write(self):
        incoming = _parsed([_oprow("2026-12-03")], ops=True)
        with patch.object(a.feeds, "parse_current_source", return_value=incoming), \
             patch.object(a.ops, "load", return_value={}), \
             patch.object(a.ops, "save") as save, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            with self.assertRaisesRegex(a.ReviewRequired, "sessão ADM"):
                a._sync_ops(_state()["ops"], TODAY, lambda: [], lambda: False)
            self.assertFalse(save.called)
            self.assertFalse(mark.called)


    def test_identical_kardex_rows_refresh_audited_token_before_receipt(self):
        parts = _ka_parts()
        current_parts = {key: a._current_subset(part, TODAY) for key, part in parts.items()}
        archive = a.history.merge_central_kardex(
            current_parts, {key: "version-anterior" for key in KEYS}, current_month="2026-12",
        )
        current = archive["rows"]
        state = _state()
        event_order = []
        with patch.object(a.feeds, "parse_current_source", side_effect=lambda k, _: parts[k]), \
             patch.object(a, "_active_kardex", return_value=current), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import", side_effect=lambda *args: event_order.append("history")) as persist, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied", side_effect=lambda *args: event_order.append("receipt")):
            self.assertIn("0 movimentos novos", a._sync_kardex(state, TODAY, lambda: ["2026-11"], allow))
            saved_batch = persist.call_args.args[0]
            self.assertEqual(saved_batch["rows"], current)
            self.assertNotEqual(saved_batch["meta"]["import_id"], archive["meta"]["import_id"])
            self.assertEqual(saved_batch["meta"]["escopos"], archive["meta"]["escopos"])
            self.assertEqual(
                {k: v["token"] for k, v in saved_batch["meta"]["fontes_central"].items()},
                {k: state[k]["token"] for k in KEYS},
            )
            self.assertEqual(event_order, ["history", "receipt", "receipt", "receipt"])

    def test_no_new_receipt_if_kardex_token_history_cannot_be_saved(self):
        parts = _ka_parts()
        same = [r for part in parts.values() for r in part["rows"] if r["data"].startswith("2026-12")]
        with patch.object(a.feeds, "parse_current_source", side_effect=lambda k, _: parts[k]), \
             patch.object(a, "_active_kardex", return_value=same), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import", side_effect=RuntimeError("não persistido")), \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            with self.assertRaises(RuntimeError):
                a._sync_kardex(_state(), TODAY, lambda: [], allow)
            self.assertFalse(mark.called)
