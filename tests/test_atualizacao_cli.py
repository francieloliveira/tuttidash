"""Versões dos CLIs das lanes (`gasto_lanes/atualizacao_cli.py`).

Nada aqui usa rede, CLI ou HOME reais: a árvore de instalação é falsa, em pasta
temporária, e a rede e o relógio são injetados.
"""
import contextlib
import datetime as dt
import email.message
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from unittest import mock

from gasto_lanes import atualizacao_cli as V
from gasto_lanes import catalogo as C

AGENTS_D = Path(__file__).resolve().parents[1] / "agents.d"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
NUCLEO = {"source": {"tap": "homebrew/core"}}


class Arvore(unittest.TestCase):
    """Mac falso: HOME, prefixo do Homebrew e pasta de aplicativos numa pasta temporária."""

    def setUp(self):
        # `realpath`: no Mac a pasta temporária é um link, e a origem sai do caminho real.
        self.raiz = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.raiz, ignore_errors=True)
        self.casa = self.raiz / "Users/teste"
        self.brew = self.raiz / "opt/homebrew"
        for p in (self.casa, self.brew / "bin"):
            p.mkdir(parents=True)
        self.blocos = {d["cli"]: d["atualizar"] for d in C.ler_diretorio(AGENTS_D).values()
                       if d["cli"] and d["atualizar"]}

    def executavel(self, caminho):
        p = Path(caminho)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Se alguém executar o CLI, o arquivo denuncia.
        p.write_text(f"#!/bin/sh\ntouch '{self.raiz}/EXECUTADO'\n", encoding="utf-8")
        p.chmod(0o755)
        return p

    def atalho(self, de, para):
        de = Path(de)
        de.parent.mkdir(parents=True, exist_ok=True)
        de.symlink_to(para)
        return de

    def ler(self, cli, caminho):
        lida = V.ler_instalada(Path(os.path.realpath(caminho)), self.blocos[cli], self.casa,
                               prefixos=(self.brew,))
        self.assertFalse((self.raiz / "EXECUTADO").exists(), "nenhum CLI pode ser executado")
        return tuple(lida)

    # Uma instalação de cada origem, com os atalhos que o instalador cria.
    def claude(self, versao="2.1.358"):
        versoes = self.casa / ".local/share/claude/versions"
        real = f"bundles/{versao}@x/claude.app/Contents/MacOS/claude"
        self.executavel(versoes / real)
        self.atalho(versoes / versao, real)
        return self.atalho(self.casa / ".local/bin/claude", versoes / versao)

    def grok(self, versao="1.0.122"):
        real = self.executavel(self.casa / f".grok/downloads/grok-{versao}-macos-aarch64")
        self.atalho(self.casa / ".grok/bin/grok", real)
        return self.atalho(self.casa / ".local/bin/grok", self.casa / ".grok/bin/grok")

    def opencode(self, pasta="2.0.29", recibo=NUCLEO, formula="opencode"):
        base = self.brew / f"Cellar/{formula}/{pasta}"
        self.executavel(base / "bin/opencode")
        if recibo is not None:
            (base / "INSTALL_RECEIPT.json").write_text(
                recibo if isinstance(recibo, str) else json.dumps(recibo), encoding="utf-8")
        return self.atalho(self.brew / "bin/opencode", f"../Cellar/{formula}/{pasta}/bin/opencode")

    def codex(self, prefixo=None, pacote="@openai/codex", texto='{"version": "0.180.0"}'):
        prefixo = prefixo or self.brew
        base = prefixo / "lib/node_modules" / pacote
        self.executavel(base / "bin/codex.js")
        (base / "package.json").write_text(texto, encoding="utf-8")
        return self.atalho(prefixo / "bin/codex", base / "bin/codex.js")

    def dsh(self, versao="0.3.0-rc.5", plist=None):
        app = self.raiz / "Applications/DeepSeek Harness.app"
        real = self.executavel(app / "Contents/Resources/runtime/cli/bin/dsh")
        (app / "Contents/Info.plist").write_bytes(
            plist if plist is not None else plistlib.dumps({"CFBundleShortVersionString": versao}))
        return real


