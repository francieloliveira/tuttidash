"""A suíte não grava no estado real de quem a roda.

O vigia e o dispatcher montam os caminhos (`~/.transcentia`, `~/Library/Logs`, `~/.grok`) a partir
do HOME, no import. Rodar os testes já pôs linha falsa no `eventos.jsonl` e no log do dispatcher.
"""
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "lanes"))
import dispatcher as d  # noqa: E402
import lanes_ctl as c  # noqa: E402

from tests import test_watch  # noqa: E402

# Os que gravavam: evento de merge, `fila.lock`, e o log do dispatcher nas duas suítes.
QUEM_GRAVAVA = ("tests.test_watch", "tests.test_dispatcher_fra608", "lanes.test_lanes")


class EstadoIsolado(unittest.TestCase):
    def test_os_caminhos_de_estado_nao_sao_os_da_pessoa(self):
        real = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        self.assertNotEqual(Path.home().resolve(), real)
        w = test_watch.watch
        for caminho in (w.STATE_DIR, w.LANES_DIR, w.APP_PID, w.LOG_FILE, w.PANEL_LOG, w.RUN_LOG_DIR,
                        d.STATE_DIR, d.LOG_FILE, d.LANE_LOG_DIR, d.LEDGER_FILE, c.D):
            for pasta in (".transcentia", "Library", ".grok"):
                with self.subTest(caminho=caminho.name, pasta=pasta):
                    self.assertNotIn(real / pasta, caminho.resolve().parents)

    def test_rodar_as_suites_nao_deixa_nada_no_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            processos = [subprocess.Popen([sys.executable, "-m", "unittest", modulo], cwd=RAIZ,
                                          env={**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                         for modulo in QUEM_GRAVAVA]
            for modulo, p in zip(QUEM_GRAVAVA, processos):
                _, erro = p.communicate(timeout=300)
                self.assertEqual(p.returncode, 0, f"{modulo}: {erro[-2000:]}")
            self.assertEqual(sorted(str(f.relative_to(home)) for f in home.rglob("*") if f.is_file()), [])


if __name__ == "__main__":
    unittest.main()
