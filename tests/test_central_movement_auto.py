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

    def test_manual_prior_open_ops_can_be_confirmed_at_year_rollover(self):
        today = date(2027, 1, 2)
        entry = _state()["ops"]
        previous = _oprow("2026-11-30")
        december = _oprow("2026-12-31")
        fresh = _parsed([previous, december], ops=True)
        with patch.object(a.feeds, "load_parsed", return_value=fresh), \
             patch.object(a.ops, "load", return_value=fresh), \
             patch.object(a.ops, "read_meta", return_value=fresh["meta"]), \
             patch.object(a.ops, "save") as save, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            self.assertEqual(a.ops_open_month_choices(today, lambda: ["2026-11"]), ["2027-01", "2026-12"])
            part = a.load_open_ops(entry, today, lambda: ["2026-11"], target_month="2026-12")
            self.assertEqual([r["data"] for r in part["rows"]], ["2026-12-31"])
            preview = a.plan_open_ops(part, fresh, today, lambda: ["2026-11"], target_month="2026-12")
            self.assertIn(previous, preview["candidate"]["rows"])
            result = a.commit_reviewed_open_ops(part, entry, today, lambda: ["2026-11"], allow,
                       expected_previous_sha=preview["impact"]["sha256_anterior"], target_month="2026-12")
            self.assertFalse(result["saved"])
            save.assert_not_called()
            mark.assert_called_once_with("ops", entry, 1)

    def test_manual_prior_ops_refuses_closed_older_or_mixed_current_month(self):
        today = date(2027, 1, 2)
        entry = _state()["ops"]
        fresh = _parsed([_oprow("2026-12-31"), _oprow("2027-01-02")], ops=True)
        with patch.object(a.feeds, "load_parsed", return_value=fresh):
            with self.assertRaisesRegex(a.ReviewRequired, "encerrada"):
                a.load_open_ops(entry, today, lambda: ["2026-12-01"], target_month="2026-12")
            with self.assertRaisesRegex(a.ReviewRequired, "imediatamente anterior"):
                a.load_open_ops(entry, today, lambda: [], target_month="2026-11")
            with self.assertRaisesRegex(a.ReviewRequired, "mês corrente"):
                a.load_open_ops(entry, today, lambda: [], target_month="2026-12")
            part = a.load_open_ops(entry, today, lambda: [], target_month="2027-01")
            self.assertEqual([r["data"] for r in part["rows"]], ["2027-01-02"])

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

    def test_kardex_replaces_retroactive_changes_and_estornos_only_inside_scope(self):
        old = a.history.prepare_import(_parsed([
            _row("2026-12-01", "S2", "estornado"),
            _row("2026-12-03", "S2", "corrigido", "1"),
            _row("2026-12-11", "S2", "fora_recorte"),
            _row("2026-12-03", "EP"),
            _row("2026-11-29", "S2", "novembro"),
        ]), "2026-11-01", "2026-12-11")
        fresh = _parsed([_row("2026-12-03", "S2", "corrigido", "2"),
                         _row("2026-12-05", "S2", "novo")])
        fresh["meta"].update(periodo_inicio="2026-12-01", periodo_fim="2026-12-07", periodo_informado=True)
        key = "kardex_s2"
        with patch.object(a.feeds, "parse_current_source", return_value=fresh), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import") as save, \
             patch.object(a.feeds, "verify_current") as verify, \
             patch.object(a.feeds, "mark_applied") as mark:
            self.assertIn("2 movimentos vigentes", a._sync_kardex(key, _state()[key], TODAY,
                                                               lambda: ["2026-11"], allow))
            new = save.call_args.args[0]
            active = [r for pack in a.history.resolve([old, new])["imports"] for r in pack["rows"]]
            self.assertEqual({(r["armazem"], r["codigo"], r["qtd_entrada"]) for r in active},
                             {("S2", "corrigido", "2"), ("S2", "novo", "1"),
                              ("S2", "fora_recorte", "1"), ("EP", "00000001", "1"),
                              ("S2", "novembro", "1")})
            self.assertEqual({s["armazem"] for s in new["meta"]["escopos"]}, {"S2"})
            self.assertEqual(new["meta"]["escopos"][0]["periodo_fim"], "2026-12-07")
            self.assertEqual(mark.call_count, 1)
            self.assertEqual(verify.call_count, 2)

    def test_one_missing_or_invalid_warehouse_does_not_stop_the_others(self):
        state = _state(applied=["ops"])
        state["kardex_ep"]["current"] = False
        with patch.object(a.feeds, "feed_state", side_effect=None, wraps=a.feeds.feed_state) as feed:
            feed.return_value = state
            with patch.object(a, "_sync_kardex", side_effect=[ValueError("layout"), "E2 confirmado"]) as sync:
                result = a.refresh_open_movements(TODAY, lambda: [], can_write=allow)
        self.assertEqual([c.args[0] for c in sync.call_args_list], ["kardex_s2", "kardex_e2"])
        self.assertEqual(result["success"], ["E2 confirmado"])
        self.assertEqual(len(result["warning"]), 2)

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


    def test_identical_content_new_token_saved_before_receipt(self):
        key = "kardex_s2"
        part = _ka_parts()[key]
        event_order = []
        with patch.object(a.feeds, "parse_current_source", return_value=part), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import", side_effect=lambda *args: event_order.append("history")) as persist, \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied", side_effect=lambda *args: event_order.append("receipt")):
            a._sync_kardex(key, _state()[key], TODAY, lambda: ["2026-11"], allow)
        self.assertEqual(event_order, ["history", "receipt"])
        self.assertEqual(persist.call_args.args[0]["meta"]["fontes_central"][key]["token"], "t" + key)

    def test_no_receipt_if_kardex_history_cannot_be_saved(self):
        key = "kardex_s2"
        with patch.object(a.feeds, "parse_current_source", return_value=_ka_parts()[key]), \
             patch.object(a.store, "list_imports", return_value=[]), \
             patch.object(a.store, "save_import", side_effect=RuntimeError("não persistido")), \
             patch.object(a.feeds, "verify_current"), \
             patch.object(a.feeds, "mark_applied") as mark:
            with self.assertRaisesRegex(RuntimeError, "não persistido"):
                a._sync_kardex(key, _state()[key], TODAY, lambda: [], allow)
            self.assertFalse(mark.called)

    def test_closed_or_wrong_warehouse_cannot_be_persisted(self):
        key = "kardex_s2"
        with patch.object(a.feeds, "parse_current_source", return_value=_ka_parts()["kardex_ep"]), \
             patch.object(a.store, "save_import") as save:
            with self.assertRaisesRegex(ValueError, "encerrada"):
                a._sync_kardex(key, _state()[key], TODAY, lambda: ["2026-12"], allow)
            with self.assertRaisesRegex(ValueError, "Armazém incompatível"):
                a._sync_kardex(key, _state()[key], TODAY, lambda: [], allow)
        self.assertFalse(save.called)

    def test_automatic_check_is_only_admin_and_throttled(self):
        from period_access import ADMIN_KEY
        self.assertFalse(a.admin_kardex_due({}))
        session = {ADMIN_KEY: ("adm", float("inf"))}
        with patch.object(a, "monotonic", side_effect=[200, 379, 380]):
            self.assertTrue(a.admin_kardex_due(session))
            self.assertFalse(a.admin_kardex_due(session))
            self.assertTrue(a.admin_kardex_due(session))
