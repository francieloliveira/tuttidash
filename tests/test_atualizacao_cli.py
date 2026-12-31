"""Versões dos CLIs das lanes (`gasto_lanes/atualizacao_cli.py`).

Nada aqui usa rede, CLI ou HOME reais: a árvore de instalação é falsa, em pasta
temporária, e a rede e o relógio são injetados.
"""
import json
import os
import plistlib
import shutil
import tempfile
import unittest
from pathlib import Path

from gasto_lanes import atualizacao_cli as V
from gasto_lanes import catalogo as C

AGENTS_D = Path(__file__).resolve().parents[1] / "agents.d"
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


if __name__ == "__main__":
    unittest.main()