class OrigemTest(Arvore):
    def test_cada_linha_da_tabela_de_origem(self):
        self.assertEqual(self.ler("claude", self.claude()), ("claude", "2.1.358", ""))
        self.assertEqual(self.ler("grok", self.grok()), ("grok", "1.0.122", ""))
        self.assertEqual(self.ler("opencode", self.opencode()), ("homebrew", "2.0.29", ""))
        self.assertEqual(self.ler("codex", self.codex()), ("npm", "0.180.0", ""))
        self.assertEqual(self.ler("dsh", self.dsh()), ("app", "0.3.0-rc.5", ""))
        solto = self.executavel(self.raiz / "qualquer/opencode")
        self.assertEqual(self.ler("opencode", solto), ("outra", None, "origem"))

    def test_sem_a_chave_do_manifesto_a_origem_e_outra(self):
        """O caminho é conhecido, mas o manifesto não diz de onde sai a versão disponível."""
        for cli, caminho in (("opencode", self.claude()), ("codex", self.grok()),
                             ("codex", self.opencode()), ("opencode", self.codex()),
                             ("codex", self.dsh())):
            with self.subTest(cli=cli, caminho=caminho.name):
                self.assertEqual(self.ler(cli, caminho), ("outra", None, "origem"))

    def test_claude_em_bundle_nao_e_app(self):
        real = self.executavel(self.casa / ".local/share/claude/versions/bundles/2.1.358@x"
                               "/claude.app/Contents/MacOS/claude")
        self.assertEqual(self.ler("claude", real), ("claude", "2.1.358", ""))
        antigo = self.executavel(self.casa / ".local/share/claude/versions/2.1.300")
        self.assertEqual(self.ler("claude", antigo), ("claude", "2.1.300", ""))

    def test_codex_npm_mesmo_com_brew_no_instalar(self):
        manifesto = json.loads((AGENTS_D / "codex.json").read_text(encoding="utf-8"))
        self.assertTrue(manifesto["instalar"]["comando"].startswith("brew "))
        self.assertEqual(self.ler("codex", self.codex()), ("npm", "0.180.0", ""))

    def test_homebrew_de_outro_tap_e_so_aviso(self):
        for i, recibo in enumerate(({"source": {"tap": "anomalyco/tap"}}, None, "{ quebrado", "[]",
                                    {"source": "homebrew/core"}, {})):
            with self.subTest(recibo=recibo):
                caminho = self.opencode(pasta=f"2.0.{i}", recibo=recibo)
                self.assertEqual(self.ler("opencode", caminho), ("outra", None, "tap"))
                caminho.unlink()

    def test_homebrew_com_revisao(self):
        self.assertEqual(self.ler("opencode", self.opencode(pasta="2.0.29_1")), ("homebrew", "2.0.29", ""))

    def test_caskroom_e_npm_em_local_sao_outra(self):
        cask = self.executavel(self.brew / "Caskroom/codex/0.180.0/codex")
        self.assertEqual(self.ler("codex", cask), ("outra", None, "origem"))
        self.assertEqual(self.ler("codex", self.codex(prefixo=self.casa / ".local")), ("outra", None, "origem"))

    def test_ordem_do_path_das_lanes(self):
        pastas = V.pastas_das_lanes(self.casa)
        self.assertEqual([str(p) for p in pastas],
                         [str(self.casa / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
                          "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin",
                          "/usr/bin", "/bin"])
        falsas = [self.casa / ".local/bin", self.brew / "bin"]
        self.executavel(self.casa / ".opencode/bin/opencode")
        self.assertIsNone(V.achar("opencode", falsas), "as lanes não usam esta cópia")
        do_brew = self.opencode()
        self.assertEqual(V.achar("opencode", falsas), do_brew)
        local = self.executavel(self.casa / ".local/bin/opencode")
        self.assertEqual(V.achar("opencode", falsas), local)
        local.chmod(0o644)
        self.assertEqual(V.achar("opencode", falsas), do_brew, "sem permissão de execução, o shell pula")
        local.unlink()
        local.mkdir()
        self.assertEqual(V.achar("opencode", falsas), do_brew, "pasta com o nome do CLI não conta")

    def test_arquivo_de_versao_ruim(self):
        grande = '{"version": "0.180.0", "x": "' + "a" * (1 << 20) + '"}'
        for texto in ("{ quebrado", "[]", "{}", '{"version": 1}', '{"version": "latest"}', grande, "[" * 5000):
            with self.subTest(npm=texto[:20]):
                caminho = self.codex(texto=texto)
                self.assertEqual(self.ler("codex", caminho), ("npm", None, ""))
                caminho.unlink()
        for plist in (b"nada disso", b"", plistlib.dumps([]), plistlib.dumps({"CFBundleShortVersionString": "x"}),
                      b"<?xml version='1.0'?><plist><dict>"):
            with self.subTest(plist=plist[:20]):
                self.assertEqual(self.ler("dsh", self.dsh(plist=plist)), ("app", None, ""))
        sem_versao = self.executavel(self.casa / ".grok/downloads/grok-macos-aarch64")
        self.assertEqual(self.ler("grok", sem_versao), ("grok", None, ""))

    def test_arquivo_de_versao_que_nao_e_arquivo_nao_prende_a_leitura(self):
        caminho = self.codex()
        pacote = self.brew / "lib/node_modules/@openai/codex/package.json"
        pacote.unlink()
        os.mkfifo(pacote)
        self.assertEqual(self.ler("codex", caminho), ("npm", None, ""))


class ComparacaoTest(unittest.TestCase):
    def setUp(self):
        self.blocos = {n: d["atualizar"] for n, d in C.ler_diretorio(AGENTS_D).items()}

    def test_ordem_das_versoes(self):
        ordem = ["0.3.0-rc.5", "0.4.0-rc.2", "0.4.0-rc.10", "0.4.0", "2.9.0", "2.10.0"]
        self.assertEqual(sorted(reversed(ordem), key=V.chave_versao), ordem)
        self.assertEqual(len({V.chave_versao(v) for v in ordem}), len(ordem))

    def test_formato_recusado(self):
        for texto in ("latest", "1.2", "v1.2.3", "1.2.3-alpha.1", "1.2.3-rc", "1.2.3.4", "1.2.3\n", " 1.2.3",
                      "<html>1.2.3</html>", "", "١.٢.٣", "1" * 5000 + ".0.0", None, 123):
            with self.subTest(texto=str(texto)[:20]):
                self.assertIsNone(V.chave_versao(texto))
                self.assertEqual(V.situacao("homebrew", "1.2.3", texto), "sem_dado")
                self.assertEqual(V.situacao("homebrew", texto, "1.2.3"), "sem_dado")

    def test_situacao_por_origem(self):
        for origem, instalada, disponivel, esperada in (
                ("homebrew", "2.0.29", "2.5.1", "ha_versao_nova"),
                ("npm", "0.180.0", "0.181.0", "ha_versao_nova"),
                ("grok", "1.0.121", "1.0.122", "atrasado"),
                ("app", "0.3.0-rc.5", "0.4.0-rc.2", "atrasado"),
                ("claude", "2.1.351", "2.1.352", "atrasado"),
                ("claude", "2.1.358", "2.1.352", "em_dia"),
                ("npm", "0.180.0", "0.180.0", "em_dia"),
                ("outra", None, None, "so_aviso"),
                ("outra", "1.0.0", "2.0.0", "so_aviso"),
                ("desconhecida", "1.0.0", "2.0.0", "sem_dado")):
            with self.subTest(origem=origem, instalada=instalada):
                self.assertEqual(V.situacao(origem, instalada, disponivel), esperada)

    def test_endereco_de_cada_origem(self):
        def endereco(origem, agente, maquina="arm64"):
            return V.endereco(origem, self.blocos[agente], maquina)
        self.assertEqual(endereco("homebrew", "opencode"), "https://formulae.brew.sh/api/formula/opencode.json")
        self.assertEqual(endereco("npm", "codex"), "https://registry.npmjs.org/@openai/codex/latest")
        self.assertEqual(endereco("claude", "claude"), "https://downloads.claude.ai/claude-code-releases/stable")
        self.assertEqual(endereco("grok", "grok"), "https://x.ai/cli/stable")
        self.assertEqual(endereco("app", "deepseek"),
                         "https://download.deepseek.com/dsh-desk/feeds/mac-arm64/stable-mac.yml")
        self.assertIsNone(endereco("app", "deepseek", maquina="x86_64"), "o endereço é só do Apple silicon")
        self.assertIsNotNone(endereco("claude", "claude", maquina="x86_64"))
        self.assertIsNone(endereco("outra", "opencode"))
        # Origem sem a fonte dela no manifesto não cai em outra fonte.
        self.assertIsNone(endereco("homebrew", "codex"))
        self.assertIsNone(endereco("npm", "opencode"))
        self.assertIsNone(endereco("app", "opencode"))

    def test_extrair_de_cada_fonte(self):
        def extrair(origem, agente, corpo):
            return V.extrair(origem, self.blocos[agente], corpo)
        self.assertEqual(extrair("homebrew", "opencode", b'{"versions": {"stable": "2.5.1", "head": null}}'), "2.5.1")
        self.assertEqual(extrair("npm", "codex", b'{"name": "@openai/codex", "version": "0.180.0"}'), "0.180.0")
        self.assertEqual(extrair("claude", "claude", b"2.1.352\n"), "2.1.352")
        self.assertEqual(extrair("grok", "grok", b"1.0.122"), "1.0.122")
        yml = b"version: 0.4.0-rc.2\nfiles:\n  - url: x.zip\n    version: 9.9.9\npath: x.zip\n"
        self.assertEqual(extrair("app", "deepseek", yml), "0.4.0-rc.2")
        self.assertEqual(extrair("app", "deepseek", b"path: x\r\nversion: '0.4.0'\r\n"), "0.4.0")

    def test_extrair_recusa_o_que_nao_entende(self):
        for origem, agente, corpo in (
                ("homebrew", "opencode", b"<html></html>"), ("homebrew", "opencode", b"{}"),
                ("homebrew", "opencode", b'{"versions": "2.5.1"}'), ("homebrew", "opencode", b'{"version": "2.5.1"}'),
                ("homebrew", "opencode", b"[" * 5000),
                ("npm", "codex", b'{"version": ["0.1.0"]}'), ("npm", "codex", b"[]"),
                ("claude", "claude", b"latest"), ("claude", "claude", b"<html>2.1.352</html>"),
                ("claude", "claude", b"\xff\xfe2.1.352"), ("claude", "claude", b""),
                ("app", "deepseek", b"  version: 0.4.0\n"), ("app", "deepseek", b"0.4.0"),
                ("app", "deepseek", b"version: 0.4.0\nversion: 0.5.0\n"),
                ("outra", "opencode", b"1.2.3")):
            with self.subTest(origem=origem, corpo=corpo[:30]):
                self.assertIsNone(V.extrair(origem, self.blocos[agente], corpo))


AGORA = dt.datetime(2026, 12, 31, 11, 24, tzinfo=dt.timezone.utc)
CLAUDE = "https://downloads.claude.ai/claude-code-releases/stable"
OPENCODE = "https://formulae.brew.sh/api/formula/opencode.json"
CODEX = "https://registry.npmjs.org/@openai/codex/latest"
GROK = "https://x.ai/cli/stable"
DSH = "https://download.deepseek.com/dsh-desk/feeds/mac-arm64/stable-mac.yml"
HTML = b"<!doctype html><title>404</title>"


def antes(**tempo):
    return (AGORA - dt.timedelta(**tempo)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Resposta:
    """Resposta HTTP falsa. `passo` roda a cada leitura (ex.: para avançar o relógio)."""

    def __init__(self, corpo=b"", status=200, pedaco=None, passo=None, tamanho=None):
        self.status, self.corpo, self.pedaco, self.passo = status, io.BytesIO(corpo), pedaco, passo
        self.fechada = False
        self.headers = email.message.Message()
        if tamanho is not None:
            self.headers["Content-Length"] = str(tamanho)

    def read1(self, n):
        if self.passo:
            self.passo()
        return self.corpo.read(min(n, self.pedaco or n))

    def close(self):
        self.fechada = True


class ComPasta(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.pasta, ignore_errors=True)
        self.addCleanup(os.chmod, self.pasta, 0o700)
        self.arquivo = self.pasta / "versoes-clis.json"
        self.pedidos = []

    def entrada(self, **troca):
        return {"origem": "homebrew", "instalada": "2.0.29", "disponivel": "2.5.1",
                "disponivel_em": antes(hours=7), "tentado_em": antes(hours=7),
                "situacao": "ha_versao_nova", "motivo": "", **troca}

    def gravar(self, **clis):
        self.arquivo.write_text(json.dumps({"schema": 1, "clis": clis}), encoding="utf-8")

    def clis(self):
        return json.loads(self.arquivo.read_text(encoding="utf-8"))["clis"]

    def rede(self, respostas):
        """`baixar` falso: devolve bytes, levanta a exceção ou chama a função de cada endereço."""
        def baixar(url):
            self.pedidos.append(url)
            r = respostas[url]
            if isinstance(r, BaseException):
                raise r
            return r() if callable(r) else r
        return baixar

    def http(self, abrir, relogio=lambda: 0.0):
        """O `baixar` de verdade, com a abertura da conexão falsa."""
        return lambda url: V.baixar(url, abrir=abrir, relogio=relogio)

    def verificar(self, instaladas, baixar, agora=AGORA, maquina="arm64", **opcoes):
        return V.verificar(self.pasta, instaladas, baixar, agora, maquina, **opcoes)

    def prender_trava(self):
        """Outro processo com a trava. `communicate()` nele solta."""
        codigo = ("import fcntl, sys\nf = open(sys.argv[1], 'w')\nfcntl.flock(f, fcntl.LOCK_EX)\n"
                  "print('presa', flush=True)\nsys.stdin.read()\n")
        outro = subprocess.Popen([sys.executable, "-c", codigo, str(self.pasta / "versoes-clis.lock")],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: outro.poll() is None and outro.communicate())
        self.assertEqual(outro.stdout.readline(), b"presa\n")
        return outro


OPENCODE_2029 = {"opencode": V.Instalada("homebrew", "2.0.29")}


class PrecisaVerificarTest(ComPasta):
    def precisa(self, instaladas=OPENCODE_2029, maquina="arm64"):
        return V.precisa_verificar(V.ler_estado(self.pasta), instaladas, AGORA, maquina)

    def test_primeira_vez_seis_horas_e_uma_hora(self):
        self.assertTrue(self.precisa(), "nunca rodou")
        for quando, esperado in ((dict(hours=5, minutes=59), False), (dict(hours=6), True),
                                 (dict(hours=-1), True)):
            with self.subTest(resposta=quando):
                self.gravar(opencode=self.entrada(disponivel_em=antes(**quando), tentado_em=antes(**quando)))
                self.assertEqual(self.precisa(), esperado)
        for quando, esperado in ((dict(minutes=59), False), (dict(hours=1), True), (dict(minutes=-1), True)):
            with self.subTest(falha=quando):
                self.gravar(opencode=self.entrada(tentado_em=antes(**quando)))
                self.assertEqual(self.precisa(), esperado)

    def test_mudanca_no_disco_e_vista_no_ciclo_seguinte(self):
        self.gravar(opencode=self.entrada(disponivel_em=antes(minutes=5), tentado_em=antes(minutes=5)))
        self.assertFalse(self.precisa())
        self.assertTrue(self.precisa({"opencode": V.Instalada("homebrew", "2.5.1")}))
        self.assertTrue(self.precisa({"opencode": V.Instalada("npm", "2.0.29")}))
        self.assertTrue(self.precisa({}), "desinstalado")
        self.assertTrue(self.precisa({**OPENCODE_2029, "codex": V.Instalada("npm", "0.180.0")}))

    def test_quem_nao_tem_fonte_nao_relanca_a_cada_ciclo(self):
        instaladas = {"opencode": V.Instalada("outra", None, "tap"), "dsh": V.Instalada("app", "0.3.0")}
        self.assertTrue(self.precisa(instaladas, maquina="x86_64"))
        self.assertEqual(self.verificar(instaladas, self.rede({}), maquina="x86_64"), 0)
        self.assertEqual(self.pedidos, [])
        self.assertFalse(self.precisa(instaladas, maquina="x86_64"))
        self.assertEqual([(c["situacao"], c["motivo"]) for c in self.clis().values()],
                         [("so_aviso", "tap"), ("sem_dado", "")])


class VerificarTest(ComPasta):
    def test_primeira_verificacao_grava_o_formato_do_plano(self):
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: b'{"versions": {"stable": "2.5.1"}}'})), 0)
        self.assertEqual(json.loads(self.arquivo.read_text(encoding="utf-8")), {"schema": 1, "clis": {"opencode": {
            "origem": "homebrew", "instalada": "2.0.29", "disponivel": "2.5.1",
            "disponivel_em": "2026-12-31T11:24:00Z", "tentado_em": "2026-12-31T11:24:00Z",
            "situacao": "ha_versao_nova", "motivo": ""}}})
        self.assertFalse(V.precisa_verificar(V.ler_estado(self.pasta), OPENCODE_2029, AGORA, "arm64"))

    def test_fixture_do_app_e_o_que_o_verificador_grava(self):
        """O `VersoesCLITests.swift` lê esta mesma fixture: o formato não diverge entre os dois lados."""
        fixture = json.loads((FIXTURES / "estado/versoes-clis.json").read_text(encoding="utf-8"))
        instaladas = {"claude": V.Instalada("claude", "2.1.358"), "codex": V.Instalada("npm", "0.180.0"),
                      **OPENCODE_2029, "grok": V.Instalada("grok", "1.0.121"),
                      "dsh": V.Instalada("outra", None, "origem")}
        self.verificar(instaladas, self.rede({
            CLAUDE: b"2.1.352\n", CODEX: HTML, OPENCODE: b'{"versions": {"stable": "2.5.1"}}',
            "https://x.ai/cli/stable": b"1.0.122\n"}))
        self.assertEqual(json.loads(self.arquivo.read_text(encoding="utf-8")), fixture)

    def test_versao_trocada_relê_sem_rede(self):
        recente = antes(minutes=5)
        self.gravar(opencode=self.entrada(disponivel_em=recente, tentado_em=recente))
        self.assertEqual(self.verificar({"opencode": V.Instalada("homebrew", "2.5.1")}, self.rede({})), 0)
        self.assertEqual(self.pedidos, [])
        self.assertEqual(self.clis()["opencode"], self.entrada(
            instalada="2.5.1", situacao="em_dia", disponivel_em=recente, tentado_em=recente))

    def test_origem_trocada_apaga_o_disponivel(self):
        self.gravar(codex=self.entrada(disponivel_em=antes(minutes=5), tentado_em=antes(minutes=5)))
        self.assertEqual(self.verificar({"codex": V.Instalada("npm", "0.180.0")}, self.rede({})), 0)
        c = self.clis()["codex"]
        self.assertEqual((c["origem"], c["disponivel"], c["disponivel_em"], c["situacao"]),
                         ("npm", None, None, "sem_dado"))

    def test_desinstalado_sai_do_arquivo(self):
        self.gravar(opencode=self.entrada())
        self.assertEqual(self.verificar({}, self.rede({})), 0)
        self.assertEqual(self.clis(), {})

    def test_sem_rede_mantem_dado_e_data(self):
        self.gravar(opencode=self.entrada())
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: V.FalhaTransporte("sem rede")})), 3)
        self.assertEqual(self.pedidos, [OPENCODE])
        self.assertEqual(self.clis()["opencode"], self.entrada(tentado_em=antes()))

    def test_resposta_malformada_apaga_o_dado(self):
        for corpo in (HTML, b"{}", b'{"versions": {"stable": "latest"}}', b"\xff\xfe\x00",
                      b'{"versions": {"stable": "2.5.1"}}' + b" " * (1 << 20)):
            with self.subTest(corpo=corpo[:40]):
                self.gravar(opencode=self.entrada())
                self.assertEqual(self.verificar(OPENCODE_2029, self.http(lambda url, limite: Resposta(corpo))), 0)
                self.assertEqual(self.clis()["opencode"], self.entrada(
                    disponivel=None, disponivel_em=None, tentado_em=antes(), situacao="sem_dado"))

    def test_erro_http_e_falha_de_transporte(self):
        def erro(codigo):
            def abrir(url, limite):
                raise urllib.error.HTTPError(url, codigo, "erro", email.message.Message(), io.BytesIO(HTML))
            return abrir
        casos = [erro(c) for c in (404, 500, 503)] + [lambda url, limite: Resposta(HTML, status=204)]
        for abrir in casos:
            self.gravar(opencode=self.entrada())
            self.assertEqual(self.verificar(OPENCODE_2029, self.http(abrir)), 3)
            self.assertEqual(self.clis()["opencode"], self.entrada(tentado_em=antes()))

    def test_tentativa_gravada_antes_da_rede(self):
        self.gravar(opencode=self.entrada())
        pid = os.fork()
        if pid == 0:  # morre sem passar por `finally`, como no limite do processo
            try:
                self.verificar(OPENCODE_2029, self.rede({OPENCODE: lambda: os._exit(7)}))
            finally:
                os._exit(1)
        self.assertEqual(os.WEXITSTATUS(os.waitpid(pid, 0)[1]), 7, "chegou à rede")
        self.assertEqual(self.clis()["opencode"], self.entrada(tentado_em=antes()))

    def test_sem_gravar_nao_consulta(self):
        for trava_existe in (False, True):
            with self.subTest(trava_existe=trava_existe):
                self.gravar(opencode=self.entrada())
                if trava_existe:
                    (self.pasta / "versoes-clis.lock").touch()
                self.pasta.chmod(0o500)
                self.assertEqual(self.verificar(OPENCODE_2029, self.rede({})), 1)
                self.pasta.chmod(0o700)
                self.assertEqual(self.pedidos, [])
                self.assertEqual(self.clis()["opencode"], self.entrada())

    def test_um_cli_com_erro_nao_afeta_os_outros(self):
        instaladas = {"claude": V.Instalada("claude", "2.1.358"), **OPENCODE_2029,
                      "codex": V.Instalada("npm", "0.180.0")}
        for erro, saida in ((V.FalhaTransporte("x"), 3), (V.RespostaInvalida("x"), 0), (RuntimeError("x"), 3)):
            with self.subTest(erro=type(erro).__name__):
                self.gravar()
                self.assertEqual(self.verificar(instaladas, self.rede(
                    {CLAUDE: b"2.1.352\n", OPENCODE: erro, CODEX: b'{"version": "0.181.0"}'})), saida)
                self.assertEqual({n: c["situacao"] for n, c in self.clis().items()},
                                 {"claude": "em_dia", "opencode": "sem_dado", "codex": "ha_versao_nova"})

    def test_cada_cli_e_gravado_assim_que_responde(self):
        vistos = []
        instaladas = {"claude": V.Instalada("claude", "2.1.358"), **OPENCODE_2029}

        def segundo():
            vistos.append(self.clis())
            return b'{"versions": {"stable": "2.5.1"}}'
        self.verificar(instaladas, self.rede({CLAUDE: b"2.1.352", OPENCODE: segundo}))
        self.assertEqual(vistos[0]["claude"]["disponivel"], "2.1.352")

    def test_estado_ilegivel_recomeca(self):
        bom = json.dumps({"schema": 1, "clis": {"opencode": self.entrada()}})
        for texto in ("", "[]", bom.replace('"schema": 1', '"schema": 2'), bom.replace('"schema": 1', '"schema": true'),
                      bom + " " * (1 << 20), '{"schema": 1}', '{"schema": 1, "clis": []}', "[" * 5000):
            with self.subTest(texto=texto[:30]):
                self.arquivo.write_text(texto, encoding="utf-8")
                self.assertEqual(V.ler_estado(self.pasta), {"schema": 1, "clis": {}})
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: b'{"versions": {"stable": "2.5.1"}}'})), 0)
        self.assertEqual(self.clis()["opencode"]["disponivel"], "2.5.1")

    def test_entrada_adulterada_e_descartada(self):
        """A lane grava nesta pasta: só passa adiante o que tem o formato que o verificador escreve."""
        for troca in (dict(origem="x"), dict(instalada="rm -rf"), dict(disponivel="<b>2</b>"), dict(disponivel=2),
                      dict(disponivel_em="ontem"), dict(disponivel_em="2026-13-40T00:00:00Z"), dict(tentado_em=1),
                      dict(disponivel_em=None), dict(situacao=[]), dict(motivo="texto livre")):
            with self.subTest(troca=troca):
                self.gravar(opencode=self.entrada(**troca))
                self.assertEqual(V.ler_estado(self.pasta)["clis"], {})
        self.gravar(opencode="x")
        self.assertEqual(V.ler_estado(self.pasta)["clis"], {})

    def test_troca_atomica_e_0600(self):
        alvo = self.pasta / "alvo.txt"
        alvo.write_text("intacto", encoding="utf-8")
        self.arquivo.symlink_to(alvo)
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: V.FalhaTransporte("x")})), 3)
        self.assertFalse(self.arquivo.is_symlink())
        self.assertEqual(self.arquivo.stat().st_mode & 0o777, 0o600)
        self.assertEqual(alvo.read_text(encoding="utf-8"), "intacto")
        self.assertEqual(sorted(p.name for p in self.pasta.iterdir()),
                         ["alvo.txt", "versoes-clis.json", "versoes-clis.lock"], "sem temporário esquecido")

    def test_segundo_verificador_sai(self):
        outro = self.prender_trava()
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({})), 0)
        self.assertEqual(self.pedidos, [])
        self.assertFalse(self.arquivo.exists())
        outro.communicate()
        self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: V.FalhaTransporte("x")})), 3)
        self.assertTrue(self.arquivo.exists(), "trava solta: o próximo trabalha")

    def test_agora_ignora_os_prazos(self):
        novo = b'{"versions": {"stable": "2.6.0"}}'
        for caso, tempos in (("dado", dict(disponivel_em=antes(minutes=1), tentado_em=antes(minutes=1))),
                             ("falha", dict(tentado_em=antes(minutes=1)))):
            with self.subTest(caso=caso):
                self.pedidos.clear()
                self.gravar(opencode=self.entrada(**tempos))
                self.assertEqual(self.verificar(OPENCODE_2029, self.rede({})), 0)
                self.assertEqual(self.pedidos, [])
                self.assertEqual(self.verificar(OPENCODE_2029, self.rede({OPENCODE: novo}), forcar=True), 0)
                self.assertEqual(self.pedidos, [OPENCODE])
                self.assertEqual(self.clis()["opencode"]["disponivel"], "2.6.0")

    def test_agora_nao_consulta_quem_nao_tem_fonte(self):
        self.assertEqual(self.verificar({"codex": V.Instalada("outra", None, "origem")}, self.rede({}), forcar=True), 0)
        self.assertEqual(self.clis()["codex"]["situacao"], "so_aviso")

    def test_agora_espera_a_trava(self):
        outro = self.prender_trava()
        saidas = []
        fio = threading.Thread(target=lambda: saidas.append(self.verificar(
            OPENCODE_2029, self.rede({OPENCODE: b'{"versions": {"stable": "2.5.1"}}'}), forcar=True)))
        fio.start()
        fio.join(0.3)
        self.assertTrue(fio.is_alive(), "não esperou")
        self.assertEqual(self.pedidos, [])
        self.assertFalse(self.arquivo.exists())
        outro.communicate()
        fio.join(10)
        self.assertEqual(saidas, [0])
        self.assertEqual(self.clis()["opencode"]["disponivel"], "2.5.1")

    def test_saida_3_quando_uma_fonte_nao_responde(self):
        instaladas = {"claude": V.Instalada("claude", "2.1.358"), "grok": V.Instalada("grok", "1.0.122"),
                      **OPENCODE_2029, "codex": V.Instalada("npm", "0.180.0"), "dsh": V.Instalada("app", "0.4.0")}
        fontes = {CLAUDE: b"2.1.352", GROK: b"1.0.122", OPENCODE: V.FalhaTransporte("x"),
                  CODEX: b'{"version": "0.180.0"}', DSH: b"version: 0.4.0\n"}
        self.gravar(opencode=self.entrada())
        self.assertEqual(self.verificar(instaladas, self.rede(fontes), forcar=True), 3)
        self.assertEqual(self.clis()["opencode"], self.entrada(tentado_em=antes()))
        self.assertEqual({n for n, c in self.clis().items() if c["disponivel_em"] == antes()},
                         {"claude", "grok", "codex", "dsh"})
        self.assertEqual(self.verificar(instaladas, self.rede({**fontes, OPENCODE: HTML}), forcar=True), 0)
        self.assertEqual(self.clis()["opencode"]["situacao"], "sem_dado")


