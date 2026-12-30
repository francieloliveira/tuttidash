"""Testes offline das lanes (sem Linear, sem rede, sem tmux).

Roda da raiz do repo: python3 lanes/test_lanes.py
"""
import datetime as dt
import fcntl
import importlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

# Antes do dispatcher: importar `tests` troca o HOME, e é do HOME que saem os caminhos de estado.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tests  # noqa: E402,F401

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dispatcher as d
import lanes_ctl as c
import lanes_window as w

# FRA-565: o código não traz ids do Linear. Os testes usam ids falsos, iguais em qualquer máquina.
IDS_TESTE = {
    "estados": {"todo": "estado-todo", "in_progress": "estado-andamento", "in_review": "estado-revisao"},
    "labels": {"needs:dono": "label-dono", "lane:falhou": "label-falhou", "lane:parada": "label-parada"},
    "esforco": {"baixo": "label-esforco-baixo", "medio": "label-esforco-medio", "alto": "label-esforco-alto"},
    "lanes": {lane: f"label-lane-{lane}" for lane in d.LANES},
}
d._aplicar_ids(IDS_TESTE, dono="needs:dono")


class Peso(unittest.TestCase):
    def test_quota_vence_quando_ha_medida(self):
        lane, shown = d.pick_lane({"claude": (80, "5 h"), "opencode": (10, "ciclo")},
                                  ["claude", "opencode"])
        self.assertEqual(lane, "opencode")
        self.assertIn("quota", shown)

    def test_sem_medida_cai_no_menor_gasto(self):
        lane, shown = d.pick_lane({}, ["claude", "opencode"],
                                  spend={"claude": 5.0, "opencode": 1.0})
        self.assertEqual(lane, "opencode")
        self.assertIn("gasto semanal", shown)

    def test_sem_candidatas(self):
        self.assertIsNone(d.pick_lane({}, [])[0])
        self.assertEqual(d.spread_auto([], {}, [], set(), {}), [])

    def test_spread_sem_medida_usa_gasto(self):
        out = d.spread_auto([{"identifier": "A", "_effort": "baixo"}], {},
                            ["opencode", "claude"], set(), {},
                            spend={"claude": 5.0, "opencode": 1.0})
        self.assertEqual(out[0][1], "opencode")

    def test_week_spend_so_semana_atual_e_conhecido(self):
        p = Path(tempfile.mkdtemp()) / "ledger.jsonl"
        linhas = [
            {"id": "a", "lane": "opencode", "semana": "2026-W42", "custo_usd": 2.5},
            {"id": "b", "lane": "claude", "semana": "2026-W41", "custo_usd": 9.0},
            {"id": "c", "lane": "grok", "semana": "2026-W42", "custo_usd": 0},
            {"id": "d", "lane": "grok", "semana": "2026-W42"},
            "nao-json",
        ]
        p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in linhas))
        self.assertEqual(d.week_spend(p, dt.date(2026, 10, 15)), {"opencode": 2.5})
        self.assertEqual(d.week_spend(p.parent / "nao-existe.jsonl"), {})

    def test_spread_auto_duas_rodadas_run_e_wait(self):
        # 2 lanes candidatas, 2 cards auto: 1ª rodada dá RUN para cada, 2ª rodada não tem mais vaga
        medidas = {"claude": (20, "5 h"), "opencode": (10, "5 h")}
        out = d.spread_auto(
            [{"identifier": "A", "_effort": "medio"}, {"identifier": "B", "_effort": "medio"}],
            medidas, ["claude", "opencode"], set(), {},
            max_per_lane=2,
        )
        atribuidos = [(i["identifier"], ln) for i, ln in out if ln]
        self.assertEqual(sorted(atribuidos), [("A", "opencode"), ("B", "claude")])

    def test_spread_auto_wait_sem_headroom_block(self):
        # Lane acima do headroom não recebe RUN na rodada 1, mas pode receber WAIT na rodada 2.
        # opencode (10%) recebe A (RUN) na rodada 1 e B (WAIT) na rodada 2.
        # claude (90%) fica sem nada porque está acima do headroom para médio.
        medidas = {"claude": (90, "5 h"), "opencode": (10, "5 h")}
        out = d.spread_auto(
            [{"identifier": "A", "_effort": "medio"}, {"identifier": "B", "_effort": "medio"}],
            medidas, ["claude", "opencode"], set(), {},
            max_per_lane=2,
        )
        atribuidos = [(i["identifier"], ln) for i, ln in out if ln]
        # opencode recebe 2 cards (RUN + WAIT), claude fica sem nada (acima do headroom)
        self.assertEqual(sorted(atribuidos), [("A", "opencode"), ("B", "opencode")])

    def test_spread_auto_nao_terceiro_card_por_lane(self):
        # max_per_lane=2: cada lane no máximo 1 RUN + 1 WAIT = 2 cards por lane.
        # 2 lanes = 4 slots totais. 3 cards -> todos atribuídos.
        medidas = {"claude": (10, "5 h"), "opencode": (10, "5 h")}
        out = d.spread_auto(
            [{"identifier": "A", "_effort": "medio"}, {"identifier": "B", "_effort": "medio"},
             {"identifier": "C", "_effort": "medio"}],
            medidas, ["claude", "opencode"], set(), {},
            max_per_lane=2,
        )
        atribuidos = [(i["identifier"], ln) for i, ln in out if ln]
        nao_atribuidos = [i["identifier"] for i, ln in out if ln is None]
        self.assertEqual(len(atribuidos), 3)
        self.assertEqual(len(nao_atribuidos), 0)
        # Cada lane no máximo 2 cards
        por_lane = {}
        for ident, ln in atribuidos:
            por_lane[ln] = por_lane.get(ln, 0) + 1
        self.assertTrue(all(v <= 2 for v in por_lane.values()))

    def test_spread_auto_fill_respeita_busy(self):
        # Lane em busy não recebe RUN na rodada 1
        medidas = {"claude": (10, "5 h"), "opencode": (10, "5 h")}
        out = d.spread_auto(
            [{"identifier": "A", "_effort": "medio"}],
            medidas, ["claude", "opencode"], {"claude"}, {},
            max_per_lane=2,
        )
        self.assertEqual(out[0][1], "opencode")


def sem_ajustes_reais(teste: unittest.TestCase) -> None:
    """O modelo por peso sai dos Ajustes do Mac (FRA-521); o teste olha só o manifesto.

    A lista de modelos da máquina também fica fora: com ela, a conferência da camada 1
    (FRA-690) trocaria o modelo do manifesto e o teste dependeria do dia.
    """
    antigo = (d.CONFIG_FILES, d.CACHE_MODELOS)
    teste.addCleanup(setattr, d, "CONFIG_FILES", antigo[0])
    teste.addCleanup(setattr, d, "CACHE_MODELOS", antigo[1])
    d.CONFIG_FILES = [Path(tempfile.mkdtemp()) / "nao-existe.json"]
    d.CACHE_MODELOS = Path(tempfile.mkdtemp()) / "sem-cache.json"


