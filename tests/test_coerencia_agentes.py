"""Contrato entre os agentes do TuttiDash: cada um lê o que o anterior escreve.

A cadeia é: norte (wizard) → ideia e cards (Brainstorm) → lane → revisor → triagem.
Cada elo tem o seu prompt, em linguagens e pastas diferentes (Swift no app, Markdown
nas lanes e nos bots, Python no dispatcher e no vigia). Estes testes falham quando um
elo muda o vocabulário e o seguinte não acompanha: seção do card que a lane não
conhece, campo do result.json que ninguém lê, prova que o prompt promete e o código
não faz, ferramenta de outro projeto num prompt de lane agnóstica.
"""
import importlib.util
import re
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
CORE = RAIZ / "apps" / "notch-mac" / "Sources" / "GastoCore"

sys.path.insert(0, str(RAIZ / "lanes"))
import dispatcher as d  # noqa: E402

from gasto_lanes import erros_conhecidos  # noqa: E402


def ler(*partes: str) -> str:
    return RAIZ.joinpath(*partes).read_text(encoding="utf-8")


PROMPTS_DA_LANE = sorted((RAIZ / "lanes").glob("lane-prompt*.md"))
PROMPTS_DOS_BOTS = sorted((RAIZ / "bots" / "prompts").glob("*.md"))
PROMPT_BASE = ler("lanes", "lane-prompt.md")
REVISOR = ler("bots", "prompts", "revisor.md")


class CardDoBrainstormELane(unittest.TestCase):
    """O card que o Brainstorm grava no Linear é o único enunciado que a lane lê."""

    def secoes_do_card(self) -> list:
        fonte = (CORE / "CardBrainstorm.swift").read_text(encoding="utf-8")
        return re.findall(r'secao\("([^"]+)"', fonte)

    def test_o_card_tem_as_secoes_do_contrato(self):
        self.assertEqual(sorted(set(self.secoes_do_card())),
                         sorted(["Objetivo", "Norte servido", "História", "Aceite", "Fora de escopo",
                                 "Arquivos / módulos prováveis", "Dependências"]))

    def test_a_lane_conhece_cada_secao_que_muda_o_que_ela_faz(self):
        for secao in self.secoes_do_card():
            if secao == "História":
                continue  # narrativa: não muda o que a lane entrega
            with self.subTest(secao=secao):
                self.assertIn(f"`{secao}`", PROMPT_BASE)

    def test_o_revisor_cobra_aceite_escopo_e_norte_servido(self):
        for secao in ("Aceite", "Fora de escopo", "Norte servido"):
            with self.subTest(secao=secao):
                self.assertIn(f"«{secao}»", REVISOR)

    def test_as_historias_pedem_o_que_o_card_exige(self):
        # O que trava o «Aprovar» no app (CardBrainstorm.Falta) o gerador tem de pedir.
        cli = (CORE / "BrainstormCLI.swift").read_text(encoding="utf-8")
        for campo in ("objetivo:", "aceite:", "fora:", "norte:", "prova:"):
            with self.subTest(campo=campo):
                self.assertIn(f"\n        {campo}", cli)


class ResultDaLaneEQuemLe(unittest.TestCase):
    """Campo que o prompt pede no result.json precisa de um leitor."""

    def campos_do_prompt(self) -> list:
        trecho = PROMPT_BASE.split("## result.json", 1)[1].split("\n## ", 1)[0]
        return re.findall(r"^- `(\w+)`:", trecho, flags=re.M)

    def test_campos_do_prompt(self):
        self.assertEqual(self.campos_do_prompt(),
                         ["status", "summary", "tests", "reason", "residual_risk", "decisions"])

    def test_todo_campo_tem_leitor_no_dispatcher(self):
        fonte = ler("lanes", "dispatcher.py")
        publicados = {campo for campo, _ in d.NOTAS_DA_LANE}
        for campo in self.campos_do_prompt():
            with self.subTest(campo=campo):
                lido = campo in publicados or re.search(rf"res(\.get\(|\[)[\"']{campo}[\"']", fonte)
                self.assertTrue(lido, f"`{campo}` é pedido à lane e ninguém lê")

    def test_o_revisor_procura_as_notas_pelo_titulo_que_o_dispatcher_escreve(self):
        titulos = dict(d.NOTAS_DA_LANE)
        for campo in ("decisions", "residual_risk"):
            with self.subTest(campo=campo):
                self.assertIn(f"«{titulos[campo]}»", REVISOR)

    def test_status_aceitos_sao_os_do_prompt(self):
        self.assertIn("`status`: `done` ou `needs_dono`", PROMPT_BASE)
        self.assertIn('("done", "needs_dono")', ler("lanes", "dispatcher.py"))