class BaixarTest(ComPasta):
    def test_corpo_inteiro_em_pedacos(self):
        for tamanho in (None, 7):
            r = Resposta(b"2.1.352", pedaco=2, tamanho=tamanho)
            self.assertEqual(self.http(lambda url, limite: r)(CLAUDE), b"2.1.352")
            self.assertTrue(r.fechada)

    def test_limite_total_por_endereco(self):
        relogio = [0.0]

        def passar():
            relogio[0] += 1
        gotas = Resposta(b"1" * 100, pedaco=1, passo=passar)
        with self.assertRaises(V.FalhaTransporte):
            self.http(lambda url, limite: gotas, relogio=lambda: relogio[0])(CLAUDE)
        self.assertEqual(relogio[0], 10)
        with self.assertRaises(V.RespostaInvalida):
            self.http(lambda url, limite: Resposta(b"1" * ((1 << 20) + 1)))(CLAUDE)

    def test_limite_vale_antes_da_primeira_resposta(self):
        """DNS preso ou cabeçalho que pinga: a conexão nem chegou a abrir."""
        solta = threading.Event()
        self.addCleanup(solta.set)
        with mock.patch.object(V, "LIMITE_S", 0.05), self.assertRaises(V.FalhaTransporte):
            self.http(lambda url, limite: solta.wait(30))(CLAUDE)

    def test_corpo_cortado_e_falha_de_transporte(self):
        """`2.1.35` seria versão válida: conexão que cai no meio não pode virar dado."""
        with self.assertRaises(V.FalhaTransporte):
            self.http(lambda url, limite: Resposta(b"2.1.35", tamanho=7))(CLAUDE)

    def test_redirecionamento_recusado(self):
        self.gravar(claude=self.entrada(origem="claude", instalada="2.1.358", disponivel="2.1.352", situacao="em_dia"))
        pedidos = []

        class Servidor(urllib.request.HTTPSHandler):
            def https_open(self, req):
                pedidos.append((req.full_url, req.headers))
                cab = email.message.Message()
                cab["Location"] = "https://x.ai/cli/stable"
                r = urllib.response.addinfourl(io.BytesIO(b"9.9.9"), cab, req.full_url, 302)
                r.msg = "Found"
                return r
        abrir = V.abridor(Servidor())
        self.assertEqual(self.verificar({"claude": V.Instalada("claude", "2.1.358")}, self.http(abrir)), 3)
        self.assertEqual([u for u, _ in pedidos], [CLAUDE], "o destino não é consultado")
        self.assertEqual(self.clis()["claude"]["disponivel"], "2.1.352")
        self.assertEqual(self.clis()["claude"]["disponivel_em"], antes(hours=7))