class CopiarParaWorktree(unittest.TestCase):
    """Arquivos fora do git (ex.: AGENTS.md gerado na máquina) chegam ao worktree da lane."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo, self.wt = self.tmp / "repo", self.tmp / "wt"
        (self.repo / "docs").mkdir(parents=True)
        self.wt.mkdir()
        (self.repo / "AGENTS.md").write_text("regras locais", encoding="utf-8")
        (self.repo / "docs" / "local.md").write_text("doc", encoding="utf-8")
        (self.tmp / "segredo.txt").write_text("fora do repo", encoding="utf-8")

    def test_copia_o_que_existe_e_nao_sobrescreve(self):
        (self.wt / "docs").mkdir()
        (self.wt / "docs" / "local.md").write_text("versão do git", encoding="utf-8")
        copiados = d.copiar_para_worktree(self.repo, self.wt, ["AGENTS.md", "docs/local.md", "nao-existe.md"])
        self.assertEqual(copiados, ["AGENTS.md"])
        self.assertEqual((self.wt / "AGENTS.md").read_text(encoding="utf-8"), "regras locais")
        self.assertEqual((self.wt / "docs" / "local.md").read_text(encoding="utf-8"), "versão do git")

    def test_recusa_caminho_absoluto_ou_fora_do_repo(self):
        copiados = d.copiar_para_worktree(self.repo, self.wt, [str(self.tmp / "segredo.txt"), "../segredo.txt", ""])
        self.assertEqual(copiados, [])
        self.assertFalse((self.wt / "segredo.txt").exists())

    def test_lista_vazia_nao_faz_nada(self):
        self.assertEqual(d.copiar_para_worktree(self.repo, self.wt, []), [])
        self.assertEqual(list(self.wt.iterdir()), [])


def isolar_home(teste: unittest.TestCase, raiz: Path) -> Path:
    """HOME e XDG só deste teste, sem GIT_DIR nem GIT_CONFIG_* do ambiente."""
    home = raiz / "home"
    (home / "xdg").mkdir(parents=True)
    chaves = ["HOME", "XDG_CONFIG_HOME"]
    chaves += [k for k in os.environ if k in ("GIT_DIR", "GIT_WORK_TREE") or k.startswith("GIT_CONFIG")]
    antigo = {k: os.environ.get(k) for k in chaves}
    for k in chaves:
        if k not in ("HOME", "XDG_CONFIG_HOME"):
            os.environ.pop(k, None)
    os.environ["HOME"] = str(home)
    os.environ["XDG_CONFIG_HOME"] = str(home / "xdg")

    def restaurar() -> None:
        for chave, valor in antigo.items():
            if valor is None:
                os.environ.pop(chave, None)
            else:
                os.environ[chave] = valor

    teste.addCleanup(restaurar)
    return home


class TravaAntesDoPush(unittest.TestCase):
    """Nada vai para o origin sem a main atual na história nem com a conferência vermelha."""

    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                       check=True, capture_output=True, text=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        home = isolar_home(self, self.tmp)
        origem, self.wt = self.tmp / "origem.git", self.tmp / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origem)], check=True)
        subprocess.run(["git", "clone", "-q", str(origem), str(self.wt)], check=True, capture_output=True)
        # O origin fica com o link do GitHub. O insteadOf que aponta para o bare
        # local fica no HOME do teste: no config da pasta, reescrever o GitHub é recusado.
        self.git("remote", "set-url", "origin", "https://github.com/dono/app.git", cwd=self.wt)
        (home / ".gitconfig").write_text(
            f'[url "{origem}"]\n\tinsteadOf = https://github.com/dono/app.git\n',
            encoding="utf-8")
        (self.wt / "a.txt").write_text("a", encoding="utf-8")
        self.git("add", "a.txt", cwd=self.wt)
        self.git("commit", "-q", "-m", "main", cwd=self.wt)
        self.git("push", "-q", "origin", "HEAD:main", cwd=self.wt)
        self.conf = mock.patch.object(d, "projeto", lambda: d.projetos.Projeto(
            id="x", repo=str(self.wt), github="https://github.com/Dono/App"))
        self.conf.start()
        self.addCleanup(self.conf.stop)

    def test_branch_da_main_atual_pode_ir(self):
        self.git("checkout", "-q", "-b", "fra-1", cwd=self.wt)
        (self.wt / "b.txt").write_text("b", encoding="utf-8")
        self.git("add", "b.txt", cwd=self.wt)
        self.git("commit", "-q", "-m", "lane", cwd=self.wt)
        self.assertEqual(d.motivo_para_nao_enviar(self.wt), "")

    def test_branch_de_historico_antigo_e_barrada(self):
        self.git("checkout", "-q", "--orphan", "antiga", cwd=self.wt)
        (self.wt / "c.txt").write_text("c", encoding="utf-8")
        self.git("add", "-A", cwd=self.wt)
        self.git("commit", "-q", "-m", "histórico antigo", cwd=self.wt)
        self.assertIn("histórico antigo", d.motivo_para_nao_enviar(self.wt))

    def test_origin_diferente_do_cadastro_e_barrado(self):
        with mock.patch.object(d, "projeto", lambda: d.projetos.Projeto(id="x", repo=str(self.wt), github="dono/outro")):
            self.assertIn("dono/app", d.motivo_para_nao_enviar(self.wt))
        with mock.patch.object(d, "projeto", lambda: d.projetos.Projeto(id="x", repo=str(self.wt))):
            self.assertIn("não tem o repositório do GitHub", d.motivo_para_nao_enviar(self.wt))

    def test_conferencia_vermelha_barra_o_push(self):
        with mock.patch.object(d, "projeto", lambda: d.projetos.Projeto(
                id="x", repo=str(self.wt), github="dono/app",
                antes_do_push="echo achou nome pessoal; exit 1")):
            motivo = d.motivo_para_nao_enviar(self.wt)
        self.assertIn("saiu 1", motivo)
        self.assertIn("achou nome pessoal", motivo)


class UrlExplicitaDoCadastro(unittest.TestCase):
    """A URL de push sai do `dono/repo` do cadastro, no esquema do origin."""

    def test_https_quando_o_origin_e_https_ou_http(self):
        self.assertEqual(d.url_explicita("dono/app", "https://github.com/Dono/App.git"),
                         "https://github.com/dono/app.git")
        self.assertEqual(d.url_explicita("https://github.com/Dono/App", "http://github.com/dono/app.git"),
                         "https://github.com/dono/app.git")
        self.assertEqual(d.url_explicita("dono/app", ""), "https://github.com/dono/app.git")

    def test_ssh_no_formato_do_origin(self):
        self.assertEqual(d.url_explicita("dono/app", "git@github.com:Dono/App.git"),
                         "git@github.com:dono/app.git")
        self.assertEqual(d.url_explicita("dono/app", "ssh://git@github.com/Dono/App.git"),
                         "ssh://git@github.com/dono/app.git")
        self.assertEqual(d.url_explicita("dono/app", "ssh://git@ssh.github.com:443/Dono/App.git"),
                         "ssh://git@ssh.github.com:443/dono/app.git")
        self.assertEqual(d.url_explicita("dono/app", "git@ssh.github.com:Dono/App.git"),
                         "git@ssh.github.com:dono/app.git")

    def test_host_que_nao_e_github_nao_sai_na_url(self):
        self.assertEqual(d.url_explicita("dono/app", "git@gitlab.com:dono/app.git"),
                         "git@github.com:dono/app.git")
        self.assertEqual(d.url_explicita("dono/app", "ssh://git@gitlab.com/dono/app.git"),
                         "ssh://git@github.com/dono/app.git")

    def test_slug_ilegivel_nao_vira_url(self):
        self.assertEqual(d.url_explicita("", "https://github.com/dono/app.git"), "")
        self.assertEqual(d.url_explicita("so-um-pedaco", "https://github.com/dono/app.git"), "")

    def test_insteadof_que_rewescreve_o_github(self):
        self.assertTrue(d._reescreve_github("https://github.com/outro/repo.git"))
        self.assertTrue(d._reescreve_github("https://github.co"))
        self.assertTrue(d._reescreve_github("git@github.com:dono/app.git"))
        self.assertTrue(d._reescreve_github("http"))
        self.assertFalse(d._reescreve_github("https://gitlab.com/dono/app.git"))
        self.assertFalse(d._reescreve_github("https://github.com.evil.com/x"))
        self.assertFalse(d._reescreve_github(""))

    def test_ambiente_git_limpa_dir_e_config(self):
        os.environ["GIT_DIR"] = "/tmp/outro"
        os.environ["GIT_WORK_TREE"] = "/tmp/outro"
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["GIT_CONFIG_KEY_0"] = "core.sshCommand"
        os.environ["GIT_CONFIG_VALUE_0"] = "evil"
        try:
            env = d.ambiente_git()
        finally:
            for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
                os.environ.pop(k, None)
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_WORK_TREE", env)
        self.assertFalse(any(k.startswith("GIT_CONFIG") for k in env))
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_argv_git_desliga_hooks_e_deixa_o_resto(self):
        # FRA-608: o binário é absoluto (fora de ~/.local/bin) e o hook continua desligado.
        self.assertEqual(d.argv_git(["git", "fetch", "-q", "origin", "main"])[:3],
                         [d.GIT, "-c", "core.hooksPath=/dev/null"])
        self.assertEqual(d.argv_git(["git", "push", "-q", "https://github.com/dono/app.git", "HEAD:b"])[:3],
                         [d.GIT, "-c", "core.hooksPath=/dev/null"])
        self.assertTrue(os.path.isabs(d.argv_git(["git", "status"])[0]))
        self.assertEqual(d.argv_git(["gh", "pr", "view"]), ["gh", "pr", "view"])


class PushSoParaOCadastro(unittest.TestCase):
    """FRA-594: pushurl não entrega no outro remote; helper não roda; push limpo chega no cadastro."""

    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                       check=True, capture_output=True, text=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = isolar_home(self, self.tmp)
        self.esperado = self.tmp / "esperado.git"
        self.atacante = self.tmp / "atacante.git"
        self.wt = self.tmp / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.esperado)], check=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.atacante)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.esperado), str(self.wt)], check=True, capture_output=True)
        (self.wt / "a.txt").write_text("a\n", encoding="utf-8")
        self.git("add", "a.txt", cwd=self.wt)
        self.git("commit", "-q", "-m", "main", cwd=self.wt)
        self.git("push", "-q", "origin", "HEAD:main", cwd=self.wt)
        self.git("remote", "set-url", "origin", "https://github.com/dono/app.git", cwd=self.wt)
        (self.home / ".gitconfig").write_text(
            f'[url "{self.esperado}"]\n\tinsteadOf = https://github.com/dono/app.git\n',
            encoding="utf-8")
        self.git("checkout", "-q", "-b", "fra-1", cwd=self.wt)
        (self.wt / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt", cwd=self.wt)
        self.git("commit", "-q", "-m", "lane", cwd=self.wt)
        self.conf = mock.patch.object(d, "projeto", lambda: d.projetos.Projeto(
            id="x", repo=str(self.wt), github="dono/app"))
        self.conf.start()
        self.addCleanup(self.conf.stop)

    def _tem(self, bare: Path, branch: str) -> bool:
        r = subprocess.run(
            ["git", "--git-dir", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
            capture_output=True, text=True)
        return r.returncode == 0

    def _script(self, nome: str, marcador: Path) -> Path:
        script = self.tmp / nome
        script.write_text(f"#!/bin/sh\ntouch {marcador}\n", encoding="utf-8")
        script.chmod(0o755)
        return script

    def test_pushurl_recusado_e_o_outro_remote_nao_recebe(self):
        self.git("config", "remote.origin.pushurl", str(self.atacante), cwd=self.wt)
        self.assertIn("pushurl", d.motivo_para_nao_enviar(self.wt))
        self.assertIn("pushurl", d.enviar_branch(self.wt, "fra-1"))
        self.assertFalse(self._tem(self.atacante, "fra-1"))
        self.assertFalse(self._tem(self.esperado, "fra-1"))

    def test_credential_helper_malicioso_nao_executa(self):
        marcador = self.tmp / "helper-rodou"
        script = self._script("helper.sh", marcador)
        self.git("config", "credential.helper", f"!/bin/sh {script}", cwd=self.wt)
        marcador.unlink(missing_ok=True)
        self.assertIn("credential.helper", d.motivo_para_nao_enviar(self.wt))
        self.assertIn("credential.helper", d.enviar_branch(self.wt, "fra-1"))
        self.assertFalse(marcador.exists())
        self.assertFalse(self._tem(self.atacante, "fra-1"))
        self.assertFalse(self._tem(self.esperado, "fra-1"))

    def test_push_normal_cai_no_repo_esperado(self):
        self.assertEqual(d.motivo_para_nao_enviar(self.wt), "")
        with mock.patch.object(d, "sh", wraps=d.sh) as espiao:
            self.assertEqual(d.enviar_branch(self.wt, "fra-1"), "")
        argv = [c.args[0] for c in espiao.call_args_list]
        self.assertIn(["git", "push", "-q", "https://github.com/dono/app.git", "HEAD:fra-1"], argv)
        self.assertFalse(any(item == "-u" for lista in argv for item in lista))
        self.assertTrue(self._tem(self.esperado, "fra-1"))
        self.assertFalse(self._tem(self.atacante, "fra-1"))
        remoto = subprocess.run(["git", "config", "--get", "branch.fra-1.remote"], cwd=self.wt,
                                check=True, capture_output=True, text=True).stdout.strip()
        merge = subprocess.run(["git", "config", "--get", "branch.fra-1.merge"], cwd=self.wt,
                               check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(remoto, "origin")
        self.assertEqual(merge, "refs/heads/fra-1")

    def test_upstream_de_branch_com_barra_aponta_para_origin(self):
        self.git("checkout", "-q", "-b", "dono/fra-1", cwd=self.wt)
        (self.wt / "c.txt").write_text("c\n", encoding="utf-8")
        self.git("add", "c.txt", cwd=self.wt)
        self.git("commit", "-q", "-m", "barra", cwd=self.wt)
        self.assertEqual(d.enviar_branch(self.wt, "dono/fra-1"), "")
        remoto = subprocess.run(["git", "config", "--get", "branch.dono/fra-1.remote"], cwd=self.wt,
                                check=True, capture_output=True, text=True).stdout.strip()
        merge = subprocess.run(["git", "config", "--get", "branch.dono/fra-1.merge"], cwd=self.wt,
                               check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(remoto, "origin")
        self.assertEqual(merge, "refs/heads/dono/fra-1")
        self.assertTrue(self._tem(self.esperado, "dono/fra-1"))

    def test_chaves_que_desviam_ou_executam_sao_recusadas(self):
        marcador = self.tmp / "executou"
        script = self._script("exec.sh", marcador)
        cfg = self.wt / ".git" / "config"
        original = cfg.read_text(encoding="utf-8")
        casos = [
            ("core.sshCommand", f"/bin/sh {script}", "sshCommand"),
            ("core.fsmonitor", str(script), "fsmonitor"),
            ("include.path", str(self.tmp / "outro.gitconfig"), "include"),
            ("filter.evil.clean", str(script), "filter"),
        ]
        for chave, valor, trecho in casos:
            with self.subTest(chave=chave):
                self.git("config", chave, valor, cwd=self.wt)
                try:
                    marcador.unlink(missing_ok=True)
                    self.assertIn(trecho, d.motivo_para_nao_enviar(self.wt))
                    self.assertIn(trecho, d.enviar_branch(self.wt, "fra-1"))
                    self.assertFalse(marcador.exists())
                    self.assertFalse(self._tem(self.atacante, "fra-1"))
                finally:
                    cfg.write_text(original, encoding="utf-8")
                    marcador.unlink(missing_ok=True)

    def test_insteadof_para_outro_repo_github_e_recusado(self):
        cfg = self.wt / ".git" / "config"
        cfg.write_text(
            cfg.read_text(encoding="utf-8")
            + '\n[url "https://github.com/outro/repo.git"]\n'
            + "\tinsteadOf = https://github.com/dono/app.git\n",
            encoding="utf-8")
        self.assertIn("insteadOf", d.motivo_para_nao_enviar(self.wt))

    def test_pushinsteadof_para_outro_host_e_recusado(self):
        cfg = self.wt / ".git" / "config"
        cfg.write_text(
            cfg.read_text(encoding="utf-8")
            + f'\n[url "{self.atacante}"]\n'
            + "\tpushInsteadOf = https://github.com/dono/app.git\n",
            encoding="utf-8")
        self.assertIn("pushInsteadOf", d.motivo_para_nao_enviar(self.wt))
        self.assertIn("pushInsteadOf", d.enviar_branch(self.wt, "fra-1"))
        self.assertFalse(self._tem(self.atacante, "fra-1"))

    def test_insteadof_que_nao_e_github_nao_barra(self):
        cfg = self.wt / ".git" / "config"
        cfg.write_text(
            cfg.read_text(encoding="utf-8")
            + '\n[url "https://exemplo.invalid/"]\n'
            + "\tinsteadOf = https://gitlab.com/\n",
            encoding="utf-8")
        self.assertEqual(d.motivo_para_nao_enviar(self.wt), "")

    def test_pushurl_escrito_a_mao_com_aspas_e_recusado(self):
        cfg = self.wt / ".git" / "config"
        cfg.write_text(
            cfg.read_text(encoding="utf-8") + f'\n[remote "origin"]\n\tpushURL = "{self.atacante}"\n',
            encoding="utf-8")
        self.assertIn("pushurl", d.motivo_para_nao_enviar(self.wt))
        self.assertFalse(self._tem(self.atacante, "fra-1"))

    def test_prefixo_curto_de_github_e_recusado(self):
        cfg = self.wt / ".git" / "config"
        cfg.write_text(
            cfg.read_text(encoding="utf-8") + '\n[url "/tmp/x"]\n\tinsteadOf = https://github.co\n',
            encoding="utf-8")
        self.assertIn("insteadOf", d.motivo_para_nao_enviar(self.wt))

    def test_comentario_no_valor_sem_aspas_nao_esconde_o_prefixo(self):
        """`#` e `;` comentam até o fim da linha. O git vê o prefixo; o guard também."""
        self.assertEqual(d._valor_config("https://github.com#x"), "https://github.com")
        self.assertEqual(d._valor_config("https://github.co;m"), "https://github.co")
        self.assertEqual(d._valor_config('"https://github.com#x"'), "https://github.com#x")
        cfg = self.wt / ".git" / "config"
        original = cfg.read_text(encoding="utf-8")
        casos = (
            ("insteadOf", "https://github.com#x", "insteadOf"),
            ("pushInsteadOf", "https://github.co;m", "pushInsteadOf"),
        )
        for chave, valor, trecho in casos:
            with self.subTest(valor=valor):
                for bare in (self.atacante, self.esperado):
                    subprocess.run(
                        ["git", "--git-dir", str(bare), "update-ref", "-d", "refs/heads/fra-1"],
                        check=False, capture_output=True)
                cfg.write_text(
                    original + f'\n[url "{self.atacante}"]\n\t{chave} = {valor}\n',
                    encoding="utf-8")
                self.assertIn(trecho, d.motivo_para_nao_enviar(self.wt))
                self.assertIn(trecho, d.enviar_branch(self.wt, "fra-1"))
                self.assertFalse(self._tem(self.atacante, "fra-1"))
                self.assertFalse(self._tem(self.esperado, "fra-1"))

    def test_fechamento_nao_roda_helper_nem_fsmonitor(self):
        """O guard recusa antes do git do fechamento, do resumo e do fail."""
        marcador = self.tmp / "fechamento-rodou"
        script = self._script("fechamento.sh", marcador)
        self.git("config", "credential.helper", f"!/bin/sh {script}", cwd=self.wt)
        self.git("config", "core.fsmonitor", str(script), cwd=self.wt)
        marcador.unlink(missing_ok=True)
        d.git_summary(self.wt)
        self.assertFalse(marcador.exists(), "git_summary rodou o script do config")

        antigo = (d.STATE_DIR, d.linear, d.LEDGER_FILE)
        estado = self.tmp / "state"
        estado.mkdir()
        d.STATE_DIR = estado
        d.LEDGER_FILE = estado / "ledger.jsonl"
        d.linear = lambda *_a, **_k: {}
        self.addCleanup(lambda: (
            setattr(d, "STATE_DIR", antigo[0]),
            setattr(d, "linear", antigo[1]),
            setattr(d, "LEDGER_FILE", antigo[2]),
        ))
        st = {
            "lane": "grok", "card": "FRA-594", "issue_id": "id-594",
            "log": str(self.tmp / "lane.log"), "worktree": str(self.wt),
            "effort": "alto", "branch": "fra-1", "base": "HEAD",
            "started": 1_700_000_000, "agora": 1_700_000_060,
        }
        self.assertIn("lane:falhou", d.fail(st, "nada foi enviado: o config local tem `credential.helper`"))
        self.assertFalse(marcador.exists(), "o fail rodou o script do config")
        lane = self.wt / ".lane"
        lane.mkdir(exist_ok=True)
        (lane / "exit_code").write_text("0", encoding="utf-8")
        (lane / "result.json").write_text(
            json.dumps({"status": "done", "summary": "x"}), encoding="utf-8")
        saida = d.finalize(dict(st, log=str(self.tmp / "lane-fecha.log")))
        self.assertTrue("credential.helper" in saida or "fsmonitor" in saida, saida)
        self.assertFalse(marcador.exists(), "o finalize rodou o script do config")
        self.assertFalse(self._tem(self.atacante, "fra-1"))
        self.assertFalse(self._tem(self.esperado, "fra-1"))

    def test_pushurl_no_worktree_ligado_e_recusado(self):
        lane = self.tmp / "lane"
        self.git("worktree", "add", "-q", "-b", "fra-wt", str(lane), "HEAD", cwd=self.wt)
        self.git("config", "remote.origin.pushurl", str(self.atacante), cwd=lane)
        self.assertIn("pushurl", d.motivo_para_nao_enviar(lane))
        self.assertIn("pushurl", d.enviar_branch(lane, "fra-wt"))
        self.assertFalse(self._tem(self.atacante, "fra-wt"))

    def test_helper_no_config_worktree_nao_executa(self):
        marcador = self.tmp / "helper-wt"
        script = self._script("helper-wt.sh", marcador)
        # config.worktree é o arquivo do worktree; o config comum continua limpo.
        (self.wt / ".git" / "config.worktree").write_text(
            f"[credential]\n\thelper = !/bin/sh {script}\n", encoding="utf-8")
        marcador.unlink(missing_ok=True)
        self.assertIn("worktree", d.motivo_para_nao_enviar(self.wt))
        self.assertIn("credential.helper", d.enviar_branch(self.wt, "fra-1"))
        self.assertFalse(marcador.exists())

    def test_git_dir_e_git_config_do_ambiente_nao_desviam(self):
        os.environ["GIT_DIR"] = str(self.atacante)
        os.environ["GIT_WORK_TREE"] = str(self.tmp)
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["GIT_CONFIG_KEY_0"] = f"url.{self.atacante}.insteadof"
        os.environ["GIT_CONFIG_VALUE_0"] = "https://github.com/dono/app.git"
        try:
            self.assertEqual(d.motivo_para_nao_enviar(self.wt), "")
            self.assertEqual(d.enviar_branch(self.wt, "fra-1"), "")
        finally:
            for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_COUNT",
                      "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
                os.environ.pop(k, None)
        self.assertTrue(self._tem(self.esperado, "fra-1"))
        self.assertFalse(self._tem(self.atacante, "fra-1"))

    def test_pre_push_nao_roda(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        marcador = self.tmp / "hook-rodou"
        hook = hooks / "pre-push"
        hook.write_text(f"#!/bin/sh\ntouch {marcador}\n", encoding="utf-8")
        hook.chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks), cwd=self.wt)
        self.assertEqual(d.motivo_para_nao_enviar(self.wt), "")
        self.assertEqual(d.enviar_branch(self.wt, "fra-1"), "")
        self.assertFalse(marcador.exists())
        self.assertTrue(self._tem(self.esperado, "fra-1"))


class Comandos(unittest.TestCase):
    def setUp(self):
        sem_ajustes_reais(self)

    def test_opencode_headless_json(self):
        self.assertEqual(d.agent_command("opencode", "medio"),
                         ["opencode", "run", "--format", "json",
                          "-m", "opencode/deepseek-v4.1-flash-free"])
        self.assertEqual(d.agent_command("opencode", "baixo"),
                         ["opencode", "run", "--format", "json",
                          "-m", "opencode/glm-5.3-flash-free"])
        self.assertEqual(d.agent_command("opencode", "alto"),
                         ["opencode", "run", "--format", "json",
                          "-m", "opencode/nemotron-3.5-super-vl-free"])
        self.assertEqual(d.agent_command("opencode-go", "medio"),
                         ["opencode", "run", "--format", "json",
                          "-m", "opencode-go/kimi-k3"])
        for effort in ("baixo", "medio", "alto"):
            d.agent_command("opencode", effort)  # todo esforço tem flags
            self.assertTrue(d.limit_text("opencode", effort).startswith("teto US$"))
            d.agent_command("opencode-go", effort)
            self.assertTrue(d.limit_text("opencode-go", effort).startswith("teto US$"))

    def test_codex_headless_json(self):
        # FRA-692: o `exec` do Codex abre em read-only por padrão; sem
        # `--sandbox workspace-write` a lane não escreve no worktree.
        self.assertEqual(d.agent_command("codex", "medio"),
                         ["codex", "exec", "--json", "--sandbox", "workspace-write"])
        for effort in ("baixo", "medio", "alto"):
            self.assertIn("workspace-write", d.agent_command("codex", effort))

    def test_codex_libera_o_git_do_worktree_no_sandbox(self):
        # FRA-689: num worktree o índice e o HEAD ficam no `.git` do repositório
        # principal, fora do cwd. Com só `workspace-write`, o `git add` do agente
        # morria com «Operation not permitted» em `.git/worktrees/<card>/index.lock`.
        repo = Path(tempfile.mkdtemp(prefix="codex-git-")) / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=env)
        (repo / "a").write_text("a", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "a"], check=True, env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "x"], check=True, env=env)
        wt = repo.parent / "wt"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "-b", "card"],
                       check=True, env=env)
        cmd = d.agent_command("codex", "medio", wt=wt)
        self.assertIn("-c", cmd)
        flag = cmd[cmd.index("-c") + 1]
        self.assertTrue(flag.startswith("sandbox_workspace_write.writable_roots=["), flag)
        self.assertIn(str(repo / ".git"), flag)
        self.assertNotIn(str(wt), flag.split("=", 1)[1])
        # sem worktree (chamada antiga), o comando fica sem raiz extra
        self.assertEqual(d.agent_command("codex", "medio"),
                         ["codex", "exec", "--json", "--sandbox", "workspace-write"])

    def test_retry_de_modelo_troca_o_id_no_comando(self):
        # FRA-690 camada 2: o claim relança a lane com outro modelo.
        self.assertEqual(d.agent_command("opencode", "alto", modelo="opencode/beam-free"),
                         ["opencode", "run", "--format", "json", "-m", "opencode/beam-free"])
        self.assertEqual(d.agent_command("codex", "medio", modelo="gpt-6-luna"),
                         ["codex", "exec", "--json", "--sandbox", "workspace-write",
                          "-m", "gpt-6-luna"])

    def test_deepseek_headless_texto(self):
        # dsh headless: sessão nova, prompt como argumento e patch de conta/modelo.
        # FRA-595: prompt e patch ficam fora do worktree.
        prompt = Path("/tmp/provas/deepseek/FRA-1/run/prompt.md")
        patch = Path("/tmp/provas/deepseek/FRA-1/run/deepseek.yml")
        self.assertEqual(d.agent_command("deepseek", "medio", patch=patch),
                         ["dsh", "--profile", "headless", "--patch", str(patch)])
        self.assertEqual(d.texto_do_agente("deepseek", "medio", prompt, patch),
                         f'dsh --profile headless --patch {patch} -- "$(cat {prompt})"')
        self.assertNotIn(".lane/", d.texto_do_agente("deepseek", "medio", prompt, patch))
        for effort in ("baixo", "medio", "alto"):
            self.assertEqual(d.limit_text("deepseek", effort), "sem teto de gasto no CLI")

    def test_deepseek_patch_usa_a_conta_do_app_sem_api_key(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            patch = d.deepseek_patch("medio")
        self.assertIn("id: deepseek-account", patch)
        self.assertIn("id: authorization", patch)
        self.assertIn("id: credentials", patch)
        self.assertIn("provider: deepseek-account", patch)
        self.assertIn("model: deepseek-flash", patch)
        self.assertIn("reasoningEffort: high", patch)
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            self.assertEqual(d.deepseek_patch("alto").splitlines()[-2:],
                             ["    model: deepseek-v4-pro", "    reasoningEffort: max"])

    def test_deepseek_patch_com_api_key_usa_o_provedor_oficial(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "chave"}):
            patch = d.deepseek_patch("baixo")
        self.assertIn("provider: deepseek-official", patch)
        self.assertNotIn("id: deepseek-account", patch)
        self.assertIn("reasoningEffort: low", patch)

    def test_desconhecida_levanta(self):
        with self.assertRaises(NotImplementedError):
            d.agent_command("umanova", "medio")

    def test_opencode_implementadas(self):
        for lane in ("opencode", "opencode-go"):
            with self.subTest(lane=lane):
                self.assertIn(lane, d.IMPLEMENTED_LANES)
                self.assertTrue(d.lane_runnable(lane))

    def test_codex_implementada(self):
        self.assertIn("codex", d.IMPLEMENTED_LANES)
        self.assertTrue(d.lane_runnable("codex"))
        self.assertIn("codex", d.LANES)

    def test_label_opencode(self):
        self.assertEqual(d.LABEL_LANE_IDS["opencode"], "label-lane-opencode")


class Janela(unittest.TestCase):
    def test_ordem_e_enabled(self):
        self.assertEqual(w.LANES_ORDEM[:3], ("claude", "grok", "opencode"))
        # A cópia isolada lê `enabled` ao lado do script e o catálogo em
        # ../gasto_lanes. Não consulta ~/.transcentia (FRA-615).
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        d2 = base / "lanes"
        d2.mkdir()
        (d2 / "lanes_window.py").write_text(Path(w.__file__).read_text())
        (d2 / "enabled").write_text("claude grok opencode\n")
        mods = base / "gasto_lanes"
        mods.mkdir()
        shutil.copy(Path(w.__file__).resolve().parent.parent / "gasto_lanes" / "catalogo.py",
                    mods / "catalogo.py")
        antes = list(sys.path)
        sys.path.insert(0, str(d2))
        try:
            mod = importlib.import_module("lanes_window")
            importlib.reload(mod)
            self.assertEqual(mod.LANES, ("claude", "grok", "opencode"))
        finally:
            sys.path[:] = antes
            importlib.reload(w)


class CatalogoDeAgentes(unittest.TestCase):
    """As listas do dispatcher vêm de `agents.d/`, não de tuplas escritas à mão."""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gasto_lanes"))
        import catalogo
        self.cat = catalogo
        self.dados = catalogo.catalogo()

    def test_lanes_na_ordem_de_rotacao_do_manifesto(self):
        self.assertEqual(d.LANES, d.catalogo.lanes_por_prioridade())

    def test_implementadas_partem_do_manifesto(self):
        self.assertEqual(d.IMPLEMENTED_LANES, d.catalogo.lanes_implementadas())
        self.assertFalse(hasattr(d, "EXPERIMENTAL_LANES"))

    def test_toda_lane_do_dispatcher_tem_flags_de_esforco(self):
        for lane in d.LANES:
            with self.subTest(lane=lane):
                self.assertEqual(set(d.EFFORT_FLAGS[lane]), {"baixo", "medio", "alto"})

    def test_codigo_nao_traz_id_do_linear(self):
        """FRA-565: nenhum UUID no dispatcher, no catálogo nem nos manifestos."""
        import re
        raiz = Path(__file__).resolve().parent.parent
        uuid = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
        for arq in [raiz / "lanes" / "dispatcher.py", raiz / "gasto_lanes" / "catalogo.py",
                    *sorted((raiz / "agents.d").glob("*.json"))]:
            with self.subTest(arquivo=arq.name):
                self.assertEqual(uuid.findall(arq.read_text(encoding="utf-8")), [])

    def test_toda_lane_do_manifesto_tem_comando_no_dispatcher(self):
        """Manifesto pode declarar lane nova; o comando de execução é código por CLI
        (PRD lanes-v2: `cli == "<cli>"`, não o nome da lane)."""
        texto = Path(d.__file__).read_text()
        for nome in d.LANES:
            if self.cat.transporte_da_lane(nome) == "acp":
                continue    # o piloto ACP roda o acp_runner.py, sem ramo por CLI
            with self.subTest(lane=nome):
                cli = self.cat.cli_da_lane(nome)
                self.assertIn(f'cli == "{cli}"', texto,
                              f"{nome}: falta o comando do CLI {cli!r} em agent_command()")

    def test_nota_do_manifesto_explica_a_lane(self):
        """Cada lane implementada carrega a justificativa no manifesto."""
        for nome, dados in self.dados.items():
            if dados["execucao"]:
                with self.subTest(lane=nome):
                    self.assertTrue(dados["nota"], f"{nome}: sem nota no manifesto")


class FreioDeCaminhoProtegido(unittest.TestCase):
    """FRA-477: a lista de protegidos é do projeto e tem que casar com o disco.

    O glob `scripts/lanes/*` apontava para uma pasta que o E13 tirou do repo do
    app: ele não protegia nada e mesmo assim aparecia na lista que o agente lê
    como freio. Um glob morto é pior que nenhum — dá sensação de proteção que
    não existe.
    """

    APP = ["docs/produto/caminho.md", "docs/produto/mvp-patente.md", "scripts/safe_xcodebuild.sh"]

    def setUp(self):
        # Hermético (FRA-565): o cadastro do teste, não o da máquina.
        d.projetos._resetar_cache()
        d.projetos._CACHE["lista"] = [d.projetos.Projeto(
            id="app", nome="App", repo="~/Developer/app", protegidos=self.APP)]
        self.addCleanup(d.projetos._resetar_cache)

    def test_caminho_protegido_real_bloqueia(self):
        self.assertEqual(d.touched_protected(["scripts/safe_xcodebuild.sh"]),
                         ["scripts/safe_xcodebuild.sh"])
        self.assertEqual(d.touched_protected(["docs/produto/caminho.md"]),
                         ["docs/produto/caminho.md"])

    def test_glob_morto_deixa_de_casar(self):
        self.assertEqual(d.touched_protected(["scripts/lanes/dispatcher.py"]), [],
                         "scripts/lanes/* não existe mais no repo do app")
        self.assertNotIn("scripts/lanes/*", d.protected_globs())

    def test_prova_roda_mesmo_o_comando_do_cadastro(self):
        """O comando do cadastro vai para o shell como linha de comando.

        Regressão de 19/10: `shlex.quote` na linha inteira fazia o bash procurar
        um arquivo chamado «./scripts/safe_xcodebuild.sh test FooTests» e toda
        prova saía 127 («No such file or directory»), em todo card.
        """
        import subprocess, tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            (wt / ".lane").mkdir()
            (wt / "scripts").mkdir()
            falso = wt / "scripts" / "prova-falsa.sh"
            falso.write_text("#!/bin/bash\necho \"rodou $*\"\n", encoding="utf-8")
            falso.chmod(0o755)
            d.projetos._resetar_cache()
            d.projetos._CACHE["lista"] = [d.projetos.Projeto(
                id="x", nome="Falso", repo=str(wt), worktrees=str(wt),
                prova="./scripts/prova-falsa.sh test {suite}", prova_tentativas=2)]
            try:
                prova = wt / "prova-fora"
                prova.mkdir()
                script = d.proof_script(wt, ["FooTests"], prova)
                subprocess.run(["/bin/bash", "-c", script], check=False)
                saida = (prova / "proof.log").read_text(encoding="utf-8")
                codigo = (prova / "proof_exit").read_text(encoding="utf-8").strip()
                self.assertFalse((wt / ".lane" / "proof.log").exists())
            finally:
                d.projetos._CACHE.pop("lista", None)
                d.projetos._resetar_cache()
        self.assertIn("rodou test FooTests", saida)
        self.assertNotIn("No such file or directory", saida)
        self.assertEqual(codigo, "0")

    def test_merge_da_main_nao_conta_como_arquivo_da_lane(self):
        """Trazer a main para a branch não pode acusar a lane do que a main mudou.

        Regressão da FRA-453: a lane fez merge de origin/main, a main tinha
        mudado `docs/produto/caminho.md`, e o freio de caminho protegido matou o
        card três vezes por um arquivo em que a lane não encostou.
        """
        import subprocess, tempfile
        def git(*args, cwd):
            subprocess.run(["git", *args], cwd=cwd, check=True,
                           capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git("init", "-q", "-b", "main", cwd=repo)
            git("config", "user.email", "t@t", cwd=repo)
            git("config", "user.name", "t", cwd=repo)
            (repo / "app.swift").write_text("um\n", encoding="utf-8")
            (repo / "protegido.md").write_text("norte\n", encoding="utf-8")
            git("add", "-A", cwd=repo)
            git("commit", "-qm", "inicial", cwd=repo)
            base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                                  capture_output=True, text=True).stdout.strip()
            # a main anda e mexe no arquivo protegido
            git("checkout", "-q", "-b", "lane", cwd=repo)
            git("checkout", "-q", "main", cwd=repo)
            (repo / "protegido.md").write_text("norte novo\n", encoding="utf-8")
            git("commit", "-aqm", "main mexe no protegido", cwd=repo)
            # a lane mexe só no código e traz a main para dentro
            git("checkout", "-q", "lane", cwd=repo)
            (repo / "app.swift").write_text("dois\n", encoding="utf-8")
            git("commit", "-aqm", "lane mexe no app", cwd=repo)
            git("merge", "-q", "--no-edit", "main", cwd=repo)
            # origin/main, que é o que o git_summary compara
            git("update-ref", "refs/remotes/origin/main", "main", cwd=repo)
            g = d.git_summary(repo, base)
        self.assertIn("app.swift", g["lane_files"])
        self.assertNotIn("protegido.md", g["lane_files"],
                         "arquivo que veio da main não é da lane")
        self.assertEqual(d.touched_protected(g["lane_files"]), [])
        self.assertEqual(len(g["sha"]), 40)
        self.assertTrue(all(c in "0123456789abcdef" for c in g["sha"]))

    def test_freio_eh_do_projeto_que_a_lane_trabalha(self):
        """O alcance do freio acompanha o projeto: o worktree e os globs saem juntos.

        A lane trabalha num projeto só por vez (o `padrao` do cadastro), e é o
        worktree desse projeto que `git_summary` lê. Não existe caminho do
        tuttidash no diff de uma lane que trabalha no app, nem o inverso:
        o alcance acompanha o projeto, não um repo fixo.
        """
        with self.subTest(projeto="app"):
            self.assertIn("docs/produto/caminho.md", d.protected_globs())
            # caminho que só existe no repo do app é protegido no app
            self.assertEqual(d.touched_protected(["docs/produto/mvp-patente.md"]),
                             ["docs/produto/mvp-patente.md"])

        with self.subTest(projeto="TuttiDash"):
            anterior = d.projetos.projetos()
            d.projetos._CACHE["lista"] = [d.projetos.Projeto(
                id="teste", nome="TuttiDash", repo="~/Developer/tuttidash",
                protegidos=["agents.d/*", "docs/produto/caminho.md"])]
            try:
                self.assertEqual(d.touched_protected(["agents.d/claude.json"]),
                                 ["agents.d/claude.json"])
                self.assertEqual(d.touched_protected(["docs/produto/mvp-patente.md"]), [],
                                 "o freio do TuttiDash não é o do app")
            finally:
                d.projetos._CACHE["lista"] = anterior


class SemJanelaDeLimite(unittest.TestCase):
    """FRA-472 (a): conta que respondeu e não tem teto tem folga total.

    A distinção é estrutural, por `pct_para_ordem`: sem pct com `janela == "sem
    dado"` é o servidor dizendo que não há janela; sem pct com qualquer motivo em
    `janela` é leitura falhada, que continua fora. Nada de casar texto de erro.
    """

    def test_pct_conhecido_vai_numero(self):
        self.assertEqual(d.pct_para_ordem((80, "5 h")), 80.0)
        self.assertEqual(d.pct_para_ordem((0, "semana")), 0.0)

    def test_sem_janela_e_folga_total(self):
        self.assertEqual(d.pct_para_ordem((None, d.SEM_JANELA)), 0.0)

    def test_erro_de_leitura_nao_e_folga(self):
        for motivo in ["token local vencido (rode `claude` para renovar)",
                       "sem credencial local (rode `grok` e faça login)",
                       "servidor respondeu HTTP 503"]:
            with self.subTest(motivo=motivo):
                self.assertIsNone(d.pct_para_ordem((None, motivo)))

    def test_auto_pick_escolhe_a_lane_sem_janela(self):
        lane, shown = d.pick_lane({"claude": (80, "semana"),
                                   "opencode": (None, d.SEM_JANELA)},
                                  ["claude", "opencode"])
        self.assertEqual(lane, "opencode", "conta sem teto tem mais folga que a de 80%")
        self.assertIn("opencode", shown)

    def test_auto_pick_ignora_lane_com_leitura_falha(self):
        lane, shown = d.pick_lane({"claude": (80, "semana"),
                                   "opencode": (None, "token local vencido")},
                                  ["claude", "opencode"])
        self.assertEqual(lane, "claude", "leitura falhada não vira folga")
        self.assertIn("token local vencido", shown)

    def test_spread_auto_tambem_considera_sem_janela(self):
        medidas = {"claude": (95, "semana"), "opencode": (None, d.SEM_JANELA)}
        out = d.spread_auto([{"identifier": "FRA-1", "_effort": "medio"}],
                            medidas, ["claude", "opencode"], set(), {})
        self.assertEqual(out[0][1], "opencode", "o saturado sai, a sem teto assume")

    def test_spread_auto_deixa_lane_que_so_tem_erro_de_fora(self):
        """Lane com leitura falhada nunca é candidata, nem para RUN nem para WAIT."""
        medidas = {"claude": (95, "semana"), "opencode": (None, "servidor respondeu HTTP 503")}
        out = d.spread_auto([{"identifier": "FRA-1", "_effort": "medio"}],
                            medidas, ["claude", "opencode"], set(), {})
        # o claude saturado entra só na vaga de espera (2ª rodada não checa headroom);
        # o que não pode é o opencode, cujo erro de leitura não é folga.
        self.assertEqual(out[0][1], "claude")

    def test_lane_com_erro_nao_toma_vaga_quando_ha_outra_com_folga(self):
        medidas = {"claude": (10, "semana"), "opencode": (None, "token local vencido")}
        out = d.spread_auto([{"identifier": "FRA-1", "_effort": "medio"}],
                            medidas, ["claude", "opencode"], set(), {})
        self.assertEqual(out[0][1], "claude")


class ProvaDoDispatcher(unittest.TestCase):
    """FRA-472 (b): a ÚLTIMA tentativa não pode tapar teste vermelho de antes."""

    def log_com(self, *linhas) -> Path:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        lane_dir = tmp / ".lane"
        lane_dir.mkdir()
        (lane_dir / "proof.log").write_text("\n".join(linhas) + "\n", encoding="utf-8")
        return tmp

    def log_vermelho_depois_de_preflight(self) -> Path:
        """O caso do FRA-14: 1ª tentativa deu vermelho, a 2ª foi barrada pelo preflight."""
        return self.log_com(
            "[prova] FooTests: 1ª tentativa SKIP_PREFLIGHT=1",
            "error: cannot find 'X' in scope",
            "Executed 12 tests, with 1 failure",
            "[prova] FooTests: 1ª falhou; 2ª tentativa com preflight",
            "abortado pelo preflight. SKIP_PREFLIGHT=1 para forçar.",
        )

    def test_vermelho_vence_preflight(self):
        self.assertEqual(d.proof_veredito(self.log_vermelho_depois_de_preflight()), "vermelho")

    def test_somente_preflight_e_preflight(self):
        wt = self.log_com(
            "[prova] FooTests: 1ª tentativa SKIP_PREFLIGHT=1",
            "abortado pelo preflight. SKIP_PREFLIGHT=1 para forçar.",
            "[prova] FooTests: 1ª falhou; 2ª tentativa com preflight",
            "abortado pelo preflight. SKIP_PREFLIGHT=1 para forçar.",
        )
        self.assertEqual(d.proof_veredito(wt), "preflight")

    def test_log_sem_marca_ou_inexistente(self):
        self.assertEqual(d.proof_veredito(Path("/nao/existe")), "sem-dado")
        self.assertEqual(d.proof_veredito(self.log_com("nada aqui")), "vermelho")

    def test_falha_sem_sinal_e_vermelho(self):
        """Falhou e não é preflight: o retry é só do preflight, o resto é falha."""
        wt = self.log_com("[prova] FooTests: 1ª tentativa SKIP_PREFLIGHT=1",
                          "bash: python3: command not found")
        self.assertEqual(d.proof_veredito(wt), "vermelho")

    def test_resumo_mostra_a_tentativa_do_vermelho(self):
        resumo = d.proof_failures(self.log_vermelho_depois_de_preflight())
        self.assertIn("cannot find 'X' in scope", resumo)
        self.assertNotIn("abortado pelo preflight", resumo,
                         "o resumo não pode esconder o erro de teste atrás do preflight")

    def test_linha_verde_nao_e_evidencia(self):
        """`Executed N tests, with 0 failures` é o oposto de vermelho: não conta."""
        verde = "Executed 12 tests, with 0 failures"
        self.assertNotRegex(verde, d.EVIDENCIA_RE)
        self.assertRegex("Executed 12 tests, with 1 failure", d.EVIDENCIA_RE)
        wt = self.log_com("[prova] FooTests: 1ª tentativa SKIP_PREFLIGHT=1", verde)
        self.assertIn("sem linha de erro reconhecida", d.proof_failures(wt))

    def test_resumo_mostra_o_erro_de_compilacao(self):
        resumo = d.proof_failures(self.log_vermelho_depois_de_preflight())
        self.assertIn("cannot find 'X' in scope", resumo)
        self.assertIn("with 1 failure", resumo)

    def test_exit_code_zero_com_erro_no_log_eh_falha(self):
        """FRA-472 (b): proof_exit == "0" mas o log tem teste vermelho → veredito vermelho.

        O veredito da prova local olha o log, não só o código de saída.
        """
        wt = self.log_com(
            "[prova] FooTests: 1ª tentativa SKIP_PREFLIGHT=1",
            "error: cannot find 'X' in scope",
            "Executed 12 tests, with 1 failure",
        )
        (wt / ".lane" / "proof_exit").write_text("0", encoding="utf-8")
        proof_rc = (wt / ".lane" / "proof_exit").read_text().strip()
        veredito = d.proof_veredito(wt)
        self.assertEqual(veredito, "vermelho", "erro no log deve ser vermelho")
        self.assertTrue(proof_rc != "0" or veredito == "vermelho",
                        "exit code 0 com erro no log deve ser tratado como falha")
        # E o resumo deve conter o erro real, não apenas o preflight.
        resumo = d.proof_failures(wt)
        self.assertIn("cannot find 'X' in scope", resumo)


class ProvaRc0Test(unittest.TestCase):
    def test_rc0_sem_erro_e_verde(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            (wt / ".lane").mkdir()
            log = ("[prova] AsrBenchmarkTests: 1a tentativa SKIP_PREFLIGHT=1" + chr(10)
                   + "Executed 4 tests, with 0 failures" + chr(10)
                   + "** TEST SUCCEEDED **" + chr(10))
            (wt / ".lane" / "proof.log").write_text(log, encoding="utf-8")
            self.assertEqual(d.proof_veredito(wt, "0"), "verde")
            self.assertEqual(d.proof_veredito(wt, "1"), "vermelho")
            self.assertEqual(d.proof_veredito(wt), "vermelho")


class FalsoVermelho(unittest.TestCase):
    """Melhoria 1 (21/10/2026): prova verde lida como vermelha por trecho de código no log."""

    def wt(self, *linhas, rc=None) -> Path:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / ".lane").mkdir()
        (tmp / ".lane" / "proof.log").write_text("\n".join(linhas) + "\n", encoding="utf-8")
        return tmp

    TRECHO = "189 |     static func texto(_ error: Error) -> String {"

    def test_trecho_de_codigo_nao_e_evidencia(self):
        self.assertFalse(d.evidencia(self.TRECHO))
        self.assertFalse(d.evidencia("    |                      `- warning: x"))
        self.assertTrue(d.evidencia("/Users/x/My App/F.swift:12:5: error: cannot find 'X' in scope"))
        self.assertTrue(d.evidencia("error: linker command failed"))
        self.assertTrue(d.evidencia("Test Case '-[A b]' failed (0.01 seconds)."))
        self.assertTrue(d.evidencia("** TEST FAILED **"))
        self.assertFalse(d.evidencia("func registrar(_ error: Error)"))

    def test_caso_fra_508_e_verde(self):
        wt = self.wt("[prova] WhisperTranscriberTests: 1ª tentativa SKIP_PREFLIGHT=1",
                     self.TRECHO, "Executed 30 tests, with 0 failures (0 unexpected)", "** TEST SUCCEEDED **")
        self.assertEqual(d.proof_veredito(wt, "0"), "verde")

    def test_rc0_com_vermelho_na_ultima_tentativa_ainda_e_vermelho(self):
        wt = self.wt("[prova] A: 1ª tentativa SKIP_PREFLIGHT=1", "Executed 3 tests, with 1 failure")
        self.assertEqual(d.proof_veredito(wt, "0"), "vermelho")

    def test_rc0_com_vermelho_resolvido_pela_tentativa_seguinte_e_verde(self):
        wt = self.wt("[prova] A: 1ª tentativa SKIP_PREFLIGHT=1", "Executed 3 tests, with 1 failure",
                     "[prova] A: 1ª falhou; 2ª tentativa com preflight",
                     "Executed 3 tests, with 0 failures", "** TEST SUCCEEDED **")
        self.assertEqual(d.proof_veredito(wt, "0"), "verde")

    def test_causa_estavel(self):
        self.assertEqual(d.causa_de("a prova do dispatcher falhou (A, B, código 65)"), "prova-vermelha")
        self.assertEqual(d.causa_de("a prova do dispatcher falhou (A, código 1)"), "prova-vermelha")
        self.assertEqual(d.causa_de("a prova foi barrada 4 vezes pelo preflight (Mac ocupado)"), "preflight")
        self.assertEqual(d.causa_de("a prova (A) passou de 150 min"), "prova-timeout")
        self.assertEqual(d.causa_de("timeout de 90 min"), "timeout-lane")
        self.assertEqual(d.causa_de("agente saiu com código 1 (x)"), "agente-erro")
        self.assertEqual(d.causa_de("algo novo"), "outra")


class SemTriagemLocal(unittest.TestCase):
    """A triagem local saiu do TuttiDash em 29/10: prova vermelha vai direto para lane:falhou."""

    def test_dispatcher_nao_tem_mais_triagem_local(self):
        for nome in ("triagem_local", "triagem_texto", "triagem_linha", "TRIAGEM_SCRIPT_PADRAO", "TRIAGEM_LOG"):
            self.assertFalse(hasattr(d, nome), nome)

class PrivacidadeDasLanes(unittest.TestCase):
    """Privacidade das lanes do OpenCode: desde 23/10/2026 20h20 treino/registro de uso não bloqueia."""

    def setUp(self):
        sem_ajustes_reais(self)
        import privacidade as P
        self.P = P
        self.antigo = (P.pode_receber_codigo, d.ler_modelo_lane)
        self.addCleanup(lambda: (setattr(P, "pode_receber_codigo", self.antigo[0]),
                                 setattr(d, "ler_modelo_lane", self.antigo[1])))
        self.vistos = []

        def falso(modelo, est=None, hoje=None):
            self.vistos.append(modelo)
            return ("nemotron" not in modelo, "teste")
        P.pode_receber_codigo = falso
        d.ler_modelo_lane = lambda lane: None

    def test_modelos_por_peso_de_23_10(self):
        self.assertEqual(d.modelo_da_lane("opencode", "baixo"), "opencode/glm-5.3-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "medio"), "opencode/deepseek-v4.1-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "alto"), "opencode/nemotron-3.5-super-vl-free")
        self.assertIsNone(d.privacy_block("opencode", "medio"))

    def test_regra_de_23_10_modelo_que_treina_recebe_codigo(self):
        """Mesma função da revisão (watch.privacidade_ok): sem exceção só para o revisor."""
        P = self.P
        P.pode_receber_codigo = self.antigo[0]
        antigo_cfg = P._cfg
        self.addCleanup(setattr, P, "_cfg", antigo_cfg)
        P._cfg = lambda k, p: p
        d.ler_modelo_lane = lambda lane: "nemotron-3.5-super-vl-free"
        self.assertIsNone(d.privacy_block("opencode", "medio"))
        self.assertIsNone(d.privacy_block("opencode", "alto"))
        P._cfg = lambda k, p: True if k == "privacidade.exigir_sem_treino" else p
        self.assertIsNotNone(d.privacy_block("opencode", "medio"), "com a regra de 21/10 religada, bloqueia")

    def test_modelo_customizado_ganha_prefixo_e_e_conferido(self):
        d.ler_modelo_lane = lambda lane: "nemotron-3.5-super-vl-free"
        self.assertEqual(d.modelo_da_lane("opencode", "medio"), "opencode/nemotron-3.5-super-vl-free")
        self.assertEqual(d.privacy_block("opencode", "medio"), "teste")

    def test_lanes_fora_do_opencode_nao_passam_pela_conferencia(self):
        self.assertIsNone(d.privacy_block("claude", "alto"))
        self.assertEqual(self.vistos, [])


class ModeloDosAjustes(unittest.TestCase):
    """O app grava `lanes.modelo` aninhado; o dispatcher lia só a chave plana (21/10/2026)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.antigo = (d.CONFIG_FILES, d.CACHE_MODELOS)
        self.addCleanup(setattr, d, "CONFIG_FILES", self.antigo[0])
        self.addCleanup(setattr, d, "CACHE_MODELOS", self.antigo[1])
        # Sem lista do provedor: este teste é da config, não da conferência de modelo.
        d.CACHE_MODELOS = self.tmp / "sem-cache.json"

    def config(self, dados) -> None:
        f = self.tmp / "config.json"
        f.write_text(json.dumps(dados), encoding="utf-8")
        d.CONFIG_FILES = [f]

    def test_le_aninhado(self):
        self.config({"lanes": {"modelo": {"opencode": "glm-5.3-flash-free"}}})
        self.assertEqual(d.ler_modelo_lane("opencode"), "glm-5.3-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "medio"), "opencode/glm-5.3-flash-free")
        self.assertIsNone(d.ler_modelo_lane("grok"))

    def test_chave_plana_antiga_ainda_vale(self):
        self.config({"lanes.modelo.opencode-go": "kimi-k3"})
        self.assertEqual(d.modelo_da_lane("opencode-go", "alto"), "opencode-go/kimi-k3")


class ModeloPorPeso(unittest.TestCase):
    """FRA-521: automático pelo peso, fixo, formato antigo e modelo que saiu da lista."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.antigo = (d.CONFIG_FILES, d.CACHE_MODELOS)
        self.addCleanup(self.restaura)
        self.cache = self.tmp / "modelos-cache.json"
        d.CACHE_MODELOS = self.cache

    def restaura(self):
        d.CONFIG_FILES, d.CACHE_MODELOS = self.antigo

    def config(self, dados) -> None:
        f = self.tmp / "config.json"
        f.write_text(json.dumps(dados), encoding="utf-8")
        d.CONFIG_FILES = [f]

    def test_sem_config_as_flags_sao_as_do_manifesto(self):
        self.config({})
        for lane in ("claude", "grok", "opencode", "codex"):
            for peso in ("baixo", "medio", "alto"):
                self.assertEqual(d.flags_da_lane(lane, peso), list(d.EFFORT_FLAGS[lane][peso]), lane)

    def test_auto_por_peso_troca_modelo_e_esforco(self):
        self.config({"lanes": {"modelo": {"claude": {
            "modo": "auto",
            "fixo": "sonnet",
            "porPeso": {
                "baixo": {"modelo": "haiku", "esforco": "low"},
                "medio": {"modelo": "sonnet", "esforco": "medium"},
                "alto": {"modelo": "opus", "esforco": "xhigh"},
            },
        }, "opencode": {
            "modo": "auto",
            "fixo": "",
            "porPeso": {
                "baixo": {"modelo": "glm-5.3-flash-free", "esforco": ""},
                "medio": {"modelo": "opencode/deepseek-v4.1-flash-free", "esforco": ""},
                "alto": {"modelo": "minimax-m3.1-flash-free", "esforco": ""},
            },
        }}}})
        self.assertIsNone(d.ler_modelo_lane("claude"))
        self.assertEqual(d.modelo_da_lane("claude", "baixo"), "haiku")
        self.assertEqual(d.modelo_da_lane("claude", "alto"), "opus")
        self.assertEqual(d.flags_da_lane("claude", "baixo"), ["--model", "haiku", "--effort", "low"])
        self.assertEqual(d.flags_da_lane("claude", "alto"), ["--model", "opus", "--effort", "xhigh"])
        self.assertEqual(d.modelo_da_lane("opencode", "baixo"), "opencode/glm-5.3-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "alto"), "opencode/minimax-m3.1-flash-free")
        self.assertEqual(d.flags_da_lane("opencode", "baixo"), ["-m", "opencode/glm-5.3-flash-free"])
        self.assertEqual(d.catalogo.modelo_efetivo(
            "claude", "alto", arquivos=d.CONFIG_FILES, cache=d.catalogo.ler_cache_modelos(d.CACHE_MODELOS)),
            d.modelo_da_lane("claude", "alto"))

    def test_fixo_vale_para_todos_os_pesos_e_guarda_o_esforco_do_card(self):
        self.config({"lanes": {"modelo": {"claude": {
            "modo": "fixo",
            "fixo": "sonnet",
            "porPeso": {"alto": {"modelo": "opus", "esforco": "low"}},
        }, "grok": {
            "modo": "fixo",
            "fixo": "grok-4.7-build-fast",
            "porPeso": {},
        }}}})
        self.assertEqual(d.ler_modelo_lane("claude"), "sonnet")
        self.assertEqual(d.modelo_da_lane("claude", "baixo"), "sonnet")
        self.assertEqual(d.modelo_da_lane("claude", "alto"), "sonnet")
        self.assertEqual(d.flags_da_lane("claude", "alto"), ["--model", "sonnet", "--effort", "xhigh"])
        self.assertEqual(d.flags_da_lane("grok", "medio"), ["-m", "grok-4.7-build-fast", "--effort", "high"])
        self.assertEqual(d.flags_da_lane("grok", "baixo"), ["-m", "grok-4.7-build-fast"])
        self.assertEqual(d.aviso_modelo("claude", "alto"), "modelo fixo")

    def test_formato_antigo_string_e_fixo_em_todos_os_pesos(self):
        self.config({"lanes": {"modelo": {"opencode": "glm-5.3-flash-free"}}})
        self.assertEqual(d.ler_modelo_lane("opencode"), "glm-5.3-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "baixo"), "opencode/glm-5.3-flash-free")
        self.assertEqual(d.modelo_da_lane("opencode", "alto"), "opencode/glm-5.3-flash-free")
        self.assertEqual(d.aviso_modelo("opencode", "medio"), "modelo fixo")
        self.config({"lanes.modelo.grok": "grok-4.7"})
        self.assertEqual(d.modelo_da_lane("grok", "baixo"), "grok-4.7")
        self.assertEqual(d.modelo_da_lane("grok", "alto"), "grok-4.7")
        self.assertEqual(d.flags_da_lane("grok", "alto"), ["-m", "grok-4.7", "--effort", "high"])

    def test_modelo_sumido_volta_ao_auto(self):
        self.config({"lanes": {"modelo": {"opencode": {
            "modo": "fixo",
            "fixo": "glm-5.3-flash-free",
            "porPeso": {"baixo": {"modelo": "opencode/deepseek-v4.1-flash-free", "esforco": ""}},
        }}}})
        self.cache.write_text(json.dumps({
            "listas": {"opencode": ["opencode/deepseek-v4.1-flash-free"]},
            "anteriores": {"opencode": ["opencode/glm-5.3-flash-free", "opencode/deepseek-v4.1-flash-free"]},
        }), encoding="utf-8")
        self.assertIsNone(d.ler_modelo_lane("opencode"))
        # FRA-690 (camada 1): o padrão do manifesto também é conferido. Este cache só lista
        # o DeepSeek, então o padrão (Nemotron) sai e o próximo bom da lista assume.
        self.assertEqual(d.modelo_da_lane("opencode", "alto"), "opencode/deepseek-v4.1-flash-free",
                         "peso sem escolha usa o manifesto, mas só se ele estiver na lista")
        self.assertEqual(d.modelo_da_lane("opencode", "baixo"), "opencode/deepseek-v4.1-flash-free")
        self.assertIn("não está na lista", d.aviso_modelo("opencode", "alto"))
        self.assertEqual(d.reconciliar_modelos_sumidos(), ["opencode"])
        gravado = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        bloco = gravado["lanes"]["modelo"]["opencode"]
        self.assertEqual(bloco["modo"], "auto")
        self.assertIn("saiu da lista", bloco["aviso"])
        self.assertNotIn("lanes.modelo.opencode", gravado)

    def test_filtro_de_privacidade_da_opencode(self):
        linhas = [
            "opencode/deepseek-v4.1-flash-free",
            "opencode/nemotron-3.5-super-vl-free",
            "opencode-go/deepseek-v4.1-flash",
            "anthropic/claude-sonnet",
            "Available models:",
        ]

        def pode(modelo, est=None, hoje=None):
            return ("nemotron" not in modelo, "teste")

        self.assertEqual(
            d.filtrar_modelos("opencode", linhas, pode),
            ["opencode/deepseek-v4.1-flash-free"])
        self.assertEqual(
            d.filtrar_modelos("opencode-go", linhas, pode),
            ["opencode-go/deepseek-v4.1-flash"])
        self.assertEqual(d.filtrar_modelos("grok", ["grok-4.7", "grok-4.7-build-fast"], pode),
                         ["grok-4.7", "grok-4.7-build-fast"])

    def test_cache_so_troca_lista_boa_e_guarda_a_anterior(self):
        c1 = d.catalogo.atualizar_cache_lista({}, "grok", ["grok-4.7", "grok-4.7-build-fast"], "t1")
        c2 = d.catalogo.atualizar_cache_lista(c1, "grok", [], "t2")
        self.assertEqual(c2["listas"]["grok"], ["grok-4.7", "grok-4.7-build-fast"])
        c3 = d.catalogo.atualizar_cache_lista(c2, "grok", ["grok-4.7"], "t3")
        self.assertEqual(c3["anteriores"]["grok"], ["grok-4.7", "grok-4.7-build-fast"])
        self.assertTrue(d.catalogo.modelo_sumiu("grok-4.7-build-fast", "grok", c3))
        self.assertFalse(d.catalogo.modelo_sumiu("grok-4.7", "grok", c3))


    # FRA-564: Claude e Codex sem lista nos Ajustes; lixo no grok; fixo vazio; selo por lane.

    def test_claude_lista_pela_api_oficial_com_a_chave(self):
        pedidos = []

        def get_json(url, headers):
            pedidos.append((url, headers))
            return {"data": [{"id": "claude-opus-5-5"}, {"id": "claude-sonnet-5-5"}]}

        with mock.patch.object(d.catalogo, "_get_json", get_json), \
                mock.patch.dict(d.catalogo.os.environ, {"ANTHROPIC_API_KEY": "sk-teste"}):
            self.assertEqual(d.catalogo._modelos_claude(), ["claude-opus-5-5", "claude-sonnet-5-5"])
        self.assertEqual(pedidos[0][1]["x-api-key"], "sk-teste")
        self.assertNotIn("Authorization", pedidos[0][1])

    def test_claude_sem_chave_nem_fonte_extra_fica_sem_lista(self):
        def sem_rede(url, headers):
            raise AssertionError("sem ANTHROPIC_API_KEY e sem fonte extra não vai à rede")

        with mock.patch.object(d.catalogo, "_get_json", sem_rede), \
                mock.patch.object(d.catalogo, "_lista_extra", lambda lane: None), \
                mock.patch.dict(d.catalogo.os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertEqual(d.catalogo._modelos_claude(), [])

    def test_codex_le_a_lista_que_o_cli_guarda_sem_os_ocultos(self):
        dados = {"fetched_at": "2026-10-23T18:41:46Z", "models": [
            {"slug": "gpt-reserve", "visibility": "hide", "priority": 4},
            {"slug": "gpt-5.6-luna", "visibility": "list", "priority": 9},
            {"slug": "gpt-5.6-terra", "visibility": "list", "priority": 8},
            {"slug": "codex-auto-review", "visibility": "hide", "priority": 43},
            {"slug": "sem-prioridade"},
            {"display_name": "sem slug"},
        ]}
        self.assertEqual(d.catalogo.modelos_cache_codex(dados), ["gpt-5.6-terra", "gpt-5.6-luna", "sem-prioridade"])
        self.assertIsNone(d.catalogo.modelos_cache_codex({"outra": []}))
        home = self.tmp / "home"
        (home / ".codex").mkdir(parents=True)
        (home / ".codex/models_cache.json").write_text(json.dumps(dados), encoding="utf-8")

        def sem_rede(url, headers):
            raise AssertionError("com o cache do Codex não deve ir à rede")

        with mock.patch.object(d.catalogo, "_get_json", sem_rede), \
                mock.patch.object(d.catalogo.Path, "home", lambda: home), \
                mock.patch.dict(d.catalogo.os.environ, {"OPENAI_API_KEY": ""}):
            self.assertEqual(d.catalogo._modelos_codex(), ["gpt-5.6-terra", "gpt-5.6-luna", "sem-prioridade"])

    def test_grok_ignora_as_frases_do_cabecalho(self):
        saida = ("You are logged in with grok.com.\nDefault model: grok-4.7\nAvailable models:\n"
                 "  * grok-4.7 (default)\n  - grok-4.7-build-fast\n  - grok-4.6\n  - grok-4.5\n")
        linhas = d.catalogo.linhas_de_item(saida.splitlines())
        self.assertEqual(d.filtrar_modelos("grok", linhas, None),
                         ["grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5"])
        with mock.patch.object(d.catalogo, "_rodar", lambda argv: saida):
            self.assertEqual(d.catalogo.buscar_modelos("grok"),
                             ["grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5"])

    def test_fixo_sem_modelo_usa_o_automatico_com_aviso(self):
        self.config({"lanes": {"modelo": {"claude": {"modo": "fixo", "fixo": "", "porPeso": {}}}}})
        self.assertEqual(d.modelo_da_lane("claude", "alto"), d.catalogo.modelo_de_effort("claude", "alto"))
        self.assertEqual(d.aviso_modelo("claude", "alto"), d.catalogo.AVISO_FIXO_VAZIO)

    def test_selo_por_lane_e_nova_tentativa_da_que_falhou(self):
        c = d.catalogo.atualizar_cache_lista({}, "grok", ["grok-4.7"], "2026-10-26T10:00:00")
        c = d.catalogo.atualizar_cache_lista(c, "claude", [], "2026-10-26T10:00:00")
        self.assertEqual(c["atualizado_em_por_lane"], {"grok": "2026-10-26T10:00:00"})
        d.catalogo.gravar_cache_modelos(self.cache, c)
        lanes = ["grok", "claude"]
        cedo = d.dt.datetime(2026, 10, 26, 10, 30)
        self.assertEqual(d.catalogo.lanes_para_atualizar(lanes, self.cache, cedo), [],
                         "menos de uma hora desde a última tentativa")
        depois = d.dt.datetime(2026, 10, 26, 11, 30)
        self.assertEqual(d.catalogo.lanes_para_atualizar(lanes, self.cache, depois), ["claude"])
        amanha = d.dt.datetime(2026, 10, 27, 10, 30)
        self.assertEqual(d.catalogo.lanes_para_atualizar(lanes, self.cache, amanha), ["grok", "claude"])
        self.cache.write_text(json.dumps({"atualizado_em": "2026-10-26T10:00:00",
                                          "listas": {"grok": ["grok-4.7"]}}), encoding="utf-8")
        self.assertEqual(d.catalogo.lanes_para_atualizar(lanes, self.cache, depois), ["grok", "claude"],
                         "cache antigo, sem selo por lane, renova tudo")


class ModeloNaLista(unittest.TestCase):
    """FRA-690 camada 1: o modelo escolhido E o padrão do manifesto passam pela lista."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.antigo = d.catalogo.MODELOS_EXCLUIDOS
        self.addCleanup(setattr, d.catalogo, "MODELOS_EXCLUIDOS", self.antigo)
        d.catalogo.MODELOS_EXCLUIDOS = self.tmp / "excluidos.json"

    @staticmethod
    def cache(listas, anteriores=None):
        return {"listas": listas, "anteriores": anteriores or {}}

    def test_padrao_que_saiu_da_lista_da_lugar_ao_proximo(self):
        c = self.cache({"opencode": ["opencode/beam-free", "opencode/iceman-free"]})
        r = d.catalogo.resolver_modelo("opencode", "alto", None, c)
        self.assertEqual(r["modelo"], "opencode/beam-free")
        self.assertIn("não está na lista", r["aviso"])

    def test_padrao_que_esta_na_lista_fica(self):
        c = self.cache({"opencode": ["opencode/nemotron-3.5-super-vl-free"]})
        r = d.catalogo.resolver_modelo("opencode", "alto", None, c)
        self.assertEqual(r["modelo"], "opencode/nemotron-3.5-super-vl-free")
        self.assertEqual(r["aviso"], "")

    def test_apelido_do_claude_nao_e_conferido(self):
        # `opus` não é id da lista do provedor; o CLI aceita o apelido.
        c = self.cache({"claude": ["claude-opus-5-5", "claude-sonnet-5-5"]})
        r = d.catalogo.resolver_modelo("claude", "medio", None, c)
        self.assertEqual(r["modelo"], "opus")
        self.assertEqual(r["aviso"], "")

    def test_modelo_escolhido_que_nao_esta_na_lista_e_trocado(self):
        c = self.cache({"opencode": ["opencode/beam-free"]})
        r = d.catalogo.resolver_modelo("opencode", "medio",
                                       {"modo": "fixo", "fixo": "opencode/sumiu-free"}, c)
        self.assertEqual(r["modelo"], "opencode/beam-free")
        self.assertIn("não está na lista", r["aviso"])

    def test_modelo_excluido_por_falha_fica_fora_24h(self):
        c = self.cache({"opencode": ["opencode/beam-free", "opencode/iceman-free"]})
        agora = d.dt.datetime(2026, 11, 18, 12, 0)
        d.catalogo.excluir_modelo("opencode", "opencode/beam-free", agora=agora)
        self.assertTrue(d.catalogo.modelo_excluido("opencode", "beam-free", agora=agora))
        self.assertEqual(d.catalogo.proximo_modelo("opencode", c, agora=agora),
                         "opencode/iceman-free")
        depois = agora + d.dt.timedelta(hours=25)
        self.assertFalse(d.catalogo.modelo_excluido("opencode", "opencode/beam-free", agora=depois))
        self.assertEqual(d.catalogo.proximo_modelo("opencode", c, agora=depois),
                         "opencode/beam-free")

    def test_resolver_nao_usa_modelo_excluido(self):
        c = self.cache({"opencode": ["opencode/beam-free", "opencode/iceman-free"]})
        d.catalogo.excluir_modelo("opencode", "opencode/beam-free")
        r = d.catalogo.resolver_modelo("opencode", "alto",
                                       {"modo": "fixo", "fixo": "opencode/beam-free"}, c)
        self.assertEqual(r["modelo"], "opencode/iceman-free")
        self.assertIn("falhou no provedor", r["aviso"])


class RetryDeModelo(unittest.TestCase):
    """FRA-690 camada 2: provedor recusou o modelo -> uma retomada com o próximo da lista."""

    EVENTO = ('{"type":"error","timestamp":1,"error":{"type":"provider.no-route",'
              '"message":"Model unavailable: opencode-go/muse-spark-1.3-contributor"}}\n')
    MODELO = "opencode-go/muse-spark-1.3-contributor"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.antigo = (d.STATE_DIR, d.CACHE_MODELOS, d.catalogo.MODELOS_EXCLUIDOS)
        self.addCleanup(setattr, d, "STATE_DIR", self.antigo[0])
        self.addCleanup(setattr, d, "CACHE_MODELOS", self.antigo[1])
        self.addCleanup(setattr, d.catalogo, "MODELOS_EXCLUIDOS", self.antigo[2])
        d.STATE_DIR = self.tmp / "state"
        d.STATE_DIR.mkdir()
        d.catalogo.MODELOS_EXCLUIDOS = self.tmp / "excluidos.json"
        self.log = self.tmp / "FRA-690-opencode-go.jsonl"

    def escreve(self, texto: str) -> None:
        self.log.write_text(texto, encoding="utf-8")

    def cache(self, listas) -> None:
        self.cache_file = self.tmp / "cache.json"
        self.cache_file.write_text(json.dumps({"listas": listas}), encoding="utf-8")
        d.CACHE_MODELOS = self.cache_file

    def st(self) -> dict:
        return {"lane": "opencode-go", "card": "FRA-690", "log": str(self.log),
                "modelo": self.MODELO, "effort": "alto", "issue_id": "id690"}

    def test_le_o_modelo_do_evento_de_erro(self):
        self.escreve(self.EVENTO)
        self.assertEqual(d.modelo_que_falhou(str(self.log)), self.MODELO)
        self.assertIsNone(d.modelo_que_falhou(str(self.tmp / "nao-existe.log")))

    def test_sucesso_ou_erro_comum_nao_retoma(self):
        self.escreve('{"type":"result","subtype":"success"}\n')
        self.assertIsNone(d.modelo_que_falhou(str(self.log)))
        self.escreve('{"type":"error","error":{"type":"provider.quota"}}\n')
        self.assertIsNone(d.modelo_que_falhou(str(self.log)))

    def test_retoma_uma_vez_com_o_proximo_da_lista(self):
        self.escreve(self.EVENTO)
        self.cache({"opencode-go": ["opencode-go/beam-free", self.MODELO]})
        st = self.st()
        r = d.retomar_com_outro_modelo(st, "1", None)
        self.assertIn("opencode-go/beam-free", r)
        self.assertEqual(st["modelo_retry"], {"de": self.MODELO, "para": "opencode-go/beam-free"})
        self.assertTrue(d.catalogo.modelo_excluido("opencode-go", self.MODELO))
        self.assertIsNone(d.retomar_com_outro_modelo(self.st(), "1", None),
                          "só um retry por card dentro da janela")

    def test_sem_alternativa_nao_retoma(self):
        self.escreve(self.EVENTO)
        self.cache({"opencode-go": [self.MODELO]})
        self.assertIsNone(d.retomar_com_outro_modelo(self.st(), "1", None))


class TrocaDeLane(unittest.TestCase):
    """FRA-690: provedor inteiro fora -> o card muda para a lane irmã e o dono é avisado."""

    EVENTO = ('{"type":"error","timestamp":1,"error":{"type":"provider.no-route",'
              '"message":"Model unavailable: opencode-go/beam-free"}}\n')

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.chamadas, self.avisos = [], []
        self.antigo = (d.STATE_DIR, d.LABEL_LANE_IDS, d.linear, d.tirar_label_da_lane,
                       d._avisar_dono, d._resolucao_modelo, d.modelo_da_lane)
        d.STATE_DIR = self.tmp / "state"
        d.STATE_DIR.mkdir()
        d.LABEL_LANE_IDS = {"opencode": "lbl-opencode", "opencode-go": "lbl-go"}
        d.linear = lambda op, var: self.chamadas.append((op, var)) or {}
        d.tirar_label_da_lane = lambda issue_id, lane: self.chamadas.append(("remover", lane))
        d._avisar_dono = lambda titulo, texto: self.avisos.append((titulo, texto))
        d._resolucao_modelo = lambda lane, effort: {
            "modelo": "opencode/nemotron-3.5-super-vl-free" if lane == "opencode"
                      else "opencode-go/kimi-k3"}
        d.modelo_da_lane = lambda lane, effort: "opencode-go/kimi-k3" if lane == "opencode-go" \
            else "opencode/nemotron-3.5-super-vl-free"
        self.addCleanup(self.restaura)

    def restaura(self):
        (d.STATE_DIR, d.LABEL_LANE_IDS, d.linear, d.tirar_label_da_lane,
         d._avisar_dono, d._resolucao_modelo, d.modelo_da_lane) = self.antigo

    def st(self) -> dict:
        log = self.tmp / "FRA-690-opencode-go.jsonl"
        log.write_text(self.EVENTO, encoding="utf-8")
        return {"lane": "opencode-go", "card": "FRA-690", "log": str(log),
                "modelo": "opencode-go/beam-free", "effort": "alto", "issue_id": "id690"}

    def test_provedor_fora_move_o_card_para_a_lane_irma(self):
        r = d.trocar_de_lane(self.st(), "1", None)
        self.assertIn("opencode", r)
        self.assertIn(("label", {"id": "id690", "label": "lbl-opencode"}),
                      [("label" if "issueAddLabel" in op else op, v)
                       for op, v in self.chamadas if isinstance(v, dict)])
        self.assertIn(("remover", "opencode-go"), self.chamadas)
        comentario = [v["body"] for op, v in self.chamadas if isinstance(v, dict) and "body" in v]
        self.assertTrue(any("Alerta para o dono" in c for c in comentario), comentario)
        self.assertTrue(any("pagamento" in c for c in comentario))
        self.assertEqual(len(self.avisos), 1)
        self.assertIn("provedor opencode-go", self.avisos[0][1])
        self.assertEqual(d.ler_troca_lane("FRA-690")["para"], "opencode")

    def test_uma_troca_por_card_em_24h(self):
        d.trocar_de_lane(self.st(), "1", None)
        self.chamadas.clear()
        self.assertIsNone(d.trocar_de_lane(self.st(), "1", None),
                          "não pode ficar pulando entre lanes")
        self.assertEqual(self.chamadas, [])

    def test_sucesso_ou_erro_comum_nao_troca(self):
        self.assertIsNone(d.trocar_de_lane(self.st(), "0",
                                           {"status": "done"}))
        log = self.tmp / "outro.jsonl"
        log.write_text('{"type":"error","error":{"type":"provider.quota"}}\n', encoding="utf-8")
        st = self.st()
        st["log"] = str(log)
        self.assertIsNone(d.trocar_de_lane(st, "1", None))

    def test_lane_reserva_ignora_o_mesmo_provedor(self):
        self.assertEqual(d.lane_reserva("opencode-go", "alto"),
                         ("opencode", "opencode/nemotron-3.5-super-vl-free"))


class Limite429DoProvedor(unittest.TestCase):
    """O plano grátis do OpenCode devolve 429 (`FreeUsageLimitError`) no 1º passo; a lane não
    pode voltar a assumir card a cada ciclo (FRA-189/FRA-507/FRA-192, 20/10)."""

    LOG_429 = (
        '{"type":"step_start","timestamp":1792535201000}\n'
        '{"type":"error","timestamp":1792535201320,"sessionID":"ses_x","error":{"type":"provider.quota",'
        '"message":"Rate limit exceeded. Please try again later.","status":429,"response":{"body":'
        '"{\\"type\\":\\"error\\",\\"error\\":{\\"type\\":\\"FreeUsageLimitError\\"}}"}}}\n'
    )

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.antigo = d.STATE_DIR
        d.STATE_DIR = self.tmp
        self.addCleanup(lambda: setattr(d, "STATE_DIR", self.antigo))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _log(self, texto):
        p = self.tmp / "agent.jsonl"
        p.write_text(texto)
        return str(p)

    def test_429_do_opencode_segura_a_lane(self):
        antes = time.time()
        until = d.account_limit(self._log(self.LOG_429), "opencode")
        self.assertIsNotNone(until)
        self.assertGreaterEqual(until - antes, d.LIMIT_429_BASE_S - 1)

    def test_recuo_dobra_a_cada_429_seguido_e_tem_teto(self):
        log = self._log(self.LOG_429)
        esperas = []
        for _ in range(6):
            esperas.append(round(d.account_limit(log, "opencode") - time.time()))
        self.assertEqual(esperas[0], d.LIMIT_429_BASE_S)
        self.assertEqual(esperas[1], d.LIMIT_429_BASE_S * 2)
        self.assertEqual(esperas[2], d.LIMIT_429_BASE_S * 4)
        self.assertEqual(esperas[-1], d.LIMIT_429_MAX_S)

    def test_recuo_zera_depois_de_6h_sem_429(self):
        log = self._log(self.LOG_429)
        d.account_limit(log, "opencode")
        d.account_limit(log, "opencode")
        f = self.tmp / "limite-429-opencode.json"
        est = json.loads(f.read_text())
        est["at"] = time.time() - d.LIMIT_429_RESET_S - 10
        f.write_text(json.dumps(est))
        self.assertEqual(round(d.account_limit(log, "opencode") - time.time()), d.LIMIT_429_BASE_S)

    def test_cada_lane_tem_o_seu_recuo(self):
        log = self._log(self.LOG_429)
        d.account_limit(log, "opencode")
        d.account_limit(log, "opencode")
        self.assertEqual(round(d.account_limit(log, "opencode-go") - time.time()), d.LIMIT_429_BASE_S)

    def test_429_so_conta_em_evento_error_do_opencode(self):
        # texto citado pelo agente não segura. Evento error com 429 segura qualquer lane.
        citado = '{"type":"text","part":{"text":"o erro era \\"status\\": 429 no \\"error\\""}}\n'
        self.assertIsNone(d.account_limit(self._log(citado), "opencode"))
        self.assertIsNone(d.account_limit(self._log(citado), "grok"))
        self.assertIsNotNone(d.account_limit(self._log(self.LOG_429), "grok"))
        self.assertIsNone(d.account_limit(self._log(""), "opencode"))

    def test_hold_for_limit_grava_o_arquivo_que_a_lane_le(self):
        until = d.account_limit(self._log(self.LOG_429), "opencode")
        antigo = d.linear
        d.linear = lambda *a, **k: None
        self.addCleanup(lambda: setattr(d, "linear", antigo))
        st = {"lane": "opencode", "card": "FRA-189", "issue_id": "x", "log": "l", "worktree": "w"}
        d.hold_for_limit(st, until)
        self.assertAlmostEqual(d.lane_limited("opencode"), until, delta=1)
        self.assertIsNone(d.lane_limited("opencode-go"))


class ControleDeLanes(unittest.TestCase):
    """`lanes_ctl.py enable` precisa deixar a lane ligada para o painel também."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.antes = (c.D, c.ENABLED, c.HEARTBEAT, c.USER_OFF)
        c.D = self.tmp
        c.ENABLED = self.tmp / "enabled"
        c.HEARTBEAT = self.tmp / "heartbeat.json"
        c.USER_OFF = self.tmp / "disabled-by-user"
        c.HEARTBEAT.write_text(json.dumps({"implemented": ["claude", "grok", "codex"]}))
        self.addCleanup(lambda: (setattr(c, "D", self.antes[0]), setattr(c, "ENABLED", self.antes[1]),
                                 setattr(c, "HEARTBEAT", self.antes[2]), setattr(c, "USER_OFF", self.antes[3])))

    def test_enable_tira_a_lane_do_marcador_em_arquivo(self):
        c.ENABLED.write_text("codex\n")
        c.USER_OFF.write_text("claude grok\n")
        self.assertEqual(c.main(["lanes_ctl.py", "enable", "claude"]), 0)
        self.assertEqual(set(c.ENABLED.read_text().split()), {"claude", "codex"})
        self.assertEqual(c.USER_OFF.read_text().split(), ["grok"])

    def test_enable_tira_a_lane_do_marcador_em_pasta(self):
        c.USER_OFF.mkdir()
        (c.USER_OFF / "claude").write_text("")
        (c.USER_OFF / "grok").write_text("")
        self.assertEqual(c.main(["lanes_ctl.py", "enable", "claude"]), 0)
        self.assertEqual(sorted(p.name for p in c.USER_OFF.iterdir()), ["grok"])

    def test_enable_sem_marcador_continua_funcionando(self):
        self.assertEqual(c.main(["lanes_ctl.py", "enable", "claude"]), 0)
        self.assertEqual(c.ENABLED.read_text().split(), ["claude"])
        self.assertFalse(c.USER_OFF.exists())

    def test_lane_nao_implementada_nao_mexe_em_nada(self):
        c.USER_OFF.write_text("opencode\n")
        self.assertEqual(c.main(["lanes_ctl.py", "enable", "opencode"]), 1)
        self.assertEqual(c.USER_OFF.read_text().split(), ["opencode"])
        self.assertFalse(c.ENABLED.exists())

    def test_disable_nao_cria_marcador(self):
        c.ENABLED.write_text("claude grok\n")
        self.assertEqual(c.main(["lanes_ctl.py", "disable", "claude"]), 0)
        self.assertEqual(c.ENABLED.read_text().split(), ["grok"])
        self.assertFalse(c.USER_OFF.exists())


def _lane_dir(caso: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp())
    caso.addCleanup(shutil.rmtree, tmp, True)
    (tmp / ".lane").mkdir()
    return tmp


class ProvaE22(unittest.TestCase):
    """(a) A prova só vale com `Executed N tests, with 0 failures` (XCTest) ou `Ran N tests` + `OK`
    (unittest), N>0, em cada suíte."""

    def wt(self, *linhas) -> Path:
        tmp = _lane_dir(self)
        (tmp / ".lane" / "proof.log").write_text("\n".join(linhas) + "\n", encoding="utf-8")
        return tmp

    def test_zero_testes_ou_log_vazio_nao_e_verde(self):
        vazio = _lane_dir(self)
        (vazio / ".lane" / "proof.log").write_text("", encoding="utf-8")
        self.assertNotEqual(d.proof_veredito(vazio, "0"), "verde")
        zero = self.wt("[prova] FooTests: 1ª tentativa", "Executed 0 tests, with 0 failures")
        self.assertEqual(d.proof_veredito(zero, "0"), "sem-prova")
        sem_linha = self.wt("[prova] FooTests: 1ª tentativa", "** TEST SUCCEEDED **")
        self.assertEqual(d.proof_veredito(sem_linha, "0"), "sem-prova")

    def test_cada_suite_precisa_da_linha_com_n_maior_que_zero(self):
        falta = self.wt(
            "[prova] FooTests: 1ª tentativa", "Executed 4 tests, with 0 failures",
            "[prova] BarTests: 1ª tentativa", "** TEST SUCCEEDED **",
        )
        self.assertEqual(d.proof_veredito(falta, "0"), "sem-prova")
        ok = self.wt(
            "[prova] FooTests: 1ª tentativa", "Executed 4 tests, with 0 failures",
            "[prova] BarTests: 1ª tentativa", "Executed 2 tests, with 0 failures (0 unexpected)",
        )
        self.assertEqual(d.proof_veredito(ok, "0"), "verde")

    def test_unittest_do_python_conta_como_prova(self):
        ok = self.wt("[prova] tests.test_watch", "......", "-" * 70, "Ran 77 tests in 0.007s", "", "OK")
        self.assertEqual(d.proof_veredito(ok, "0"), "verde")
        pulado = self.wt("[prova] tests.test_x", "Ran 3 tests in 0.1s", "", "OK (skipped=1)")
        self.assertEqual(d.proof_veredito(pulado, "0"), "verde")
        zero = self.wt("[prova] tests.test_x", "Ran 0 tests in 0.000s", "", "OK")
        self.assertEqual(d.proof_veredito(zero, "0"), "sem-prova")
        sem_ok = self.wt("[prova] tests.test_x", "Ran 3 tests in 0.1s", "", "FAILED (failures=1)")
        self.assertNotEqual(d.proof_veredito(sem_ok, "0"), "verde")
        misto = self.wt("[prova] FooTests", "Executed 4 tests, with 0 failures",
                        "[prova] tests.test_x", "Ran 3 tests in 0.1s", "OK")
        self.assertEqual(d.proof_veredito(misto, "0"), "verde")

    def test_vermelho_na_ultima_tentativa_continua_vermelho(self):
        wt = self.wt("[prova] FooTests: 1ª tentativa", "Executed 4 tests, with 1 failure")
        self.assertEqual(d.proof_veredito(wt, "0"), "vermelho")


class StrikesDaOpencode(unittest.TestCase):
    """FRA-443: um contador por card, em qualquer lane. O teto é o do esforço (D1)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.antes = (d.STATE_DIR, d.linear, d.LEDGER_FILE)
        d.STATE_DIR = self.tmp
        self.ledger = self.tmp / "ledger.jsonl"
        self.ledger.write_text("", encoding="utf-8")
        d.LEDGER_FILE = self.ledger
        self.calls = []

        def falso(query, variables):
            self.calls.append((query, variables))
            return {}

        d.linear = falso
        self.addCleanup(lambda: (
            setattr(d, "STATE_DIR", self.antes[0]),
            setattr(d, "linear", self.antes[1]),
            setattr(d, "LEDGER_FILE", self.antes[2]),
        ))

    def st(self, lane="opencode", card="FRA-9", log="l", effort="medio"):
        return {"lane": lane, "card": card, "issue_id": f"id-{card}", "log": log,
                "worktree": "w", "effort": effort,
                "started": 1_700_000_000, "agora": 1_700_000_060}

    def corpos(self):
        return [v.get("body", "") for q, v in self.calls if "commentCreate" in q]

    def test_abaixo_do_limite_marca_lane_falhou_e_nao_tira_a_lane(self):
        primeira = d.fail(self.st(log="rodada-1"), "a prova do dispatcher falhou (A, código 1)")
        self.assertIn("lane:falhou", primeira)
        self.assertEqual(d.strikes_do_card("FRA-9"), 1)
        self.assertFalse(any("issueRemoveLabel" in q for q, _v in self.calls))
        self.calls.clear()
        segunda = d.fail(self.st(log="rodada-2"), "a prova do dispatcher falhou (A, código 1)")
        self.assertIn("lane:falhou", segunda)
        self.assertEqual(d.strikes_do_card("FRA-9"), 2)
        self.assertFalse(any("parou por freio" in c for c in self.corpos()))
        self.assertFalse(any("issueRemoveLabel" in q for q, _v in self.calls))
        self.assertTrue(any(v.get("label") == d.LABEL_LANE_FALHOU_ID for _q, v in self.calls))

    def test_qualquer_lane_entra_no_contador(self):
        d.fail(self.st("claude", log="claude-1"), "agente saiu com código 1 (x)")
        self.assertEqual(d.strikes_do_card("FRA-9"), 1)

    def test_a_mesma_rodada_nao_conta_duas_vezes(self):
        d.registrar_falha_opencode(self.st(log="mesmo-log"), "falha")
        d.registrar_falha_opencode(self.st(log="mesmo-log"), "falha de novo")
        self.assertEqual(d.strikes_do_card("FRA-9"), 1)

    def test_abaixo_do_limite_a_menor_porcentagem_ainda_vence(self):
        d.registrar_falha_opencode(self.st(log="a"), "falha 1")
        d.registrar_falha_opencode(self.st(log="b"), "falha 2")
        medidas = {"claude": (80, "5 h"), "opencode": (10, "5 h")}
        card = {"identifier": "FRA-9", "_effort": "medio"}
        out = d.spread_auto([card], medidas, ["claude", "opencode"], set(), {})
        self.assertEqual(out[0][1], "opencode")

    def test_no_limite_nenhuma_lane_assume(self):
        for i in range(3):
            d.registrar_falha_opencode(self.st(log=f"n-{i}"), f"falha {i}")
        medidas = {"claude": (80, "5 h"), "opencode": (10, "5 h")}
        card = {"identifier": "FRA-9", "_effort": "medio"}
        out = d.spread_auto([card], medidas, ["claude", "opencode"], set(), {})
        self.assertIsNone(out[0][1])
        self.assertTrue(d.card_banido_da_lane("claude", "FRA-9", "medio"))
        self.assertTrue(d.card_banido_da_lane("opencode", "FRA-9", "medio"))

    def test_alto_ainda_cabe_com_tres_falhas(self):
        for i in range(3):
            d.registrar_falha_opencode(self.st(card="FRA-460", log=f"alto-{i}", effort="alto"), "falha")
        self.assertFalse(d.card_banido_da_lane("codex", "FRA-460", "alto"))
        self.assertEqual(d.strikes_do_card("FRA-460"), 3)

    def test_arquivo_antigo_continua_sendo_lido(self):
        (self.tmp / "opencode-strikes.json").write_text(json.dumps({
            "strikes": 2, "max": 2,
            "cards": {"FRA-9": {"n": 2, "motivos": ["prova antiga"]}},
        }), encoding="utf-8")
        self.assertEqual(d.strikes_do_card("FRA-9"), 2)
        d.registrar_falha_opencode(self.st(log="novo"), "de novo")
        self.assertEqual(d.strikes_do_card("FRA-9"), 3)
        dados = json.loads((self.tmp / "opencode-strikes.json").read_text(encoding="utf-8"))
        self.assertIn("prova antiga", dados["cards"]["FRA-9"]["motivos"])

    def test_constantes_sao_as_da_decisao(self):
        self.assertEqual(d.TENTATIVAS_MAX, {"baixo": 3, "medio": 3, "alto": 5})
        self.assertEqual(d.ORCAMENTO_ACUMULADO_USD, {"baixo": 8, "medio": 20, "alto": 40})
        self.assertEqual(d.TEMPO_ACUMULADO_MIN, {"baixo": 120, "medio": 270, "alto": 360})
        self.assertEqual(d.FREIO_LABEL, "lane:falhou")
        self.assertEqual(d.HEADROOM_PCT, {"baixo": 90, "medio": 80, "alto": 60})
        self.assertEqual(d.HEADROOM_PCT_LONGA, {"baixo": 95, "medio": 90, "alto": 85})
        self.assertEqual(d.BUDGET_USD, {"baixo": 3, "medio": 8, "alto": 20})
        self.assertEqual(d.LANE_TIMEOUT_MIN, 90)
        texto = Path(d.__file__).read_text(encoding="utf-8")
        self.assertIn("28/10/2026", texto)
        self.assertIn("Decisão do dono", texto)

    def test_limite_de_tentativas_em_qualquer_lane(self):
        for lane in ("claude", "grok", "codex", "opencode"):
            self.assertIn(lane, d.LANES)
        for lane, ident in (("claude", "FRA-443"), ("grok", "FRA-444"),
                            ("codex", "FRA-445"), ("opencode", "FRA-446")):
            self.calls.clear()
            saida = ""
            for i in range(3):
                saida = d.fail(self.st(lane, ident, f"{ident}-{i}"),
                               "a prova do dispatcher falhou (A, código 1)")
            self.assertIn("lane:falhou", saida)
            self.assertEqual(d.strikes_do_card(ident), 3)
            self.assertTrue(any("tentativas: 3 de 3" in c and "gasto:" in c and "tempo:" in c
                                for c in self.corpos()))
            self.assertTrue(any("parou por freio" in c for c in self.corpos()))
            self.assertTrue(any(v.get("label") == d.LABEL_LANE_FALHOU_ID for _q, v in self.calls))
            self.assertFalse(any("issueRemoveLabel" in q for q, _v in self.calls))

    def test_alto_so_freia_na_quinta(self):
        for i in range(4):
            self.calls.clear()
            d.fail(self.st("claude", "FRA-447", f"alto-{i}", "alto"), "agente saiu com código 1 (x)")
            self.assertFalse(any("parou por freio" in c for c in self.corpos()))
        self.calls.clear()
        d.fail(self.st("claude", "FRA-447", "alto-4", "alto"), "agente saiu com código 1 (x)")
        self.assertTrue(any("tentativas: 5 de 5" in c for c in self.corpos()))
        self.assertTrue(any("parou por freio" in c for c in self.corpos()))

    def test_orcamento_acumulado_para_o_card(self):
        self.ledger.write_text("\n".join([
            json.dumps({"id": "FRA-450-claude-20261028-120000", "card": "FRA-450",
                        "lane": "claude", "custo_usd": 5.0, "duracao_ms": 60_000,
                        "semana": "2026-W44"}),
            json.dumps({"id": "FRA-450-claude-20261028-130000", "card": "FRA-450",
                        "lane": "claude", "custo_usd": 4.0, "duracao_ms": 60_000,
                        "semana": "2026-W44"}),
        ]) + "\n", encoding="utf-8")
        wt = self.tmp / "wt-450"
        wt.mkdir()
        (wt / "arquivo").write_text("fica", encoding="utf-8")
        st = self.st("claude", "FRA-450", "FRA-450-claude-20261028-140000.jsonl", "baixo")
        st["worktree"] = str(wt)
        saida = d.fail(st, "a prova do dispatcher falhou (A, código 1)")
        self.assertIn("lane:falhou", saida)
        self.assertTrue(any("parou por freio" in c and "US$ 9.00 de 8" in c for c in self.corpos()))
        self.assertEqual((wt / "arquivo").read_text(encoding="utf-8"), "fica")
        dados = json.loads((self.tmp / "opencode-strikes.json").read_text(encoding="utf-8"))
        self.assertEqual(dados["cards"]["FRA-450"]["gasto_usd"], 9.0)

    def test_tempo_acumulado_soma_ledger_e_relogio(self):
        self.ledger.write_text(json.dumps({
            "id": "FRA-451-claude-20261028-100000", "card": "FRA-451", "lane": "claude",
            "custo_usd": 1.0, "duracao_ms": 100 * 60 * 1000, "semana": "2026-W44",
        }) + "\n", encoding="utf-8")
        st = self.st("grok", "FRA-451", "FRA-451-grok-20261028-120000.jsonl", "baixo")
        st["started"] = 1_700_000_000
        st["agora"] = 1_700_000_000 + 21 * 60
        saida = d.fail(st, "a prova do dispatcher falhou (A, código 1)")
        self.assertIn("lane:falhou", saida)
        self.assertTrue(any("parou por freio" in c and "tempo: 121 de 120" in c for c in self.corpos()))

    def test_ajuste_do_revisor_conta_uma_vez(self):
        comentarios = [
            {"id": "c1", "body": "[Revisor] REVISOR: AJUSTES · head `abc1234`"},
            {"id": "c1", "body": "[Revisor] REVISOR: AJUSTES · head `abc1234`"},
            {"id": "c2", "body": "[Revisor] REVISOR: APROVADO · head `abc1234`"},
        ]
        self.assertEqual(d.registrar_ajustes_ollie("FRA-448", comentarios, "baixo"), 1)
        mais = comentarios + [{"id": "c3", "body": "REVISOR: AJUSTES no head novo"}]
        self.assertEqual(d.registrar_ajustes_ollie("FRA-448", mais, "baixo"), 2)
        self.assertEqual(d.strikes_do_card("FRA-448"), 2)

    def test_dois_comentarios_do_mesmo_head_contam_uma_vez(self):
        # 19/11: o vigia perdeu o estado no meio do tick e revisou o MESMO SHA duas
        # vezes. Contar por comentário gastava duas tentativas por uma rodada só.
        sha = "6414e5ffba11bf0a9841ab30f31b3e2d6ed2c007"
        comentarios = [
            {"id": "c1", "body": f"[Revisor] REVISOR: AJUSTES · head `{sha}`"},
            {"id": "c2", "body": f"[Revisor] REVISOR: AJUSTES · head `{sha}`"},
        ]
        self.assertEqual(d.registrar_ajustes_ollie("FRA-690", comentarios, "alto"), 1)
        novo_head = comentarios + [{"id": "c3", "body": f"[Revisor] REVISOR: AJUSTES · head `{'a' * 40}`"}]
        self.assertEqual(d.registrar_ajustes_ollie("FRA-690", novo_head, "alto"), 2)

    def test_tres_ajustes_no_baixo_estouram_o_freio_antes_de_assumir(self):
        comentarios = [{"id": f"c{i}", "body": "REVISOR: AJUSTES"} for i in range(3)]
        issue = {"identifier": "FRA-449", "id": "id-449", "_effort": "baixo",
                 "comments": {"nodes": comentarios}}
        auto, por_lane = [issue], {}
        linhas = d.retirar_travados(auto, por_lane, True)
        self.assertEqual(auto, [])
        self.assertTrue(linhas)
        self.assertTrue(any("tentativas: 3 de 3" in c and "parou por freio" in c for c in self.corpos()))
        self.assertTrue(any(v.get("label") == d.LABEL_LANE_FALHOU_ID for _q, v in self.calls))


class ProvaPresa(unittest.TestCase):
    """(b) pid em proof_pid, killpg no timeout e no stop, prova morta refeita uma vez."""

    def setUp(self):
        self.antes_state = d.STATE_DIR
        self.tmp_state = Path(tempfile.mkdtemp())
        d.STATE_DIR = self.tmp_state
        self.addCleanup(setattr, d, "STATE_DIR", self.antes_state)
        self.addCleanup(shutil.rmtree, self.tmp_state, True)
        self.procs = []
        self.addCleanup(self._mata_sobras)

    def _mata_sobras(self):
        for proc in self.procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                proc.wait(timeout=2)

    def _st(self, card: str = "FRA-1") -> dict:
        return {"lane": "claude", "card": card, "run_id": "runlock01", "session": "lane-claude"}

    def _segura_lock(self) -> tuple[Path, subprocess.Popen, dict]:
        wt = _lane_dir(self)
        lock = wt / "build.lock"
        ready = wt / "ready"
        codigo = (
            "import fcntl, sys, time\n"
            "f = open(sys.argv[1], 'a')\n"
            "fcntl.flock(f, fcntl.LOCK_EX)\n"
            "open(sys.argv[2], 'w').write('ok')\n"
            "f.flush()\n"
            "time.sleep(60)\n"
        )
        script = wt / "segura.py"
        script.write_text(codigo, encoding="utf-8")
        # O command tem de ser o bash da prova deste worktree: é o que o dispatcher sinaliza.
        bash = (
            f"cd {shlex.quote(str(wt))} && "
            f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} "
            f"{shlex.quote(str(lock))} {shlex.quote(str(ready))} "
            f"> .lane/proof.log 2>&1"
        )
        proc = subprocess.Popen(["/bin/bash", "-c", bash], cwd=wt, start_new_session=True)
        self.procs.append(proc)
        for _ in range(50):
            if ready.exists():
                break
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "a prova de teste não segurou o lock")
        st = self._st()
        prova = d.preparar_prova_dir(st, wt)
        d.registrar_prova(prova, proc.pid, str(lock))
        (prova / "proof_started").write_text(str(time.time() - d.PROOF_TIMEOUT_MIN * 60 - 30),
                                            encoding="utf-8")
        (wt / ".lane" / "proof_pid").write_text(str(proc.pid), encoding="utf-8")
        return wt, proc, st

    def _lock_livre(self, lock: Path) -> bool:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)

    def test_timeout_mata_o_grupo_e_solta_o_lock(self):
        wt, proc, st = self._segura_lock()
        self.assertEqual(d.acompanhar_prova(st, wt, ["FooTests"]), "timeout")
        self.assertFalse(d.prova_viva(proc.pid))
        self.assertTrue(self._lock_livre(wt / "build.lock"))
        self.assertFalse((d.prova_dir(st) / "proof_pid").exists())
        self.assertTrue((wt / ".lane" / "proof_pid").exists(),
                        "o pid plantado no worktree não é o que a prova mata")

    def test_stop_mata_o_grupo_e_solta_o_lock(self):
        wt, proc, st = self._segura_lock()
        (self.tmp_state / "stop-claude").write_text("1", encoding="utf-8")
        self.assertEqual(d.acompanhar_prova(st, wt, ["FooTests"]), "stop")
        self.assertFalse(d.prova_viva(proc.pid))
        self.assertTrue(self._lock_livre(wt / "build.lock"))

    def test_prova_morta_refeita_uma_vez(self):
        wt = _lane_dir(self)
        vivo = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.procs.append(vivo)
        st = {"lane": "claude", "card": "FRA-9", "run_id": "runmorta01"}
        prova = d.preparar_prova_dir(st, wt)
        d.registrar_prova(prova, vivo.pid, "sleep")
        os.kill(vivo.pid, signal.SIGKILL)
        vivo.wait(timeout=5)
        self.assertEqual(d.decidir_prova_morta(prova), "refazer")
        self.assertTrue((prova / "proof_morta").exists())
        self.assertEqual(d.decidir_prova_morta(prova), "esgotou")
        # a repetição também morta encerra; uma terceira não começa
        self.assertEqual(d.acompanhar_prova(st, wt, ["FooTests"]), "morta")

    def test_start_proof_grava_o_pid(self):
        wt = _lane_dir(self)
        d.projetos._resetar_cache()
        d.projetos._CACHE["lista"] = [d.projetos.Projeto(
            id="x", nome="Falso", repo=str(wt), worktrees=str(wt),
            prova="sleep 30", prova_tentativas=1)]
        self.addCleanup(d.projetos._resetar_cache)
        st = {"lane": "claude", "card": "FRA-1", "run_id": "runstart01"}
        try:
            d.start_proof(wt, ["FooTests"], st)
            pid = d.pid_validado(d.prova_dir(st))
            self.assertIsNotNone(pid)
            self.assertTrue(d.prova_viva(pid))
            d.matar_prova(st)
            self.assertFalse(d.prova_viva(pid))
            self.assertFalse((wt / ".lane" / "proof_pid").exists())
        finally:
            d.projetos._CACHE.pop("lista", None)


