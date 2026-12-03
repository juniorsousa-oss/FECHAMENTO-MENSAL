from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from streamlit.testing.v1 import AppTest

PROGRAM = '''
import pandas as pd
import issue_check as c
import issue_check_ui as ui
from datetime import date
g = pd.DataFrame([
    {"Projeto": "26000101001", "Código": "00001000", "Lote": "000001", "Descrição": "MATERIAL CONFIRMADO", "Qtd. necessária": 10,
     "Qtd. atendida": 10, "Data de separação": "19/10/26 08:00", "Data de conferência": "20/10/26 08:00"},
    {"Projeto": "26000201001", "Código": "00002000", "Lote": "000002", "Descrição": "OUTRO MATERIAL", "Qtd. necessária": 3,
     "Qtd. atendida": 3, "Data de separação": "19/10/26 08:00", "Data de conferência": None},
    {"Projeto": "26000301001", "Código": "00002000", "Lote": "000002",
     "Qtd. necessária": 3, "Qtd. atendida": 0},
    {"Projeto": "26000401001", "Código": "00002000", "Lote": "000002",
     "Qtd. necessária": 3, "Qtd. atendida": 0},
])
s = pd.DataFrame([{"Produto": "00001000", "Lote": "000001", "Armazem": "S2", "Endereco": "G9-PROD", "Quantidade": 6}])
m = [{"codigo": "00001000", "ae_original": "OP26000101001", "armazem": "S2", "data": "2026-10-20", "tes": "550", "qtd_saida": "4", "qtd_entrada": None, "documento": "DOC", "arquivo_origem": "teste.xlsx", "linha_origem": 3}]
meta = [{"arquivo_nome": "teste.xlsx", "periodo_inicio": "2026-01-01", "periodo_fim": "2026-10-21", "lancamentos": 1}]
model = c.reconcile(c.parse_general(g), c.parse_stock(s), m, history_metas=meta, as_of="2026-10-21")
model["source_meta"] = {key: {"last_file_name": "base_21-10-2026.xlsx", "source_version": 1, "last_update_at": "2026-10-21T10:00:00+00:00"} for key in ui.SOURCE_KEYS}
model["history_meta"] = meta
model["duplicates"] = 0
model = ui.op_rules.apply(model)
model["ops"]["data_faturamento"] = model["ops"]["op"].map({
    "26000101001": "20/10/2026", "26000201001": "21/10/2026",
    "26000301001": "30/09/2026", "26000401001": "NI",
})
ui.render_results(model, today=date(2026, 10, 21))
'''


