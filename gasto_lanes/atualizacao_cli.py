"""Versões dos CLIs das lanes: de onde cada um veio, qual está instalada e qual está disponível.

Nenhum CLI é executado, nem com `--version`: abrir alguns deles dispara a atualização
própria. A versão instalada sai do disco (nome da pasta, recibo ou `Info.plist`).

O manifesto do pacote assinado (bloco `atualizar`) diz qual origem é aceita para cada CLI.
Instalação que não bate com ele é "outra": a tela só avisa, sem comparar versões.

Somente Python 3 da stdlib.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import stat
from pathlib import Path
from typing import NamedTuple, Optional

#: Instalações do Homebrew: Apple silicon e Intel.
PREFIXOS = (Path("/opt/homebrew"), Path("/usr/local"))
DSH_BIN = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin")
TETO_ARQUIVO = 1 << 20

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
    if origem not in ("claude", "grok", "homebrew", "npm", "app") or tem is None or ha is None:
        return "sem_dado"
    if tem >= ha:
        return "em_dia"
    # Homebrew e npm não se atualizam sozinhos; os outros sim, e atraso neles é sinal de problema.
    return "ha_versao_nova" if origem in ("homebrew", "npm") else "atrasado"