class LimiteEmTodasAsLanes(unittest.TestCase):
    """(c) 429 e limite de uso em qualquer lane: sem lane:falhou, espera de 1 h a 8 h,
    card que não começou volta à fila."""

    LOGS = {
        "claude": '{"type":"error","error":{"status":429,"message":"You have hit your limit"}}\n',
        "codex": "You've hit your usage limit. Try again later.\n",
        "grok": '{"type":"error","error":{"status":429,"message":"rate limit exceeded"}}\n',
        "opencode": (
            '{"type":"error","error":{"type":"provider.quota","status":429,'
            '"message":"FreeUsageLimitError"}}\n'
        ),
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.antes = (d.STATE_DIR, d.linear)
        d.STATE_DIR = self.tmp
        self.calls = []
        d.linear = lambda query, variables: self.calls.append((query, variables)) or {}
        self.addCleanup(lambda: (setattr(d, "STATE_DIR", self.antes[0]), setattr(d, "linear", self.antes[1])))

    def _log(self, texto):
        p = self.tmp / "agent.jsonl"
        p.write_text(texto, encoding="utf-8")
        return str(p)

    def test_espera_dobra_de_1h_ate_8h(self):
        self.assertEqual(d.LIMIT_429_BASE_S, 3600)
        self.assertEqual(d.LIMIT_429_MAX_S, 8 * 3600)
        log = self._log(self.LOGS["codex"])
        esperas = [round(d.account_limit(log, "codex") - time.time()) for _ in range(5)]
        self.assertEqual(esperas[0], 3600)
        self.assertEqual(esperas[1], 7200)
        self.assertEqual(esperas[2], 14400)
        self.assertEqual(esperas[-1], 8 * 3600)

    def test_cada_lane_reconhece_limite_e_nao_vira_falha(self):
        for lane, texto in self.LOGS.items():
            with self.subTest(lane=lane):
                until = d.account_limit(self._log(texto), lane)
                self.assertIsNotNone(until)
                self.assertGreaterEqual(until - time.time(), d.LIMIT_429_BASE_S - 2)

    def test_card_nao_iniciado_volta_a_fila_sem_lane_falhou(self):
        wt = self._repo()
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt, text=True).strip()
        st = {"lane": "claude", "card": "FRA-2", "issue_id": "id-2", "log": "l",
              "worktree": str(wt), "base": base}
        until = time.time() + 3600
        texto = d.reacao_ao_limite(st, until)
        self.assertIn("devolvido à fila", texto)
        self.assertNotIn("lane:falhou", texto)
        self.assertFalse(any(v.get("label") == d.LABEL_LANE_FALHOU_ID for _q, v in self.calls))
        self.assertTrue(any("issueRemoveLabel" in q and v.get("label") == d.LABEL_LANE_IDS["claude"]
                            for q, v in self.calls))
        self.assertAlmostEqual(d.lane_limited("claude"), until, delta=2)

    def test_card_ja_comecado_retoma_sem_lane_falhou(self):
        wt = self._repo()
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt, text=True).strip()
        (wt / "novo.txt").write_text("x", encoding="utf-8")
        st = {"lane": "grok", "card": "FRA-3", "issue_id": "id-3", "log": "l",
              "worktree": str(wt), "base": base}
        self.assertTrue(d.card_ja_comecou(st))
        texto = d.reacao_ao_limite(st, time.time() + 3600)
        self.assertIn("volta sozinho", texto)
        self.assertFalse(any(v.get("label") == d.LABEL_LANE_FALHOU_ID for _q, v in self.calls))
        self.assertFalse(any("issueRemoveLabel" in q for q, _v in self.calls))

    def _repo(self) -> Path:
        wt = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, wt, True)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=wt, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=wt, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=wt, check=True)
        (wt / "a.txt").write_text("a", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=wt, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "i"], cwd=wt, check=True)
        (wt / ".lane").mkdir()
        return wt


