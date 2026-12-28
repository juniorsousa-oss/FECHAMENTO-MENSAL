"""Classificação da planilha Setta, independente do ajuste físico."""
import unittest
from copy import deepcopy
from io import BytesIO

import pandas as pd
from openpyxl import load_workbook

import kardex_adjustments as adjustments
import kardex_conditions as kc
import kardex_group_config as gc
import movements
import reports


def sample(tes, *, desc="PRODUTO", tipo="MP", code="00000001", date="2026-11-10",
           armazem="S2", doc="T001"):
    return dict(tes=tes, codigo=code, descricao=desc, tipo=tipo, grupo="", data=date,
                documento=doc, armazem=armazem, valor_entrada=1, valor_saida=5,
                qtd_saida=1, qtd_entrada=0, liquido_valor=-4, ae_original="",
                cc_identificado="", op_identificada="", um="PC", descricao_tes="TESTE",
                linha_origem=1, id_registro=doc)


class SettaWorkbookRulesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = gc.validated({
            "versao": 7,
            "grupos": [{"id": "flow", "nome": "FLUXO DE ESTOQUE", "tes": [
                "020", "040", "499", "520", "547", "550", "999"]},
                {"id": "purchase", "nome": "COMPRAS", "tes": ["144"]}],
            "condicoes": [{key: t[key] for key in ("id", "regra", "nome")}
                         for t in kc.SETTA_TEMPLATES],
            "planilha_setta": {
                "inicio": "2026-11-01", "codigos_consumo": ["00000002"],
                "subgrupos_tes": {
                    "020": "AJUSTE DE ESTOQUE", "040": "RETORNO DE PRODUÇÃO",
                    "520": "AJUSTE DE ESTOQUE", "547": "TRANSFERÊNCIA ASTEC",
                    "550": "ACERTO, ADEQUAÇÃO DE ESTOQUE", "999": "CONSUMO DE OP"},
                "tes_incluidas": ["144"],
            },
        })

    def test_types_list_and_scoped_production(self):
        frame = pd.DataFrame([
            sample("520", tipo="II"),
            sample("520", tipo="EP", armazem="S2"),
            sample("520", code="00000002"),
            sample("520", desc="TC 15 KV", tipo="PI"),
            sample("520", armazem="EP", tipo="MP"),
            sample("550", tipo="II"),
            sample("550", tipo="EP"),
            sample("550", code="00000002"),
            sample("550", desc="TC 15 KV", tipo="PI"),
            sample("550", desc="TP 15 KV", tipo="MP"),
            sample("020", desc="TC 15 KV", tipo="MP"),
            sample("020", desc="TCV 15 KV", tipo="PI"),
            sample("040", desc="tp 15 KV", tipo="PI"),
            sample("040", tipo="PI"),
            sample("547"), sample("999"), sample("499", code="00000002"),
        ])
        result = kc.classify(frame, self.cfg)
        self.assertEqual(result["subgrupo_usuario"].tolist(), [
            "MATERIAL DE CONSUMO", "MATERIAL DE CONSUMO", "MATERIAL DE CONSUMO",
            "AJUSTE DE ESTOQUE", "AJUSTE DE ESTOQUE", "CONSUMO", "CONSUMO", "CONSUMO",
            "PRODUÇÃO INTERNA", "ACERTO, ADEQUAÇÃO DE ESTOQUE", "PRODUÇÃO INTERNA",
            "AJUSTE DE ESTOQUE", "PRODUÇÃO INTERNA", "RETORNO DE PRODUÇÃO",
            "TRANSFERÊNCIA ASTEC", "CONSUMO DE OP", "ADEQUAÇÃO DE ESTOQUE",
        ])
        pd.testing.assert_frame_equal(result[frame.columns], frame)
        self.assertEqual(result["grupo_usuario"].nunique(), 1)
        self.assertFalse(result["ajuste_confirmado"].any())

    def test_electrolytic_copper_requires_520_outgoing_and_uses_no_cost_center(self):
        desc = "BARRA DE COBRE ELETROLÍTICO NU - 30 MM"
        incoming = {**sample("520", desc=desc, doc="IN"), "qtd_saida": 0, "valor_saida": 0}
        rows = pd.DataFrame([
            {**sample("520", desc=desc, doc="CC1"), "cc_identificado": "600307"},
            {**sample("520", desc=desc, doc="CC2"), "cc_identificado": "600109"},
            sample("520", desc="  Barra de cobre  eletrolitico nu", doc="CC3"),
            sample("550", desc=desc, doc="550"),
            sample("520", desc="CHAPA DE COBRE ELETROLÍTICO", doc="CHAPA"),
            sample("520", desc=desc, date="2026-10-31", doc="OUT"),
            incoming,
        ])
        result = kc.classify(rows, self.cfg).set_index("documento")
        self.assertEqual(result.loc[["CC1", "CC2", "CC3"], "subgrupo_usuario"].tolist(),
                         ["CONSUMO DE OP"] * 3)
        self.assertEqual(result.loc[["CC1", "CC2", "CC3"], "grupo_usuario"].tolist(),
                         ["FLUXO DE ESTOQUE"] * 3)
        self.assertFalse(result.loc[["550", "CHAPA", "OUT", "IN"], "condicao_id"].eq(
            "kardex_setta_520_barra_cobre").any())
        liquid = movements.export_excel(rows, group_config=self.cfg)
        with BytesIO(liquid) as content:
            book = load_workbook(content, read_only=True, data_only=True)
            try:
                exported = {r[12]: r[6] for r in book["Movimentações"].iter_rows(min_row=5, values_only=True)}
                self.assertEqual(exported["CC2"], "CONSUMO DE OP")
                self.assertNotEqual(exported["IN"], "CONSUMO DE OP")
            finally:
                book.close()

    def test_520_550_with_op_override_type_list_and_production_in_open_competence(self):
        rows = []
        for tes in ("520", "550"):
            for kind, code, desc, name in [
                ("II", "00000001", "PRODUTO", "II"),
                ("EP", "00000001", "PRODUTO", "EP"),
                ("MP", "00000002", "PRODUTO", "LISTA"),
                ("MP", "00000003", "PRODUTO", "PADRAO"),
                ("PI", "00000004", "TC 15 KV", "TC"),
            ]:
                rows.append({**sample(tes, tipo=kind, code=code, desc=desc,
                                      date="2026-12-15", doc=f"{tes}-{name}"),
                             "ae_original": "OP00001234567"})
        rows.extend([
            {**sample("550", tipo="II", date="2026-12-15", doc="CC"),
             "ae_original": "CC600307"},
            {**sample("520", tipo="II", date="2026-12-15", doc="SEMOP")},
            {**sample("550", tipo="II", date="2026-11-15", doc="HIST"),
             "ae_original": "OP00001234567"},
            {**sample("550", tipo="II", date="2026-12-15", doc="ENTRADA"),
             "ae_original": "OP00001234567", "qtd_saida": 0, "valor_saida": 0,
             "qtd_entrada": 1, "valor_entrada": 5},
            {**sample("520", tipo="II", date="2026-12-15", doc="NEGATIVO"),
             "ae_original": "OP00001234567", "qtd_saida": -1, "valor_saida": -5},
            {**sample("999", tipo="II", date="2026-12-15", doc="999"),
             "ae_original": "OP00001234567"},
        ])
        # Mesmo enriquecimento utilizado na importação do KARDEX pela tela.
        frame = pd.DataFrame([movements.classify(r, movements.rules()) for r in rows])
        result = kc.classify(frame, self.cfg).set_index("documento")
        op_docs = [r["documento"] for r in rows[:10]] + ["NEGATIVO"]
        self.assertTrue(result.loc[op_docs, "subgrupo_usuario"].eq("CONSUMO DE OP").all())
        self.assertTrue(result.loc[op_docs, "condicao_id"].eq(kc.SETTA_OP_CONSUMPTION_RULE).all())
        self.assertEqual(result.loc[["CC", "SEMOP", "HIST", "ENTRADA", "999"],
                                    "subgrupo_usuario"].tolist(),
                         ["CONSUMO", "MATERIAL DE CONSUMO", "CONSUMO",
                          "CONSUMO", "CONSUMO DE OP"])
        self.assertFalse(result.loc[["CC", "SEMOP", "HIST", "ENTRADA", "999"],
                                   "condicao_id"].eq(kc.SETTA_OP_CONSUMPTION_RULE).any())
        pd.testing.assert_frame_equal(result.reset_index()[frame.columns], frame)
        # O Excel usa exatamente a mesma regra que a visão.
        with BytesIO(movements.export_excel(frame, group_config=self.cfg)) as content:
            book = load_workbook(content, read_only=True, data_only=True)
            try:
                exported = {r[12]: r[6] for r in
                            book["Movimentações"].iter_rows(min_row=5, values_only=True)}
                self.assertTrue(all(exported[doc] == "CONSUMO DE OP" for doc in op_docs))
                self.assertEqual(exported["CC"], "CONSUMO")
                self.assertEqual(exported["HIST"], "CONSUMO")
            finally:
                book.close()

    def test_inventory_and_op_consumption_strictly_separate_from_december(self):
        cfg = deepcopy(self.cfg)
        cfg["grupos"].append({"id": "sales", "nome": "VENDAS", "tes": ["699"]})
        cfg = gc.validated(cfg)
        rows = []
        for tes, ae, doc, expected in [
            ("999", "CC", "999-NO-OP", "INVENTÁRIO"),
            ("999", "OP00001234567", "999-OP", "CONSUMO DE OP"),
            ("499", "", "499-INV", "INVENTÁRIO"),
            ("499", "OP00001234567", "499-ENTRADA", "INVENTÁRIO"),
            ("699", "CC600307", "699-INV", "INVENTÁRIO"),
            ("699", "OP26023102003", "699-OP", "CONSUMO DE OP"),
            ("999", "OPINV", "999-MALFORMADA", "INVENTÁRIO"),
            ("520", "CC600307", "COBRE-CC", "CONSUMO DE OP"),
            ("520", "OP26023102003", "COBRE-OP", "CONSUMO DE OP"),
        ]:
            row = sample(tes, date="2026-12-15", doc=doc,
                         desc="BARRA DE COBRE ELETROLÍTICO NU" if doc.startswith("COBRE") else "PRODUTO")
            row["ae_original"] = ae
            if tes == "499":
                row.update(qtd_saida=0, valor_saida=0, qtd_entrada=1, valor_entrada=5)
            rows.append((row, expected))
        # Os dados de novembro e a regra de cobre anterior permanecem intactos.
        rows.extend([
            ({**sample("999", doc="999-HIST"), "ae_original": "CC"}, "CONSUMO DE OP"),
            ({**sample("699", doc="699-HIST"), "ae_original": "CC"}, "VENDAS"),
            ({**sample("520", desc="BARRA DE COBRE ELETROLÍTICO", doc="COBRE-HIST"),
              "ae_original": "CC600307"}, "CONSUMO DE OP"),
        ])
        frame = pd.DataFrame([movements.classify(r, movements.rules()) for r, _ in rows])
        result = kc.classify(frame, cfg)
        self.assertEqual(result["subgrupo_usuario"].tolist(), [expected for _, expected in rows])
        self.assertTrue(result.iloc[:9]["grupo_usuario"].eq("FLUXO DE ESTOQUE").all())
        self.assertEqual(result.loc[result["documento"].eq("699-HIST"), "grupo_usuario"].iloc[0], "VENDAS")
        december = result.loc[result["data"].str.startswith("2026-12")]
        except_copper = december["subgrupo_usuario"].eq("CONSUMO DE OP") & december["documento"].ne("COBRE-CC")
        self.assertTrue(december.loc[except_copper, "op_identificada"].ne("").all())
        self.assertEqual(december.loc[december["documento"].eq("COBRE-CC"), "op_identificada"].iloc[0], "")
        self.assertEqual(december["subgrupo_usuario"].eq("INVENTÁRIO").sum(), 5)
        flow = reports.filtered_kardex(frame, group_names={"FLUXO DE ESTOQUE"}, group_config=cfg)
        self.assertIn("699-INV", flow["documento"].tolist())
        self.assertNotIn("699-HIST", flow["documento"].tolist())
        pd.testing.assert_frame_equal(result[frame.columns], frame)
        with BytesIO(movements.export_excel(frame, group_config=cfg)) as content:
            book = load_workbook(content, read_only=True, data_only=True)
            try:
                exported = {r[12]: (r[5], r[6]) for r in
                            book["Movimentações"].iter_rows(min_row=5, values_only=True)}
                self.assertEqual(exported["699-INV"], ("FLUXO DE ESTOQUE", "INVENTÁRIO"))
                self.assertEqual(exported["999-OP"], ("FLUXO DE ESTOQUE", "CONSUMO DE OP"))
                self.assertEqual(exported["999-NO-OP"], ("FLUXO DE ESTOQUE", "INVENTÁRIO"))
                self.assertEqual(exported["COBRE-CC"], ("FLUXO DE ESTOQUE", "CONSUMO DE OP"))
                self.assertEqual(exported["699-HIST"], ("VENDAS", "VENDAS"))
            finally:
                book.close()

    def test_december_adequations_consumption_production_epi_and_non_s2_adjustments(self):
        cfg = deepcopy(self.cfg)
        cases = [
            ("520", "MP", "S2", "04010030", "CC600307", "CONSUMO-520", "MATERIAL DE CONSUMO"),
            ("520", "MP", "S2", "04010030", "OP26023102003", "OP-520", "CONSUMO DE OP"),
            ("520", "MP", "S2", "00000009", "CC600307", "AJUSTE-520", "AJUSTE DE ESTOQUE"),
            ("550", "MP", "S2", "04010030", "CC600307", "NAO-ALTERAR-550", "ACERTO, ADEQUAÇÃO DE ESTOQUE"),
            ("499", "MP", "S2", "04010030", "CC", "INV", "INVENTÁRIO"),
            ("020", "II", "S2", "03000099", "CC600307", "DEV-CONSUMO", "MATERIAL DE CONSUMO"),
            ("040", "PI", "S2", "00051385", "CC600307", "PROD-PI", "PRODUÇÃO INTERNA"),
            ("040", "PA", "S2", "70030008", "CC600307", "PROD-PA", "PRODUÇÃO INTERNA"),
            ("564", "EP", "EP", "09000193", "F-000161", "EPI", "CONSUMO DE EPI"),
            ("564", "EP", "S2", "09000193", "F-000161", "564-FORA-EP", "SEM GRUPO"),
            ("020", "PA", "E2", "52502451", "CC600307", "AJUSTE-E2", "DEMAIS AJUSTES"),
            ("020", "EP", "EP", "09090005", "CC601401", "AJUSTE-EP", "DEMAIS AJUSTES"),
            ("020", "PA", "S2", "52502451", "CC600307", "AJUSTE-S2", "AJUSTE DE ESTOQUE"),
            ("520", "MP", "EP", "04010030", "CC600307", "AJUSTE-OUTRO", "DEMAIS AJUSTES"),
        ]
        rows = [{**sample(tes, tipo=kind, armazem=wh, code=code, doc=doc,
                           date="2026-12-20"), "ae_original": ae}
                for tes, kind, wh, code, ae, doc, _ in cases]
        rows.append({**sample("040", tipo="PI", code="00051385", doc="HIST"),
                     "ae_original": "CC600307"})
        frame = pd.DataFrame([movements.classify(r, movements.rules()) for r in rows])
        result = kc.classify(frame, cfg)
        self.assertEqual(result["subgrupo_usuario"].tolist(),
                         [case[-1] for case in cases] + ["RETORNO DE PRODUÇÃO"])
        self.assertEqual(result.loc[result["documento"].eq("EPI"), "grupo_usuario"].iloc[0],
                         "FLUXO DE ESTOQUE")
        self.assertTrue(result.loc[result["subgrupo_usuario"].eq("AJUSTE DE ESTOQUE"), "armazem"].eq("S2").all())
        pd.testing.assert_frame_equal(result[frame.columns], frame)
        # EPI (564) também aparece no grupo certo ao exportar com filtro de grupo.
        flow = reports.filtered_kardex(frame, group_names={"FLUXO DE ESTOQUE"}, group_config=cfg)
        self.assertIn("EPI", flow["documento"].tolist())
        self.assertNotIn("564-FORA-EP", flow["documento"].tolist())
        with BytesIO(movements.export_excel(frame, group_config=cfg)) as content:
            book = load_workbook(content, read_only=True, data_only=True)
            try:
                data = {r[12]: (r[5], r[6]) for r in book["Movimentações"].iter_rows(min_row=5,values_only=True)}
                self.assertEqual(data["EPI"], ("FLUXO DE ESTOQUE", "CONSUMO DE EPI"))
                self.assertEqual(data["AJUSTE-E2"], ("FLUXO DE ESTOQUE", "DEMAIS AJUSTES"))
                self.assertEqual(data["CONSUMO-520"], ("FLUXO DE ESTOQUE", "MATERIAL DE CONSUMO"))
            finally:
                book.close()

    def test_priority_history_144_and_export_group_filter(self):
        rows = pd.DataFrame([sample("144", date="2026-10-31", doc="old"), sample("144", doc="new"),
                             sample("520", tipo="II", code="00000002")], index=[5, 5, 1])
        result = kc.classify(rows, self.cfg)
        self.assertEqual(result.index.tolist(), [5, 5, 1])
        self.assertEqual(result["grupo_usuario"].tolist(), ["SEM GRUPO", "COMPRAS", "FLUXO DE ESTOQUE"])
        self.assertEqual(result["condicao_id"].iloc[-1], "kardex_setta_520_ii")
        only_purchase = reports.filtered_kardex(rows, group_names={"COMPRAS"}, group_config=self.cfg)
        self.assertEqual(only_purchase["documento"].tolist(), ["new"])
        xlsx = movements.export_excel(rows.reset_index(drop=True), group_config=self.cfg)
        with BytesIO(xlsx) as content:
            book = load_workbook(content, read_only=True, data_only=True)
            try:
                data = {record[12]: (record[5], record[6]) for record in
                        book["Movimentações"].iter_rows(min_row=5, values_only=True)}
                self.assertEqual(data["old"], ("SEM GRUPO", "SEM GRUPO"))
                self.assertEqual(data["new"], ("COMPRAS", "COMPRAS"))
                self.assertEqual(data["T001"], ("FLUXO DE ESTOQUE", "MATERIAL DE CONSUMO"))
            finally:
                book.close()
        self.assertEqual(movements.rules()["tes"]["144"]["descricao"], "ESTORNO DE DEVOLUÇÃO")

    def test_gerencial_does_not_overwrite_adjustment_evidence(self):
        rows = pd.DataFrame([sample("520"), sample("550", tipo="II", doc="T002")])
        second = rows.iloc[1]
        key = adjustments.row_key(second["data"], second["codigo"], second["armazem"],
                                  second["tes"], second["documento"])
        self.cfg["_ajustes_confirmados"] = {"meses": {"2026-11": [key]}}
        found = kc.classify(rows, self.cfg)
        self.assertEqual(found["ajuste_confirmado"].tolist(), [False, True])
        self.assertEqual(found["subgrupo_usuario"].tolist(), ["AJUSTE DE ESTOQUE", "CONSUMO"])

    def test_saved_profile_survives_catalog_operations(self):
        known = set(movements.rules()["tes"])
        updated = gc.delete_condition(self.cfg, "kardex_setta_520_ii", known_tes=known)
        self.assertEqual(updated["planilha_setta"], self.cfg["planilha_setta"])
        bad = deepcopy(self.cfg)
        bad["planilha_setta"]["codigos_consumo"] = ["1234", "000000000"]
        with self.assertRaises(ValueError):
            gc.validated(bad)