class ProvaUmaSoVerdade(unittest.TestCase):
    """Norte §3.1: a prova remota vence prova local e DONE. Nenhum prompt diz o contrário."""

    def test_nenhum_prompt_promete_prova_local(self):
        velhas = ("a prova é do dispatcher", "quem roda a prova é o dispatcher",
                  "para o dispatcher provar", "executed n tests")
        for arq in PROMPTS_DA_LANE + PROMPTS_DOS_BOTS:
            texto = arq.read_text(encoding="utf-8").lower()
            for frase in velhas:
                with self.subTest(arquivo=arq.name, frase=frase):
                    self.assertNotIn(frase, texto)

    def test_lane_e_revisor_falam_do_mesmo_check(self):
        self.assertIn(f"`{d.NOME_CHECK_REMOTO}`", PROMPT_BASE)
        self.assertIn(f"`{d.NOME_CHECK_REMOTO}`", REVISOR)

    def test_toda_lane_ouve_que_nao_roda_build_nem_suite(self):
        for arq in PROMPTS_DA_LANE:
            with self.subTest(arquivo=arq.name):
                texto = arq.read_text(encoding="utf-8").lower()
                self.assertTrue("não rode o build" in texto or "não rode build" in texto)


class NorteDoComecoAoFim(unittest.TestCase):
    """O mesmo arquivo e as mesmas seções, do wizard ao revisor."""

    def test_um_caminho_so(self):
        caminho = "docs/produto/caminho.md"
        self.assertIn(f'caminhoPadrao = "{caminho}"', (CORE / "NorteRascunho.swift").read_text(encoding="utf-8"))
        self.assertIn(f'NORTE = "{caminho}"', ler("tools", "instalar-norte"))
        self.assertIn(f"`{caminho}`", PROMPT_BASE)

    def test_secoes_do_wizard_sao_as_que_os_agentes_citam(self):
        fonte = (CORE / "NorteRascunho.swift").read_text(encoding="utf-8")
        bloco = fonte.split("public static let secoes = [", 1)[1].split("]", 1)[0]
        secoes = re.findall(r'"([^"]+)"', bloco)
        self.assertEqual(secoes, ["Objetivo", "Restrições inegociáveis", "Desempate",
                                  "O que nunca se faz", "Glossário"])
        # Quem corta o glossário corta no mesmo título: o card e o revisor leem §1 a §4.
        self.assertIn('"## §5"', (CORE / "CardBrainstorm.swift").read_text(encoding="utf-8"))
        self.assertIn('"## §5"', ler("bots", "watch.py"))

    def test_quem_julga_recebe_o_norte(self):
        self.assertIn("{norte}", REVISOR)
        self.assertIn("{norte}", ler("bots", "prompts", "triagem-parada.md"))
        cli = (CORE / "BrainstormCLI.swift").read_text(encoding="utf-8")
        for funcao in ("func prompt(", "func promptHistorias("):
            with self.subTest(funcao=funcao):
                assinatura = cli.split(funcao, 1)[1].split("-> String", 1)[0]
                self.assertIn("norte", assinatura, "agente da ideia sem o norte critica no escuro")

    def test_ninguem_edita_o_norte(self):
        self.assertIn("Nunca edite esse arquivo", PROMPT_BASE)
        self.assertIn("editar o norte", ler("bots", "prompts", "triagem-parada.md"))


class LaneAgnosticaDeProjeto(unittest.TestCase):
    """Norte R1: a lane não guarda projeto. Prompt não cita ferramenta de um projeto só."""

    DE_UM_PROJETO = ("safe_xcodebuild", "TranscentIA", "mvp-patente")

    def test_prompts_sem_ferramenta_de_um_projeto(self):
        fontes = PROMPTS_DA_LANE + PROMPTS_DOS_BOTS + [RAIZ / "gasto_lanes" / "erros_conhecidos.py"]
        for arq in fontes:
            texto = arq.read_text(encoding="utf-8")
            for termo in self.DE_UM_PROJETO:
                with self.subTest(arquivo=arq.name, termo=termo):
                    self.assertNotIn(termo, texto)

    def test_todo_agente_sem_tela_ouve_que_nao_ha_pessoa(self):
        self.assertIn("Não há pessoa do outro lado", PROMPT_BASE)
        self.assertIn("não há ninguém para responder", REVISOR)

    def test_codigo_de_erro_citado_existe_no_registro(self):
        registro = {e["codigo"] for e in erros_conhecidos.todos()}
        for arq in PROMPTS_DA_LANE + PROMPTS_DOS_BOTS:
            for codigo in set(re.findall(r"\bE\d+\b", arq.read_text(encoding="utf-8"))):
                with self.subTest(arquivo=arq.name, codigo=codigo):
                    self.assertIn(codigo, registro)


if __name__ == "__main__":
    unittest.main()