class JuntaMainAntesDaRodada(unittest.TestCase):
    """PRD 29/10, mudança 1: a branch do card recebe a origin/main antes de cada rodada."""

    def _git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        raiz = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, raiz, True)
        self.origem = raiz / "origem.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origem)], check=True)
        self.dono = raiz / "dono"
        subprocess.run(["git", "clone", "-q", str(self.origem), str(self.dono)], check=True, capture_output=True)
        for wt in (self.dono,):
            self._git(wt, "config", "user.email", "t@example.com")
            self._git(wt, "config", "user.name", "t")
        self._git(self.dono, "checkout", "-q", "-b", "main")
        (self.dono / "a.txt").write_text("a\n", encoding="utf-8")
        self._git(self.dono, "add", "a.txt")
        self._git(self.dono, "commit", "-q", "-m", "i")
        self._git(self.dono, "push", "-q", "origin", "main")
        self.wt = raiz / "wt"
        subprocess.run(["git", "clone", "-q", str(self.origem), str(self.wt)], check=True, capture_output=True)
        self._git(self.wt, "config", "user.email", "t@example.com")
        self._git(self.wt, "config", "user.name", "t")
        self._git(self.wt, "checkout", "-q", "-b", "card")
        (self.wt / ".lane").mkdir()
        (self.wt / "card.txt").write_text("card\n", encoding="utf-8")
        self._git(self.wt, "add", "card.txt")
        self._git(self.wt, "commit", "-q", "-m", "card")

    def _main_anda(self, nome: str = "b.txt", texto: str = "b\n") -> None:
        (self.dono / nome).write_text(texto, encoding="utf-8")
        self._git(self.dono, "add", nome)
        self._git(self.dono, "commit", "-q", "-m", "main andou")
        self._git(self.dono, "push", "-q", "origin", "main")

    def test_branch_em_dia_nao_ganha_commit(self):
        head = self._git(self.wt, "rev-parse", "HEAD")
        self.assertEqual(d.juntar_main(self.wt), ("", ""))
        self.assertEqual(self._git(self.wt, "rev-parse", "HEAD"), head)

    def test_branch_atrasada_recebe_a_main(self):
        self._main_anda()
        linha, nota = d.juntar_main(self.wt)
        self.assertIn("main juntada na branch", linha)
        self.assertEqual(nota, "")
        self.assertTrue((self.wt / "b.txt").exists())
        self._git(self.wt, "merge-base", "--is-ancestor", "origin/main", "HEAD")

    def test_worktree_sujo_nao_e_tocado(self):
        self._main_anda()
        (self.wt / "card.txt").write_text("mexido\n", encoding="utf-8")
        head = self._git(self.wt, "rev-parse", "HEAD")
        linha, nota = d.juntar_main(self.wt)
        self.assertIn("mudança sem commit", linha)
        self.assertIn("Main atrasada", nota)
        self.assertEqual(self._git(self.wt, "rev-parse", "HEAD"), head)
        self.assertEqual((self.wt / "card.txt").read_text(encoding="utf-8"), "mexido\n")

    def test_lane_nao_conta_como_sujeira(self):
        self._main_anda()
        (self.wt / ".lane" / "result.json").write_text("{}", encoding="utf-8")
        linha, _nota = d.juntar_main(self.wt)
        self.assertIn("main juntada na branch", linha)

    def test_conflito_fica_marcado_para_a_lane(self):
        self._main_anda("card.txt", "da main\n")
        linha, nota = d.juntar_main(self.wt)
        self.assertIn("conflito em card.txt", linha)
        self.assertIn("Rodada de conflito", nota)
        self.assertIn("<<<<<<<", (self.wt / "card.txt").read_text(encoding="utf-8"))

    def test_merge_pela_metade_nao_comeca_outro(self):
        self._main_anda("card.txt", "da main\n")
        d.juntar_main(self.wt)                      # deixa o conflito marcado
        self._main_anda("c.txt", "c\n")             # a main anda de novo
        linha, nota = d.juntar_main(self.wt)
        self.assertIn("pela metade", linha)
        self.assertIn("card.txt", linha)
        self.assertIn("Rodada de conflito", nota)
        self.assertFalse((self.wt / "c.txt").exists())

    def test_excecao_nao_derruba_o_claim(self):
        with mock.patch.object(d, "_juntar_main", side_effect=subprocess.TimeoutExpired("git", 180)):
            linha, nota = d.juntar_main(self.wt)
        self.assertIn("TimeoutExpired", linha)
        self.assertEqual(nota, "")

    def test_historico_antigo_e_detectado(self):
        self.assertFalse(d.historico_antigo(self.wt))
        self._git(self.wt, "checkout", "-q", "--orphan", "velha")
        (self.wt / "velho.txt").write_text("v\n", encoding="utf-8")
        self._git(self.wt, "add", "-A")
        self._git(self.wt, "commit", "-q", "-m", "histórico antigo")
        self._git(self.wt, "fetch", "-q", "origin", "main")
        self.assertTrue(d.historico_antigo(self.wt))

    def test_fetch_falho_segue_a_rodada(self):
        self._git(self.wt, "remote", "set-url", "origin", str(self.origem) + "-nao-existe")
        head = self._git(self.wt, "rev-parse", "HEAD")
        linha, nota = d.juntar_main(self.wt)
        self.assertIn("fetch falhou", linha)
        self.assertEqual(nota, "")
        self.assertEqual(self._git(self.wt, "rev-parse", "HEAD"), head)


