"""Pacote de testes. Importar `tests` já troca o HOME por uma pasta temporária.

O vigia, o dispatcher e os módulos de `gasto_lanes` calculam os caminhos de estado a partir do
HOME, no import. Por isso a troca fica aqui, que o unittest importa antes de qualquer
`tests.test_*`; `lanes/test_lanes.py` importa este pacote antes do dispatcher. Os processos que os
testes abrem herdam o mesmo HOME. Quem precisa de um HOME próprio troca por cima, como antes.
"""
import atexit
import os
import shutil
import tempfile

# `realpath`: no Mac a pasta temporária é um link, e a conferência de raiz compara o caminho resolvido.
HOME_DE_TESTE = os.path.realpath(tempfile.mkdtemp(prefix="tuttidash-testes-home-"))
atexit.register(shutil.rmtree, HOME_DE_TESTE, ignore_errors=True)
os.environ["HOME"] = HOME_DE_TESTE
os.environ["XDG_CONFIG_HOME"] = os.path.join(HOME_DE_TESTE, ".config")