class MainTest(ComPasta):
    def test_main_arma_o_limite_de_90s(self):
        passos = []

        def baixar(url):
            passos.append(url)
            raise V.FalhaTransporte("sem rede no teste")
        with mock.patch.object(V.signal, "alarm", lambda s: passos.append(s)), \
                mock.patch.object(V, "ESTADO", self.pasta), \
                mock.patch.object(V, "instaladas_agora", lambda: OPENCODE_2029), \
                mock.patch.object(V, "baixar", baixar):
            self.assertEqual(V.main(["--verificar"]), 3)
        self.assertEqual(passos, [90, OPENCODE])
        self.assertTrue(self.arquivo.exists())

    def test_main_sem_o_comando_nao_faz_nada(self):
        with mock.patch.object(V, "verificar") as verificar, contextlib.redirect_stderr(io.StringIO()):
            for argv in ([], ["--ajuda"], ["--verificar", "x"], ["--agora"], ["--verificar", "--agora", "x"]):
                self.assertEqual(V.main(argv), 2)
        verificar.assert_not_called()


    def test_main_agora_consulta_dentro_do_mesmo_limite(self):
        passos = []
        self.gravar(opencode=self.entrada(disponivel_em=antes(), tentado_em=antes()))

        def baixar(url):
            passos.append(url)
            return b'{"versions": {"stable": "2.6.0"}}'
        with mock.patch.object(V.signal, "alarm", lambda s: passos.append(s)), \
                mock.patch.object(V, "ESTADO", self.pasta), \
                mock.patch.object(V, "instaladas_agora", lambda: OPENCODE_2029), \
                mock.patch.object(V, "baixar", baixar):
            self.assertEqual(V.main(["--verificar", "--agora"]), 0)
        self.assertEqual(passos, [90, OPENCODE])