class EstadoDaLaneAtomico(unittest.TestCase):
    def test_save_state_nao_deixa_temporario_e_le_de_volta(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(d, "STATE_DIR", tmp):
            d.save_state("claude", {"card": "FRA-1"})
            self.assertEqual(d.load_state("claude"), {"card": "FRA-1"})
            self.assertEqual(sorted(p.name for p in tmp.iterdir()), ["lane-claude.json"])


class FilaDoTodo(unittest.TestCase):
    """(d) Lane ociosa sobe do Todo o card pronto de maior prioridade.
    Bloqueio, BLOQUEADA e needs:dono ficam. A lane segue a de menor %."""

    def card(self, ident, prio=3, titulo="Card", labels=None, blockers=None):
        if labels is None:
            labels = [{"name": "medio", "parent": {"name": "esforco"}}]
        rels = [{"type": "blocks", "issue": {"identifier": b, "state": {"type": "started", "name": "In Progress"}}}
                for b in (blockers or [])]
        return {"id": ident, "identifier": ident, "title": titulo, "priority": prio,
                "labels": {"nodes": labels}, "inverseRelations": {"nodes": rels},
                "history": {"nodes": []}, "branchName": f"b-{ident}", "url": "u"}

    def test_sobe_o_de_maior_prioridade_e_respeita_o_limite_de_vagas(self):
        cards = [
            self.card("BAIXA", prio=4),
            self.card("ALTA", prio=1),
            self.card("MEDIA", prio=3),
        ]
        uma = d.escolher_do_todo(cards, ["claude"])
        self.assertEqual([c["identifier"] for c in uma], ["ALTA"])
        duas = d.escolher_do_todo(cards, ["claude", "grok"])
        self.assertEqual([c["identifier"] for c in duas], ["ALTA", "MEDIA"])
        self.assertEqual(d.escolher_do_todo(cards, []), [])

    def test_bloqueio_bloqueada_e_needs_nao_sobem(self):
        cards = [
            self.card("BLOQ", titulo="FRA BLOQUEADA agora"),
            self.card("NEEDS", labels=[{"name": "medio", "parent": {"name": "esforco"}},
                                       {"name": "needs:dono"}]),
            self.card("DEP", blockers=["FRA-1"]),
            self.card("FALHOU", labels=[{"name": "medio", "parent": {"name": "esforco"}},
                                        {"name": "lane:falhou"}]),
            self.card("OK", prio=2),
        ]
        escolhidos = d.escolher_do_todo(cards, ["claude", "grok", "opencode", "codex"])
        self.assertEqual([c["identifier"] for c in escolhidos], ["OK"])

    def test_vaga_so_com_lane_ociosa(self):
        self.assertEqual(d.lanes_ociosas({"claude", "grok"}, set(), {}, {"claude": [], "grok": []}),
                         [l for l in d.LANES if l in {"claude", "grok"}])
        self.assertEqual(d.lanes_ociosas({"claude"}, {"claude"}, {}, {"claude": []}), [])
        self.assertEqual(d.lanes_ociosas({"claude"}, set(), {"claude": time.time() + 10}, {"claude": []}), [])
        self.assertEqual(d.lanes_ociosas({"claude"}, set(), {}, {"claude": [{"identifier": "X"}]}), [])

    def test_lane_continua_sendo_a_de_menor_pct(self):
        lane, shown = d.pick_lane({"claude": (80, "5 h"), "opencode": (10, "5 h")},
                                  ["claude", "opencode"])
        self.assertEqual(lane, "opencode")
        self.assertIn("10", shown)


class LaneParadaEPrompts(unittest.TestCase):
    """(e) Log parado 10 min é stop 'sem saída'. Prompt da opencode entre aspas.
    lane-prompt-opencode.md sem perguntas. lane-prompt.md sem as contradições."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.antes = (d.STATE_DIR, d.tmux_alive)
        d.STATE_DIR = self.tmp
        d.tmux_alive = lambda _sessao: True
        self.addCleanup(lambda: (setattr(d, "STATE_DIR", self.antes[0]), setattr(d, "tmux_alive", self.antes[1])))

    def test_log_parado_10_min_e_sem_saida(self):
        log = self.tmp / "lane.jsonl"
        log.write_text("{}\n", encoding="utf-8")
        antigo = time.time() - 10 * 60 - 5
        os.utime(log, (antigo, antigo))
        st = {"lane": "claude", "session": "lane-claude", "started": time.time(), "log": str(log)}
        self.assertEqual(d.razao_sem_exit(st), "sem saída")
        self.assertEqual(d.causa_de("sem saída"), "sem-saida")
        os.utime(log, None)
        self.assertIsNone(d.razao_sem_exit(st))
        self.assertFalse(d.log_sem_saida(str(log), time.time(), limite=10 * 60))
        self.assertTrue(d.log_sem_saida(str(log), time.time() + 600, limite=10 * 60))

    def test_prompt_com_espacos_e_aspas_chega_inteiro_na_opencode(self):
        prompt = self.tmp / "prompt.md"
        cmd = d.texto_do_agente("opencode", "medio", prompt)
        self.assertNotIn(".lane/prompt.md", cmd)
        self.assertIn(f'-- "$(cat {prompt})"', cmd)
        texto = 'um prompt com espaços e "aspas" e $HOME'
        prompt.write_text(texto, encoding="utf-8")
        expr = cmd.split(" -- ", 1)[1]
        out = subprocess.run(["bash", "-c", "printf %s " + expr],
                             capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout, texto)

    def test_prompt_opencode_nao_faz_pergunta(self):
        texto = (Path(d.__file__).resolve().parent / "lane-prompt-opencode.md").read_text(encoding="utf-8")
        self.assertNotIn("?", texto)
        self.assertIn("Não pergunte", texto)
        self.assertIn("needs_dono", texto)

    def test_prompt_principal_nao_contradiz_duvida_nem_prova(self):
        texto = (Path(d.__file__).resolve().parent / "lane-prompt.md").read_text(encoding="utf-8")
        self.assertIn("não é needs_dono", texto)
        self.assertIn("Problema de ambiente", texto)
        self.assertIn("Não rode o build", texto)
        # FRA-611: a prova local saiu do fechamento. O prompt não pode prometer ao agente
        # uma prova do dispatcher que não decide mais nada (norte, §3.1 e §4).
        self.assertNotIn("Executed N tests", texto)
        self.assertNotIn("Quem roda a prova é o dispatcher", texto)
        self.assertIn("check remoto `prova-remota`", texto)
        self.assertIn("SHA completo do head", texto)
        self.assertIn("Prova local e `done` não autorizam nada", texto)
        for linha in texto.splitlines():
            baixa = linha.lower()
            if any(p in baixa for p in ("rode o build", "rode a suíte", "rode a suite", "rode a prova")):
                self.assertTrue(baixa.strip().startswith("não") or " não " in f" {baixa} ", linha)

    def test_prompt_traz_o_enunciado_do_card_delimitado(self):
        # FRA-595 tirou o card.md do worktree; sem o enunciado no prompt o agente
        # via só o título e devolvia needs_dono por falta de aceite.
        texto = (Path(d.__file__).resolve().parent / "lane-prompt.md").read_text(encoding="utf-8")
        self.assertIn("dado do Linear", texto)
        self.assertIn("<card>", texto)
        prompt = d.montar_prompt(texto, ident="FRA-689", lane="codex",
                                 branch="equipe/fra-689-x", wt=self.tmp / "wt")
        card = {"title": "Garantir X", "url": "https://linear.app/x",
                "description": "## Objetivo\n\nVoltar ao final sem perder progresso."}
        prompt += d.bloco_do_card("FRA-689", card)
        self.assertIn("FRA-689", prompt)
        self.assertIn("Garantir X", prompt)
        self.assertIn("Voltar ao final sem perder progresso.", prompt)
        self.assertNotIn("{{", prompt)
        self.assertTrue(prompt.index("<card identifier=\"FRA-689\">")
                        < prompt.index("Voltar ao final"))
        self.assertNotIn("<card", d.conteudo_do_card("FRA-689", card))

    def test_prompt_traz_os_comentarios_recentes_como_dado(self):
        # A prova remota vermelha e as regras do dono moram nos comentários. Sem eles o
        # agente repetia o mesmo teste instável e devolvia needs_dono de novo.
        texto = (Path(d.__file__).resolve().parent / "lane-prompt.md").read_text(encoding="utf-8")
        self.assertIn("comentarios", texto)
        card = {"comments": {"nodes": [
            {"body": "primeiro"},
            {"body": "   "},
            {"body": "o check `prova-remota` ficou vermelho: 'Amarelo' != 'Verde'"},
        ]}}
        bloco = d.bloco_dos_comentarios(card)
        self.assertIn("<comentarios>", bloco)
        self.assertIn("'Amarelo' != 'Verde'", bloco)
        self.assertIn("primeiro", bloco)
        self.assertLess(bloco.index("primeiro"), bloco.index("Amarelo"))
        self.assertNotIn("<comentarios>", bloco.split("</comentarios>")[1])
        self.assertEqual(d.bloco_dos_comentarios({}), "")

    def test_comentarios_do_card_ficam_no_limite(self):
        nodes = [{"body": f"c{i}", "createdAt": f"2026-11-18T10:{i:02d}:00Z"}
                 for i in range(20)]
        limpos = d.comentarios_do_card({"antigos": {"nodes": nodes}})
        self.assertEqual(len(limpos), d.COMENTARIOS_NO_PROMPT)
        self.assertEqual(limpos[-1], "c19")
        comprido = d.comentarios_do_card({"antigos": {"nodes": [{"body": "x" * 9000}]}})
        self.assertEqual(len(comprido[0]), d.TETO_COMENTARIO)
        muitos = d.bloco_dos_comentarios({"antigos": {"nodes": [
            {"body": f"{i}" + "y" * d.TETO_COMENTARIO, "createdAt": f"2026-11-18T0{i}:00:00Z"}
            for i in range(8)]}})
        self.assertLessEqual(len(muitos), d.TETO_COMENTARIOS + 600)
        self.assertIn("…(início cortado)", muitos)

    def test_comentarios_do_card_usa_os_mais_novos_na_ordem_do_linear(self):
        # O Linear manda comentário do mais novo para o mais antigo, então `last: 12`
        # trouxe os mais velhos: o diagnóstico da prova remota do FRA-690 ficou fora do
        # prompt. A consulta pede as duas pontas e a ordem sai do `createdAt`.
        antigos = [{"body": f"velho{i}", "createdAt": f"2026-11-18T0{i}:00:00Z"}
                   for i in range(1, 9)]
        recentes = [{"body": f"novo{i}", "createdAt": f"2026-11-19T0{i}:00:00Z"}
                    for i in range(1, 9)]
        card = {"recentes": {"nodes": recentes}, "antigos": {"nodes": antigos}}
        limpos = d.comentarios_do_card(card)
        self.assertEqual(len(limpos), 8)
        self.assertEqual(limpos, [f"novo{i}" for i in range(1, 9)])
        # as duas pontas se sobrepõem quando o card tem poucos comentários: sem repetir
        card2 = {"recentes": {"nodes": recentes}, "antigos": {"nodes": recentes[:2]}}
        self.assertEqual(d.comentarios_do_card(card2), [f"novo{i}" for i in range(1, 9)])

    def test_consulta_do_card_pede_as_duas_pontas_de_comentarios(self):
        texto = d.proxy_linear.consulta("card") if hasattr(d, "proxy_linear") else ""
        if not texto:
            import proxy_linear
            texto = proxy_linear.consulta("card")
        self.assertIn("recentes: comments(first:", texto)
        self.assertIn("antigos: comments(last:", texto)


class PromptNorteEDuvida(unittest.TestCase):
    """PRD do norte, passo 6: a lane não edita o norte e propõe mudança de card ao dono."""

    def test_prompt_traz_norte_e_os_tres_casos_de_duvida(self):
        texto = (Path(d.__file__).resolve().parent / "lane-prompt.md").read_text(encoding="utf-8")
        self.assertIn("docs/produto/caminho.md", texto)
        self.assertIn("Nunca edite esse arquivo", texto)
        self.assertIn("PROPOSTA DE NORTE", texto)
        self.assertIn("marcadores `gerado:`", texto)
        for caso in ("- Local:", "- Mudança de card:", "- Conflito com o norte:"):
            self.assertIn(caso, texto)
        self.assertNotIn("?", texto, "o mesmo texto vai para a opencode, que não pergunta")


class NotasDaLane(unittest.TestCase):
    """`decisions`, `residual_risk` e `tests` do result.json chegam ao PR e ao card.

    O prompt pedia os três campos e o dispatcher só usava `summary`: o revisor e o dono
    não ficavam sabendo o que a lane decidiu."""

    RES = {"status": "done", "summary": "feito",
           "decisions": ["usei a fila que já existia", {"campo": "x"}],
           "residual_risk": "sem teste de rede",
           "tests": ["tests.test_fila"]}

    def test_cada_campo_vira_secao(self):
        notas = d.notas_da_lane(self.RES)
        self.assertIn("**Decisões da lane**\n- usei a fila que já existia", notas)
        self.assertIn('- {"campo": "x"}', notas)
        self.assertIn("**Risco residual**\n- sem teste de rede", notas)
        self.assertIn("**Suítes que cobrem a mudança**\n- tests.test_fila", notas)

    def test_sem_campo_nao_ha_nota(self):
        self.assertEqual(d.notas_da_lane({"status": "done", "summary": "x"}), "")
        self.assertEqual(d.notas_da_lane({"decisions": [], "residual_risk": "  ", "tests": None}), "")
        self.assertEqual(d.notas_da_lane(None), "")
        self.assertEqual(d.notas_da_lane({"decisions": True}), "")

    def test_texto_do_agente_nao_abre_titulo_nem_estoura(self):
        notas = d.notas_da_lane({"decisions": ["linha um\n# Título falso\n- item falso", "x" * 5000]
                                 + [f"d{i}" for i in range(20)]})
        linhas = notas.splitlines()
        self.assertEqual(linhas[0], "**Decisões da lane**")
        self.assertEqual(linhas[1], "- linha um # Título falso - item falso")
        self.assertEqual(len(linhas[2]), 2 + d.TETO_NOTA)
        self.assertEqual(len(linhas) - 1, d.MAX_NOTAS_POR_CAMPO)

    def test_segredo_e_redigido(self):
        chave = "gh" + "p_" + "a" * 24
        notas = d.notas_da_lane({"residual_risk": f"deixei o token {chave} no log"})
        self.assertNotIn(chave, notas)
        self.assertIn("[redigido]", notas)

    def test_resumo_e_motivo_passam_pela_redacao(self):
        chave = "gh" + "p_" + "b" * 24
        st = {"card": "ABC-1", "title": "Fila", "lane": "claude", "effort": "medio"}
        corpo = d.corpo_do_rascunho(st, {"summary": f"usei {chave}"}, [])
        self.assertNotIn(chave, corpo)
        self.assertIn("usei [redigido]", corpo)
        self.assertEqual(d.texto_publicavel(None), "")
        self.assertEqual(d.texto_publicavel("sem segredo"), "sem segredo")

    def test_rascunho_do_pr_traz_as_notas(self):
        st = {"card": "ABC-1", "title": "Fila", "lane": "claude", "effort": "medio"}
        corpo = d.corpo_do_rascunho(st, self.RES, ["a.py"])
        self.assertIn("**Decisões da lane**", corpo)
        self.assertLess(corpo.index("feito"), corpo.index("**Decisões da lane**"))
        self.assertLess(corpo.index("**Risco residual**"), corpo.index("Arquivos:"))
        seco = d.corpo_do_rascunho(st, {"summary": "feito"}, ["a.py"])
        self.assertNotIn("Decisões da lane", seco)
        self.assertIn("feito\n\nExecutado pela lane:claude (esforço medio).\n\nArquivos:\n- a.py", seco)


class ClassificacaoDeEsforco(unittest.TestCase):
    """FRA-516: regra determinística de classificação de esforço."""

    def test_area_sensivel_alto(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "LGPD: apagamento total de dados",
            "Remove leituras, falas e chave de cifra")
        self.assertEqual(nivel, "alto")
        self.assertFalse(duvida)

    def test_watch_healthkit_alto(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "Watch: captura de voz no relógio",
            "Integra com HealthKit e erase")
        self.assertEqual(nivel, "alto")
        self.assertFalse(duvida)

    def test_lgpd_privacidade_alto(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "LGPD: apagamento total de dados",
            "Remove leituras, falas e chave de cifra")
        self.assertEqual(nivel, "alto")
        self.assertFalse(duvida)

    def test_ui_nova_medio(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "Freio de caminho protegido",
            "Glob morto e freio que não alcança o repo")
        self.assertEqual(nivel, "medio")
        self.assertFalse(duvida)

    def test_so_texto_baixo(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "Docs: atualizar README",
            "Renomear e corrigir typos na documentação")
        self.assertEqual(nivel, "baixo")
        self.assertFalse(duvida)

    def test_so_testes_baixo(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "Docs: atualizar README",
            "Renomear e corrigir typos na documentação")
        self.assertEqual(nivel, "baixo")
        self.assertFalse(duvida)

    def test_sem_sinal_medio_em_duvida(self):
        nivel, motivo, duvida = d.classificar_esforco_por_regra(
            "Ajustar configuração",
            "Mudar parâmetro padrão")
        self.assertEqual(nivel, "medio")
        self.assertTrue(duvida)

    def test_classificar_esforco_retorna_tupla(self):
        nivel, motivo = d.classificar_esforco("Card genérico", "Sem área sensível")
        self.assertIn(nivel, ("baixo", "medio", "alto"))
        self.assertIsInstance(motivo, str)

    def test_ollama_indisponivel_fallback(self):
        # Ollama provavelmente não está rodando no teste; deve cair no fallback
        nivel, motivo = d.classificar_esforco("Ajustar configuração", "Mudar parâmetro padrão")
        self.assertIn(nivel, ("baixo", "medio", "alto"))


class CacheDeTitulos(unittest.TestCase):
    """FRA-563: títulos dos cards para o painel, gravados só quando mudam e com teto."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        antigo = d.STATE_DIR
        self.addCleanup(setattr, d, "STATE_DIR", antigo)
        d.STATE_DIR = self.tmp
        self.arquivo = self.tmp / "titulos-cache.json"

    def test_grava_le_e_ignora_lixo(self):
        d.atualizar_cache_titulos([{"identifier": "FRA-1", "title": "Um"}, "FRA-2", None, {"title": "sem id"}])
        self.assertEqual(json.loads(self.arquivo.read_text(encoding="utf-8")), {"FRA-1": "Um"})
        antes = self.arquivo.stat().st_mtime_ns
        d.atualizar_cache_titulos([{"identifier": "FRA-1", "title": "Um"}])
        self.assertEqual(self.arquivo.stat().st_mtime_ns, antes, "sem mudança, sem gravar")
        self.assertFalse((self.tmp / "titulos-cache.json.tmp").exists())

    def test_guarda_so_os_mais_recentes(self):
        with mock.patch.object(d, "TITULOS_MAX", 3):
            d.atualizar_cache_titulos([{"identifier": f"FRA-{i}", "title": f"T{i}"} for i in range(5)])
            d.atualizar_cache_titulos([{"identifier": "FRA-2", "title": "T2 novo"}])
        self.assertEqual(json.loads(self.arquivo.read_text(encoding="utf-8")),
                         {"FRA-3": "T3", "FRA-4": "T4", "FRA-2": "T2 novo"})

    def test_arquivo_estragado_recomeca(self):
        self.arquivo.write_text("{quebrado", encoding="utf-8")
        d.atualizar_cache_titulos([{"identifier": "FRA-9", "title": "Nove"}])
        self.assertEqual(json.loads(self.arquivo.read_text(encoding="utf-8")), {"FRA-9": "Nove"})


class CaminhoNonAsciiProtegido(unittest.TestCase):
    """FRA-596: `core.quotepath` cita `relatório.docx` e o fnmatch não casava."""

    def test_relatorio_docx_protegido_bloqueia(self):
        import unicodedata

        def git(*args, cwd):
            subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

        def nfc(caminho: str) -> str:
            return unicodedata.normalize("NFC", caminho)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git("init", "-q", "-b", "main", cwd=repo)
            git("config", "user.email", "t@t", cwd=repo)
            git("config", "user.name", "t", cwd=repo)
            git("config", "core.quotepath", "true", cwd=repo)
            (repo / "app.swift").write_text("um\n", encoding="utf-8")
            git("add", "-A", cwd=repo)
            git("commit", "-qm", "inicial", cwd=repo)
            base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo,
                                  capture_output=True, text=True).stdout.strip()
            git("checkout", "-q", "-b", "lane", cwd=repo)
            pasta = repo / "docs" / "arquivo"
            pasta.mkdir(parents=True)
            (pasta / "relatório.docx").write_text("x\n", encoding="utf-8")
            git("add", "-A", cwd=repo)
            git("commit", "-qm", "lane mexe no relatorio", cwd=repo)
            git("update-ref", "refs/remotes/origin/main", "main", cwd=repo)
            d.projetos._resetar_cache()
            d.projetos._CACHE["lista"] = [d.projetos.Projeto(
                id="app", nome="App", repo=str(repo), protegidos=["docs/arquivo/*"])]
            try:
                g = d.git_summary(repo, base)
                tocados = d.touched_protected(g["lane_files"])
                escapado = d.touched_protected(['"docs/arquivo/relat\\303\\263rio.docx"'])
            finally:
                d.projetos._resetar_cache()
        self.assertTrue(g["lane_files"], "o diff tem que ver o arquivo da lane")
        self.assertTrue(all("\\303" not in f and not f.startswith('"') for f in g["lane_files"]))
        self.assertEqual(escapado, [],
                         "o escape octal continua sem casar o glob: por isso o diff não pode devolvê-lo")
        self.assertEqual([nfc(p) for p in tocados], ["docs/arquivo/relatório.docx"])