class FallbackFonteGeralTests(unittest.TestCase):
    """Verifica isolamento por versão: não cruza lote de arquivos diferentes."""

    def setUp(self):
        import issue_check_ui as ui
        ui._source.clear()

    def tearDown(self):
        import issue_check_ui as ui
        ui._source.clear()

    def _payload_sem_lote(self):
        return {
            "normalized": True, "pack": {
                "sheets": [{"name": "Geral", "rows": [
                    ["Projeto", "Código", "Qtd. necessária", "Qtd. atendida",
                     "Data de separação", "Data de conferência"],
                    ["26000101001", "00001000", 1, 1, "", ""],
                ]}]
            }
        }

    def test_fallback_bruto_mesma_versao_salva_o_lote_e_sinaliza(self):
        from unittest.mock import patch
        import issue_check_ui as ui
        dados = [{"codigo": "00001000", "lote": "000001"}]
        meta = {"version": 40, "status": "ATUALIZADO"}
        with patch.object(ui.central, "download_preferred_source",
                          return_value=(self._payload_sem_lote(), meta)), \
             patch.object(ui.central, "download_source",
                          return_value=(b"excel_teste", {"version": 40})), \
             patch.object(ui.check, "parse_raw", return_value=dados) as raw_parser:
            rows, result = ui._source("relatorio_geral", 40, "2026-11-11")
        self.assertEqual(rows[0]["lote"], "000001")
        self.assertIn("normalizado sem Lote", result["diagnostico_leitura"])
        raw_parser.assert_called_once_with(b"excel_teste", "relatorio_geral")

    def test_fallback_rejeita_excel_de_versao_diferente(self):
        from unittest.mock import patch
        import issue_check_ui as ui
        meta = {"version": 40, "status": "ATUALIZADO"}
        with patch.object(ui.central, "download_preferred_source",
                          return_value=(self._payload_sem_lote(), meta)), \
             patch.object(ui.central, "download_source",
                          return_value=(b"excel_teste", {"version": 39})), \
             patch.object(ui.check, "parse_raw") as parse:
            with self.assertRaisesRegex(RuntimeError, "versões diferentes"):
                ui._source("relatorio_geral", 40, "2026-11-11")
        parse.assert_not_called()

    def test_bruto_sem_lote_exibe_erro_preciso(self):
        from unittest.mock import patch
        import issue_check_ui as ui
        meta = {"version": 40, "status": "ATUALIZADO"}
        with patch.object(ui.central, "download_preferred_source",
                          return_value=(self._payload_sem_lote(), meta)), \
             patch.object(ui.central, "download_source",
                          return_value=(b"excel_teste", {"version": 40})), \
             patch.object(ui.check, "parse_raw",
                          side_effect=ValueError("sem a coluna Lote")):
            with self.assertRaisesRegex(RuntimeError, "nem no Excel original"):
                ui._source("relatorio_geral", 40, "2026-11-11")