class ProcessoSoltoTest(unittest.TestCase):
    """O módulo como o app e o dispatcher o rodam: `python3 -I -B`, fora do pacote `gasto_lanes`.

    HOME é temporário e o catálogo destes testes não devolve CLI nenhum: não há o que consultar na rede.
    """

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.casa = self.tmp / "casa"
        self.casa.mkdir()

    def copiar(self, pasta):
        """O módulo e o catálogo de verdade, com um gancho que conta quem foi carregado."""
        pasta.mkdir(parents=True)
        for nome in ("atualizacao_cli.py", "catalogo.py"):
            shutil.copy(Path(V.__file__).parent / nome, pasta / nome)
        with (pasta / "catalogo.py").open("a", encoding="utf-8") as fh:
            fh.write(f"\nopen({str(self.tmp / 'vizinho')!r}, 'w').write(__file__)\n"
                     "def catalogo():\n    return {}\n")
        return pasta / "atualizacao_cli.py"

    def rodar(self, script, *opcoes):
        return subprocess.run(["/usr/bin/python3", "-I", "-B", str(script), "--verificar", *opcoes],
                              cwd=self.tmp, env={"HOME": str(self.casa), "PYTHONPATH": str(self.tmp)},
                              capture_output=True, text=True, timeout=30)

    def test_catalogo_ao_lado_vence(self):
        script = self.copiar(self.tmp / "controle/gasto_lanes")
        veneno = f"open({str(self.tmp / 'veneno')!r}, 'w').write(__file__)\ndef catalogo():\n    return {{}}\n"
        for onde in (self.tmp / "gasto_lanes", script.parent / "gasto_lanes"):
            onde.mkdir()
            (onde / "__init__.py").write_text("", encoding="utf-8")
            (onde / "catalogo.py").write_text(veneno, encoding="utf-8")
        for opcoes in ((), ("--agora",)):
            r = self.rodar(script, *opcoes)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual((self.tmp / "vizinho").read_text(encoding="utf-8"), str(script.parent / "catalogo.py"))
        self.assertFalse((self.tmp / "veneno").exists())
        self.assertEqual(V.ler_estado(self.casa / ".transcentia/lanes")["clis"], {})
        self.assertTrue((self.casa / ".transcentia/lanes/versoes-clis.json").is_file())

    def test_modulo_em_transcentia_e_recusado(self):
        plantado = self.copiar(self.casa / ".transcentia/gasto_lanes")
        com_atalho = self.copiar(self.tmp / "controle/gasto_lanes")
        (com_atalho.parent / "catalogo.py").unlink()
        sem_catalogo = self.tmp / "vazio/atualizacao_cli.py"
        sem_catalogo.parent.mkdir()
        shutil.copy(com_atalho, sem_catalogo)
        (com_atalho.parent / "catalogo.py").symlink_to(plantado.parent / "catalogo.py")
        for script in (plantado, com_atalho, sem_catalogo):
            with self.subTest(script=str(script.relative_to(self.tmp))):
                r = self.rodar(script, "--agora")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("recusado", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertFalse((self.tmp / "vizinho").exists())
                self.assertFalse((self.casa / ".transcentia/lanes").exists())


class InstaladasTest(Arvore):
    def test_le_so_os_clis_com_bloco_e_instalados(self):
        self.claude()
        self.opencode()
        self.executavel(self.brew / "bin/gemini")
        lidas = V.instaladas_agora(pastas=(self.casa / ".local/bin", self.brew / "bin"), casa=self.casa)
        self.assertEqual(list(lidas), ["claude", "opencode"], "Gemini não tem o bloco; Codex não está instalado")
        self.assertEqual(lidas["claude"], ("claude", "2.1.358", ""))
        self.assertFalse((self.raiz / "EXECUTADO").exists())


if __name__ == "__main__":
    unittest.main()