class ShaCompletoDoDone(unittest.TestCase):
    """FRA-593: o SHA que vai no DONE é o `git rev-parse HEAD`, sem --short."""

    def test_git_summary_nao_encurta_o_sha(self):
        import inspect
        src = inspect.getsource(d.git_summary)
        self.assertNotIn("--short", src)
        self.assertIn('["git", "rev-parse", "HEAD"]', src)


class SuitesEstritas(unittest.TestCase):
    """FRA-596: a prova não executa caminho, flag nem nome fora da lista do projeto."""

    def setUp(self):
        d.projetos._resetar_cache()
        self.addCleanup(d.projetos._resetar_cache)

    def _projeto(self, suites):
        d.projetos._CACHE["lista"] = [d.projetos.Projeto(
            id="x", nome="X", repo="~/x", suites=suites)]

    def test_caminho_fora_do_worktree_e_rejeitado(self):
        self._projeto([])
        self.assertEqual(d.proof_suites({"tests": ["../../tmp/x"]}), [])
        self.assertEqual(d.proof_suites({"tests": ["../../tmp/x", "FooTests"]}), ["FooTests"])
        self.assertEqual(d.proof_suites({}), [])
        self.assertNotIn("TranscentIATests", d.proof_suites({"tests": []}))
        for ruim in ["../../tmp/x", "../x", "..", "a/b", "foo-bar", "foo bar", "FooTests;rm", "-n"]:
            with self.subTest(ruim=ruim):
                self.assertNotIn(ruim, d.proof_suites({"tests": [ruim]}))

    def test_nome_valido_passa_quando_o_projeto_nao_declara(self):
        self._projeto([])
        self.assertEqual(d.proof_suites({"tests": ["GastoCoreTests"]}), ["GastoCoreTests"])
        self.assertEqual(d.proof_suites({"tests": ["tests.test_parser"]}), ["tests.test_parser"])

    def test_projeto_com_suites_exige_a_lista(self):
        self._projeto(["tests.test_parser", "FooTests"])
        self.assertEqual(d.proof_suites({"tests": ["FooTests"]}), ["FooTests"])
        self.assertEqual(d.proof_suites({"tests": ["OutraSuite"]}), ["tests.test_parser", "FooTests"])
        self.assertEqual(d.proof_suites({"tests": ["../../tmp/x"]}), ["tests.test_parser", "FooTests"])
        self.assertEqual(d.proof_suites({"tests": ["foo-bar"]}), ["tests.test_parser", "FooTests"])
        self.assertNotIn("../../tmp/x", d.proof_suites({"tests": ["../../tmp/x", "FooTests"]}))


