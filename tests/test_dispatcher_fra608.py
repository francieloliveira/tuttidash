"""FRA-608: lock do ciclo, PATH, retomada citada e permissões do dispatcher; lançamento do verificador de versões."""
import datetime as dt
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "lanes"))

import dispatcher as d  # noqa: E402

APP_ABERTA = d.app_aberta


class ConsistenciaDispatcher(unittest.TestCase):
    def test_path_pospoe_diretorio_gravavel_e_binarios_sao_absolutos(self):
        gravavel = f"{Path.home()}/.local/bin"
        partes = d.TOOL_PATH.split(":")
        self.assertNotEqual(partes[0], gravavel)
        self.assertEqual(partes[-1], gravavel)
        self.assertLess(partes.index("/usr/bin"), partes.index(gravavel))
        for nome, caminho in (("git", d.GIT), ("gh", d.GH), ("tmux", d.TMUX)):
            self.assertTrue(os.path.isabs(caminho), nome)
            self.assertNotIn(f"{os.sep}.local{os.sep}bin{os.sep}", caminho + os.sep)
            self.assertFalse(caminho.endswith("/.local/bin/" + nome))

    def test_lock_impede_ciclo_concorrente_de_matar_sessao(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(d, "STATE_DIR", tmp), mock.patch.object(d, "_ciclo", return_value=7) as ciclo:
            self.assertEqual(d.run(False, False), 7)
            ciclo.assert_called_once()
        self.assertEqual(stat.S_IMODE(os.stat(tmp).st_mode), 0o700)
        lock = tmp / "dispatcher.lock"
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)
        with mock.patch.object(d, "STATE_DIR", tmp), \
                mock.patch.object(d, "_ciclo", side_effect=AssertionError("entrou no ciclo")):
            fh = open(lock, "a")
            self.addCleanup(fh.close)
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(d.run(False, False), 0)
            fcntl.flock(fh, fcntl.LOCK_UN)

    def test_casa_transcentia_fica_0700(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        estado = tmp / ".transcentia" / "lanes"
        with mock.patch.object(d, "STATE_DIR", estado):
            d._apertar_casa()
        self.assertEqual(stat.S_IMODE(os.stat(estado).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(tmp / ".transcentia").st_mode), 0o700)

    def test_estado_grava_0600(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(d, "STATE_DIR", tmp):
            d.save_state("claude", {"card": "FRA-608"})
        arq = tmp / "lane-claude.json"
        self.assertEqual(stat.S_IMODE(os.stat(arq).st_mode), 0o600)
        self.assertIn("FRA-608", arq.read_text())

    def test_retomada_cita_sessao_e_recusa_id_do_log(self):
        self.assertTrue(d.sessao_citavel("01a11399-e338"))
        self.assertFalse(d.sessao_citavel("a;rm"))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "l.jsonl"
        log.write_text('{"session_id": "01a11399-e338"}\n', encoding="utf-8")
        linha = d.resume_line({"log": str(log), "lane": "claude", "worktree": "/tmp/a b"})
        self.assertIn("cd '/tmp/a b'", linha)
        self.assertIn("--resume 01a11399-e338", linha)
        self.assertNotIn(";", linha)
        log.write_text('{"session_id": "a;rm -rf /"}\n', encoding="utf-8")
        self.assertEqual(d.resume_line({"log": str(log), "lane": "claude", "worktree": "/w"}), "")

    def test_plists_umask_077_e_log_do_agente_sem_seguir_symlink(self):
        for nome in (
            "app.tuttidash.agente.dispatcher.plist",
            "app.tuttidash.agente.chave.plist",
            "app.tuttidash.agente.vigia.plist",
        ):
            arvore = ElementTree.parse(RAIZ / "apps/notch-mac/Resources/LaunchAgents" / nome)
            umask = None
            chave = None
            for el in arvore.getroot().iter():
                if el.tag == "key":
                    chave = el.text
                elif chave == "Umask" and el.tag == "integer":
                    umask = int(el.text)
                    break
            self.assertEqual(umask, 63, nome)
        agente = (RAIZ / "apps/notch-mac/Agente/agente.c").read_text(encoding="utf-8")
        self.assertIn("O_NOFOLLOW", agente)
        self.assertIn("0600", agente)
        self.assertNotIn("0644", agente)


class VerificadorDeVersoes(unittest.TestCase):
    """O ciclo só lê o disco e lança `atualizacao_cli.py --verificar`; a rede fica no outro processo.

    `Popen` é falso e a lista de CLIs instalados também: nada é aberto nem lido fora da pasta temporária.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = {}
        self.passos = []
        self.popen = mock.Mock(side_effect=lambda *a, **k: self.passos.append("lançou") or mock.DEFAULT)
        self.registro = []
        self.app = mock.Mock(return_value=True)
        self.v = d.atualizacao_cli
        for alvo, nome, valor in (
                (d, "STATE_DIR", self.tmp), (d, "PAUSE_FILE", self.tmp / "PAUSE"), (d, "MODE_FILE", self.tmp / "modo"),
                (d, "log", self.registro.append), (d, "app_aberta", self.app),
                (d, "_cfg", lambda chave, padrao=None: self.cfg.get(chave, padrao)),
                (d, "_ciclo_simultaneo", lambda real, verbose: self.passos.append("simultâneo") or 7),
                # Sem projeto cadastrado o ciclo comum termina antes de qualquer rede.
                (d.projetos, "recarregar", lambda: self.passos.append("comum")),
                (d.projetos, "configurado", lambda: False),
                (d.subprocess, "Popen", self.popen),
                (self.v, "instaladas_agora", lambda: {"opencode": self.v.Instalada("homebrew", "2.0.29")})):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def gravar(self, **idade):
        selo = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(**idade)).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.tmp / "versoes-clis.json").write_text(json.dumps({"schema": 1, "clis": {"opencode": {
            "origem": "homebrew", "instalada": "2.0.29", "disponivel": "2.5.1", "disponivel_em": selo,
            "tentado_em": selo, "situacao": "ha_versao_nova", "motivo": ""}}}), encoding="utf-8")

    def test_lanca_sem_esperar(self):
        self.assertEqual(d.run(True, False), 0)
        script = str(RAIZ / "gasto_lanes" / "atualizacao_cli.py")
        self.popen.assert_called_once_with(
            ["/usr/bin/python3", "-I", "-B", script, "--verificar"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.assertEqual(self.popen.return_value.mock_calls, [], "nem wait nem communicate")
        self.gravar(hours=7)
        d.run(True, False)
        self.assertEqual(self.popen.call_count, 2, "dado vencido")

    def test_nao_lanca(self):
        d.run(False, False)
        self.popen.assert_not_called()
        self.app.return_value = False
        d.run(True, False)
        self.popen.assert_not_called()
        self.app.return_value = True
        d.PAUSE_FILE.touch()
        d.run(True, False)
        self.popen.assert_not_called()
        d.PAUSE_FILE.unlink()
        self.gravar(minutes=5)
        d.run(True, False)
        self.popen.assert_not_called()
        (self.tmp / "versoes-clis.json").unlink()
        with mock.patch.object(d, "atualizacao_cli", None):
            d.run(True, False)
        self.popen.assert_not_called()
        self.assertEqual([r for r in self.registro if "versões" in r], [])

    def test_lanca_nos_dois_modos(self):
        self.assertEqual(d.run(True, False), 0)
        self.cfg["agenda.simultaneo"] = True
        self.assertEqual(d.run(True, False), 7)
        self.assertEqual(self.passos, ["lançou", "comum", "lançou", "simultâneo"])

    def test_headless_com_app_fechado_verifica(self):
        """A fatia de atualização não pode usar este gancho para trocar CLI: aqui o app pode estar fechado."""
        self.app.side_effect = APP_ABERTA
        with mock.patch.object(d, "APP_PID", self.tmp / "nao-existe.pid"), \
                mock.patch.object(d, "proxy_vivo", return_value=True):
            d.run(True, False)
            self.popen.assert_not_called()
            self.cfg["agenda.headless"] = True
            d.run(True, False)
        self.popen.assert_called_once()

    def test_erro_no_lancamento_nao_derruba_o_ciclo(self):
        self.cfg["agenda.simultaneo"] = True
        self.popen.side_effect = OSError("sem processo")
        self.assertEqual(d.run(True, False), 7)
        self.assertEqual(self.passos, ["simultâneo"])
        self.assertEqual(len([r for r in self.registro if "sem processo" in r]), 1)
        with mock.patch.object(self.v, "ler_estado", side_effect=RuntimeError("leitura quebrada")):
            self.assertEqual(d.run(True, False), 7)
        self.assertTrue(any("leitura quebrada" in r for r in self.registro))


if __name__ == "__main__":
    unittest.main()
