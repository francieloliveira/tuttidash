"""Versões dos CLIs das lanes: de onde cada um veio, qual está instalada e qual está disponível.

Nenhum CLI é executado, nem com `--version`: abrir alguns deles dispara a atualização
própria. A versão instalada sai do disco (nome da pasta, recibo ou `Info.plist`).

O manifesto do pacote assinado (bloco `atualizar`) diz qual origem é aceita para cada CLI.
Instalação que não bate com ele é "outra": a tela só avisa, sem comparar versões.

`--verificar` é o único escritor de `versoes-clis.json`; o dispatcher e o app só leem. A pasta
é gravável por uma lane, então o arquivo nunca fornece comando nem endereço: serve para mostrar.

  --verificar           ciclo do dispatcher: só consulta o que venceu; outro já rodando, sai
  --verificar --agora   clique em "Conferir de novo": consulta tudo; outro já rodando, espera

Saída: 0 = todas as fontes responderam; 1 = não gravou; 2 = argumento errado ou módulo recusado;
3 = ao menos uma fonte não respondeu.

Somente Python 3 da stdlib.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import platform
import plistlib
import re
import signal
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple, Optional


def _pasta_dos_modulos() -> str:
    """Pasta deste arquivo, com o catálogo ao lado. Cópia em `~/.transcentia` é gravável por uma lane."""
    pasta = Path(__file__).resolve().parent
    catalogo_ao_lado = (pasta / "catalogo.py").resolve()
    if ".transcentia" in f"{pasta}{catalogo_ao_lado}" or not catalogo_ao_lado.is_file():
        raise ImportError("catalogo não está no bundle; import recusado")
    return str(pasta)


if __package__:
    from . import catalogo
else:  # no pacote do app os módulos ficam lado a lado, e o `-I` tira a pasta deles do sys.path
    try:
        _pasta = _pasta_dos_modulos()
    except ImportError as _recusa:
        if __name__ != "__main__":
            raise
        print(_recusa, file=sys.stderr)
        sys.exit(2)
    if _pasta not in sys.path:
        sys.path.insert(0, _pasta)
    import catalogo

#: Instalações do Homebrew: Apple silicon e Intel.
PREFIXOS = (Path("/opt/homebrew"), Path("/usr/local"))
DSH_BIN = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin")
TETO_ARQUIVO = 1 << 20

ESTADO = Path.home() / ".transcentia" / "lanes"
ARQUIVO = "versoes-clis.json"
TRAVA = "versoes-clis.lock"
SCHEMA = 1
ORIGENS = ("claude", "grok", "homebrew", "npm", "app", "outra")
SITUACOES = ("em_dia", "ha_versao_nova", "atrasado", "so_aviso", "sem_dado")
MOTIVOS = ("", "origem", "tap")

#: Consulta de novo 6 h depois da última resposta boa; depois de falha, 1 h (igual às listas de modelos).
INTERVALO_S = 6 * 3600
ESPERA_S = 3600
#: Por endereço, do pedido ao último byte.
LIMITE_S = 10.0
LIMITE_PROCESSO_S = 90
TETO_CORPO = 1 << 20

_VERSAO = re.compile(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})(?:-rc\.([0-9]{1,9}))?\Z")
_VERSAO_YML = re.compile(r"^version:[ \t]*(['\"]?)([^\s'\"]+)\1[ \t]*\r?$", re.M)
_ARQUIVO_GROK = re.compile(r"grok-([0-9.]+(?:-rc\.[0-9]+)?)-")


class Instalada(NamedTuple):
    """`origem`: claude, grok, homebrew, npm, app ou outra. `versao` None = não deu para ler.
    `motivo` só em "outra": "origem" (instalação não reconhecida) ou "tap" (fórmula de outro repositório)."""
    origem: str
    versao: Optional[str]
    motivo: str = ""


def pastas_das_lanes(casa: Path) -> tuple:
    """O PATH do `run_lane.sh`, na mesma ordem: vale o executável que a lane abriria."""
    return (casa / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), DSH_BIN,
            Path("/usr/bin"), Path("/bin"))


def achar(cli: str, pastas) -> Optional[Path]:
    """Primeiro executável com esse nome, como o shell procura. None = não instalado."""
    for pasta in pastas:
        p = Path(pasta) / cli
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _ler_arquivo(caminho: Path) -> Optional[bytes]:
    """Conteúdo de um arquivo comum de até 1 MB. None = ausente, grande demais ou de outro tipo."""
    try:
        # O_NONBLOCK: um FIFO no lugar do arquivo prenderia o ciclo do dispatcher.
        fd = os.open(caminho, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            dados = fh.read(TETO_ARQUIVO + 1)
    except OSError:
        return None
    return dados if len(dados) <= TETO_ARQUIVO else None


def _objeto(dados: Optional[bytes]) -> dict:
    """Objeto JSON. {} = ilegível ou de outro tipo."""
    if dados is None:
        return {}
    try:
        obj = json.loads(dados.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _versao(texto) -> Optional[str]:
    return texto if isinstance(texto, str) and _VERSAO.match(texto) else None


def _dentro(real: Path, pasta: Path) -> tuple:
    """Partes de `real` depois de `pasta`. () = não está dentro dela."""
    try:
        return real.relative_to(os.path.realpath(pasta)).parts
    except ValueError:
        return ()


def _do_homebrew(partes: tuple, cellar: Path, bloco: dict) -> Instalada:
    formula, pasta = partes[0], partes[1] if len(partes) > 1 else ""
    if formula != bloco["formula"]:
        return Instalada("outra", None, "origem")
    recibo = _objeto(_ler_arquivo(cellar / formula / pasta / "INSTALL_RECEIPT.json"))
    fonte = recibo.get("source")
    if not isinstance(fonte, dict) or fonte.get("tap") != "homebrew/core":
        return Instalada("outra", None, "tap")
    # `_N` é a revisão do Homebrew: mesma versão do CLI, empacotada de novo.
    return Instalada("homebrew", _versao(re.sub(r"_[0-9]+\Z", "", pasta)))


def _do_npm(partes: tuple, modulos: Path, bloco: dict) -> Instalada:
    pacote = "/".join(partes[:2] if partes[0].startswith("@") else partes[:1])
    if pacote != bloco["npm"]:
        return Instalada("outra", None, "origem")
    return Instalada("npm", _versao(_objeto(_ler_arquivo(modulos / pacote / "package.json")).get("version")))


def _versao_do_app(app: Path) -> Optional[str]:
    dados = _ler_arquivo(app / "Contents/Info.plist")
    if dados is None:
        return None
    try:
        info = plistlib.loads(dados)
    except Exception:  # noqa: BLE001 - cada formato de plist quebrado levanta um erro diferente
        return None
    return _versao(info.get("CFBundleShortVersionString")) if isinstance(info, dict) else None


def ler_instalada(real: Path, bloco: dict, casa: Path, prefixos=PREFIXOS) -> Instalada:
    """Origem e versão pelo caminho real do executável. `bloco` é o `atualizar` do manifesto.

    A ordem importa: o Claude mora num `.app` dentro da pasta dele e não pode virar "app".
    """
    oficial = bool(bloco["oficial"])
    partes = _dentro(real, casa / ".local/share/claude/versions")
    if partes and oficial:
        nome = partes[1].split("@")[0] if partes[0] == "bundles" and len(partes) > 1 else partes[0]
        return Instalada("claude", _versao(nome))
    partes = _dentro(real, casa / ".grok/downloads")
    if partes and oficial:
        m = _ARQUIVO_GROK.match(partes[0])
        return Instalada("grok", _versao(m.group(1)) if m else None)
    for prefixo in prefixos:
        partes = _dentro(real, prefixo / "Cellar")
        if partes:
            return _do_homebrew(partes, prefixo / "Cellar", bloco)
        partes = _dentro(real, prefixo / "lib/node_modules")
        if partes:
            return _do_npm(partes, prefixo / "lib/node_modules", bloco)
    # O `.app` mais externo: um CLI pode trazer outro `.app` dentro do dele.
    app = next((p for p in reversed(real.parents) if p.suffix == ".app"), None)
    if app is not None and oficial:
        return Instalada("app", _versao_do_app(app))
    return Instalada("outra", None, "origem")


# --- Versão disponível ---------------------------------------------------------------
def chave_versao(texto) -> Optional[tuple]:
    """Chave de ordenação de `n.n.n` ou `n.n.n-rc.N`. None = outro formato, que não se compara."""
    m = _VERSAO.match(texto) if isinstance(texto, str) else None
    if not m:
        return None
    a, b, c, rc = m.groups()
    # A versão final vem depois de todas as candidatas dela.
    return (int(a), int(b), int(c), 1, 0) if rc is None else (int(a), int(b), int(c), 0, int(rc))


def endereco(origem: str, bloco: dict, maquina: str) -> Optional[str]:
    """De onde ler a versão disponível. None = esta origem não tem fonte neste Mac."""
    if origem == "homebrew" and bloco["formula"]:
        return f"https://formulae.brew.sh/api/formula/{bloco['formula']}.json"
    if origem == "npm" and bloco["npm"]:
        return f"https://registry.npmjs.org/{bloco['npm']}/latest"
    oficial = bloco["oficial"]
    if origem in ("claude", "grok", "app") and oficial and oficial["maquina"] in ("", maquina):
        return oficial["url"]
    return None


def extrair(origem: str, bloco: dict, corpo: bytes) -> Optional[str]:
    """Versão dentro da resposta da fonte. None = resposta fora do formato."""
    if origem == "homebrew":
        versoes = _objeto(corpo).get("versions")
        return _versao(versoes.get("stable")) if isinstance(versoes, dict) else None
    if origem == "npm":
        return _versao(_objeto(corpo).get("version"))
    if origem not in ("claude", "grok", "app") or not bloco["oficial"]:
        return None
    try:
        texto = corpo.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if bloco["oficial"]["formato"] == "texto":
        return _versao(texto.strip())
    achadas = _VERSAO_YML.findall(texto)
    return _versao(achadas[0][1]) if len(achadas) == 1 else None


def situacao(origem: str, instalada: Optional[str], disponivel: Optional[str]) -> str:
    """em_dia, ha_versao_nova, atrasado, so_aviso ou sem_dado."""
    if origem == "outra":
        return "so_aviso"
    tem, ha = chave_versao(instalada), chave_versao(disponivel)
    if origem not in ORIGENS or tem is None or ha is None:
        return "sem_dado"
    if tem >= ha:
        return "em_dia"
    # Homebrew e npm não se atualizam sozinhos; os outros sim, e atraso neles é sinal de problema.
    return "ha_versao_nova" if origem in ("homebrew", "npm") else "atrasado"


# --- Rede ----------------------------------------------------------------------------
class FalhaTransporte(Exception):
    """A fonte não respondeu (rede, tempo, status fora de 200): o último dado continua valendo."""


class RespostaInvalida(Exception):
    """A fonte respondeu algo que não é uma versão: o dado anterior deixa de valer."""


class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # o urllib trata como erro HTTP; o destino não está na lista de endereços


def abridor(*extras):
    """`abrir(url, limite)` que não segue redirecionamento. `extras` são handlers do urllib."""
    abre = urllib.request.build_opener(_SemRedirecionar, *extras)

    def abrir(url: str, limite: float):
        return abre.open(urllib.request.Request(url, headers={"User-Agent": "TuttiDash"}), timeout=limite)
    return abrir


def _receber(url: str, abrir, relogio, fim: float) -> bytes:
    resp = abrir(url, LIMITE_S)
    try:
        if resp.status != 200:
            raise FalhaTransporte(f"status {resp.status}")
        tamanho = resp.headers.get("Content-Length")
        total = int(tamanho) if tamanho else None
        corpo = b""
        while total is None or len(corpo) < total:
            if relogio() >= fim:
                raise FalhaTransporte("tempo esgotado")
            pedaco = resp.read1(1 << 16)
            if not pedaco:
                break
            corpo += pedaco
            if len(corpo) > TETO_CORPO:
                raise RespostaInvalida("resposta acima de 1 MB")
        # Conexão que cai no meio: `2.1.35` de `2.1.352` passaria por versão válida.
        if total is not None and len(corpo) < total:
            raise FalhaTransporte("resposta cortada")
        return corpo
    finally:
        resp.close()


def baixar(url: str, abrir=None, relogio=time.monotonic) -> bytes:
    """Corpo da resposta 200, em até `LIMITE_S` no total.

    O `timeout` do urllib vale por leitura e não cobre DNS nem cabeçalho que pinga. Por isso a
    conexão corre numa thread, e quem espera desiste no limite.
    """
    abrir = abrir or abridor()
    fim = relogio() + LIMITE_S
    caixa: list = []

    def correr():
        try:
            caixa.append((_receber(url, abrir, relogio, fim), None))
        except Exception as erro:  # noqa: BLE001 - vai inteiro para quem espera
            caixa.append((None, erro))

    fio = threading.Thread(target=correr, daemon=True)
    fio.start()
    fio.join(LIMITE_S)
    if not caixa:
        raise FalhaTransporte("tempo esgotado")
    corpo, erro = caixa[0]
    if isinstance(erro, urllib.error.HTTPError):
        erro.close()
    if erro is None:
        return corpo
    if isinstance(erro, (FalhaTransporte, RespostaInvalida)):
        raise erro
    raise FalhaTransporte(str(erro)) from erro


# --- Estado --------------------------------------------------------------------------
_DATA = "%Y-%m-%dT%H:%M:%SZ"


def _ler_data(texto) -> Optional[dt.datetime]:
    if not isinstance(texto, str):
        return None
    try:
        lida = dt.datetime.strptime(texto, _DATA).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None
    # O strptime aceita `2026-1-1`; a volta confere o texto exato.
    return lida if lida.strftime(_DATA) == texto else None


def _entrada_valida(e) -> bool:
    if not isinstance(e, dict):
        return False
    for chave in ("instalada", "disponivel"):
        if e.get(chave) is not None and _versao(e[chave]) is None:
            return False
    for chave in ("disponivel_em", "tentado_em"):
        if e.get(chave) is not None and _ler_data(e[chave]) is None:
            return False
    return (e.get("origem") in ORIGENS and e.get("situacao") in SITUACOES and e.get("motivo") in MOTIVOS
            and (e.get("disponivel") is None) == (e.get("disponivel_em") is None))


def ler_estado(pasta: Path) -> dict:
    """`{"schema": 1, "clis": {executável: entrada}}`. Arquivo ou entrada fora do formato = sem estado."""
    doc = _objeto(_ler_arquivo(Path(pasta) / ARQUIVO))
    clis = doc.get("clis")
    if type(doc.get("schema")) is not int or doc["schema"] != SCHEMA or not isinstance(clis, dict):
        clis = {}
    return {"schema": SCHEMA, "clis": {cli: e for cli, e in clis.items() if _entrada_valida(e)}}


def _gravar(pasta: Path, estado: dict) -> None:
    """Troca o arquivo de uma vez. O `mkstemp` já cria com 0600."""
    fd, tmp = tempfile.mkstemp(dir=pasta, prefix=ARQUIVO + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(estado, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, Path(pasta) / ARQUIVO)
    except BaseException:
        os.unlink(tmp)
        raise


# --- Verificação ---------------------------------------------------------------------
def blocos() -> dict:
    """{executável: bloco `atualizar`} do catálogo. OpenCode e OpenCode Go são o mesmo executável."""
    return {d["cli"]: d["atualizar"] for d in catalogo.catalogo().values() if d["cli"] and d["atualizar"]}


def instaladas_agora(pastas=None, casa: Optional[Path] = None) -> dict:
    """{executável: Instalada} dos CLIs com bloco `atualizar`. Só lê o disco."""
    casa = casa or Path.home()
    saida = {}
    for cli, bloco in blocos().items():
        caminho = achar(cli, pastas or pastas_das_lanes(casa))
        if caminho is not None:
            saida[cli] = ler_instalada(Path(os.path.realpath(caminho)), bloco, casa)
    return saida


def _passou(selo: Optional[str], agora: dt.datetime, intervalo_s: float) -> bool:
    """True sem data, com data no futuro (o relógio voltou) ou depois do intervalo."""
    quando = _ler_data(selo)
    if quando is None:
        return True
    passados = (agora - quando).total_seconds()
    return passados < 0 or passados >= intervalo_s


def _enderecos(instaladas: dict, maquina: str) -> dict:
    todos = blocos()
    return {cli: endereco(lida.origem, todos[cli], maquina) if cli in todos else None
            for cli, lida in instaladas.items()}


def _nova_entrada(anterior: Optional[dict], lida: Instalada, url: Optional[str]) -> dict:
    """A entrada com o que está no disco agora. Só reaproveita o disponível lido da mesma fonte."""
    anterior = anterior or {}
    mesma = url is not None and anterior.get("origem") == lida.origem
    disponivel = anterior.get("disponivel") if mesma else None
    return {"origem": lida.origem, "instalada": lida.versao, "disponivel": disponivel,
            "disponivel_em": anterior.get("disponivel_em") if mesma else None,
            "tentado_em": anterior.get("tentado_em"),
            "situacao": situacao(lida.origem, lida.versao, disponivel), "motivo": lida.motivo}


def _vencida(entrada: dict, agora: dt.datetime) -> bool:
    return (_passou(entrada["disponivel_em"], agora, INTERVALO_S)
            and _passou(entrada["tentado_em"], agora, ESPERA_S))


def precisa_verificar(estado: dict, instaladas: dict, agora: dt.datetime, maquina: Optional[str] = None) -> bool:
    """O disco mudou desde a última gravação, ou alguma consulta venceu. Não usa a rede."""
    urls = _enderecos(instaladas, maquina or platform.machine())
    novas = {cli: _nova_entrada(estado["clis"].get(cli), lida, urls[cli]) for cli, lida in instaladas.items()}
    # Quem não tem fonte nunca vence: senão o verificador seria lançado a cada ciclo.
    return novas != estado["clis"] or any(urls[cli] and _vencida(e, agora) for cli, e in novas.items())


def verificar(pasta: Path, instaladas: dict, baixar, agora: dt.datetime, maquina: Optional[str] = None,
              forcar: bool = False) -> int:
    """Atualiza `versoes-clis.json`. 0 = feito, ou outro verificador já roda; 1 = não deu para gravar;
    3 = alguma fonte não respondeu.

    `forcar` é o clique: ignora os prazos e espera a trava, para não terminar sem resposta.
    """
    pasta = Path(pasta)
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        trava = os.open(pasta / TRAVA, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        return 1
    try:
        try:
            fcntl.flock(trava, fcntl.LOCK_EX | (0 if forcar else fcntl.LOCK_NB))
        except BlockingIOError:
            return 0
        return _verificar_com_trava(pasta, instaladas, baixar, agora, maquina or platform.machine(), forcar)
    except OSError:
        return 1
    finally:
        os.close(trava)


def _verificar_com_trava(pasta: Path, instaladas: dict, baixar, agora: dt.datetime, maquina: str,
                         forcar: bool) -> int:
    anterior = ler_estado(pasta)["clis"]
    urls = _enderecos(instaladas, maquina)
    clis = {cli: _nova_entrada(anterior.get(cli), lida, urls[cli]) for cli, lida in instaladas.items()}
    estado = {"schema": SCHEMA, "clis": clis}
    # A versão instalada não espera a rede.
    _gravar(pasta, estado)
    todos, selo = blocos(), agora.astimezone(dt.timezone.utc).strftime(_DATA)
    saida = 0
    for cli, e in clis.items():
        if not urls[cli] or not (forcar or _vencida(e, agora)):
            continue
        # Antes da rede: se o processo morrer aqui, o próximo ciclo não repete a consulta.
        e["tentado_em"] = selo
        _gravar(pasta, estado)
        try:
            versao = extrair(e["origem"], todos[cli], baixar(urls[cli]))
        except RespostaInvalida:
            versao = None
        except Exception:  # noqa: BLE001 - falha de um CLI não pode parar os outros
            saida = 3
            continue
        e["disponivel"], e["disponivel_em"] = versao, selo if versao else None
        e["situacao"] = situacao(e["origem"], e["instalada"], versao)
        _gravar(pasta, estado)
    return saida


def main(argv) -> int:
    if list(argv) not in (["--verificar"], ["--verificar", "--agora"]):
        print("uso: atualizacao_cli.py --verificar [--agora]", file=sys.stderr)
        return 2
    # Sem tratador, o SIGALRM encerra o processo mesmo com a rede presa. O que já foi gravado fica.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(LIMITE_PROCESSO_S)
    return verificar(ESTADO, instaladas_agora(), baixar, dt.datetime.now(dt.timezone.utc),
                     forcar="--agora" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