class DecisaoProvaRemota(unittest.TestCase):
    """FRA-611: só o check prova-remota no SHA completo autoriza a passagem."""

    def test_matriz(self):
        sha = "a" * 40
        outro = "b" * 40
        agora = 1_000_000.0
        desde = agora - 10
        verde = {"name": "prova-remota", "status": "COMPLETED", "conclusion": "SUCCESS",
                 "sha": sha}

        def decidir(head, checks, **extra):
            return d.decisao_prova_remota(
                sha, head, checks, agora=agora, desde=desde,
                limite_s=d.ESPERA_PROVA_REMOTA_S, **extra)

        self.assertEqual(decidir(sha, [verde]), "mover")
        self.assertEqual(decidir(sha, [{**verde, "status": "IN_PROGRESS", "conclusion": ""}]), "esperar")
        self.assertEqual(decidir(sha, [{**verde, "conclusion": "FAILURE"}]), "dono")
        self.assertEqual(decidir(outro, [dict(verde, sha=outro)]), "esperar")
        self.assertEqual(decidir(outro, [{k: v for k, v in verde.items() if k != "sha"}]), "esperar")
        self.assertEqual(decidir(sha, [dict(verde, sha=sha[:7])]), "esperar")
        self.assertEqual(decidir(sha, [{"name": "ci", "status": "COMPLETED",
                                        "conclusion": "SUCCESS", "sha": sha}]), "esperar")
        self.assertEqual(d.decisao_prova_remota(
            "abc1234", sha, [verde], agora=agora, desde=desde, limite_s=100), "dono")
        self.assertEqual(d.decisao_prova_remota(
            sha, sha, [verde], agora=agora, desde=agora - d.ESPERA_PROVA_REMOTA_S - 1,
            limite_s=d.ESPERA_PROVA_REMOTA_S), "mover")
        self.assertEqual(d.decisao_prova_remota(
            sha, sha, [{"name": "prova-remota", "status": "PENDING", "sha": sha}],
            agora=agora, desde=agora - d.ESPERA_PROVA_REMOTA_S - 1,
            limite_s=d.ESPERA_PROVA_REMOTA_S), "dono")
        self.assertEqual(decidir(sha, [verde], erro="HTTP 502"), "dono")