class IssueCheckUITests(unittest.TestCase):
    def test_source_date_mismatch_is_not_a_banner_but_other_warnings_remain(self):
        program = PROGRAM.replace(
            "ui.render_results(model, today=",
            'model["source_meta"]["endereco"]["last_file_name"] = "base_22-10-2026.xlsx"\n'
            'model["source_meta"]["relatorio_geral"]["diagnostico_leitura"] = "Aviso técnico do leiaute"\n'
            "ui.render_results(model, today=",
        )
        app = AppTest.from_string(program, default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertEqual([entry.value for entry in app.warning], ["Aviso técnico do leiaute"])
        self.assertTrue(any("OP 26000101001" in button.label for button in app.button))

    def test_switching_op_keeps_headers_and_only_one_details_table(self):
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        next(x for x in app.selectbox if x.label == "Mostrar").set_value("Todos")
        next(b for b in app.button if b.label == "Buscar").click().run()
        def headers():
            return [(b.key, b.label) for b in app.button if b.key and b.key.startswith("fm_issue_select_")]
        def get_value():
            return app.dataframe[0].value.iloc[0]["Descrição"]
        before = headers()
        self.assertEqual(len(before), 2)
        for index, label in ((0, "MATERIAL CONFIRMADO"), (1, "OUTRO MATERIAL")):
            app.button(key=before[index][0]).click().run()
            self.assertFalse(app.exception)
            self.assertEqual(headers(), before)
            self.assertEqual(len(app.dataframe), 1)
            self.assertFalse(any("PRÉVIA DO EXCEL" in t.label for t in app.toggle))
            self.assertEqual(get_value(), label)
            self.assertEqual(len(app.expander), 1)
        app.button(key=before[1][0]).click().run()
        self.assertEqual(headers(), before)
        self.assertEqual(len(app.dataframe), 0)

    def test_op_filters_material_evidence_and_export(self):
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertEqual([e.label for e in app.expander], ["Filtros"])
        self.assertTrue(any("ORDEM COM ALERTA" in b.label for b in app.button))
        self.assertFalse(any("ORDEM EM SEPARAÇÃO" in b.label for b in app.button))
        self.assertEqual(len(app.dataframe), 0)  # nenhum detalhe pesado antes do clique
        self.assertFalse(any(r.label == "Consulta" for r in app.radio))

        next(b for b in app.button if "OP 26000101001" in b.label).click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe), 1)
        self.assertFalse(any("Histórico incompleto" in t.value.columns for t in app.dataframe))
        self.assertIn("Outros endereços", app.dataframe[0].value.columns)

        # A tabela possui seleção nativa (checkbox) e já não oferece a
        # busca duplicada por selectbox. Evidências só aparecem após seleção.
        self.assertFalse(any(x.label == "DETALHAR MATERIAL E EVIDÊNCIAS" for x in app.selectbox))
        self.assertEqual(len(app.tabs), 0)
        import issue_check_ui as ui
        frame = ui._filter(pd.DataFrame([{"op": "26000101001", "item_id": "a"},
                                        {"op": "26000201001", "item_id": "b"}]),
                           "", "Todos")
        self.assertEqual(ui._material_at_position(frame, {"rows": [0]})["item_id"], "a")
        self.assertEqual(ui._material_at_position(frame, {"rows": [1]})["item_id"], "b")
        self.assertIsNone(ui._material_at_position(frame, {"rows": []}))

        next(x for x in app.selectbox if x.label == "Mostrar").set_value("Com alertas")
        # Formulários só enviam os valores rascunhados quando recebem submit.
        self.assertEqual(len([b for b in app.button if "OP 2600" in b.label]), 1)
        next(b for b in app.button if b.label == "Buscar").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len([b for b in app.button if "OP 2600" in b.label]), 1)

        next(x for x in app.selectbox if x.label == "Mostrar").set_value("Prioridade")
        next(x for x in app.text_input if x.label == "Buscar OP").set_value("26000201001")
        self.assertFalse(app.exception)
        next(b for b in app.button if b.label == "Buscar").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len([b for b in app.button if "OP 2600" in b.label]), 1)
        self.assertTrue(any("ORDEM EM SEPARAÇÃO" in b.label for b in app.button))
        self.assertFalse(any("PREPARAR EXCEL" in b.label for b in app.button))
        self.assertFalse(any("CRITÉRIOS TÉCNICOS" in t.label for t in app.toggle))


    def test_result_color_only_for_real_material_alert(self):
        import issue_check_ui as ui
        self.assertEqual(
            ui._result_style({
                "status": "PRODUTO CONSUMIDO",
                "divergente": False, "historico_incompleto": True,
            }), "",
        )
        self.assertEqual(
            ui._result_style({
                "status": "PRODUTO NÃO CONSUMIDO SEM SALDO PARA CONSUMO",
                "divergente": True, "historico_incompleto": False,
            }),
            "background-color:#fef2f2;color:#991b1b",
        )
        self.assertEqual(
            ui._result_style({
                "status": "PRODUTO CONSUMIDO", "divergente": False,
            }), "",
        )

    def test_active_alert_is_red_even_when_its_category_is_usually_amber(self):
        import issue_check_ui as ui
        for outcome in [
            "PRODUTO AGUARDANDO SEPARAÇÃO",
            "PRODUTO SEPARADO AGUARDANDO CONFERÊNCIA",
            "BAIXA A MAIOR NESTE LOTE",
            "BAIXA A MENOR NESTE LOTE",
            "DIVERGÊNCIA DE LOTE",
        ]:
            for alert in (True, False):
                with self.subTest(outcome=outcome, alert=alert):
                    self.assertEqual(
                        ui._result_style({
                            "resultado_lote": outcome,
                            "divergente": alert,
                        }),
                        ("background-color:#fef2f2;color:#991b1b" if alert
                         else "background-color:#fff3d6;color:#92400e"),
                    )
        self.assertEqual(
            ui._result_style({
                "resultado_lote": "DIVERGÊNCIA DE LOTES — PENDÊNCIA A APURAR",
                "divergente": True,
            }),
            "background-color:#fef2f2;color:#991b1b",
        )

    def test_small_grid_fits_its_records_and_preserves_zero_values(self):
        from unittest.mock import patch
        import issue_check_ui as ui

        grid = pd.DataFrame([{"codigo": "00000001", "baixada": 0, "conferida": 1}])
        with patch.object(ui.st, "dataframe") as display:
            ui._table(grid, ["codigo", "baixada", "conferida"])
            self.assertEqual(display.call_args.kwargs["height"], "auto")
            self.assertEqual(display.call_args.args[0].data["Qtd baixada"].tolist(), [0])
        self.assertEqual(ui._grid_height(5), "auto")
        self.assertLess(ui._grid_height(11), ui._grid_height(50))
        self.assertEqual(ui._grid_height(50), 620)

    def test_lot_results_render_amber_attention_and_red_only_for_other_errors(self):
        import pandas as pd
        from unittest.mock import patch
        import issue_check_ui as ui
        grid = pd.DataFrame([
            {"op": "26015901001", "codigo": "00041468", "lotes": "062285",
             "resultado_lote": "BAIXA A MENOR NESTE LOTE", "divergente": False},
            {"op": "26015901001", "codigo": "00041468", "lotes": "062984",
             "resultado_lote": "PRODUTO CONSUMIDO", "divergente": False},
            {"op": "26015901001", "codigo": "00041468", "lotes": "062985",
             "resultado_lote": "PRODUTO NÃO CONSUMIDO SEM SALDO PARA CONSUMO",
             "divergente": True},
        ])
        with patch.object(ui.st, "dataframe") as display:
            ui._table(grid, ["codigo", "lotes", "resultado_lote"])
        style = display.call_args.args[0]
        self.assertEqual(list(style.data.columns),
                         ["Produto", "Lotes", "Resultado"])
        html = style.to_html()
        self.assertIn("background-color: #fef2f2", html)
        self.assertIn("background-color: #fff3d6", html)
        self.assertIn("PRODUTO CONSUMIDO", html)
        self.assertEqual(html.count("background-color: #fef2f2"), 1)
        self.assertEqual(html.count("background-color: #fff3d6"), 1)

    def test_responsive_filters_cards_and_all_warehouses_without_manual_controls(self):
        import issue_check_ui as ui
        source = (Path(__file__).resolve().parents[1] / "issue_check_ui.py").read_text("utf-8")
        renderer = source.split("def render_issue_check(", 1)[1]
        self.assertNotIn('ATUALIZAR CONFERÊNCIA', renderer)
        self.assertNotIn('st.multiselect(', renderer)
        self.assertIn('chosen = tuple(sorted(set(options) | import_warehouses))', renderer)
        self.assertIn('st-key-fm_issue_toolbar', source)
        self.assertIn('[data-baseweb="input"]', source)
        self.assertIn('focus-within', source)
        self.assertIn('.fm-issue-meta', source)
        self.assertIn('grid-template-columns:repeat(2,minmax(0,1fr))', source)
        markup = ui._op_metadata({
            "cliente": "<script>alert(1)</script>",
            "condicao": "FINALIZADO", "nota_fiscal": "100",
            "data_faturamento": "21/10/2026", "dias_patio": "3",
            "status_op": "FINALIZADO EM PÁTIO",
        })
        self.assertIn("&lt;script&gt;", markup)
        self.assertNotIn("<script>", markup)
        self.assertIn("21/10/2026", markup)
        self.assertIn("FINALIZADO EM PÁTIO", markup)

    def test_filter_inputs_have_contrast_borders_and_desktop_mobile_groups(self):
        # Regressão: os placeholders eram visíveis, mas as superfícies
        # clicáveis dos selects, datas e busca não possuíam demarcação.
        source = (Path(__file__).resolve().parents[1] / "issue_check_ui.py").read_text("utf-8")
        for selector in (
            '.st-key-fm_issue_filters [data-testid="stTextInput"] [data-baseweb="input"]',
            '.st-key-fm_issue_filters [data-testid="stDateInput"] [data-baseweb="input"]',
            '.st-key-fm_issue_filters [data-testid="stSelectbox"] [data-baseweb="select"] > div',
            '.st-key-fm_issue_filters [data-testid="stTextInput"] input',
            '.st-key-fm_issue_filters [data-testid="stDateInput"] input',
        ):
            self.assertIn(selector, source)
        self.assertIn('border:2px solid #9dabbf!important', source)
        self.assertIn('min-height:48px!important', source)
        self.assertIn('box-shadow:0 0 0 3px rgba(24,49,79,.16)', source)
        self.assertIn('with st.expander("Filtros", expanded=False):', source)
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertEqual({w.label for w in app.date_input}, {"Faturamento inicial", "Faturamento final"})
        self.assertTrue(any(w.label == "Buscar OP" for w in app.text_input))
        self.assertTrue(any(w.label == "Status da OP" for w in app.selectbox))
        self.assertTrue(any(w.label == "Mostrar" for w in app.selectbox))

    def test_selectbox_content_and_filter_buttons_use_shared_alignment(self):
        source = (Path(__file__).resolve().parents[1] / "issue_check_ui.py").read_text("utf-8")
        self.assertIn(
            '.st-key-fm_issue_filters [data-testid="stSelectbox"] [data-baseweb="select"] > div > div:first-child',
            source,
        )
        self.assertIn('align-items:center!important;', source)
        self.assertIn(
            '.st-key-fm_issue_filters [data-testid="stSelectbox"] [data-baseweb="select"] svg',
            source,
        )
        self.assertIn(
            '.st-key-fm_issue_filters .st-key-fm_issue_search_submit button,',
            source,
        )
        self.assertIn(
            '.st-key-fm_issue_filters .st-key-fm_issue_clear_filters button {',
            source,
        )
        # A altura do cartão precisa comportar os selects, sem esticar seus
        # nós internos (isso causava truncamento junto à borda inferior).
        select_rules = source.split("/* Classificação: a caixa inteira", 1)[1].split(
            ".st-key-fm_issue_toolbar", 1
        )[0]
        self.assertIn('height:auto!important;', select_rules)
        self.assertNotIn('height:100%!important;', select_rules)
        self.assertIn('height:48px!important;', select_rules)
        self.assertIn('overflow:visible!important;', select_rules)
        toolbar = source.split('with st.container(key="fm_issue_toolbar"):', 1)[1].split(
            'with st.expander("Filtros"', 1
        )[0]
        self.assertIn('lookup_col, alert_col, search_col, clear_col', toolbar)
        self.assertIn('vertical_alignment="bottom"', toolbar)
        self.assertIn('flex-wrap:wrap!important;', source)
        self.assertIn('"Buscar"', toolbar)
        self.assertIn('"Limpar filtros"', toolbar)
        self.assertIn('height:46px!important;', source)
        self.assertIn('margin:0!important;', source)
        self.assertIn('with st.form("fm_issue_filter_form"', source)
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertTrue(any(b.label == "Buscar" for b in app.button))
        self.assertTrue(any(b.label == "Limpar filtros" for b in app.button))

    def test_invoice_filters_have_two_independent_calendars_and_can_clear(self):
        from datetime import date
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        self.assertFalse(app.exception)
        dates = {widget.label: widget for widget in app.date_input}
        self.assertEqual(set(dates), {"Faturamento inicial", "Faturamento final"})
        self.assertEqual(dates["Faturamento inicial"].value, date(2026, 10, 1))
        self.assertEqual(dates["Faturamento final"].value, date(2026, 10, 21))
        # Como ambos os calendários pertencem ao mesmo formulário, os
        # rascunhos só chegam ao servidor quando Buscar é pressionado.
        dates["Faturamento inicial"].set_value(date(2026, 10, 1))
        dates["Faturamento final"].set_value(date(2026, 10, 31))
        next(x for x in app.button if x.label == "Buscar").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(
            next(x for x in app.date_input if x.label == "Faturamento inicial").value,
            date(2026, 10, 1)
        )
        self.assertEqual(
            next(x for x in app.date_input if x.label == "Faturamento final").value,
            date(2026, 10, 31)
        )
        self.assertFalse(app.exception)
        next(x for x in app.button if x.label == "Limpar filtros").click().run()
        self.assertFalse(app.exception)
        self.assertEqual([widget.value for widget in app.date_input],
                         [date(2026, 10, 1), date(2026, 10, 21)])

    def test_older_or_undated_orders_are_not_in_default_month(self):
        from datetime import date
        app = AppTest.from_string(PROGRAM, default_timeout=20).run()
        app.selectbox(key="fm_issue_filter").set_value("Todos")
        app.button(key="fm_issue_search_submit").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("26000101001" in b.label for b in app.button))
        self.assertFalse(any("26000301001" in b.label or "26000401001" in b.label for b in app.button))
        app.date_input(key="fm_issue_invoice_start").set_value(date(2026, 9, 1))
        app.date_input(key="fm_issue_invoice_end").set_value(date(2026, 9, 30))
        app.button(key="fm_issue_search_submit").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("26000301001" in b.label for b in app.button))
        self.assertFalse(any("26000101001" in b.label for b in app.button))
        app.button(key="fm_issue_clear_filters").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("26000101001" in b.label for b in app.button))
        self.assertFalse(any("26000301001" in b.label for b in app.button))

    def test_selected_row_lookup_preserves_original_dataframe_position(self):
        import pandas as pd
        import issue_check_ui as ui
        group = pd.DataFrame([
            {"item_id": "op:a", "codigo": "A"},
            {"item_id": "op:b", "codigo": "B"},
            {"item_id": "op:c", "codigo": "C"},
        ], index=[99, 10, 25])
        self.assertEqual(ui._material_at_position(group, {"rows": [1]})["item_id"], "op:b")
        self.assertIsNone(ui._material_at_position(group, {"rows": []}))
        self.assertIsNone(ui._material_at_position(group, {"rows": [6]}))
        self.assertIsNone(ui._material_at_position(group, {"rows": [-1]}))

    def test_kardex_manifest_warehouses_are_included_in_conference_without_stock_rows(self):
        import issue_check_ui as ui
        entries = [
            {"meta": {"armazens": ["EP", "20", "E2"], "escopos": [
                {"armazem": "EP", "competencia": "2026-01"},
                {"armazem": "20", "competencia": "2026-10"},
                {"armazem": "E2", "competencia": "2026-10"},
            ]}},
            {"meta": {"armazem": "S2"}},
        ]
        self.assertEqual(ui._history_warehouses(entries), {"S2", "EP", "20", "E2"})
        self.assertEqual(ui._history_warehouses([{"meta": {}}, {"meta": None}]), set())

    def test_an_unavailable_source_is_not_presented_as_zero_stock_or_issues(self):
        program = '''
from unittest.mock import patch
import issue_check_ui as ui
import pmp_issue_view as pmp
with patch.object(pmp.browser, "mount", side_effect=lambda job: {"id": job["id"], "ok": True, "files": {}} if job else None), patch.object(ui, "_ops_meta", return_value={}), patch.object(ui, "_states", return_value={"relatorio_geral": {"available": False, "status": "ERRO"}}), patch.object(pmp.central, "api_call", return_value={"data": {"sources": []}}):
    ui.render_issue_check()
'''
        app = AppTest.from_string(program, default_timeout=10).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("indisponível" in x.value for x in app.error))
        self.assertEqual(len(app.dataframe), 0)
        self.assertFalse(app.radio)
        app = AppTest.from_string(
            program.replace("ui.render_issue_check()", "ui.render_issue_check(diagnostics=True)"),
            default_timeout=10,
        ).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("indisponível" in x.value for x in app.error))
        self.assertEqual(len(app.dataframe), 0)


if __name__ == "__main__":
    unittest.main()