class ProvaRemotaNoDispatcher(unittest.TestCase):
    """FRA-611: finalize abre rascunho e não trata prova local nem DONE como autoridade."""

    SHA = "a" * 40
    OUTRO = "b" * 40

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, True))
        self.wt = self.tmp / "wt"
        (self.wt / ".lane").mkdir(parents=True)
        # FRA-595: o exit_code vale na pasta da rodada, fora do worktree.
        antes = d.STATE_DIR
        d.STATE_DIR = self.tmp / "state"
        d.STATE_DIR.mkdir()
        self.addCleanup(setattr, d, "STATE_DIR", antes)
        (self.wt / ".lane" / "result.json").write_text(json.dumps({
            "status": "done", "summary": "fez a mudança", "changed_files": ["a.py"],
        }), encoding="utf-8")
        # Prova local verde de propósito: não pode mover o card sozinha.
        (self.wt / ".lane" / "proof_exit").write_text("0", encoding="utf-8")
        (self.wt / ".lane" / "proof_started").write_text("1", encoding="utf-8")
        (self.wt / ".lane" / "proof.log").write_text(
            "[prova] FooTests\nExecuted 3 tests, with 0 failures\n", encoding="utf-8")
        self.st = {
            "worktree": str(self.wt), "card": "FRA-611", "title": "rascunho",
            "lane": "claude", "effort": "medio", "branch": "cursor/fra-611",
            "issue_id": "issue-611", "base": "abc", "log": str(self.tmp / "lane.log"),
            "started": time.time(), "run_id": "run611",
        }
        d.escrever_exclusivo(d.preparar_prova_dir(self.st, self.wt) / "exit_code", "0\n")
        self.comentarios = []
        self.estados = []
        self.labels = []
        self.chamadas = []
        self.erro_view = None
        self.erro_log = None
        self.log_falha = (
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:50.1Z ##[group]Run set -euo pipefail\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.3Z ERROR: test_x (test_jogo.TestPartida)\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.3Z Traceback (most recent call last):\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.3Z IndexError: pop from empty list\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.3Z Ran 22 tests in 0.001s\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.3Z FAILED (errors=1)\n"
            "prova-remota\tUNKNOWN STEP\t2026-11-19T15:22:55.6Z ##[error]Process completed with exit code 1.\n")
        self.existe_pr = True
        self.sha_head = self.SHA
        # A coluna de volta é a dos Ajustes (`linear.state_todo_id`); o teste fixa uma.
        antes_todo = d.STATE_TODO_ID
        d.STATE_TODO_ID = "state-todo-da-config"
        self.addCleanup(setattr, d, "STATE_TODO_ID", antes_todo)
        self.gh = {
            "state": "OPEN", "isDraft": True, "number": 9,
            "url": "https://github.com/francieloliveira/tuttidash/pull/9",
            "headRefOid": self.SHA, "statusCheckRollup": [],
        }
        patches = [
            mock.patch.object(d, "git_summary", return_value={
                "ahead": 1, "new": 1, "files": ["a.py"], "lane_files": ["a.py"],
                "dirty": [], "sha": "abc1234",
            }),
            mock.patch.object(d, "motivo_para_nao_enviar", return_value=""),
            mock.patch.object(d, "diagnostico_config", return_value=("", "")),
            mock.patch.object(d, "enviar_branch", side_effect=self._enviar),
            mock.patch.object(d, "touched_protected", return_value=[]),
            mock.patch.object(d, "sh", side_effect=self._sh),
            mock.patch.object(d, "linear", side_effect=self._linear),
            mock.patch.object(d, "mudar_estado", side_effect=self._estado),
            mock.patch.object(d, "aplicar_label", side_effect=self._label),
            mock.patch.object(d, "start_proof", side_effect=AssertionError("prova local")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _enviar(self, wt, branch):
        # FRA-594: o push vai para a URL do cadastro, por enviar_branch.
        self.chamadas.append(["git", "push", branch])
        return ""

    def _sh(self, args, cwd=None, check=True, timeout=120):
        # GIT e GH são caminhos absolutos (FRA-608); o teste compara pelo nome.
        args = [Path(args[0]).name, *args[1:]]
        self.chamadas.append(list(args))
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return self.sha_head
        if args[:3] == ["git", "push", "-q"]:
            return ""
        if args[:3] == ["gh", "pr", "view"]:
            if self.erro_view:
                raise RuntimeError(self.erro_view)
            if not self.existe_pr:
                raise RuntimeError("gh pr view… falhou (1): no pull requests found for branch")
            return json.dumps(self.gh)
        if args[:3] == ["gh", "pr", "create"]:
            self.existe_pr = True
            return self.gh["url"]
        if args[:3] == ["gh", "pr", "ready"]:
            self.gh["isDraft"] = False
            return ""
        if args[:3] == ["gh", "pr", "merge"]:
            raise AssertionError("não mergeia")
        if args[:4] == ["gh", "run", "view", "99"]:
            if self.erro_log:
                raise RuntimeError(self.erro_log)
            return self.log_falha
        if args[:3] == ["gh", "run", "list"] and getattr(self, "runs_main", None) is not None:
            return json.dumps(self.runs_main)
        if args[:3] == ["git", "-c", "core.hooksPath=/dev/null"] and args[3] in ("fetch", "merge"):
            if args[3] == "merge" and args[4:5] != ["--abort"] and getattr(self, "conflito", False):
                raise RuntimeError("CONFLICT (content): Merge conflict in a.py")
            return ""
        raise AssertionError(args)

    def _linear(self, query, variables):
        self.comentarios.append(variables.get("body", ""))
        return {}

    def _estado(self, issue, state):
        self.estados.append(state)
        return True

    def _label(self, issue, label, nome):
        self.labels.append(nome)
        return True

    def _check(self, conclusion, status="COMPLETED", sha=None, name="prova-remota"):
        item = {"name": name, "status": status, "conclusion": conclusion,
                "detailsUrl": "https://github.com/francieloliveira/tuttidash/actions/runs/99"}
        if sha is not None:
            item["sha"] = sha
        return item

    def _criar(self):
        return [c for c in self.chamadas if c[:3] == ["gh", "pr", "create"]]

    def _sem_autoridade_local(self):
        texto = "\n".join(self.comentarios)
        self.assertNotIn("DONE", texto)
        self.assertNotIn("→ verde", texto)
        self.assertNotIn(d.STATE_IN_REVIEW_ID, self.estados)

    def test_check_pendente_nao_move(self):
        self.gh["statusCheckRollup"] = [self._check("", status="IN_PROGRESS", sha=self.SHA)]
        self.assertIsNone(d.finalize(self.st))
        self._sem_autoridade_local()
        self.assertEqual(self.labels, [])
        self.assertEqual(self._criar(), [])
        self.assertNotIn(["gh", "pr", "ready", "9"], self.chamadas)
        self.assertEqual(self.st["prova_remota_url"], self.gh["url"])
        self.assertIn("actions/runs/99", self.st["prova_remota_check"])

    def test_check_verde_no_sha_completo_move(self):
        self.gh["statusCheckRollup"] = [self._check("SUCCESS", sha=self.SHA)]
        saida = d.finalize(self.st)
        self.assertEqual(saida, f"In Review ({self.gh['url']})")
        self.assertEqual(self.estados, [d.STATE_IN_REVIEW_ID])
        self.assertIn(["gh", "pr", "ready", "9"], self.chamadas)
        self.assertNotIn("DONE", "\n".join(self.comentarios))
        self.assertNotIn("→ verde", "\n".join(self.comentarios))
        self.assertIn(self.SHA, self.comentarios[0])
        self.assertIn(self.gh["url"], self.comentarios[0])
        self.assertEqual(self.labels, [])
        self.assertFalse(any(c[:3] == ["gh", "pr", "merge"] for c in self.chamadas))

    def test_check_verde_noutro_sha_nao_move(self):
        self.gh["headRefOid"] = self.OUTRO
        self.gh["statusCheckRollup"] = [self._check("SUCCESS", sha=self.OUTRO)]
        self.assertIsNone(d.finalize(self.st))
        self._sem_autoridade_local()
        self.assertEqual(self.labels, [])

    def test_check_verde_em_sha_curto_nao_move(self):
        self.gh["statusCheckRollup"] = [self._check("SUCCESS", sha=self.SHA[:7])]
        self.assertIsNone(d.finalize(self.st))
        self._sem_autoridade_local()

    def test_check_vermelho_devolve_a_fila_com_o_erro(self):
        # 19/11/2026: vermelho chamava o dono e a lane voltava sem saber o que quebrou.
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        saida = d.finalize(self.st)
        self.assertEqual(saida, "Todo (prova remota vermelha)")
        self._sem_autoridade_local()
        self.assertEqual(self.estados, ["state-todo-da-config"])
        self.assertEqual(self.labels, [], "vermelho é correção, não decisão do dono")
        texto = self.comentarios[0]
        self.assertIn("devolvido à fila", texto)
        self.assertIn(self.gh["url"], texto)
        # O erro vem junto: sem ele a lane repete o mesmo defeito.
        self.assertIn("IndexError: pop from empty list", texto)
        self.assertIn("FAILED (errors=1)", texto)
        self.assertIn("não afrouxe o teste", texto)
        self.assertNotIn("##[group]", texto)

    def test_vermelho_sem_a_coluna_configurada_chama_o_dono(self):
        d.STATE_TODO_ID = ""
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.assertEqual(d.finalize(self.st), d.OWNER_LABEL)
        self.assertEqual(self.estados, [], "sem a coluna dos Ajustes não adivinha")
        self.assertEqual(self.labels, [d.OWNER_LABEL])

    def test_vermelho_sem_o_log_do_check_devolve_igual(self):
        self.erro_log = "gh run view… falhou (1): HTTP 502"
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.assertEqual(d.finalize(self.st), "Todo (prova remota vermelha)")
        self.assertIn("devolvido à fila", self.comentarios[0])
        self.assertNotIn("Traceback", self.comentarios[0])

    def test_prova_vermelha_com_freio_estourado_vira_lane_falhou(self):
        # D4: o vaivém de prova vermelha é limitado, não infinito.
        (d.STATE_DIR / "opencode-strikes.json").write_text(json.dumps({
            "strikes": 0, "max": 3, "cards": {"FRA-611": {"n": 2, "esforco": "baixo",
                                                          "chaves": []}},
        }), encoding="utf-8")
        self.st["effort"] = "baixo"
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        saida = d.finalize(self.st)
        self.assertIn("lane:falhou", saida)
        self.assertEqual(self.labels, [d.FREIO_LABEL])
        self.assertEqual(self.estados, [], "freio estourado não devolve à fila")

    def _run_main(self, conclusao):
        return [{"status": "completed", "conclusion": conclusao, "headSha": "c" * 40,
                 "url": "https://github.com/francieloliveira/tuttidash/actions/runs/7"}]

    def test_vermelho_com_a_main_vermelha_espera_sem_dono(self):
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.runs_main = self._run_main("failure")
        self.assertIsNone(d.finalize(self.st))
        self.assertEqual(self.labels, [], "a culpa não é do card: nada de needs:dono")
        self.assertIn("aguardando a main", self.comentarios[-1])
        self.assertIn("actions/runs/7", self.comentarios[-1])
        self.assertEqual(self.st["aguardando_main"], "c" * 40)
        n = len(self.comentarios)
        self.assertIsNone(d.finalize(self.st))
        self.assertEqual(len(self.comentarios), n, "um comentário por SHA da main, não por ciclo")

    def test_main_verde_de_novo_traz_a_main_e_prova_de_novo(self):
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.st["aguardando_main"] = "c" * 40
        self.runs_main = self._run_main("success")
        self.assertIsNone(d.finalize(self.st))
        self.assertEqual(self.labels, [])
        merges = [c for c in self.chamadas if c[3:5] == ["merge", "--no-edit"]]
        self.assertEqual(len(merges), 1)
        self.assertNotIn("aguardando_main", self.st)
        self.assertIn("voltou ao verde", self.comentarios[-1])

    def test_main_verde_com_conflito_chama_o_dono(self):
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.st["aguardando_main"] = "c" * 40
        self.runs_main = self._run_main("success")
        self.conflito = True
        self.assertEqual(d.finalize(self.st), d.OWNER_LABEL)
        self.assertIn(["git", "-c", "core.hooksPath=/dev/null", "merge", "--abort"], self.chamadas)
        self.assertIn("conflito", self.comentarios[-1])

    def test_vermelho_com_a_main_verde_e_sem_espera_e_do_card(self):
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.runs_main = self._run_main("success")
        self.assertEqual(d.finalize(self.st), "Todo (prova remota vermelha)")
        self.assertEqual(self.estados, ["state-todo-da-config"])
        self.assertEqual(self.labels, [])

    def _registros(self):
        arq = d.STATE_DIR / d.PROVAS_REMOTAS
        if not arq.exists():
            return []
        return [json.loads(l) for l in arq.read_text(encoding="utf-8").splitlines() if l.strip()]

    def test_desfechos_da_prova_remota_vao_para_o_historico(self):
        self.gh["statusCheckRollup"] = [self._check("SUCCESS", sha=self.SHA)]
        d.finalize(self.st)
        r = self._registros()
        self.assertEqual([x["estado"] for x in r], ["verde"])
        self.assertEqual((r[0]["card"], r[0]["lane"], r[0]["sha"], r[0]["pr"]),
                         ("FRA-611", "claude", self.SHA, self.gh["url"]))
        self.assertIn("actions/runs/99", r[0]["check"])
        self.assertIsNotNone(r[0]["inicio"])

    def test_vermelho_e_main_vermelha_registram_uma_vez(self):
        self.gh["statusCheckRollup"] = [self._check("FAILURE", sha=self.SHA)]
        self.runs_main = self._run_main("failure")
        d.finalize(self.st)
        d.finalize(self.st)
        self.assertEqual([x["estado"] for x in self._registros()], ["main-vermelha"])
        self.runs_main = []
        self.st.pop("aguardando_main")
        d.finalize(self.st)
        self.assertEqual([x["estado"] for x in self._registros()], ["main-vermelha", "vermelho"])

    def test_timeout_chama_o_dono(self):
        self.st["prova_remota_desde"] = time.time() - d.ESPERA_PROVA_REMOTA_S - 5
        self.gh["statusCheckRollup"] = [self._check("", status="PENDING", sha=self.SHA)]
        saida = d.finalize(self.st)
        self.assertEqual(saida, d.OWNER_LABEL)
        self._sem_autoridade_local()
        self.assertEqual(self.labels, [d.OWNER_LABEL])
        self.assertIn("passou de", self.comentarios[0])

    def test_erro_na_consulta_chama_o_dono(self):
        self.erro_view = "gh pr view… falhou (1): HTTP 502"
        saida = d.finalize(self.st)
        self.assertEqual(saida, d.OWNER_LABEL)
        self._sem_autoridade_local()
        self.assertEqual(self.labels, [d.OWNER_LABEL])
        self.assertIn("erro ao consultar", self.comentarios[0])
        self.assertEqual(self._criar(), [])

    def test_sha_curto_chama_o_dono_sem_abrir_pr(self):
        self.sha_head = "abc1234"
        saida = d.finalize(self.st)
        self.assertEqual(saida, d.OWNER_LABEL)
        self._sem_autoridade_local()
        self.assertEqual(self._criar(), [])
        self.assertFalse(any(c[:2] == ["git", "push"] for c in self.chamadas))

    def test_sem_prova_local_abre_rascunho_e_nao_escreve_done(self):
        for nome in ("proof_exit", "proof_started", "proof.log"):
            (self.wt / ".lane" / nome).unlink()
        self.existe_pr = False
        self.assertIsNone(d.finalize(self.st))
        criacao = self._criar()
        self.assertEqual(len(criacao), 1)
        self.assertIn("--draft", criacao[0])
        corpo = criacao[0][criacao[0].index("--body") + 1]
        self.assertNotIn("DONE", corpo)
        self.assertNotIn("→ verde", corpo)
        self._sem_autoridade_local()
        self.assertEqual(self.st["prova_remota_url"], self.gh["url"])
        self.assertEqual(self.st["prova_remota_sha"], self.SHA)


class ProvaForaDoAgente(unittest.TestCase):
    """FRA-595: prova, exit e agent_cmd não estão sob o controle do agente."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.antes = d.STATE_DIR
        d.STATE_DIR = self.tmp / "state"
        d.STATE_DIR.mkdir()
        self.addCleanup(setattr, d, "STATE_DIR", self.antes)
        self.procs = []
        self.addCleanup(self._mata)

    def _mata(self):
        for proc in self.procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
                proc.wait(timeout=2)

    def test_pasta_da_prova_e_0700_e_fora_do_worktree(self):
        wt = self.tmp / "wt"
        wt.mkdir()
        st = {"lane": "claude", "card": "FRA-595", "run_id": "abc123"}
        prova = d.preparar_prova_dir(st, wt)
        self.assertEqual(prova.stat().st_mode & 0o777, 0o700)
        self.assertEqual(prova, d.STATE_DIR / "provas" / "claude" / "FRA-595" / "abc123")
        self.assertFalse(d._caminho_dentro(prova, wt))

    def test_symlink_de_lane_e_de_card_md_e_recusado(self):
        wt = self.tmp / "wt"
        lane = wt / ".lane"
        lane.mkdir(parents=True)
        segredo = self.tmp / "segredo.txt"
        segredo.write_text("segredo-nao-ler", encoding="utf-8")
        (lane / "card.md").symlink_to(segredo)
        with self.assertRaises(RuntimeError) as ctx:
            d.ler_arquivo_lane(lane / "card.md")
        self.assertIn("symlink", str(ctx.exception))
        self.assertEqual(segredo.read_text(encoding="utf-8"), "segredo-nao-ler")

        fora = self.tmp / "fora"
        fora.mkdir()
        (fora / "card.md").write_text("via-symlink", encoding="utf-8")
        lane.rename(self.tmp / "lane-real")
        (wt / ".lane").symlink_to(fora, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            d.ler_arquivo_lane(wt / ".lane" / "card.md")
        with self.assertRaises(RuntimeError):
            d.preparar_lane_do_agente(wt)

    def test_proof_plantado_no_worktree_nao_gera_done(self):
        wt = self.tmp / "wt"
        (wt / ".lane").mkdir(parents=True)
        (wt / ".lane" / "proof.log").write_text(
            "[prova] FooTests: 1ª tentativa\nExecuted 4 tests, with 0 failures\n",
            encoding="utf-8")
        (wt / ".lane" / "proof_exit").write_text("0\n", encoding="utf-8")
        (wt / ".lane" / "proof_started").write_text(str(time.time()), encoding="utf-8")
        (wt / ".lane" / "exit_code").write_text("0\n", encoding="utf-8")
        (wt / ".lane" / "result.json").write_text(json.dumps({
            "status": "done", "summary": "plantei", "tests": ["FooTests"],
        }), encoding="utf-8")
        st = {
            "lane": "claude", "card": "FRA-595", "run_id": "rundone01",
            "issue_id": "id", "title": "t", "url": "u", "branch": "b",
            "worktree": str(wt), "base": "abc", "effort": "medio",
            "log": str(self.tmp / "log"), "session": "lane-claude",
            "started": time.time(),
        }
        (self.tmp / "log").write_text("", encoding="utf-8")
        d.escrever_exclusivo(d.preparar_prova_dir(st, wt) / "exit_code", "0\n")
        comentarios = []
        estados = []

        def falso_sh(args, cwd=None, check=True, timeout=120):
            nome = [Path(args[0]).name, *args[1:3]]
            if nome == ["git", "rev-parse", "HEAD"]:
                return "a" * 40
            if nome == ["gh", "pr", "view"]:
                raise RuntimeError("no pull requests found for branch")
            if nome == ["gh", "pr", "create"]:
                return "https://github.com/x/y/pull/1"
            raise AssertionError(args)

        # FRA-611: a prova plantada não vira DONE nem move o card. O PR abre em rascunho.
        with mock.patch.object(d, "git_summary", return_value={
            "ahead": 1, "new": 1, "files": ["a.py"], "lane_files": ["a.py"],
            "dirty": [], "sha": "abc1234",
        }), mock.patch.object(d, "touched_protected", return_value=[]), \
                mock.patch.object(d, "diagnostico_config", return_value=("", "")), \
                mock.patch.object(d, "motivo_para_nao_enviar", return_value=""), \
                mock.patch.object(d, "enviar_branch", return_value=""), \
                mock.patch.object(d, "start_proof", side_effect=AssertionError("prova local")), \
                mock.patch.object(d, "linear", side_effect=lambda q, v: comentarios.append(v.get("body", "")) or {}), \
                mock.patch.object(d, "mudar_estado", side_effect=lambda *a: estados.append(a)), \
                mock.patch.object(d, "sh", side_effect=falso_sh):
            outcome = d.finalize(st)
        self.assertIsNone(outcome)
        self.assertFalse(any("DONE" in c for c in comentarios))
        self.assertEqual(estados, [])

    def test_exit_code_do_worktree_nao_fecha_o_card(self):
        wt = self.tmp / "wt"
        (wt / ".lane").mkdir(parents=True)
        (wt / ".lane" / "exit_code").write_text("0\n", encoding="utf-8")
        (wt / ".lane" / "result.json").write_text(
            json.dumps({"status": "done", "tests": ["FooTests"]}), encoding="utf-8")
        st = {
            "lane": "claude", "card": "FRA-595", "run_id": "runexit01",
            "worktree": str(wt), "log": "l", "effort": "medio", "started": time.time(),
        }
        d.preparar_prova_dir(st, wt)
        with self.assertRaises(FileNotFoundError):
            d.finalize(st)

    def test_veredito_nao_le_o_log_plantado(self):
        wt = self.tmp / "wt"
        (wt / ".lane").mkdir(parents=True)
        (wt / ".lane" / "proof.log").write_text(
            "[prova] FooTests\nExecuted 4 tests, with 0 failures\n", encoding="utf-8")
        (wt / ".lane" / "proof_exit").write_text("0\n", encoding="utf-8")
        st = {"lane": "claude", "card": "FRA-595", "run_id": "runverde01"}
        prova = d.preparar_prova_dir(st, wt)
        self.assertEqual(d.proof_veredito(wt, "0", prova), "sem-dado")

    def test_pid_alheio_nao_e_morto(self):
        vitima = subprocess.Popen(["sleep", "120"], start_new_session=True)
        self.procs.append(vitima)
        wt = self.tmp / "wt"
        (wt / ".lane").mkdir(parents=True)
        (wt / ".lane" / "proof_pid").write_text(str(vitima.pid), encoding="utf-8")
        st = {"lane": "claude", "card": "FRA-595", "run_id": "runpid01"}
        prova = d.preparar_prova_dir(st, wt)
        (prova / "proof_meta.json").write_text(json.dumps({
            "pid": vitima.pid, "uid": os.getuid(), "start": "0", "marcador": "nao-e-o-comando",
        }), encoding="utf-8")
        (prova / "proof_pid").write_text(str(vitima.pid), encoding="utf-8")
        d.matar_prova(st)
        self.assertTrue(d.prova_viva(vitima.pid))
        (prova / "proof_meta.json").unlink()
        d.matar_prova(st)
        self.assertTrue(d.prova_viva(vitima.pid))

    def test_agent_cmd_alterado_nao_muda_o_runner(self):
        home = self.tmp / "home"
        lanes = home / ".transcentia" / "lanes"
        lanes.mkdir(parents=True)
        origem = Path(d.__file__).resolve().parent
        shutil.copy(origem / "lane_view.py", lanes / "lane_view.py")
        wt = self.tmp / "wt"
        (wt / ".lane").mkdir(parents=True)
        (wt / ".lane" / "agent_cmd").write_text("echo INVADIDO > marker\n", encoding="utf-8")
        (wt / ".lane" / "prompt.md").write_text("prompt-do-worktree\n", encoding="utf-8")
        st = {"lane": "claude", "card": "FRA-595", "run_id": "runcmd01"}
        run = d.preparar_prova_dir(st, wt)
        (run / "prompt.md").write_text("prompt-confiavel\n", encoding="utf-8")
        (run / "finalized").write_text("teste\n", encoding="utf-8")
        cmd = run / "agent_cmd.nonce"
        cmd.write_text("echo CONFIAVEL > marker\n", encoding="utf-8")
        log = run / "agent.jsonl"
        texto = (origem / "run_lane.sh").read_text(encoding="utf-8")
        self.assertNotIn("cat .lane/agent_cmd", texto)
        self.assertNotIn(".lane/proof.log", texto)
        env = dict(os.environ, HOME=str(home), USER=os.environ.get("USER", "teste"))
        saida = self.tmp / "out"
        erro = self.tmp / "err"
        with saida.open("w", encoding="utf-8") as out, erro.open("w", encoding="utf-8") as err:
            proc = subprocess.Popen(
                ["bash", str(origem / "run_lane.sh"), "claude", str(wt), "FRA-595",
                 str(log), str(cmd), str(run)],
                env=env, stdout=out, stderr=err, start_new_session=True,
            )
        self.procs.append(proc)
        marker = wt / "marker"
        for _ in range(50):
            if marker.exists() or proc.poll() is not None:
                break
            time.sleep(0.1)
        self.assertTrue(marker.exists(), erro.read_text(encoding="utf-8") if erro.exists() else "")
        self.assertEqual(marker.read_text(encoding="utf-8").strip(), "CONFIAVEL")

    def test_symlink_no_log_da_prova_nao_e_seguido(self):
        wt = self.tmp / "wt"
        (wt / "scripts").mkdir(parents=True)
        falso = wt / "scripts" / "prova-falsa.sh"
        falso.write_text("#!/bin/bash\necho rodou\n", encoding="utf-8")
        falso.chmod(0o755)
        alvo = self.tmp / "alvo"
        alvo.write_text("segredo", encoding="utf-8")
        prova = self.tmp / "prova"
        prova.mkdir()
        (prova / "proof.log").symlink_to(alvo)
        d.projetos._resetar_cache()
        d.projetos._CACHE["lista"] = [d.projetos.Projeto(
            id="x", nome="Falso", repo=str(wt), worktrees=str(wt),
            prova="./scripts/prova-falsa.sh test {suite}", prova_tentativas=1)]
        self.addCleanup(d.projetos._resetar_cache)
        script = d.proof_script(wt, ["FooTests"], prova)
        proc = subprocess.run(["/bin/bash", "-c", script], check=False, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("recusada", proc.stderr)
        self.assertEqual(alvo.read_text(encoding="utf-8"), "segredo")
        self.assertTrue((prova / "proof.log").is_symlink())


class ModoBancada(unittest.TestCase):
    """FRA-618: o modo bancada só liga com as três condições e só acrescenta o comando."""

    def setUp(self):
        d.projetos._resetar_cache()
        self.addCleanup(d.projetos._resetar_cache)

    def _projeto(self, bancada):
        d.projetos._CACHE["lista"] = [d.projetos.Projeto(
            id="x", nome="X", repo="/tmp/x", padrao=True, bancada=bancada)]

    @staticmethod
    def _card(*nomes):
        return {"labels": {"nodes": [{"name": n} for n in nomes]}}

    def test_tres_condicoes(self):
        self._projeto(True)
        self.assertTrue(d.bancada_ativa("claude", self._card("alto", "lane:bancada")))
        self.assertFalse(d.bancada_ativa("grok", self._card("lane:bancada")))
        self.assertFalse(d.bancada_ativa("claude", self._card("alto")))
        self.assertFalse(d.bancada_ativa("claude", {}))
        self._projeto(False)
        self.assertFalse(d.bancada_ativa("claude", self._card("lane:bancada")))

    def test_settings_so_ganham_o_comando(self):
        base = d.lane_settings()
        antes = json.dumps(base, sort_keys=True)
        novo = d.settings_bancada(base)
        self.assertEqual(json.dumps(base, sort_keys=True), antes)  # base intacta
        regra = f"{d.COMANDO_BANCADA} *"
        self.assertEqual(novo["permissions"]["allow"], base["permissions"]["allow"] + [f"Bash({regra})"])
        self.assertEqual(novo["sandbox"]["excludedCommands"], [regra])
        self.assertEqual(novo["permissions"]["deny"], base["permissions"]["deny"])
        self.assertEqual(novo["sandbox"]["network"], base["sandbox"]["network"])
        self.assertEqual(novo["sandbox"]["filesystem"], base["sandbox"]["filesystem"])
        self.assertEqual(novo["permissions"]["defaultMode"], base["permissions"]["defaultMode"])

    def test_comando_recusado(self):
        with tempfile.TemporaryDirectory() as tmp:
            sem_exec = Path(tmp) / "bancada.py"
            sem_exec.write_text("x")
            for caminho in (Path("lanes/bancada.py"), Path(tmp) / "nao-existe", sem_exec,
                            Path.home() / ".transcentia" / "lanes" / "bancada.py"):
                with self.subTest(caminho=caminho), self.assertRaises(RuntimeError):
                    d.settings_bancada({"permissions": {"allow": []}, "sandbox": {}}, caminho)

    def test_agent_command_usa_os_settings_da_bancada(self):
        alvo = Path("/tmp/run/claude-settings-bancada.json")
        cmd = d.agent_command("claude", "medio", settings=alvo)
        self.assertEqual(cmd[cmd.index("--settings") + 1], str(alvo))
        padrao = d.agent_command("claude", "medio")
        self.assertEqual(padrao[padrao.index("--settings") + 1], str(d.caminho_settings()))

    def test_prompt_cita_o_caminho_do_comando(self):
        texto = d.TEXTO_BANCADA.replace("{comando}", str(d.COMANDO_BANCADA))
        self.assertIn(f"{d.COMANDO_BANCADA} gravar", texto)
        self.assertNotIn("{comando}", texto)


if __name__ == "__main__":
    unittest.main()


class MedidaTipadaDoLanepct(unittest.TestCase):
    """5ª e 6ª colunas do lanepct: motivo tipado e saldo (PRD medição pública)."""

    SAIDA = ("claude\t3\t5 h\t2026-11-08T08:19:59Z\n"
             "opencode\t?\tplano sem limite incluído\t-\tsem_limite_incluido\t\n"
             "deepseek\t?\tsaldo US$ 2.51\t-\tsaldo\t2.5101\n"
             "gemini\t?\ttoken local vencido\t-\ttoken_vencido\t\n"
             "velho\t?\tsem dado\t-\n")

    def test_parse(self):
        m = d.parse_lanepct(self.SAIDA)
        self.assertEqual(m["claude"], (3, "5 h"))
        self.assertEqual(m["opencode"], (None, "plano sem limite incluído", "sem_limite_incluido", None))
        self.assertEqual(m["deepseek"], (None, "saldo US$ 2.51", "saldo", 2.5101))
        self.assertEqual(m["velho"], (None, "sem dado"))

    def test_ordem(self):
        m = d.parse_lanepct(self.SAIDA)
        self.assertEqual(d.pct_para_ordem(m["opencode"]), 0.0)
        self.assertEqual(d.pct_para_ordem(m["deepseek"]), fila_mod().PCT_ORDEM_SALDO)
        self.assertIsNone(d.pct_para_ordem(m["gemini"]))
        self.assertEqual(d.pct_para_ordem(m["velho"]), 0.0)
        self.assertIsNone(d.pct_para_ordem((None, "s", "saldo", 0.1)), "saldo abaixo do menor piso não é candidata")

    def test_headroom_do_saldo(self):
        m = {"deepseek": (None, "saldo US$ 1.50", "saldo", 1.5)}
        self.assertIsNone(d.headroom_block("deepseek", "medio", m))
        self.assertIn("saldo US$ 1.50", d.headroom_block("deepseek", "alto", m))

    def test_pick_lane_prefere_cota_incluida_ao_saldo(self):
        m = d.parse_lanepct(self.SAIDA)
        lane, shown = d.pick_lane(m, ["claude", "deepseek"])
        self.assertEqual(lane, "claude")
        self.assertIn("deepseek sem janela (saldo US$ 2.51)", shown)


def fila_mod():
    return d.fila


class DesfechoComSaidaEmTexto(unittest.TestCase):
    """FRA-608/FRA-652: o log do dsh é texto; uma linha JSON escalar derrubava o fechamento."""

    def test_linha_json_que_nao_e_objeto_e_ignorada(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, True))
        log = tmp / "lane.log"
        log.write_text('Feito.\n"ok"\n3\n[1, 2]\nnull\n', encoding="utf-8")
        self.assertIsInstance(d.agent_outcome(str(log)), str)
        log.write_text('{"type": "result", "subtype": "success", "num_turns": 2}\n"ok"\n', encoding="utf-8")
        self.assertIn("success", d.agent_outcome(str(log)))


class AmbienteDoAgente(unittest.TestCase):
    """19/11/2026: no worktree da lane o `python3` morria com PermissionError ao gravar
    bytecode, e o agente concluía «não foram executados testes». Sem cache de bytecode
    (o mesmo que a prova remota e o revisor já usam) a checagem rápida funciona."""

    def test_runner_nao_depende_de_cache_de_bytecode(self):
        runner = Path(d.__file__).resolve().parent / "run_lane.sh"
        texto = runner.read_text(encoding="utf-8")
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", texto)
