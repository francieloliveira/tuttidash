#!/usr/bin/env python3
"""Vigia dos bots (triagem, revisor e gestor) por evento. Espelho das rotinas do gestor na nuvem.

Roda a cada 3 min (launchd com.transcentia.bots.watch, pelo lançador
"~/Library/Application Support/AgentesLocais/TuttiDash Vigia").
Pausa do dono: com ~/.transcentia/bots/PAUSE.manual presente não faz nada.
O antigo ~/.transcentia/bots/PAUSE automático não existe mais e é ignorado.

Eventos (cada tick, nesta ordem; no máximo 1 rodada de IA e 1 merge por tick):
  0. Instalação no aparelho em andamento/terminada -> registra o resultado no card
     (só com `watch.instalar_comando` configurado: lista de argv; texto antigo
     ainda vale via shlex.split, sem shell, e gera aviso de migração).
  1. Card em In Review com o check `prova-remota` verde no SHA completo do head
     (FRA-611; prova local e comentário DONE não contam) -> merge (um por vez) só com `mergeStateStatus`
     CLEAN e `statusCheckRollup` sem FAILURE/PENDING. UNSTABLE espera. HAS_HOOKS
     segura e chama o dono (não é CI vermelho). Caminho protegido no PR não mergeia.
     Depois: Done e instala a main no aparelho (SKIP_PREFLIGHT=1 primeiro; se falhar,
     com preflight). PR aguardando teste no aparelho não é mergeado: instala a branch.
  2. PR mergeado cujo card não está Done -> Done (determinístico).
  3. lane:parada / lane:falhou -> a triagem acha a causa; o card volta para a fila
     (remove a label). Na 3ª parada pelo mesmo motivo chama o dono (`linear.owner_label`).
  4. etiqueta do dono -> a triagem confere se a pendência ainda existe; se não, remove a label.
  5. Fila: lane ociosa e fila vazia -> puxa o card pronto mais prioritário do Todo
     (até 2 tarefas ao mesmo tempo, uma por lane; a lane é escolhida pelo dispatcher
     via lanepct-auto, menor %). Menos de 2 cards prontos no Todo -> pede à triagem
     (comentário no Linear).
  6. PR aberto -> publica o comentário [Revisor] que o runner limpo já redigiu,
     citando o SHA completo do head. A IA da revisão não roda neste processo e não vê o home.

A IA de triagem (claude -p) só lê e devolve texto; quem publica, mergeia e instala é este script.
A revisão de PR sai do check `revisao-ia` (runner limpo, token de leitura).
Nunca toca caminhos protegidos — a lista é a do projeto no cadastro (`projetos.py`),
relida a cada uso. Vai no prompt do agente e, no merge, casa o caminho completo
do PR (`fnmatch`) com essa lista.
"""
from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


def _caminho_cfg() -> Path:
    """`tools/cfg` do checkout, ou a cópia instalada. O cfg usa o resolvedor único."""
    local = Path(__file__).resolve().parent.parent / "tools" / "cfg"
    if local.is_file():
        return local
    return Path.home() / ".transcentia" / "tools" / "cfg"


def _cfg(chave, padrao):
    """Lê o `cfg` (FRA-295); sem cfg ou com erro, devolve o padrão."""
    try:
        import runpy
        v = runpy.run_path(str(_caminho_cfg()))["get"](chave, padrao)
        if isinstance(padrao, bool):
            if isinstance(v, str):
                return v.strip().lower() in ("1", "true", "sim", "on", "ligado")
            return bool(v)
        return type(padrao)(v) if padrao is not None and not isinstance(padrao, (list, set, dict)) else v
    except Exception:
        return padrao


HOME = Path.home()
STATE_DIR = HOME / ".transcentia" / "bots"
APP_PID = HOME / ".transcentia" / "lanes" / "app.pid"


PROXY_PID = STATE_DIR / "linear-proxy.pid"


def proxy_vivo() -> bool:
    try:
        pid = int(PROXY_PID.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        args = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "args="],
                              capture_output=True, text=True, timeout=5, check=False).stdout
    except Exception:  # noqa: BLE001
        return False
    return "proxy_linear.py" in args


def app_aberta() -> bool:
    """Sem o app do TuttiDash aberto, o vigia não trabalha; com headless, o proxy vivo basta."""
    if _cfg("agenda.headless", False) and proxy_vivo():
        return True
    try:
        pid = int(APP_PID.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


STATE_FILE_PADRAO = STATE_DIR / "state.json"
STATE_FILE = STATE_FILE_PADRAO
PROMPTS_DIR = STATE_DIR / "prompts"
LANES_DIR = HOME / ".transcentia" / "lanes"
SAUDE_LANES = LANES_DIR / "saude-lanes.json"
LOG_FILE = HOME / "Library" / "Logs" / "TranscentIA" / "bots-watch.log"
RUN_LOG_DIR = HOME / "Library" / "Logs" / "TranscentIA" / "bots"
PATH_ENV = f"/opt/homebrew/bin:{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# Projeto que o vigia consulta no Linear. Vem do cadastro `projetos`; sem a
# chave na config vale o iOS, como antes. Lido a cada ciclo.
def projeto_linear():
    return projeto().id
# Documentos do Linear (opcionais): sem id, o diário fica de fora; a lista de erros
# conhecidos usa o registro canônico (`gasto_lanes/erros_conhecidos.py`) — FRA-668.
DIARY_DOC_ID = _cfg("linear.diary_doc_id", "")
KNOWN_ERRORS_DOC_ID = _cfg("linear.erros_conhecidos_doc_id", "")
# Estados e etiquetas: ids da config, do cache ou da API pelo nome (linear_ids, FRA-565).
STATE_IN_PROGRESS_ID = STATE_TODO_ID = ""
OWNER_LABEL = str(_cfg("linear.owner_label", "needs:dono") or "needs:dono").strip()
LABEL_IDS: dict = {}
STOP_LABELS = ("lane:parada", "lane:falhou")
BLOCKING = {OWNER_LABEL, "lane:falhou", "lane:parada"}
# Assinatura dos comentários: a função de quem escreveu.
TAG_TRIAGEM, TAG_REVISOR, TAG_GESTOR = "[Triagem]", "[Revisor]", "[Gestor]"


def achar_tag(texto: str, tag: str) -> int:
    """Posição da assinatura no texto; -1 se não tiver."""
    return texto.find(tag)


def tem_tag(texto: str, tag: str) -> bool:
    return achar_tag(texto, tag) >= 0


def normalizar_tag(texto: str, tag: str) -> str:
    return texto
# Card ou PR com uma destas labels está aguardando teste no aparelho: não mergeia, instala a branch.
DEVICE_TEST_LABELS = set(_cfg("watch.labels_teste_aparelho", ["teste:aparelho", "needs:teste-aparelho", "teste-no-aparelho"]))
# Caminhos que a lane não pode tocar, anunciados ao agente no prompt (FRA-477).
# Sai do `protegidos` do projeto no cadastro; a leitura é feita na hora, então
# mexer na config muda o freio sem reinstalar o vigia.
def protected() -> tuple:
    return tuple(projeto().protegidos)
MAX_RUNS_PER_TICK = _cfg("watch.max_runs_per_tick", 1)
CLAUDE_BUDGET_USD = _cfg("watch.claude_budget_usd", "4")
CLAUDE_TIMEOUT_S = _cfg("watch.claude_timeout_s", 20 * 60)
MAX_PARALLEL = _cfg("watch.max_tarefas", 2)            # até 2 tarefas ao mesmo tempo, uma por lane
MAX_PARALLEL_POR_AGENTE = _cfg("watch.max_tarefas_por_agente", {})  # ex.: {"codex": 1}
MAX_PER_LANE = _cfg("watch.max_tarefas_por_lane", 2)   # teto por lane ativa: 1 RUN + (N-1) WAIT
READY_TARGET = _cfg("watch.prontos_no_todo", 2)        # 2 cards prontos esperando no Todo
# Mesma régua do dispatcher: lane só conta para vaga se a cota atual tem folga.
HEADROOM_PCT = {"baixo": 90, "medio": 80, "alto": 60}
HEADROOM_PCT_LONGA = {"baixo": 95, "medio": 90, "alto": 85}
JANELA_LONGA_RE = re.compile(r"\d+\s*dias?\b|semana|m[êe]s\b|mensal", re.I)
_EFFORT_EN = {"baixo": "low", "medio": "medium", "alto": "high"}
# v2 do contexto: card que acabou de falhar não volta no ciclo seguinte; lane que
# falhou fica fora da fila por um tempo. Risco alto prefere lane forte quando o
# card não traz uma lane explícita (não bloqueia: é preferência, não regra de ferro).
FAIL_COOLDOWN_S = _cfg("watch.cooldown_apos_falha_s", 30 * 60)
LANE_FAIL_COOLDOWN_S = _cfg("watch.cooldown_lane_s", 30 * 60)
# Só falha de infraestrutura/modelo põe a lane em cooldown: prova vermelha ou
# card cancelado é problema do card, não da lane.
LANE_FAIL_RE = re.compile(r"model|modelo|limite|quota|token|429|indispon|api|rede|conex|autentic|login|cli", re.I)
_RISCO_ALTO_CFG = _cfg("watch.lanes_risco_alto", ["claude", "grok"])
LANES_RISCO_ALTO = set(_RISCO_ALTO_CFG.split() if isinstance(_RISCO_ALTO_CFG, str) else _RISCO_ALTO_CFG)
STOPS_TO_CALL = _cfg("watch.paradas_para_chamar", 3)   # chama o dono na 3ª parada pelo mesmo motivo
# Card onde a triagem pede cards novos quando o Todo esvazia; vazio = não pede.
TRIAGEM_PEDIDOS_CARD = _cfg("watch.card_pedidos_triagem", "")
TRIAGEM_PEDIDOS_S = _cfg("watch.pedido_triagem_intervalo_s", 4 * 3600)
# Catálogo de agentes: `catalogo.py` lê os manifests em `agents.d/`. A pasta
# deste arquivo entra primeiro (repo ou bundle). Os módulos ficam em
# ../gasto_lanes. ~/.transcentia não entra no sys.path (FRA-615).
_AQUI = Path(__file__).resolve().parent


def _ativar_modulos() -> Path:
    """`gasto_lanes/` do bundle assinado, ou o do repo. Nunca `~/.transcentia`.

    Igual em `lanes/dispatcher.py` e `lanes/lanes_window.py`. Sem `catalogo.py`
    nessa pasta, o import fecha: a cópia gravável não é consultada.
    """
    aqui = Path(__file__).resolve().parent
    pasta = (aqui.parent / "gasto_lanes").resolve()
    catalogo = (pasta / "catalogo.py").resolve()
    if ".transcentia" in str(pasta) or ".transcentia" in str(catalogo) or not catalogo.is_file():
        sys.exit("catalogo não está no bundle; import recusado")
    for nome in ("agenda.py", "eventos.py", "projetos.py", "privacidade.py", "linear_ids.py",
                 "fila.py", "config.py", "proxy_linear.py", "revisao_ia.py",
                 "erros_conhecidos.py", "gasto_privado.py"):
        arq = pasta / nome
        if not arq.exists():
            continue
        if ".transcentia" in str(arq.resolve()):
            sys.exit(f"{nome} não está no bundle; import recusado")

    def suspeito(p: str) -> bool:
        if ".transcentia" in p:
            return True
        if p == "":
            try:
                return ".transcentia" in str(Path.cwd().resolve())
            except OSError:
                return True
        return False

    resto = [p for p in sys.path if p not in (str(aqui), str(pasta)) and not suspeito(p)]
    sys.path[:] = [str(aqui), str(pasta), *resto]
    return pasta


_ativar_modulos()
try:
    import agenda  # noqa: E402
    import catalogo  # noqa: E402
    import eventos  # noqa: E402
    import fila  # noqa: E402
    import linear_ids  # noqa: E402
    import erros_conhecidos  # noqa: E402  fonte única de erros conhecidos (FRA-668)
    import instalar  # noqa: E402  instalação por projeto (FRA-698)
    import projetos  # noqa: E402
    import proxy_linear  # noqa: E402  token do Linear fica no proxy (FRA-607)
    import revisao_ia  # noqa: E402
except ModuleNotFoundError as _falta:  # pragma: no cover - bundle incompleto
    sys.exit(f"{_falta.name} não está no bundle; import recusado")
try:
    import privacidade  # noqa: E402  privacidade por modelo do OpenCode (21/10/2026)
except ModuleNotFoundError:  # pragma: no cover - sem o módulo: o OpenCode fica fechado
    privacidade = None
if str(_AQUI) not in sys.path:
    sys.path.insert(0, str(_AQUI))
import caixa_leitura as caixa  # noqa: E402  caixa do revisor (FRA-599)

# --- Projeto em que o vigia trabalha ----------------------------------------
# Vem do cadastro `projetos` da config do TuttiDash, o mesmo que o dispatcher
# lê. Sem a chave não há projeto e o vigia não faz nada (FRA-565).
WATCH_PROJETO = None


def projeto():
    """Projeto em que este ciclo trabalha. A config é lida uma vez por ciclo —
    quem chama `recarregar()` no começo dele."""
    return WATCH_PROJETO or projetos.padrao()


def definir_projeto(p) -> None:
    global WATCH_PROJETO
    WATCH_PROJETO = p


def agenda_ligada() -> bool:
    return agenda.habilitado(_cfg("agenda.multiprojeto", False))


def _estado_do_projeto(p) -> Path:
    """Arquivo de estado do projeto quando a agenda liga; o antigo state.json fica no padrão."""
    if not agenda_ligada() or not getattr(p, "id", ""):
        return STATE_FILE_PADRAO
    seguro = "".join(c for c in str(p.id) if c.isalnum() or c in "-")
    return STATE_DIR / "projetos" / f"{seguro}.json"


def _repos_do_projeto(p) -> dict:
    """Todos os repos do projeto. Sem `repos`, um só com a chave `app` (compatível)."""
    if getattr(p, "repos", None):
        saida = {}
        for i, r in enumerate(p.repos):
            # O primeiro usa a chave histórica `app`; os demais, o slug.
            chave = "app" if i == 0 else (r.slug or f"repo{i + 1}")
            saida[chave] = {"dir": Path(r.repo), "slug": r.github or _slug_git(Path(r.repo))}
        return saida
    return {"app": {"dir": Path(p.repo), "slug": p.github or _slug_git(Path(p.repo))}}


def selecionar_projeto():
    """Projeto do ciclo do vigia. Sem a agenda, é o `padrao()` de sempre."""
    if not agenda_ligada():
        return projetos.padrao()
    ocupados: set[str] = set()
    for arq in LANES_DIR.glob("lane-*.json"):
        # `lane-mcp.json`, `lane-prompt*.md` e lixo não são estado de lane.
        nome = arq.name
        if not nome.startswith("lane-") or not nome.endswith(".json"):
            continue
        try:
            st = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(st, dict) or not st.get("lane") or not st.get("card"):
            continue
        pid = st.get("projeto")
        if isinstance(pid, str) and pid:
            ocupados.add(pid)
        else:
            return projetos.padrao()   # estado antigo sem dono: não troca
    ultimo = agenda.ler_ultimo(STATE_DIR / "agenda.json")
    escolhido = agenda.escolher(projetos.projetos(), ultimo, ocupados)
    if escolhido is None:
        return projetos.padrao()
    agenda.gravar_ultimo(STATE_DIR / "agenda.json", escolhido.id)
    return escolhido


def _repos_do_ciclo(p) -> dict:
    if agenda_ligada():
        return _repos_do_projeto(p)
    return _repos()


def _slug_git(pasta: Path) -> str:
    """`dono/repo` do remoto `origin`, para o `gh`. Vazio se não der para ler."""
    try:
        url = subprocess.run(["git", "-C", str(pasta), "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def _repos() -> dict:
    """Repositórios que o vigia acompanha (PRs, merges). `watch.repos` na config
    ({"app": {"dir": "~/…", "slug": "dono/repo"}}); sem ela, o repo do projeto ativo (FRA-565)."""
    bruto = _cfg("watch.repos", {})
    if isinstance(bruto, dict) and bruto:
        return {k: {"dir": Path(os.path.expanduser(str(v.get("dir", "")))), "slug": str(v.get("slug", ""))}
                for k, v in bruto.items() if isinstance(v, dict) and v.get("dir")}
    try:
        repo = projeto().repo
    except Exception:  # noqa: BLE001 — sem cadastro: o vigia fica sem repo e não mergeia nada
        return {}
    return {"app": {"dir": repo, "slug": _slug_git(repo)}}


IDS_LINEAR: dict = {}


def _aplicar_ids(ids: dict) -> None:
    global STATE_IN_PROGRESS_ID, STATE_TODO_ID, LABEL_IDS, IDS_LINEAR
    IDS_LINEAR = dict(ids or {})
    estados, labels = ids.get("estados") or {}, ids.get("labels") or {}
    STATE_IN_PROGRESS_ID = estados.get("in_progress", "")
    STATE_TODO_ID = estados.get("todo", "")
    LABEL_IDS = {n: labels.get(n, "") for n in (OWNER_LABEL, "lane:falhou", "lane:parada")}


def garantir_ids() -> None:
    """Começo do tick: resolve pelo nome o que faltar (o dispatcher usa o mesmo cache)."""
    try:
        # lanes: a caixa do dono precisa do id da etiqueta de cada lane (opção «passar à lane X»).
        _aplicar_ids(linear_ids.garantir(_cfg, lambda q, v: linear(q, v), dono=OWNER_LABEL,
                                         lanes=catalogo.lanes_por_prioridade(), project_id=projeto().id, log=log))
    except Exception as exc:  # noqa: BLE001
        log(f"linear: ids não conferidos ({exc})")


REPOS = _repos()
_aplicar_ids(linear_ids.carregar(_cfg, project_id=projetos.padrao().id))


def projeto_repo() -> Path:
    return projeto().repo


def projeto_worktrees() -> Path:
    return projeto().worktrees


#: lane -> dados do manifesto (só o que o vigia precisa: o `cli` do agente).
AGENTES = {nome: {"cli": d["cli"]} for nome, d in catalogo.catalogo().items()}
AGENTES_NOMES = tuple(AGENTES)
# Lanes com execução real (mesma lista do dispatcher, via manifesto e `lanes.acp`).
IMPLEMENTED_LANES = catalogo.lanes_implementadas()
# Nomes de lane que o vigia reconhece nos `lane-<nome>.json`: agentes e lanes ACP.
LANES_CONHECIDAS = frozenset(AGENTES_NOMES) | frozenset(IMPLEMENTED_LANES)
# Conflito entre cards (mesmos arquivos): o mais pesado mergeia primeiro, o outro rebaseia.
EFFORT_WEIGHT = {"baixo": 1, "medio": 2, "alto": 3}
CONFLICT_WAIT_MAX_S = _cfg("watch.conflito_espera_max_s", 6 * 3600)
# Merge só com APROVADO do revisor no head atual (revisão de 29/10, R2). Sem veredito por
# este tempo depois da prova verde, o card ganha needs:dono em vez de mergear sozinho.
REVIEW_WAIT_MAX_S = _cfg("watch.revisao_espera_max_s", 6 * 3600)
# Revisão que falhou (nenhum revisor, erro do CLI) é tentada de novo depois deste tempo (R3).
REVIEW_RETRY_S = _cfg("watch.revisao_nova_tentativa_s", 3600)
FILE_RE = re.compile(r"((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:swift|plist|json|ya?ml|py|sh|xcstrings|strings|entitlements))")
EMPTY_QUEUE_PANEL_S = _cfg("watch.fila_vazia_painel_s", 3600)   # aviso de fila vazia no painel, no máximo 1/h
STOP_ANALYSIS_TRIES = 3          # tentativas de analisar a mesma parada antes de desistir e avisar
AGENT_LIMIT_PAUSE_S = 30 * 60    # conta Claude no limite: vigia não chama IA por 30 min
# Limite MENSAL de gasto não volta em 30 min: o vigia tenta de novo só a cada 6 h e avisa uma vez por pausa.
AGENT_MONTHLY_PAUSE_S = _cfg("watch.pausa_limite_mensal_s", 6 * 3600)
NEEDS_RECHECK_S = _cfg("watch.reconferir_needs_s", 30 * 60)
INSTALL_SESSION = "instalar-aparelho"
INSTALL_SCRIPT = STATE_DIR / "instalar.sh"
# Comando que instala o app no aparelho, no worktree `install-main` do projeto.
# Lista de argv (ex.: ["./scripts/instalar-no-iphone.sh"]). Vazio = não instala (FRA-565).
# Texto antigo ainda vale, partido com shlex.split e com aviso para migrar à lista.
# FRA-585/FRA-698: o comando por projeto é `projetos[].entrega` (campo
# `instalacao`), usado antes desta chave. A chave global fica só como reserva de
# projeto sem instalação declarada.
INSTALAR_RESERVA_OBSOLETA = ("watch.instalar_comando é reserva obsoleta: cadastre a instalação "
                             "do projeto em Ajustes › Projetos (FRA-698).")


def instalar_argv(bruto=None) -> tuple[list[str], str]:
    """(argv, aviso). Lista = argv direto. Texto = shlex.split, sem shell, com aviso.

    O aviso pede a migração para a lista. Vazio não avisa e não instala.
    Item que não é texto desliga a instalação em vez de rodar um comando pela metade.
    """
    if bruto is None:
        bruto = _cfg("watch.instalar_comando", [])
    if isinstance(bruto, str):
        texto = bruto.strip()
        if not texto:
            return [], ""
        try:
            partes = shlex.split(texto)
        except ValueError as exc:
            return [], (f"watch.instalar_comando ilegível ({exc}); instalação desligada. "
                        "Migre para uma lista de argv.")
        if not partes:
            return [], ""
        return partes, ("watch.instalar_comando ainda é texto; migre para uma lista de argv "
                        "(programa e argumentos). O texto foi partido com shlex.split, sem shell.")
    if isinstance(bruto, list):
        partes = []
        for item in bruto:
            if not isinstance(item, str) or not item.strip():
                return [], ("watch.instalar_comando: a lista só aceita textos não vazios; "
                            "instalação desligada.")
            partes.append(item)
        return partes, ""
    return [], "watch.instalar_comando: use uma lista de argv; instalação desligada."


INSTALAR_SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "instalar.py"


def instalacao_argv(p) -> tuple:
    """(argv, aviso) da instalação declarada no cadastro do projeto.

    `argv` é a ação a rodar depois do merge (`subir` para serviço, `instalar` para
    artefato). Devolve `None` quando o projeto decidiu não instalar (classe
    `nenhuma`, cadastro inválido ou artefato que exige administrador) — nesse caso
    o vigia não cai na chave global. `[]` significa projeto sem `instalacao`: aí a
    reserva obsoleta `watch.instalar_comando` ainda vale.
    """
    bruto = getattr(p, "instalacao", None)
    if not isinstance(bruto, dict) or not bruto:
        return [], ""
    e = instalar.de_projeto(p)
    if e.erros:
        return None, "instalação recusada: " + "; ".join(e.erros)
    if e.classe == "nenhuma":
        return None, "projeto declara instalação nenhuma; o vigia não instala"
    if e.classe == "servico":
        if not e.subir:
            return None, "instalação de serviço sem comando de subir; o vigia não instala"
        if e.requer_admin:
            return None, "instalação de serviço exige administrador; use a tela Instalar"
        acao = "subir"
    elif e.classe == "artefato":
        if not e.instalar:
            return None, "instalação de artefato sem comando de instalar; o vigia não instala"
        if e.requer_admin:
            return None, ("instalação exige administrador: instale pela tela Instalar "
                          "(o vigia não pode pedir senha)")
        acao = "instalar"
    else:  # pragma: no cover - de_projeto já barra classe desconhecida
        return None, f"classe de instalação desconhecida: {e.classe_declarada}"
    if not INSTALAR_SCRIPT.is_file():
        return None, f"o CLI da instalação não está no bundle: {INSTALAR_SCRIPT}"
    return (["/usr/bin/python3", str(INSTALAR_SCRIPT), acao,
             "--projeto", p.id, "--json"], "")


PANEL_LOG = HOME / "Library" / "Logs" / "TranscentIA" / "lanes-dispatcher.log"
FORMAT_RETRIES = 1  # nova tentativa antes de desistir de uma revisão fora do formato


def panel(msg: str) -> None:
    """Linha no log que o painel mostra (mesmo arquivo do dispatcher), para nada parar calado."""
    try:
        PANEL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with PANEL_LOG.open("a") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} vigia: {msg}\n")
    except OSError:
        pass


def format_failure(st: dict, sha: str) -> bool:
    """Conta uma saída fora do formato para o head; True quando esgotou as tentativas (desistir)."""
    n = st.setdefault("formato_falhas", {}).get(sha, 0) + 1
    st["formato_falhas"][sha] = n
    return n > FORMAT_RETRIES


def log(msg: str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a") as fh:
        fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def sh(args: list[str], cwd: Path | None = None, timeout: int = 120, inp: str | None = None, check: bool = True) -> str:
    env = {**os.environ, "PATH": PATH_ENV}
    out = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env, input=inp)
    if check and out.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])}… ({out.returncode}): {out.stderr.strip()[:300]}"
                           f" | {out.stdout.strip()[-300:]}")
    return out.stdout


def load_state() -> dict:
    caminho = STATE_FILE
    # Migração silenciosa do estado antigo para o projeto padrão na primeira agenda.
    if not caminho.exists() and agenda_ligada():
        if (getattr(projeto(), "id", "") == getattr(projetos.padrao(), "id", "")
                and STATE_FILE_PADRAO.exists()):
            caminho = STATE_FILE_PADRAO
    try:
        st = json.loads(caminho.read_text())
    except Exception:  # noqa: BLE001
        st = {}
    for k in ("reviewed", "alerts", "done_moves", "stops", "needs_checked", "merged", "installs", "formato_falhas", "analise_falhas", "conflitos", "rebases", "bloqueios", "removidas_pelo_vigia", "sem_revisao", "erros_revisao", "caixa_analise", "caixa_desde", "cancelados_limpos", "hooks_dono"):
        st.setdefault(k, {})
    return st


def save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False))
    tmp.replace(STATE_FILE)


# ---------- Linear ----------
def linear(query: str, variables: dict) -> dict:
    """Pede a consulta ao proxy local. O token não passa por este processo."""
    try:
        return proxy_linear.executar_consulta(query, variables)
    except proxy_linear.ErroProxy as exc:
        raise RuntimeError(str(exc)) from None


ISSUE_FIELDS = proxy_linear.ISSUE_FIELDS


def em_ordem(ci: dict | None) -> dict | None:
    """Comentários do mais antigo para o mais novo, como o resto do vigia espera.

    O Linear devolve do mais novo para o mais antigo: `comments(last:30)` trazia os 30
    MAIS ANTIGOS. Card com mais de 30 comentários (FRA-582, 29/10) ficava sem o DONE
    novo, e o PR aprovado não mergeava; a parada mais recente também sumia da triagem.
    Agora a consulta pede os 30 mais novos e aqui eles voltam à ordem cronológica."""
    if ci and ci.get("comments"):
        ci["comments"]["nodes"] = sorted(ci["comments"]["nodes"], key=lambda n: n.get("createdAt") or "")
    return ci


def issue(ident: str) -> dict | None:
    try:
        return em_ordem(linear(proxy_linear.consulta("issue"), {"id": ident})["issue"])
    except RuntimeError as exc:
        log(f"issue {ident}: {exc}")
        return None


def project_issues(state_names: list[str] | None = None) -> list[dict]:
    q = proxy_linear.consulta("issues_projeto")
    nodes: list[dict] = []
    after = None
    # Board grande não pode sumir depois dos 100 primeiros. O teto de 10 páginas
    # evita laço infinito se a API devolver cursor repetido.
    for _ in range(10):
        pagina = linear(q, {"p": projeto_linear(), "after": after})["issues"]
        nodes.extend(em_ordem(n) for n in pagina["nodes"])
        info = pagina.get("pageInfo") or {}
        if not info.get("hasNextPage") or not info.get("endCursor"):
            break
        after = info["endCursor"]
    if state_names:
        nodes = [n for n in nodes if n["state"]["name"] in state_names]
    return nodes


def labels_of(ci: dict) -> set[str]:
    return {n["name"] for n in ci["labels"]["nodes"]}


def comment(issue_id: str, body: str) -> None:
    linear(proxy_linear.consulta("comentar_vigia"), {"i": {"issueId": issue_id, "body": body}})


def add_label(issue_id: str, name: str) -> None:
    if not LABEL_IDS.get(name):
        log(f"linear: etiqueta «{name}» sem id; não apliquei")
        return
    linear(proxy_linear.consulta("adicionar_etiqueta_vigia"), {"id": issue_id, "l": LABEL_IDS[name]})


def remove_label(issue_id: str, name: str) -> None:
    if not LABEL_IDS.get(name):
        return
    linear(proxy_linear.consulta("remover_etiqueta_vigia"), {"id": issue_id, "l": LABEL_IDS[name]})


def prepend_description(ci: dict, text: str) -> None:
    linear(proxy_linear.consulta("atualizar_issue"),
           {"id": ci["id"], "i": {"description": text + (ci.get("description") or "")}})


def set_state(issue_id: str, state_id: str) -> None:
    if not state_id:
        log("linear: estado sem id; não mudei o card")
        return
    linear(proxy_linear.consulta("atualizar_issue"), {"id": issue_id, "i": {"stateId": state_id}})


def diary_append(lines: list[str]) -> None:
    if not lines or not DIARY_DOC_ID:
        return
    try:
        doc = linear(proxy_linear.consulta("ler_documento"), {"id": DIARY_DOC_ID})["document"]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        block = f"\n\n### {stamp} BRT — vigia dos bots (por evento)\n\n" + "\n".join(f"- {l}" for l in lines)
        linear(proxy_linear.consulta("atualizar_documento"),
               {"id": DIARY_DOC_ID, "i": {"content": (doc.get("content") or "") + block}})
    except RuntimeError as exc:
        log(f"diário: {exc}")


def known_errors() -> str:
    """Lista de erros conhecidos das lanes no texto que vai ao revisor e à triagem (FRA-668).

    Fonte única: o documento do Linear (`linear.erros_conhecidos_doc_id`) quando
    configurado com conteúdo; sem isso, o registro canônico versionado em
    `gasto_lanes/erros_conhecidos.py`. Falha de rede não derruba o prompt: o agente
    recebe o registro canônico (fail-closed para o critério de erro conhecido).
    """
    if KNOWN_ERRORS_DOC_ID:
        try:
            doc = linear(proxy_linear.consulta("ler_documento"), {"id": KNOWN_ERRORS_DOC_ID})["document"]
            conteudo = (doc.get("content") or "").strip()
            if conteudo:
                return conteudo[:12000]
        except RuntimeError as exc:
            log(f"erros conhecidos: {exc}")
    try:
        return erros_conhecidos.formatar()
    except Exception as exc:  # noqa: BLE001 — o fallback também falha; o prompt avisa
        log(f"erros conhecidos: {exc}")
        return "(registro de erros conhecidos indisponível agora)"


TETO_NORTE_REVISOR = 4000


def norte_para_revisor(rdir) -> str:
    """§1 a §4 do norte do projeto, lidos da `origin/main` (o glossário fica de fora).

    É a mesma fatia que o Brainstorm usa para gerar os cards: o revisor julga o PR contra o
    texto que o card citou em «Norte servido». A triagem de parada recebe o mesmo texto (R11).
    Sem norte, o prompt diz isso e a revisão ou a triagem segue."""
    caminho = str(getattr(projeto(), "norte", "") or "")
    if not caminho:
        return "(o projeto não tem norte no cadastro)"
    try:
        texto = sh(["git", "show", f"origin/main:{caminho}"], cwd=rdir, timeout=30)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        log(f"norte no prompt: {exc}")
        return "(o norte não está na origin/main deste repositório)"
    corte = texto.find("## §5")
    if corte >= 0:
        texto = texto[:corte]
    texto = texto.strip()
    if not texto:
        return "(o norte está vazio na origin/main)"
    return texto[:TETO_NORTE_REVISOR] + ("\n…(cortado)" if len(texto) > TETO_NORTE_REVISOR else "")


def nome_do_revisor(agente: str) -> str:
    """Nome do agente que revisa, para o prompt. Antes o texto dizia «você é Claude» mesmo
    quando a revisão caía na reserva (Codex, OpenCode…)."""
    try:
        return catalogo.rotulo(agente) or agente
    except Exception:  # noqa: BLE001 — agente fora do catálogo: vale o nome cru
        return agente


def done_state_id(team_issue: dict) -> str | None:
    nodes = linear(proxy_linear.consulta("estados_do_card"), {"id": team_issue["id"]})["issue"]["team"]["states"]["nodes"]
    for n in nodes:
        if n["type"] == "completed" and n["name"].lower() == "done":
            return n["id"]
    return next((n["id"] for n in nodes if n["type"] == "completed"), None)


def move_done(ci: dict, why: str, diary: list[str]) -> None:
    sid = done_state_id(ci)
    if sid:
        set_state(ci["id"], sid)
        comment(ci["id"], f"[Triagem] {why}; card movido para Done (vigia dos bots).")
        diary.append(f"Triagem · {ci['identifier']} → Done ({why})")
        log(f"{ci['identifier']} → Done")


# ---------- GitHub ----------
def open_prs(repo: dict) -> list[dict]:
    raw = sh(["gh", "pr", "list", "--state", "open", "--limit", "30", "--json",
              "number,title,headRefOid,headRefName,url,mergeStateStatus,isDraft,body,labels,"
              "statusCheckRollup"], cwd=repo["dir"])
    return [p for p in json.loads(raw) if not p.get("isDraft")]


# SHA completo, com fronteira: prefixo de 7 hex dentro do head não casa, nem um
# hex a mais. A comparação do gate é igualdade, nunca startswith.
_SHA40_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")


def cita_sha_completo(texto: str, sha: str) -> bool:
    """O texto cita `sha` como token de 40 hex. Igualdade, não prefixo."""
    alvo = (sha or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", alvo):
        return False
    return any(tok == alvo for tok in _SHA40_RE.findall((texto or "").lower()))


def login_do_gh() -> str:
    """Login do usuário autenticado no `gh`. Cache só em memória; vazio se a leitura falhar."""
    cache = getattr(login_do_gh, "cache", None)
    if cache is not None:
        return cache
    try:
        login = sh(["gh", "api", "user", "--jq", ".login"]).strip()
    except (RuntimeError, OSError):
        return ""
    if login:
        login_do_gh.cache = login  # type: ignore[attr-defined]
    return login


def comentario_confiavel(c: dict) -> bool:
    """O comentário é do usuário autenticado no `gh`.

    `gh pr view --json comments` traz `viewerDidAuthor` em cada comentário: True
    é esse usuário, False é outra pessoa, sem outra chamada. Sem o campo, vale
    `author.login` igual ao login do `gh`. Sem os dois, a autoria é desconhecida
    e o comentário não conta.

    No modelo de mesmo usuário, um agente comprometido ainda comenta com o mesmo
    token. A barreira real é o isolamento (FRA-589, fase 5).
    """
    if not isinstance(c, dict):
        return False
    viu = c.get("viewerDidAuthor")
    if viu is False:
        return False
    if viu is True:
        return True
    autor = c.get("author") if isinstance(c.get("author"), dict) else {}
    login = str(autor.get("login") or "")
    if not login:
        return False
    esperado = login_do_gh()
    return bool(esperado) and login.lower() == esperado.lower()


def comentarios_do_pr(repo: dict, pr: dict) -> list[dict]:
    raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "comments"], cwd=repo["dir"])
    dados = json.loads(raw).get("comments") or []
    return [c for c in dados if isinstance(c, dict)]


def _comentarios_revisor_do_head(repo: dict, pr: dict) -> list[dict]:
    sha = pr.get("headRefOid") or ""
    return [c for c in comentarios_do_pr(repo, pr)
            if tem_tag(c.get("body") or "", TAG_REVISOR)
            and comentario_confiavel(c)
            and cita_sha_completo(c.get("body") or "", sha)]


def revisor_ja_revisou(repo: dict, pr: dict) -> bool:
    """Há [Revisor] do usuário do gh citando o SHA completo deste head."""
    return bool(_comentarios_revisor_do_head(repo, pr))


def veredito_publicado(repo: dict, pr: dict) -> str | None:
    """Veredito do último [Revisor] confiável que cita o SHA completo do head; None sem nenhum."""
    achados = _comentarios_revisor_do_head(repo, pr)
    if not achados:
        return None
    body = achados[-1].get("body") or ""
    return veredito_de(body[achar_tag(body, TAG_REVISOR):])


def veredito_do_head(repo: dict, pr: dict, st: dict) -> str | None:
    """APROVADO, AJUSTES ou None (sem veredito).

    `APROVADO` e `ja-tinha` gravados não trazem autoria. Sem um comentário do
    usuário do gh com o SHA completo, não aprovam e a revisão pode repetir.
    """
    head = pr["headRefOid"]
    v = st["reviewed"].get(head)
    if v in ("APROVADO", "ja-tinha"):
        publicado = veredito_publicado(repo, pr)
        if publicado in ("APROVADO", "AJUSTES"):
            st["reviewed"][head] = publicado
            return publicado
        st["reviewed"].pop(head, None)
        return None
    if v == "AJUSTES":
        return v
    return None


def revisao_pode_tentar(st: dict, head: str, agora: float | None = None) -> bool:
    """Head sem revisão, ou com erro mais velho que REVIEW_RETRY_S (R3)."""
    v = st["reviewed"].get(head)
    if v is None:
        return True
    if not str(v).startswith("erro"):
        return False
    agora = time.time() if agora is None else agora
    return agora - float(st.setdefault("erros_revisao", {}).get(head, 0)) >= REVIEW_RETRY_S


def segurar_sem_aprovacao(ci: dict, pr: dict, st: dict, diary: list[str], agora: float | None = None) -> None:
    """PR pronto sem APROVADO: espera; passou de REVIEW_WAIT_MAX_S, chama o dono (uma vez por head)."""
    agora = time.time() if agora is None else agora
    head = pr["headRefOid"]
    desde = st.setdefault("sem_revisao", {}).setdefault(head, agora)
    if agora - desde < REVIEW_WAIT_MAX_S or st["sem_revisao"].get(head + "|avisado"):
        return
    st["sem_revisao"][head + "|avisado"] = agora
    situacao = st["reviewed"].get(head) or "nenhuma revisão ainda"
    add_label(ci["id"], OWNER_LABEL)
    comment(ci["id"], f"[Gestor] PR #{pr['number']} está pronto (prova verde), mas o head `{head[:7]}` "
                      f"está sem APROVADO do revisor há {int((agora - desde) // 3600)} h ({situacao}). "
                      f"Não mergeio sem revisão: revise o PR ou mergeie à mão, e tire `{OWNER_LABEL}`.")
    diary.append(f"Gestor · {ci['identifier']} PR #{pr['number']} sem revisão há "
                 f"{int((agora - desde) // 3600)} h → chamou o dono")


def devolver_por_ajustes(ci: dict, pr: dict, st: dict, diary: list[str] | None = None) -> bool:
    """Card com AJUSTES volta à fila, uma vez por head.

    A fila do dispatcher lê só a coluna do `linear.state_todo_id` (o id vem dos
    Ajustes, por `linear_ids`; nunca o literal «Todo»). Sem isto o card ficava em
    In Review com o PR parado: o [`merge_ready`] só olhava APROVADO e seguia.
    """
    head = str(pr.get("headRefOid") or "")
    feitos = st.setdefault("ajustes_devolvidos", {})
    if not head or head in feitos:
        return False
    if not STATE_TODO_ID:
        # Sem a coluna dos Ajustes não adivinha: o card espera e o gestor avisa.
        log(f"{ci.get('identifier')}: AJUSTES sem `linear.state_todo_id`; card fica em In Review")
        return False
    if labels_of(ci) & BLOCKING:
        # Dono no meio (`needs:dono`) ou freio estourado (`lane:falhou`): não volta sozinho.
        return False
    set_state(ci["id"], STATE_TODO_ID)
    comment(ci["id"],
            f"♻️ **Devolvido à fila**: o revisor pediu AJUSTES no PR #{pr['number']} (head `{head[:7]}`).\n\n"
            "- a revisão completa está no comentário abaixo e no PR\n"
            "- a lane retoma o mesmo worktree e corrige; o veredito novo vale para o próximo head\n")
    feitos[head] = {"desde": datetime.now().isoformat(timespec="seconds"), "pr": pr["number"]}
    if len(feitos) > 300:  # o state.json não cresce sem fim
        for antigo in sorted(feitos, key=lambda h: str((feitos[h] or {}).get("desde") or ""))[:-300]:
            feitos.pop(antigo, None)
    panel(f"revisor: {ci['identifier']} PR #{pr['number']} AJUSTES → card de volta à fila")
    log(f"{ci['identifier']}: AJUSTES no PR #{pr['number']} → card de volta à fila")
    if diary is not None:
        diary.append(f"Revisor · {ci['identifier']} PR #{pr['number']} AJUSTES → card de volta à fila")
    return True


def card_of(title: str, branch: str) -> str | None:
    m = re.search(r"\b(FRA-\d+)\b", title, re.I) or re.search(r"\b(fra-\d+)\b", branch, re.I)
    return m.group(1).upper() if m else None


# ---------- agente ----------
# FRA-599: a triagem (`run_agent`) e o revisor compartilham esta lista. Sem cat/head/tail/grep/ls
# e sem `git show/diff/log` cru (`--output` escreve arquivo). O git passa por `git-leitura`.
# O revisor ainda entra na caixa (disco só do repo, rede negada); a triagem usa a lista e a redação.
READ_ONLY_SETTINGS = {
    "permissions": {
        "defaultMode": "dontAsk",
        # FRA-690: o Claude Code 2.1.325 recusa `Glob(./**)`/`Grep(./**)` no allow
        # («is not matched by file permission checks») e a triagem/revisão morria antes
        # de ler o card. Só `Read` tem checagem de arquivo; Glob/Grep entram pelo Read.
        "allow": ["Read(./**)", "Bash(git-leitura:*)"],
        "deny": ["Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch",
                 "Bash(cat:*)", "Bash(/bin/cat:*)", "Bash(head:*)", "Bash(tail:*)",
                 "Bash(grep:*)", "Bash(ls:*)", "Bash(wc:*)",
                 "Bash(git show:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git ls-tree:*)",
                 "Bash(git push:*)", "Bash(git commit:*)", "Bash(git merge:*)", "Bash(git rebase:*)",
                 "Bash(git checkout:*)", "Bash(git reset:*)", "Bash(gh:*)", "Bash(rm:*)",
                 "Bash(curl:*)", "Bash(wget:*)", "Bash(osascript:*)", "Bash(xcodebuild:*)",
                 "Bash(sudo:*)", "Bash(git worktree:*)", "Bash(git clone:*)",
                 "Read(**/.ssh/**)", "Read(**/.config/gh/**)", "Read(**/.aws/**)", "Read(**/.gnupg/**)",
                 "Grep(**/.ssh/**)", "Grep(**/.config/gh/**)", "Grep(**/.aws/**)", "Grep(**/.gnupg/**)"],
    },
    "sandbox": {
        "enabled": True,
        "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": False,
        "allowUnsandboxedCommands": False,
        "excludedCommands": [],
        "network": {
            "allowedDomains": [],
            "deniedDomains": ["*"],
            "strictAllowlist": True,
            "allowLocalBinding": False,
        },
        "filesystem": {
            "denyRead": ["~/.ssh", "~/.config/gh", "~/.aws", "~/.gnupg"],
            "denyWrite": [".git"],
        },
    },
}


def prompt(name: str) -> str:
    """Prompts versionados em tuttidash/bots/prompts, instalados em ~/.transcentia/bots/prompts."""
    return (PROMPTS_DIR / f"{name}.md").read_text()


LIMIT_FILE = STATE_DIR / "limite-agente"
LIMIT_RE = re.compile(r"(hit your|reached your)[^|\n]{0,60}limit|rate.?limit|usage limit", re.I)
MONTHLY_RE = re.compile(r"monthly (spend|usage|spending) limit", re.I)


def ler_pausa() -> tuple[float, bool]:
    """(até quando, se é o limite mensal). (0, False) sem pausa gravada."""
    try:
        linhas = LIMIT_FILE.read_text().split()
        return float(linhas[0]), "mensal" in linhas[1:]
    except (OSError, ValueError, IndexError):
        return 0.0, False


def agent_paused() -> bool:
    """True enquanto a conta Claude está no limite (sem chamar IA para não gastar ciclos à toa)."""
    until, mensal = ler_pausa()
    if not until:
        return False
    if until > time.time():
        return True
    LIMIT_FILE.unlink(missing_ok=True)
    if mensal:
        log("pausa do limite mensal acabou; o vigia tenta o Claude de novo")
    else:
        panel("conta Claude saiu do limite; vigia volta a analisar paradas e revisar PRs")
    return False


def note_agent_failure(exc: Exception) -> None:
    """Falha do `claude -p` por limite de uso pausa a IA do vigia e avisa no painel."""
    if LIMIT_RE.search(str(exc)) and not agent_paused():
        mensal = bool(MONTHLY_RE.search(str(exc)))
        until = time.time() + (AGENT_MONTHLY_PAUSE_S if mensal else AGENT_LIMIT_PAUSE_S)
        LIMIT_FILE.write_text(f"{until}{' mensal' if mensal else ''}")
        if mensal:
            panel(f"conta Claude sem cota mensal de gasto; vigia tenta de novo às {datetime.fromtimestamp(until):%H:%M} "
                  "(para voltar antes, suba o limite em claude.ai/settings/usage)")
        else:
            panel(f"conta Claude no limite de uso; vigia pausa a IA até {datetime.fromtimestamp(until):%H:%M} "
                  "e tenta de novo (paradas e revisões ficam pendentes, não perdidas)")


def run_agent(text: str, cwd: Path, tag: str, agente: str | None = None, modelo: str = "opus", esforco: str | None = None,
              teto: str | float | None = None) -> str:
    RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(READ_ONLY_SETTINGS, fh)
        settings = fh.name
    mcp = STATE_DIR / "empty-mcp.json"
    if not mcp.exists():
        mcp.write_text('{"mcpServers":{}}')
    # A análise de parada e de PR é do vigia, Claude headless (GESTAO_IOS §5). As flags do
    # `claude -p` não existem em opencode/codex/grok: a análise de card de opencode saía
    # "Unrecognized flag: -p" e a parada ficava sem análise (FRA-449, 19/10).
    cli = "claude"
    args = [cli, "-p", "--output-format", "text", "--permission-mode", "default",
            "--settings", settings, "--strict-mcp-config", "--mcp-config", str(mcp),
            "--max-budget-usd", str(teto or CLAUDE_BUDGET_USD), "--model", modelo, "--effort", esforco or ("high" if modelo == "opus" else "low")]
    started = time.time()
    try:
        out = sh(args, cwd=cwd, timeout=CLAUDE_TIMEOUT_S, inp=text)
    except Exception as exc:  # noqa: BLE001
        if caixa.tem_segredo(str(exc)):
            _log_saida_agente(tag, str(exc))
        note_agent_failure(exc)
        raise
    finally:
        os.unlink(settings)
    _log_saida_agente(tag, out)
    log(f"agente {tag} [{modelo}/{args[-1]}]: {int(time.time() - started)} s, {len(out)} chars")
    return out.strip()


def _log_saida_agente(tag: str, texto: str) -> None:
    """Grava o log já redigido. Se havia credencial, não devolve o texto para publicar."""
    RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
    (RUN_LOG_DIR / f"{tag}-{datetime.now():%Y%m%d-%H%M%S}.md").write_text(caixa.redigir(texto))
    if caixa.tem_segredo(texto):
        raise caixa.SegredoDetectado()


def chamar_dono_segredo(ci: dict | None, diary: list[str] | None, onde: str) -> None:
    """Não publica a saída. Avisa o dono sem repetir o texto que vazaria."""
    msg = (f"[Gestor] {onde}: a saída do agente trazia credencial ou chave. "
           f"Não publiquei. Confira e tire `{OWNER_LABEL}`.")
    panel(msg)
    if diary is not None:
        diary.append(msg)
    if not ci:
        return
    add_label(ci["id"], OWNER_LABEL)
    comment(ci["id"], msg)


def lane_of(ci: dict | None) -> str:
    if not ci:
        return "desconhecida"
    names = labels_of(ci)
    for agente in AGENTES_NOMES:
        if agente in names:
            return agente
    return "manual"


def max_parallel_para(agente: str) -> int:
    """Limite de tarefas simultâneas: por agente se configurado, senão o global."""
    try:
        v = (MAX_PARALLEL_POR_AGENTE or {}).get(agente)
        return int(v) if v else int(MAX_PARALLEL)
    except (TypeError, ValueError):
        return int(MAX_PARALLEL)


def fmt_comments(ci: dict | None, limit: int = 6, cut: int = 1500) -> str:
    if not ci:
        return "(sem card)"
    nodes = ci["comments"]["nodes"][-limit:]
    return "\n\n---\n".join(n["body"][:cut] for n in nodes) or "(sem comentários)"


def lane_log_tail(ident: str) -> tuple[str, str]:
    logs = sorted((HOME / "Library/Logs/TranscentIA/lanes").glob(f"{ident}-*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not logs:
        return "-", "(sem log de lane)"
    return logs[-1].name, logs[-1].read_text(errors="replace")[-6000:]


INSTR_RE = re.compile(r"^INSTRU[ÇC][ÃA]O:\s*(.+)$", re.M | re.I)


def stop_note(ci: dict, text: str, count: int, reason: str) -> str | None:
    """Contramedida FRA-326 (11/10): a instrução da triagem ficava só no comentário e a lane só lê a
    descrição: a parada repetia pela mesma instrução. Devolve o bloco para o topo da descrição, ou None se
    não há instrução ou ela já está lá."""
    m = INSTR_RE.search(text)
    if not m:
        return None
    instr = m.group(1).strip()
    if not instr or instr in (ci.get("description") or ""):
        return None
    return (f"> ⛔ **Retomada {count} ({reason[:80]}), triagem {datetime.now():%d/%m %H:%M}:** {instr}\n"
            "> (instrução da parada anterior; vale antes de tudo abaixo)\n\n")


def decision(text: str) -> str:
    m = re.search(r"^DECIS[ÃA]O:\s*(\w+)", text, re.M | re.I)
    return m.group(1).lower() if m else "manter"


RETOMADA_RE = re.compile(r"^> ⛔ \*\*Retomada \d+[^\n]*\n> \(instru[çc][ãa]o da parada anterior[^\n]*(?:\n|$)\n*", re.M)


def limpar_retomadas(desc: str) -> tuple[str, list[str]]:
    """Tira da descrição os blocos que o `stop_note` pôs no topo. Devolve (descrição nova,
    blocos tirados). O resto do texto fica como estava."""
    tirados = [m.group(0).rstrip("\n") for m in RETOMADA_RE.finditer(desc or "")]
    return (RETOMADA_RE.sub("", desc or "") if tirados else (desc or "")), tirados


def set_description(ci: dict, text: str) -> None:
    linear(proxy_linear.consulta("atualizar_issue"), {"id": ci["id"], "i": {"description": text}})


def expirar_retomadas(issues: list[dict], st: dict, diary: list[str]) -> None:
    """PRD 29/10, mudança 2: a instrução da triagem expira quando o dono libera o card.

    Liberar = `needs:dono` sumiu (dono ou `recheck_needs`), ou `lane:falhou` sumiu sem ter
    sido o vigia (o `voltar_fila` tira a label logo depois de escrever a instrução, e aí ela
    vale). Na liberação o vigia tira os blocos de Retomada da descrição, cita o texto num
    comentário e zera o contador de paradas do card. Sem o zero, a 1ª falha depois da
    liberação já contava como a 4ª e chamava o dono sem triagem (FRA-581, 29/10)."""
    vigiadas = (OWNER_LABEL, "lane:falhou")
    st.setdefault("bloqueios", {})
    st.setdefault("removidas_pelo_vigia", {})
    vistos: set[str] = set()
    for ci in issues:
        ident = ci["identifier"]
        vistos.add(ident)
        atuais = labels_of(ci) & set(vigiadas)
        antes = set(st["bloqueios"].get(ident, []))
        sumiram = antes - atuais
        pelo_vigia = {lb for lb in sumiram if f"{ident}|{lb}" in st["removidas_pelo_vigia"]}
        liberado = OWNER_LABEL in sumiram or ("lane:falhou" in sumiram and "lane:falhou" not in pelo_vigia)
        for lb in sumiram:
            st["removidas_pelo_vigia"].pop(f"{ident}|{lb}", None)
        if atuais:
            st["bloqueios"][ident] = sorted(atuais)
        else:
            st["bloqueios"].pop(ident, None)
        if not liberado:
            continue
        if ident in st["stops"]:
            st["stops"][ident]["motivos"] = {}
        nova, tirados = limpar_retomadas(ci.get("description") or "")
        if not tirados:
            continue
        set_description(ci, nova)
        ci["description"] = nova
        comment(ci["id"], "[Triagem] Card liberado: tirei da descrição a instrução de retomada, "
                          "que valia para a parada anterior. Texto tirado (se ainda valer, cole de volta):\n\n"
                          + "\n\n".join(tirados))
        diary.append(f"Triagem · {ident} liberado → {len(tirados)} instrução(ões) de retomada tirada(s)")
    for ident in list(st["bloqueios"]):
        if ident not in vistos:
            st["bloqueios"].pop(ident, None)
    for chave in list(st["removidas_pelo_vigia"]):
        if chave.split("|", 1)[0] not in vistos:
            st["removidas_pelo_vigia"].pop(chave, None)


# ---------- 0/1. merge + instalação no aparelho ----------
def tmux_alive(session: str) -> bool:
    return subprocess.run(["tmux", "has-session", "-t", session], capture_output=True,
                          env={**os.environ, "PATH": PATH_ENV}).returncode == 0


def start_install(ref: str, tag: str, card_id: str | None, st: dict, diary: list[str]) -> bool:
    """Instala ou sobe a instalação numa sessão tmux própria (E14).

    Ordem (FRA-698): a `instalacao` do cadastro do projeto manda. Projeto sem ela
    cai na reserva obsoleta `watch.instalar_comando`, no worktree
    `<worktrees>/install-main`. Projeto que declara `nenhuma` não instala nada.
    O comando entra como argv, cada pedaço citado para o tmux não reabrir um shell.
    """
    if tmux_alive(INSTALL_SESSION):
        log(f"instalação {tag}: outra instalação em andamento, fica para o próximo tick")
        return False
    p = projeto()
    argv, aviso = instalacao_argv(p)
    if aviso:
        log(aviso)
    if argv is None:
        return True                  # decidido: não instalar; o pendente pode ser limpo
    if argv:
        trava = instalar.bloqueio(p)
        if trava:
            log(f"instalação {tag}: {trava}; fica para o próximo tick")
            return False
        out = HOME / "Library/Logs/TranscentIA" / f"instalacao-{tag}-{datetime.now():%Y%m%d-%H%M%S}.log"
        comando = " ".join(shlex.quote(x) for x in argv)
        cmdline = (f"{comando} > {shlex.quote(str(out))} 2>&1; "
                   f"echo $? > {shlex.quote(str(out) + '.exit')}")
        sh(["tmux", "new-session", "-d", "-s", INSTALL_SESSION,
            "-c", str(p.repo), "/bin/bash", "-c", cmdline])
        st["installs"]["atual"] = {"ref": ref, "tag": tag, "card_id": card_id, "log": str(out),
                                   "projeto": p.id, "origem": "instalacao",
                                   "inicio": datetime.now().isoformat(timespec="seconds")}
        diary.append(f"Gestor · instalação do projeto iniciada ({ref}); log {out.name}")
        log(f"instalação {tag} iniciada ({ref})")
        return True
    # Reserva obsoleta: projeto sem `instalacao` continua como antes (FRA-565/FRA-585).
    log(INSTALAR_RESERVA_OBSOLETA)
    argv, aviso = instalar_argv()
    if aviso:
        log(aviso)
    if not argv:
        return True
    wt = p.worktrees / "install-main"
    codigo, detalhe = projetos.checar_alvo_instalar(p.repo, wt, cadastro=p)
    if codigo:
        log(f"instalação {tag} recusada: {detalhe.splitlines()[0]}")
        return False
    out = HOME / "Library/Logs/TranscentIA" / f"device-build-{tag}-{datetime.now():%Y%m%d-%H%M%S}.log"
    cmdline = " ".join(shlex.quote(x) for x in
                       ["/bin/bash", str(INSTALL_SCRIPT), ref, str(out), str(p.repo), str(wt), *argv])
    sh(["tmux", "new-session", "-d", "-s", INSTALL_SESSION, cmdline])
    st["installs"]["atual"] = {"ref": ref, "tag": tag, "card_id": card_id, "log": str(out),
                               "projeto": p.id, "origem": "watch.instalar_comando",
                               "inicio": datetime.now().isoformat(timespec="seconds")}
    diary.append(f"Gestor · instalação no aparelho iniciada ({ref}); log {out.name}")
    log(f"instalação {tag} iniciada ({ref})")
    return True


def check_install(st: dict, diary: list[str]) -> None:
    cur = st["installs"].get("atual")
    if not cur or tmux_alive(INSTALL_SESSION):
        return
    exit_f = Path(cur["log"] + ".exit")
    rc = exit_f.read_text().strip() if exit_f.exists() else "?"
    ok = rc == "0"
    rotulo = "Instalação" if cur.get("origem") == "instalacao" else "Instalação no aparelho"
    msg = (f"[Gestor] {rotulo} de `{cur['ref']}`: {'concluída' if ok else f'falhou (código {rc})'}. "
           f"Log: `{cur['log']}`")
    if cur.get("card_id"):
        try:
            comment(cur["card_id"], msg)
        except RuntimeError as exc:
            log(f"comentário da instalação: {exc}")
    diary.append(msg.replace("[Gestor] ", "Gestor · "))
    log(msg)
    st["installs"]["ultima"] = dict(cur, rc=rc)
    st["installs"].pop("atual", None)
    # Falha não reinstala sozinha em laço: fica no card/diário para a próxima rodada de merge ou para o gestor.


# Check que o workflow publica no PR (FRA-610). É a prova que autoriza o merge.
NOME_PROVA_REMOTA = "prova-remota"


def proof_passed(pr: dict, rollup) -> bool:
    """Prova verde no head: `prova-remota` com SUCCESS no SHA completo (FRA-611).

    Prova local, `→ verde` no corpo do PR e comentário DONE não autorizam o
    merge. Check de outro SHA, prefixo ou check pendente não passa.
    """
    head = str(pr.get("headRefOid") or "")
    return revisao_ia.veredito_check(head, head, rollup, nome=NOME_PROVA_REMOTA) == "verde"


def waiting_device_test(ci: dict, pr: dict) -> bool:
    names = labels_of(ci) | {l["name"] for l in pr.get("labels") or []}
    return bool(names & DEVICE_TEST_LABELS)


def _itens_rollup(bruto) -> list:
    """`statusCheckRollup` do gh: lista, ou objeto com `nodes`/`contexts`."""
    if isinstance(bruto, dict):
        bruto = bruto.get("nodes") or bruto.get("contexts") or []
    return list(bruto) if isinstance(bruto, list) else []


def motivo_checks(pr: dict) -> str | None:
    """Por que o rollup segura o merge, ou None se não há FAILURE nem PENDING.

    Sem a lista não dá para afirmar que o PR está limpo: o merge espera.
    CheckRun traz `conclusion`/`status`; StatusContext traz `state`."""
    if "statusCheckRollup" in pr:
        itens = _itens_rollup(pr.get("statusCheckRollup"))
    else:
        try:
            raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "statusCheckRollup"],
                     cwd=REPOS["app"]["dir"])
            itens = _itens_rollup(json.loads(raw).get("statusCheckRollup"))
        except (RuntimeError, ValueError, OSError):
            return "statusCheckRollup indisponível"
    ruins = []
    for item in itens:
        if not isinstance(item, dict):
            continue
        conclusion = str(item.get("conclusion") or "").upper()
        status = str(item.get("status") or "").upper()
        state = str(item.get("state") or "").upper()
        if conclusion == "FAILURE" or state == "FAILURE" or status == "PENDING" or state == "PENDING":
            ruins.append(str(item.get("name") or item.get("context") or item.get("workflowName") or "check"))
    if ruins:
        return "checks " + ", ".join(ruins)
    return None


def segurar_has_hooks(ci: dict, pr: dict, st: dict, diary: list[str]) -> None:
    """HAS_HOOKS não é CI vermelho: checks passaram e um pre-receive hook segura.

    O merge não acontece. O dono é chamado uma vez por head. Não vira `lane:falhou`."""
    head = pr.get("headRefOid") or ""
    ja = st.setdefault("hooks_dono", {})
    if ja.get(head):
        return
    ja[head] = time.time()
    add_label(ci["id"], OWNER_LABEL)
    comment(ci["id"],
            f"[Gestor] PR #{pr['number']} está com `mergeStateStatus` HAS_HOOKS "
            f"(pre-receive hook, não é check vermelho nem CI falhando). "
            f"Não mergeio sozinho. Confira os hooks e mergeie à mão, e tire `{OWNER_LABEL}`.")
    diary.append(f"Gestor · {ci['identifier']} PR #{pr['number']} HAS_HOOKS → chamou o dono")
    log(f"{ci['identifier']} PR #{pr['number']}: HAS_HOOKS, merge seguro, dono chamado")


def rollup_de(pr: dict, repo: dict | None = None) -> list:
    """`statusCheckRollup` já no PR, ou a consulta ao gh quando o campo não veio."""
    if "statusCheckRollup" in pr:
        return revisao_ia.normalizar_rollup(pr.get("statusCheckRollup"))
    repo = repo or REPOS["app"]
    try:
        raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "statusCheckRollup"], cwd=repo["dir"])
        return revisao_ia.normalizar_rollup(json.loads(raw).get("statusCheckRollup"))
    except (RuntimeError, ValueError, OSError):
        return []


def chamar_dono_revisao(st: dict, ci: dict, pr: dict) -> None:
    """Check vermelho ou segredo: uma vez por SHA. O texto não leva o corpo da revisão."""
    sha = str(pr.get("headRefOid") or "")
    ja = st.setdefault("revisao_ia_dono", {})
    if sha and ja.get(sha):
        return
    if sha:
        ja[sha] = time.time()
    add_label(ci["id"], OWNER_LABEL)
    comment(ci["id"],
            f"[Gestor] PR #{pr.get('number')} head `{sha}`: o check `{revisao_ia.NOME_DO_CHECK}` "
            f"não deixou publicar a revisão. Nada de segredo foi para o PR. "
            f"Veja o check e tire `{OWNER_LABEL}`.")


def comentarios_de(pr: dict, repo: dict) -> list[str]:
    if isinstance(pr.get("comments"), list):
        return [str(c.get("body") or "") for c in pr["comments"] if isinstance(c, dict)]
    raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "comments"], cwd=repo["dir"])
    nodes = json.loads(raw).get("comments") or []
    return [str(c.get("body") or "") for c in nodes if isinstance(c, dict)]


def log_da_revisao(repo: dict, sha: str) -> str:
    if not revisao_ia.sha_completo(sha):
        return ""
    raw = sh(["gh", "run", "list", "--commit", sha, "--workflow", "revisao-ia.yml",
              "--json", "databaseId,headSha,conclusion", "--limit", "5"],
             cwd=repo["dir"], check=False)
    if not raw:
        return ""
    try:
        runs = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    for item in runs if isinstance(runs, list) else []:
        if str(item.get("headSha") or "").lower() != sha:
            continue
        if str(item.get("conclusion") or "").upper() != "SUCCESS":
            continue
        ident = str(item.get("databaseId") or "")
        if not ident.isdigit():
            continue
        return sh(["gh", "run", "view", ident, "--log"], cwd=repo["dir"], check=False, timeout=180)
    return ""


def publicar_comentario_redigido(repo: dict, pr: dict, corpo: str) -> None:
    sha = str(pr.get("headRefOid") or "")
    if revisao_ia.detectar_segredo(corpo) or not revisao_ia.comentario_deste_sha(corpo, sha):
        raise RuntimeError("recusei publicar a revisão")
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
        fh.write(corpo)
        caminho = fh.name
    try:
        sh(["gh", "pr", "comment", str(pr["number"]), "--body-file", caminho], cwd=repo["dir"])
    finally:
        os.unlink(caminho)


def listar_prs_revisao(repo: dict) -> list:
    raw = sh(["gh", "pr", "list", "--state", "open", "--limit", "30", "--json",
              "number,title,headRefOid,headRefName,statusCheckRollup"], cwd=repo["dir"])
    data = json.loads(raw)
    return data if isinstance(data, list) else []


def _publicar_uma_revisao(repo: dict, st: dict, diary: list[str], pr: dict) -> None:
    sha = str(pr.get("headRefOid") or "")
    rollup = rollup_de(pr, repo)
    comentarios: list[str] = []
    log = ""
    if revisao_ia.veredito_check(sha, sha, rollup) == "verde":
        comentarios = comentarios_de(pr, repo)
        if not any(revisao_ia.comentario_deste_sha(c, sha) for c in comentarios):
            log = log_da_revisao(repo, sha)
    acao = revisao_ia.acao_da_revisao(sha, sha, rollup, log, comentarios)
    if acao["acao"] == "comentar" and acao["corpo"]:
        publicar_comentario_redigido(repo, pr, acao["corpo"])
        diary.append(f"Revisor · PR #{pr.get('number')} head `{sha}` publicado do runner limpo")
        return
    if acao["acao"] != "dono":
        return
    card = card_of(str(pr.get("title") or ""), str(pr.get("headRefName") or ""))
    ci = issue(card) if card else None
    if ci:
        chamar_dono_revisao(st, ci, pr)
        return
    panel(f"PR #{pr.get('number')}: revisão remota não publicada; sem card para chamar o dono")


def publicar_revisoes_remotas(repo: dict, st: dict, diary: list[str]) -> None:
    """Publica o comentário já redigido no runner. Segredo ou check vermelho chama o dono."""
    for pr in listar_prs_revisao(repo):
        try:
            _publicar_uma_revisao(repo, st, diary, pr)
        except Exception as exc:  # noqa: BLE001
            log(f"revisão remota PR #{pr.get('number')}: {exc}")


def garantir_revisao(repo: dict, st: dict, diary: list[str]) -> None:
    """Garante que o PR tenha revisão (APROVADO ou AJUSTES).

    Sempre produz revisão:
    - Tenta o runner remoto primeiro (quando o workflow existe na main).
    - Fallback local via review_pr para projetos sem workflow (docs, TranscentIA etc.).
    - Detecta mudanças só de documentação e usa revisão mais leve (ainda exige APROVADO).
    """
    publicar_revisoes_remotas(repo, st, diary)

    usar_fallback = _cfg("watch.usar_fallback_local_revisao", True)
    if not usar_fallback:
        return

    for pr in open_prs(repo):
        head = pr.get("headRefOid") or ""
        if not head:
            continue
        v = st.get("reviewed", {}).get(head)
        if v in ("APROVADO", "AJUSTES"):
            continue

        docs_only = eh_mudanca_somente_documentacao(pr)
        tag = "fallback-local-docs" if docs_only else "fallback-local"
        if docs_only:
            log(f"PR #{pr.get('number')}: mudança somente documentação — revisão leve")

        # Fallback local: chama a lógica existente de review_pr
        # (que já lida com escolher_revisor, prompt, publicação de comentário etc.)
        try:
            review_pr(tag, repo, pr, st, diary)
            log(f"revisao fallback local usada para PR #{pr.get('number')}" + (" (docs-only)" if docs_only else ""))
        except Exception as exc:  # noqa: BLE001
            log(f"revisao fallback local falhou PR #{pr.get('number')}: {exc}")


# O check revisao-ia é opcional (exige_revisao_ia). 
# Mesmo sem o workflow, o fluxo agora GARANTE revisão via fallback local
# (garantir_revisao + review_pr). Projetos de documentação e sem workflow
# recebem revisão automática (leve quando só docs).
WORKFLOW_REVISAO = ".github/workflows/revisao-ia.yml"


def exige_revisao_ia(repo: dict) -> bool:
    """True se a `origin/main` do repo tem o workflow da revisao-ia.

    Nota: mesmo quando False, o fluxo agora garante revisão via fallback local
    (garantir_revisao). O check só é exigido para o status do CI.
    """
    pasta = repo.get("dir")
    if not pasta:
        return True
    try:
        sh(["git", "rev-parse", "--verify", "-q", "origin/main^{commit}"], cwd=pasta, timeout=30)
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return True                                  # repo ou main ilegível: falha fechado
    try:
        sh(["git", "cat-file", "-e", f"origin/main:{WORKFLOW_REVISAO}"], cwd=pasta, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return True
    except RuntimeError:
        return False                                 # main legível e sem o workflow
    return True


def merge_ready(st: dict, diary: list[str], repo_key: str = "app", repo: dict | None = None) -> None:
    repo = repo or REPOS.get(repo_key) or REPOS["app"]
    antigo = REPOS.get("app")
    REPOS["app"] = repo
    try:
        _merge_ready(st, diary, repo_key)
    finally:
        if antigo is not None:
            REPOS["app"] = antigo


def _merge_ready(st: dict, diary: list[str], repo_key: str) -> None:
    repo = REPOS["app"]
    prs = {card_of(p["title"], p["headRefName"]): p for p in open_prs(repo)}
    for ci in sorted(project_issues(["In Review"]), key=lambda c: c.get("sortOrder") or 0):
        pr = prs.get(ci["identifier"])
        if not pr or labels_of(ci) & BLOCKING:
            continue
        if pr.get("isDraft"):
            # FRA-611: rascunho espera a prova remota. Não mergeia.
            continue
        if waiting_device_test(ci, pr):
            key = f"{repo_key}#{pr['number']}@{pr['headRefOid'][:7]}"
            if st["installs"].get("branch_feita") != key and start_install(
                    f"branch:{pr['headRefName']}", f"pr{pr['number']}", ci["id"], st, diary):
                st["installs"]["branch_feita"] = key
            continue
        rollup = rollup_de(pr, repo)
        if not proof_passed(pr, rollup):
            continue
        veredito = veredito_do_head(repo, pr, st)
        if veredito == "AJUSTES":
            devolver_por_ajustes(ci, pr, st, diary)
            continue
        if veredito != "APROVADO":
            segurar_sem_aprovacao(ci, pr, st, diary)
            continue
        sha_head = str(pr.get("headRefOid") or "")
        exigir_revisao = exige_revisao_ia(repo)
        revisao = revisao_ia.veredito_check(sha_head, sha_head, rollup) if exigir_revisao else "verde"
        if not exigir_revisao:
            log(f"{ci['identifier']} PR #{pr['number']}: {revisao_ia.NOME_DO_CHECK} dispensado "
                f"(sem workflow — revisão garantida por fallback local)")
        if revisao == "vermelho":
            # Check falho bloqueia o merge e chama o dono. O corpo da revisão não entra aqui.
            chamar_dono_revisao(st, ci, pr)
            log(f"{ci['identifier']} PR #{pr['number']}: merge bloqueado (check {revisao_ia.NOME_DO_CHECK})")
            continue
        if revisao != "verde":
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado ({revisao_ia.NOME_DO_CHECK} pendente)")
            continue
        estado = pr.get("mergeStateStatus")
        if estado == "HAS_HOOKS":
            segurar_has_hooks(ci, pr, st, diary)
            continue
        if estado == "UNSTABLE":
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado (UNSTABLE)")
            continue
        if estado != "CLEAN":
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado ({estado})")
            continue
        checks = motivo_checks(pr)
        if checks:
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado ({checks})")
            continue
        try:
            tocados = protegidos_no_merge(pr)
        except RuntimeError as exc:
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado (arquivos do PR indisponíveis: {exc})")
            continue
        if tocados:
            log(f"{ci['identifier']} PR #{pr['number']}: merge adiado (caminho protegido: {', '.join(tocados)})")
            continue
        if hold_for_heavier(ci, pr, st, diary):
            continue
        sh(["gh", "pr", "merge", str(pr["number"]), "--squash", "--match-head-commit", pr["headRefOid"]],
           cwd=repo["dir"], timeout=180)
        st["merged"][f"{repo_key}#{pr['number']}"] = datetime.now().isoformat(timespec="seconds")
        st["done_moves"][f"{repo_key}#{pr['number']}"] = ci["identifier"]
        eventos.registrar(LANES_DIR / "eventos.jsonl", projeto=projeto().id,
                          card=ci["identifier"], lane=lane_of(ci) or "revisor",
                          etapa="merge", status="mergeado", sha=str(pr.get("headRefOid") or ""),
                          pr=f"#{pr['number']}")
        move_done(ci, f"PR #{pr['number']} mergeado com a prova do dispatcher verde e revisão APROVADO", diary)
        st["installs"]["pendente_main"] = True
        st["installs"]["card_main"] = ci["id"]
        st["installs"]["repo_main"] = repo_key
        return  # um merge por vez


def pr_files(pr: dict) -> set[str]:
    """Basename, de propósito: o conflito entre cards compara o nome, sem a pasta."""
    raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "files", "-q", ".files[].path"],
             cwd=REPOS["app"]["dir"], check=False)
    return {l.rsplit("/", 1)[-1] for l in raw.splitlines() if l.strip()}


def eh_mudanca_somente_documentacao(pr: dict) -> bool:
    """Detecta PRs que tocam apenas arquivos de documentação (não código).

    Usado para revisão mais leve, mas *ainda exige* APROVADO.
    Nunca pula a revisão.
    """
    try:
        arquivos = pr_files(pr) | set(pr.get("files") or [])
        if not arquivos:
            # fallback: consulta completa
            raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "files", "-q", ".files[].path"],
                     cwd=REPOS.get("app", {}).get("dir", "."), check=False)
            arquivos = {l.rsplit("/", 1)[-1] for l in raw.splitlines() if l.strip()}
        doc_exts = (".md", ".mdx", ".rst", ".txt", ".adoc")
        doc_dirs = ("docs/", "doc/", "documentation/", "README")
        for f in arquivos:
            f_lower = f.lower()
            if any(f_lower.endswith(ext) for ext in doc_exts):
                continue
            if any(d in f_lower for d in doc_dirs):
                continue
            # Qualquer outro arquivo (código, config, etc.) → não é só docs
            return False
        return bool(arquivos)  # só docs se tinha arquivos e todos eram docs
    except Exception:
        return False


def pr_paths(pr: dict) -> list[str]:
    """Caminhos completos dos arquivos do PR. Não substitui `pr_files` nem `card_files`."""
    raw = sh(["gh", "pr", "view", str(pr["number"]), "--json", "files", "-q", ".files[].path"],
             cwd=REPOS["app"]["dir"])
    return [linha.strip() for linha in raw.splitlines() if linha.strip()]


def protegidos_no_merge(pr: dict) -> list[str]:
    """Caminhos do PR que casam um glob protegido do projeto (`fnmatch` no caminho inteiro)."""
    globs = protected()
    return [p for p in pr_paths(pr) if any(fnmatch.fnmatch(p, g) for g in globs)]


def hold_for_heavier(ci: dict, pr: dict, st: dict, diary: list[str]) -> bool:
    """True = segurar o merge deste PR: um card mais pesado, ativo e sem bloqueio, mexe nos mesmos
    arquivos e mergeia primeiro. Teto de espera: CONFLICT_WAIT_MAX_S (depois mergeia e o outro rebaseia)."""
    active = [c for c in project_issues(["In Progress", "In Review"])
              if c["id"] != ci["id"] and not (labels_of(c) & BLOCKING)]
    if not active:
        st["conflitos"].pop(ci["identifier"], None)
        return False
    files = pr_files(pr) | card_files(ci)
    hit = heavier_conflict(ci, files, [(c, card_files(c)) for c in active])
    if not hit:
        st["conflitos"].pop(ci["identifier"], None)
        return False
    other, shared = hit
    rec = st["conflitos"].setdefault(ci["identifier"], {"desde": time.time(), "com": other["identifier"]})
    waited = time.time() - rec["desde"]
    if waited > CONFLICT_WAIT_MAX_S:
        if not rec.get("liberado"):
            rec["liberado"] = True
            msg = (f"{ci['identifier']} esperou {int(waited // 3600)} h pelo {other['identifier']} (mais pesado); "
                   f"mergeia agora e o {other['identifier']} rebaseia depois")
            panel(f"conflito: {msg}")
            diary.append(f"Gestor · {msg}")
        return False
    if rec.get("com") != other["identifier"] or not rec.get("avisado"):
        rec.update({"com": other["identifier"], "avisado": True})
        msg = (f"{ci['identifier']} PR #{pr['number']} pronto, mas segura o merge: {other['identifier']} é mais "
               f"pesado e mexe nos mesmos arquivos ({', '.join(sorted(shared)[:6])}). Ordem: "
               f"{other['identifier']} primeiro; este rebaseia na main depois (teto {CONFLICT_WAIT_MAX_S // 3600} h)")
        panel(f"conflito: {msg}")
        comment(ci["id"], f"[Gestor] {msg}.")
        diary.append(f"Gestor · {msg}")
    return True


def rebase_dirty(st: dict, diary: list[str], repo_key: str = "app", repo: dict | None = None) -> None:
    """PR em conflito com a main (DIRTY) no repo indicado."""
    repo = repo or REPOS.get(repo_key) or REPOS["app"]
    antigo = REPOS.get("app")
    REPOS["app"] = repo
    try:
        _rebase_dirty(st, diary, repo_key)
    finally:
        if antigo is not None:
            REPOS["app"] = antigo


def _lane_do_arquivo(arq: Path) -> str:
    """Lane pelo campo ou, em estado antigo, pelo nome `lane-<lane>.json`/namespaced."""
    stem = arq.stem
    if not stem.startswith("lane-"):
        return ""
    resto = stem[len("lane-"):]
    for lane in LANES_CONHECIDAS:
        if resto == lane or resto.endswith("-" + lane):
            return lane
    return ""


def _estados_de_lane():
    """(caminho, estado) de cada lane-*.json válido, aceitando nome com projeto."""
    for arq in LANES_DIR.glob("lane-*.json"):
        try:
            st = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(st, dict) or not st.get("card"):
            continue
        lane = st.get("lane") or _lane_do_arquivo(arq)
        if lane in LANES_CONHECIDAS:
            st = dict(st)
            st["lane"] = lane
            yield arq, st


def _estado_da_lane(lane: str) -> dict | None:
    for _arq, st in _estados_de_lane():
        if st.get("lane") == lane:
            return st
    return None


def _rebase_dirty(st: dict, diary: list[str], repo_key: str) -> None:
    repo = REPOS["app"]
    running = {st.get("card") for _arq, st in _estados_de_lane()}
    for pr in open_prs(repo):
        if pr.get("mergeStateStatus") != "DIRTY":
            continue
        card = card_of(pr["title"], pr["headRefName"])
        key = f"{repo_key}#{pr['number']}@{pr['headRefOid'][:7]}"
        if not card or card in running or key in st["rebases"]:
            continue
        ci = issue(card)
        if not ci or ci["state"]["name"] != "In Review" or labels_of(ci) & BLOCKING:
            continue
        wt = projeto_worktrees() / card.lower()
        st["rebases"][key] = datetime.now().isoformat(timespec="seconds")
        if not (wt / ".git").exists():
            msg = f"{card} PR #{pr['number']} em conflito com a main e sem worktree local; precisa do gestor"
            panel(f"conflito: {msg}")
            comment(ci["id"], f"[Gestor] ⚠️ {msg}.")
            continue
        sh(["git", "fetch", "-q", "origin"], cwd=wt, timeout=180)
        head = sh(["git", "rev-parse", "HEAD"], cwd=wt).strip()
        dirty = [l for l in sh(["git", "status", "--porcelain"], cwd=wt).splitlines()
                 if l.strip() and ".lane/" not in l]
        if head != pr["headRefOid"] or dirty:
            msg = (f"{card} PR #{pr['number']} em conflito com a main, mas o worktree não está no head do PR "
                   f"ou tem mudança local; precisa do gestor")
            panel(f"conflito: {msg}")
            comment(ci["id"], f"[Gestor] ⚠️ {msg}.")
            continue
        out = subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=wt, capture_output=True,
                             text=True, env={**os.environ, "PATH": PATH_ENV})
        conflicted = sh(["git", "diff", "--name-only", "--diff-filter=U"], cwd=wt, check=False).split()
        what = (f"conflito em {', '.join(conflicted[:8])}" if conflicted
                else "a main entrou sem conflito textual (commit de merge local, ainda não enviado)")
        prepend_description(ci,
            f"## Rodada de conflito (vigia, {datetime.now():%d/%m %H:%M})\n\n"
            f"O PR #{pr['number']} ficou em conflito com a `main` depois do merge de um card mais pesado. "
            f"O vigia já rodou `git merge origin/main` neste worktree: {what}.\n\n"
            "- Faça **só** isto: resolva os marcadores de conflito mantendo o que a `main` trouxe e o que este "
            "card fez, `git add` dos arquivos e `git commit --no-edit`.\n"
            "- Rode a prova do card e escreva `.lane/result.json` com `done`. Não refaça o card.\n\n---\n\n")
        set_state(ci["id"], STATE_IN_PROGRESS_ID)
        comment(ci["id"], f"[Gestor] PR #{pr['number']} em conflito com a main: {what}. Card de volta à fila da "
                          "mesma lane para resolver e provar de novo (instrução no topo da descrição).")
        panel(f"conflito: {card} PR #{pr['number']} DIRTY → main juntada no worktree ({what}); volta à lane")
        diary.append(f"Gestor · {card} PR #{pr['number']} em conflito → rodada de rebase na lane")
        log(f"{card}: rebase preparado (merge rc={out.returncode}, conflitos={len(conflicted)})")
        return  # um por ciclo


def install_main_if_pending(st: dict, diary: list[str]) -> None:
    if not st["installs"].get("pendente_main"):
        return
    chave = str(st["installs"].get("repo_main") or "app")
    p = projeto()
    if getattr(p, "repos", None):
        p = p.com_repositorio(chave)
    definir_projeto(p)
    if start_install("main", "main", st["installs"].get("card_main"), st, diary):
        st["installs"]["pendente_main"] = False
        st["installs"].pop("repo_main", None)


# ---------- 2. mergeado e não Done ----------
def merged_not_done(st: dict, diary: list[str]) -> None:
    for key, repo in REPOS.items():
        raw = sh(["gh", "pr", "list", "--state", "merged", "--limit", "10", "--json", "number,title,headRefName"],
                 cwd=repo["dir"])
        for pr in json.loads(raw):
            card = card_of(pr["title"], pr["headRefName"])
            mark = f"{key}#{pr['number']}"
            if not card or mark in st["done_moves"]:
                continue
            ci = issue(card)
            st["done_moves"][mark] = card
            if ci and ci["state"]["type"] not in ("completed", "canceled"):
                move_done(ci, f"PR #{pr['number']} já está na main", diary)


# ---------- 3. paradas ----------
CAUSA_RE = re.compile(r"causa:\s*`([a-z0-9-]+)`")


def stop_reason(ci: dict, label: str) -> tuple[str, str]:
    """(id do comentário da parada, motivo normalizado).

    Melhoria 1 (21/10/2026): o dispatcher grava `- causa: `x`` no comentário; quando
    existe, o motivo é a causa (estável entre rodadas). Sem ela (comentário antigo),
    o texto do motivo sem números e sem o que vem entre parênteses (lista de suítes,
    códigos), que mudava de rodada para rodada e escondia a parada repetida."""
    for n in reversed(ci["comments"]["nodes"]):
        body = n["body"]
        if body.lstrip().startswith("["):
            continue  # análise da triagem/gestor/revisor cita a label, mas não é a parada
        if label in body or "Motivo:" in body:
            c = CAUSA_RE.search(body)
            if c:
                return n["id"], "causa:" + c.group(1)
            m = re.search(r"Motivo:\**\s*(.+)", body) or re.search(rf"{label}\s*\(([^)]+)\)", body)
            raw = (m.group(1) if m else body.splitlines()[0])[:160]
            raw = re.sub(r"\([^)]*(?:\)|$)", "", raw)
            norm = re.sub(r"\s+", " ", re.sub(r"[0-9]+", "#", raw.lower())).strip()
            return n["id"], norm
    return "sem-comentario", "motivo não registrado"


def analysis_failed(st: dict, cid: str) -> bool:
    """Conta uma falha ao analisar a parada `cid`; True quando esgotou as tentativas."""
    n = st.setdefault("analise_falhas", {}).get(cid, 0) + 1
    st["analise_falhas"][cid] = n
    return n >= STOP_ANALYSIS_TRIES


def modelo_da_analise(st: dict, cid: str, count: int) -> str:
    # Análise progressiva da parada (20/10): haiku, depois sonnet, por fim opus, esforço médio.
    # Sobe um nível a cada falha de análise da mesma parada e a cada parada repetida pelo mesmo motivo.
    nivel = min(2, max(st.get("analise_falhas", {}).get(cid, 0), count - 1))
    return ("haiku", "sonnet", "opus")[nivel]


def handle_stops(ci: dict, label: str, st: dict, diary: list[str]) -> bool:
    """Devolve True se usou uma rodada de IA."""
    cid, reason = stop_reason(ci, label)
    per_card = st["stops"].setdefault(ci["identifier"], {"vistos": [], "motivos": {}})
    if label == "lane:falhou" and LANE_FAIL_RE.search(reason):
        # Só modelo/infra colocam a lane em cooldown; prova/card não.
        for lane in catalogo.lanes_por_prioridade():
            if lane in labels_of(ci):
                st.setdefault("lane_falhas", {})[lane] = time.time()
    if cid in per_card["vistos"]:
        return False
    count = per_card["motivos"].get(reason, 0) + 1

    def seen() -> None:
        per_card["vistos"] = (per_card["vistos"] + [cid])[-20:]
        per_card["motivos"][reason] = count
        per_card["ultimo"] = time.time()
        st["analise_falhas"].pop(cid, None)
    if count >= STOPS_TO_CALL:
        add_label(ci["id"], OWNER_LABEL)
        comment(ci["id"], f"[Triagem] {count}ª parada pelo mesmo motivo ({reason}). dono, preciso de você neste "
                          f"card: a causa se repete e a fila não resolve sozinha. O card fica com `{label}` e "
                          f"`{OWNER_LABEL}` até a sua decisão.")
        diary.append(f"Triagem · {ci['identifier']} {label} {count}x ({reason}) → chamou o dono")
        seen()
        return False
    # FRA-532 (23/10/2026 20h33): triagem local primeiro, depois opencode free, Claude por último.
    # Conta Claude no limite não segura mais a análise: só pula a etapa do Claude.
    try:
        text, quem = analisar_parada(ci, label, st, cid, count, reason)
        caixa.exigir_sem_segredo(text)
        problem = None
    except caixa.SegredoDetectado:
        chamar_dono_segredo(ci, diary, f"{ci['identifier']} {label}")
        seen()
        return True
    except Exception as exc:  # noqa: BLE001
        problem = str(exc)[:160]
    if problem:
        if analysis_failed(st, cid):
            seen()
            msg = (f"{ci['identifier']} {label}: a triagem não conseguiu analisar a parada "
                   f"{STOP_ANALYSIS_TRIES}x ({problem}); card parado, precisa do gestor")
            panel(msg)
            comment(ci["id"], f"[Gestor] ⚠️ {msg}.")
            diary.append(f"Triagem · {msg}")
        else:
            panel(f"{ci['identifier']} {label}: análise da parada falhou ({problem}); tento de novo no próximo ciclo")
        return True
    seen()
    dec = decision(text)
    comment(ci["id"], text + rodape_analise(quem))
    if dec == "chamar_dono":
        add_label(ci["id"], OWNER_LABEL)
        diary.append(f"Triagem · {ci['identifier']} {label} → precisa do dono")
    else:
        note = stop_note(ci, text, count, reason)
        if note:
            prepend_description(ci, note)
        remove_label(ci["id"], label)
        st.setdefault("removidas_pelo_vigia", {})[f"{ci['identifier']}|{label}"] = datetime.now().isoformat(timespec="seconds")
        diary.append(f"Triagem · {ci['identifier']} {label} ({count}x: {reason}) → de volta à fila"
                     + (" com a instrução no topo da descrição" if note else ""))
    return True


# ---------- 4. etiqueta do dono ----------
SHADOW_NEEDS_LOG = HOME / 'Library' / 'Logs' / 'TranscentIA' / 'shadow-needs.jsonl'
OLLAMA_URL = 'http://localhost:11434/api/generate'
OLLAMA_TAGS_URL = 'http://localhost:11434/api/tags'
# Aviso do Ollama (servidor parado, sem modelo, modelo não baixado): uma linha a cada 6 h,
# não uma por card. O vigia roda um processo por ciclo, por isso a marca fica em arquivo.
OLLAMA_AVISO_FILE = STATE_DIR / "ollama-aviso.json"
OLLAMA_AVISO_S = 6 * 3600


def ollama_modelos(timeout: float = 3) -> list[str] | None:
    """Modelos baixados no Ollama local; None = servidor fora do ar ou Ollama ausente."""
    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=timeout) as resp:
            dados = json.loads(resp.read())
    except Exception:  # noqa: BLE001
        return None
    return [str(m.get('name') or '') for m in (dados.get('models') or []) if m.get('name')]


def _mesmo_modelo(a: str, b: str) -> bool:
    """`gemma4` e `gemma4:latest` são o mesmo modelo para o Ollama."""
    def n(x: str) -> str:
        return x if ':' in x else x + ':latest'
    return n(a.strip()) == n(b.strip())


def modelo_ollama(instalados: list[str]) -> str:
    """O modelo dos Ajustes (`watch.modelo_needs_ollama`); vazio = o primeiro baixado."""
    escolhido = str(_cfg("watch.modelo_needs_ollama", "") or "").strip()
    return escolhido or (instalados[0] if instalados else "")


def avisar_ollama(msg: str) -> None:
    try:
        marcas = json.loads(OLLAMA_AVISO_FILE.read_text())
    except (OSError, ValueError):
        marcas = {}
    agora = time.time()
    if agora - float(marcas.get(msg, 0) or 0) < OLLAMA_AVISO_S:
        return
    marcas = {k: v for k, v in marcas.items() if agora - float(v or 0) < OLLAMA_AVISO_S}
    marcas[msg] = agora
    try:
        OLLAMA_AVISO_FILE.write_text(json.dumps(marcas))
    except OSError:
        pass
    log(f"ollama: {msg} (Ajustes › Revisão › Modelo local)")


def local_call(p: str, modelo: str | None = None) -> str:
    body = json.dumps({'model': modelo, 'prompt': p, 'stream': False,
                       'options': {'temperature': 0.1, 'num_ctx': 8192}}).encode()
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())['response']


def shadow_needs(ci: dict, p: str, principal: str, principal_por: str, etapa: str) -> None:
    """Sombra (FRA-532): roda a próxima etapa da ordem só para comparar; não comenta nem mexe em label.
    Antes o principal era o opencode e o Ollama a sombra; agora é o contrário."""
    rec = {'ts': datetime.now().isoformat(timespec='seconds'), 'card': ci['identifier'],
           'principal': decision(principal), 'principal_por': principal_por, 'sombra_etapa': etapa}
    t0 = time.time()
    try:
        out, por = ETAPAS_NEEDS[etapa](p)
        rec['sombra'] = decision(out)
        rec['sombra_por'] = por
        rec['sombra_formato_ok'] = True
    except Exception as exc:  # noqa: BLE001
        rec['sombra'] = None
        rec['sombra_erro'] = str(exc)[:160]
    rec['sombra_s'] = round(time.time() - t0, 1)
    rec['igual'] = rec.get('sombra') == rec['principal']
    panel(f"sombra needs {ci['identifier']}: {principal_por}={rec['principal']} {etapa}={rec.get('sombra')} "
          f"({rec['sombra_s']} s)")
    try:
        with open(SHADOW_NEEDS_LOG, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + chr(10))
    except OSError:
        pass


OPENCODE_NEEDS_MODEL = _cfg("watch.modelo_needs_opencode", "opencode/deepseek-v4.1-flash-free")


def privacidade_ok(agente: str, modelo: str) -> tuple[bool, str]:
    """O modelo deste agente pode receber código/texto de card? Só confere agentes com
    `privacidade` no manifesto (os do OpenCode); fail-closed sem o módulo."""
    if not (catalogo.catalogo().get(agente) or {}).get("privacidade"):
        return True, ""
    if privacidade is None:
        return False, "módulo de privacidade ausente"
    return privacidade.pode_receber_codigo(modelo)


def opencode_call(p: str, modelo: str | None = None, cwd: Path | None = None) -> str:
    # Modelo free do opencode (20/10). Agente plan (só lê), numa pasta vazia ou no repo
    # quando a parada pede leitura do código; devolve o texto a partir de [Triagem], sem o rodapé do CLI.
    modelo = modelo or OPENCODE_NEEDS_MODEL
    ok, motivo = privacidade_ok("opencode", modelo)
    if not ok:
        raise RuntimeError(f"privacidade: {motivo}")
    with tempfile.TemporaryDirectory() as tmp:
        out = sh(["opencode", "run", "-m", modelo, "--agent", "plan", p], cwd=cwd or Path(tmp), timeout=300)
    i = achar_tag(out, TAG_TRIAGEM)
    if i < 0:
        raise RuntimeError("opencode: saída fora do formato")
    linhas = [l for l in out[i:].splitlines() if chr(27) not in l and not l.lstrip().startswith("> ")]
    return normalizar_tag(chr(10).join(linhas).strip(), TAG_TRIAGEM)


# ---------- ordem dos modelos do vigia (FRA-532, decisão de 23/10/2026 20h33) ----------
# Local primeiro (Ollama), depois opencode free, Claude só por último. Cada tarefa tem a
# sua ordem nos Ajustes (`watch.ordem_*`, lista ou texto com vírgulas); etapa desconhecida é ignorada.
ORDEM_PADRAO = {
    "needs": ["ollama", "opencode", "claude"],
    "paradas": ["opencode", "claude"],
    "revisao": ["escolhido", "fallback", "opencode-go", "claude"],
}
ETAPAS_VALIDAS = {"needs": {"ollama", "opencode", "claude"}, "paradas": {"opencode", "claude"}}
ETAPAS_APELIDOS: dict = {}
ANALISES_LOG = HOME / "Library" / "Logs" / "TranscentIA" / "vigia-analises.jsonl"
ESFORCOS = ("alto", "medio", "baixo")


class Pular(Exception):
    """Etapa que não se aplica agora (conta no limite): passa para a próxima sem erro."""


def ordem(tarefa: str) -> list[str]:
    v = _cfg(f"watch.ordem_{tarefa}", None)
    if isinstance(v, str):
        v = v.split(",")
    if not isinstance(v, (list, tuple)):
        v = ORDEM_PADRAO[tarefa]
    validas = ETAPAS_VALIDAS.get(tarefa)
    out: list[str] = []
    for e in v:
        e = str(e).strip().lower()
        e = ETAPAS_APELIDOS.get(e, e)
        if e and e not in out and (validas is None or e in validas):
            out.append(e)
    return out or list(ORDEM_PADRAO[tarefa])


def cfg_bool(chave: str, padrao: bool) -> bool:
    v = _cfg(chave, None)
    if v is None:
        return padrao
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "sim", "yes", "on")
    return bool(v)


def registrar_analise(tarefa: str, card: str, quem: str, tentativas: list[dict]) -> None:
    """Quem fez cada análise: linha no painel (log do dispatcher) e no vigia-analises.jsonl."""
    pulos = [f"{t['etapa']}: {t.get('pulou') or t.get('erro')}" for t in tentativas if not t.get("ok")]
    panel(f"{tarefa} {card}: análise feita por {quem}" + (f" (antes: {'; '.join(pulos)[:200]})" if pulos else ""))
    try:
        ANALISES_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ANALISES_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "tarefa": tarefa, "card": card,
                                 "quem": quem, "tentativas": tentativas}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def rodape_analise(quem: str) -> str:
    return f"\n\n_Análise: {quem}._" if quem else ""


def encadear(tarefa: str, card: str, etapas: list[tuple]) -> tuple[str, str, list[dict]]:
    """Tenta cada (nome, fn) na ordem; fn devolve (texto, quem). Pular passa adiante sem contar erro.
    (texto, quem, tentativas) da primeira que responder; RuntimeError se nenhuma responder."""
    tentativas: list[dict] = []
    for nome, fn in etapas:
        t0 = time.time()
        try:
            texto, quem = fn()
        except Pular as exc:
            tentativas.append({"etapa": nome, "pulou": str(exc)[:160]})
            continue
        except caixa.SegredoDetectado:
            raise
        except Exception as exc:  # noqa: BLE001
            tentativas.append({"etapa": nome, "erro": str(exc)[:160], "s": round(time.time() - t0, 1)})
            log(f"{tarefa} {card}: {nome} falhou ({str(exc)[:120]}); tento a próxima")
            continue
        tentativas.append({"etapa": nome, "ok": True, "quem": quem, "s": round(time.time() - t0, 1)})
        registrar_analise(tarefa, card, quem, tentativas)
        return texto, quem, tentativas
    resumo = "; ".join(f"{t['etapa']}: {t.get('pulou') or t.get('erro')}" for t in tentativas) or "nenhuma etapa"
    raise RuntimeError(f"nenhum modelo respondeu ({resumo})")


def formato_triagem(out: str, decisoes: set[str]) -> str:
    """Texto a partir de [Triagem] com uma linha DECISAO válida; senão, erro (a próxima etapa tenta)."""
    i = achar_tag(out, TAG_TRIAGEM)
    if i < 0:
        raise RuntimeError("saída fora do formato (sem [Triagem])")
    texto = normalizar_tag(out[i:].strip(), TAG_TRIAGEM)
    m = re.search(r"^DECIS[ÃA]O:\s*(\w+)", texto, re.M | re.I)
    if not m or m.group(1).lower() not in decisoes:
        raise RuntimeError("saída fora do formato (sem DECISAO válida)")
    return texto


def claude_livre() -> None:
    if agent_paused():
        raise Pular("conta Claude no limite de uso")


def esforco_do_card(ci: dict) -> str:
    nomes = labels_of(ci)
    for e in ESFORCOS:
        if e in nomes:
            return e
    e = str(_cfg("lanes.effort_default", "medio") or "medio")
    return e if e in ESFORCOS else "medio"


def modelo_opencode_por_peso(ci: dict) -> str:
    """O mesmo modelo que a lane opencode usaria neste card (FRA-521: Ajustes por peso,
    senão o manifesto). FRA-690: passa pelo resolvedor, que confere o modelo contra a
    lista boa — o vigia não pode divergir da lane nem usar um id que saiu da lista."""
    e = esforco_do_card(ci)
    m = ""
    try:
        conf = _cfg("lanes.modelo.opencode", None)
        r = catalogo.resolver_modelo(
            "opencode", e, conf, catalogo.ler_cache_modelos(catalogo.CACHE_MODELOS))
        m = str(r.get("modelo") or "")
    except Exception:  # noqa: BLE001 — sem catálogo, o padrão do manifesto segura a triagem
        m = ""
    if not m:
        m = catalogo.modelo_de_effort("opencode", e) or OPENCODE_NEEDS_MODEL
    return m if "/" in m else "opencode/" + m


# --- etiqueta do dono: Ollama -> opencode -> Claude
def needs_ollama(p: str) -> tuple[str, str]:
    instalados = ollama_modelos()
    if instalados is None:
        avisar_ollama("Ollama parado ou não instalado; a triagem segue sem ele")
        raise Pular("Ollama fora do ar")
    modelo = modelo_ollama(instalados)
    if not modelo:
        avisar_ollama("nenhum modelo baixado no Ollama; a triagem segue sem ele")
        raise Pular("Ollama sem modelo")
    if not any(_mesmo_modelo(modelo, m) for m in instalados):
        avisar_ollama(f"modelo {modelo} não baixado; baixe nos Ajustes")
        raise Pular(f"modelo {modelo} não baixado")
    return formato_triagem(local_call(p, modelo), {"remover_needs", "manter"}), "ollama/" + modelo


def needs_opencode(p: str) -> tuple[str, str]:
    return formato_triagem(opencode_call(p), {"remover_needs", "manter"}), OPENCODE_NEEDS_MODEL


def needs_claude(p: str) -> tuple[str, str]:
    claude_livre()
    out = run_agent(p, REPOS["app"]["dir"], "triagem-pendencia", modelo="haiku")
    return formato_triagem(out, {"remover_needs", "manter"}), "claude/haiku"


ETAPAS_NEEDS = {"ollama": needs_ollama, "opencode": needs_opencode, "claude": needs_claude}


def analisar_needs(ci: dict, p: str) -> tuple[str, str]:
    seq = ordem("needs")
    text, quem, tent = encadear("needs", ci["identifier"], [(e, (lambda f=ETAPAS_NEEDS[e]: f(p))) for e in seq])
    venceu = next(t["etapa"] for t in tent if t.get("ok"))
    resto = [e for e in seq[seq.index(venceu) + 1:] if e != "claude"]
    if resto and cfg_bool("watch.sombra_needs", True):
        shadow_needs(ci, p, text, quem, resto[0])
    return text, quem


# --- paradas: opencode -> Claude (a triagem local saiu em 29/10/2026)
def analisar_parada(ci: dict, label: str, st: dict, cid: str, count: int, reason: str) -> tuple[str, str]:
    log_name, tail = lane_log_tail(ci["identifier"])
    dica: list[str] = []
    decisoes = {"voltar_fila", "chamar_dono"}

    def montar() -> str:
        log_tail = ("\n".join(dica) + "\n\n" if dica else "") + tail
        return prompt("triagem-parada").format(
            label=label, card=ci["identifier"], title=ci["title"], state=ci["state"]["name"], count=count,
            reason=reason, desc=(ci.get("description") or "")[:4000], comments=fmt_comments(ci, 4, 1200),
            log_name=log_name, log_tail=log_tail, known_errors=known_errors(),
            norte=norte_para_revisor(REPOS["app"]["dir"]))

    def opencode() -> tuple[str, str]:
        modelo = modelo_opencode_por_peso(ci)
        return formato_triagem(opencode_call(montar(), modelo, REPOS["app"]["dir"]), decisoes), modelo

    def claude() -> tuple[str, str]:
        claude_livre()
        modelo = modelo_da_analise(st, cid, count)
        out = run_agent(montar(), REPOS["app"]["dir"], f"triagem-{ci['identifier']}", agente=lane_of(ci),
                        modelo=modelo, esforco="medium")
        return formato_triagem(out, decisoes), f"claude/{modelo}"

    fns = {"opencode": opencode, "claude": claude}
    text, quem, _ = encadear("parada", ci["identifier"], [(e, fns[e]) for e in ordem("paradas")])
    return text, quem


def needs_prompt(ci: dict, log_name: str, tail: str) -> str:
    return prompt('triagem-pendencia').format(
        card=ci['identifier'], title=ci['title'], state=ci['state']['name'],
        desc=(ci.get('description') or '')[:4000], comments=fmt_comments(ci, 6, 1200),
        log_name=log_name, log_tail=tail[-3000:], owner_label=OWNER_LABEL)


# Melhoria 2 (21/10/2026): a reconferência da etiqueta do dono é por EVENTO. Só roda quando
# o card muda (descrição, labels, estado ou comentário de pessoa); comentário de bot não
# conta. `watch.reconferir_needs_max_s` é a rede de segurança: reconfere mesmo sem
# mudança depois desse tempo (0 = nunca). Antes: a cada 30 min, 7 cards, ~150 chamadas/dia.
NEEDS_MAX_S = _cfg("watch.reconferir_needs_max_s", 24 * 3600)
BOT_PREFIXOS = tuple(_cfg("watch.prefixos_bots", ["[Triagem]", "[Gestor]", "[Revisor]", "▶️", "⛔", "⏸️",
                                                   "✋", "⏳", "DONE "]))


def needs_impressao(ci: dict) -> str:
    """Impressão digital do que uma pessoa pode ter mudado no card."""
    humanos = [n["id"] for n in ci["comments"]["nodes"] if not n["body"].lstrip().startswith(BOT_PREFIXOS)]
    base = json.dumps([ci.get("description") or "", sorted(labels_of(ci)),
                       (ci.get("state") or {}).get("name"), humanos[-5:]], ensure_ascii=False)
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def needs_deve_reconferir(ci: dict, st: dict, agora: float | None = None) -> tuple[bool, str]:
    agora = agora or time.time()
    imp = needs_impressao(ci)
    ant = st["needs_checked"].get(ci["identifier"])
    if isinstance(ant, dict):
        if ant.get("imp") == imp and (not NEEDS_MAX_S or agora - float(ant.get("at", 0)) < NEEDS_MAX_S):
            return False, imp
        return True, imp
    if isinstance(ant, (int, float)) and agora - ant < NEEDS_RECHECK_S:
        return False, imp  # registro antigo (só horário): respeita o intervalo antigo uma última vez
    return True, imp


def recheck_needs(ci: dict, st: dict, diary: list[str]) -> bool:
    deve, imp = needs_deve_reconferir(ci, st)
    if not deve:
        return False
    st['needs_checked'][ci['identifier']] = {"imp": imp, "at": time.time()}
    log_name, tail = lane_log_tail(ci['identifier'])
    p = needs_prompt(ci, log_name, tail)
    try:
        text, quem = analisar_needs(ci, p)
        caixa.exigir_sem_segredo(text)
    except caixa.SegredoDetectado:
        chamar_dono_segredo(ci, diary, f"{ci['identifier']} reconferência")
        return True
    except Exception as exc:  # noqa: BLE001
        panel(f"{ci['identifier']} {OWNER_LABEL}: reconferência sem resposta ({str(exc)[:140]}); tento quando o card mudar")
        return True
    an = caixa_da_analise(text)
    st.setdefault("caixa_analise", {})
    if decision(text) == "remover_needs":
        st["caixa_analise"].pop(ci["identifier"], None)
    else:
        st["caixa_analise"][ci["identifier"]] = dict(an, imp=imp, quem=quem, at=time.time())
    if decision(text) == "remover_needs":
        remove_label(ci["id"], OWNER_LABEL)
        comment(ci["id"], text + rodape_analise(quem))
        diary.append(f"Triagem · {ci['identifier']} {OWNER_LABEL} removida (pendência não existe mais)")
    elif ci["identifier"] + "|" + OWNER_LABEL not in st["alerts"]:
        comment(ci["id"], text + rodape_analise(quem))
    st["alerts"][ci["identifier"] + "|" + OWNER_LABEL] = datetime.now().isoformat(timespec="seconds")
    return True


# ---------- 4b. caixa do dono (PRD de 29/10) ----------
# O vigia monta `~/.transcentia/lanes/caixa-dono.json`: um item por card com a etiqueta do dono,
# com a pendência, até 3 decisões e a recomendada (da reconferência), para o app mostrar e o
# dono decidir com um clique. Card cancelado com pendência é limpo aqui também.
# FRA-601: o arquivo não leva id de issue, de etiqueta nem de estado. Quem escreve esta pasta
# escolheria o card e a etiqueta que o clique aplica. O app resolve o issue pelo identifier
# e lê os ids no cache/config do Linear (o mesmo do vigia), com o token já compartilhado.
CAIXA_ARQUIVO = LANES_DIR / "caixa-dono.json"
ACAO_RE = re.compile(r"\[\s*(esforco\s*=\s*(baixo|medio|alto)|lane\s*=\s*([a-z0-9-]+)|cancelar)\s*\]\s*$", re.I)
SEM_DECISAO_RE = re.compile(r"\b(manter|esperar|aguardar)\b", re.I)


def caixa_da_analise(texto: str) -> dict:
    """PENDENCIA / OPCOES / RECOMENDA da reconferência. Linha ausente = campo vazio; opção
    "manter/esperar" ou com ação fora da lista fechada é descartada (não responder já é manter)."""
    def linha(nome: str) -> str:
        m = re.search(rf"^{nome}:\s*(.+)$", texto or "", re.M | re.I)
        return m.group(1).strip() if m else ""
    opcoes = []
    for parte in re.split(r"\s*\|\s*", linha("OPCOES")):
        m = re.match(r"^\(?([A-Da-d])\)\s*(.+)$", parte.strip())
        if not m:
            continue
        texto_op, acao = m.group(2).strip(), None
        a = ACAO_RE.search(texto_op)
        if a:
            texto_op = texto_op[:a.start()].strip()
            if a.group(2):
                acao = {"tipo": "esforco", "valor": a.group(2).lower()}
            elif a.group(3):
                if a.group(3).lower() not in catalogo.lanes_por_prioridade():
                    continue
                acao = {"tipo": "lane", "valor": a.group(3).lower()}
            else:
                acao = {"tipo": "cancelar", "valor": ""}
        elif "[" in texto_op:
            continue  # ação fora da lista fechada
        if not texto_op or (acao is None and SEM_DECISAO_RE.search(texto_op)):
            continue
        opcoes.append({"letra": m.group(1).upper(), "texto": texto_op, "acao": acao})
    rec = linha("RECOMENDA")
    m = re.match(r"^([A-Da-d])\b\s*[—–:-]?\s*(.*)$", rec)
    letra = m.group(1).upper() if m else ""
    opcoes = opcoes[:3]
    return {"pendencia": linha("PENDENCIA"), "opcoes": opcoes,
            "recomenda": letra if any(o["letra"] == letra for o in opcoes) else "",
            "porque": m.group(2).strip() if m else ""}


def _limpar_md(texto: str, n: int = 240) -> str:
    t = re.sub(r"[*`_>#]", "", texto or "")
    t = re.sub(r"\s+", " ", t).strip()
    return t[:n] + ("…" if len(t) > n else "")


def origem_e_motivo(ci: dict) -> tuple[str, str]:
    """Quem chamou o dono e por quê, pelo comentário mais novo que pediu o dono."""
    for n in reversed(ci["comments"]["nodes"]):
        b = n["body"] or ""
        if b.lstrip().startswith("✋"):
            m = re.search(r"Motivo:\*\*\s*(.+?)(?:\n\n|$)", b, re.S)
            return "lane", _limpar_md(m.group(1) if m else b)
        if b.startswith("[Triagem]") and ("preciso de você" in b or "chamar_dono" in b):
            return "triagem", _limpar_md(b.split("\n", 1)[0].replace("[Triagem]", ""))
        if b.startswith("[Gestor]") and OWNER_LABEL in b:
            return "gestor", _limpar_md(b.replace("[Gestor]", ""))
    return "dono", ""


def escrever_caixa(issues: list[dict], st: dict, agora: float | None = None) -> dict:
    """Grava a caixa do dono (atômica) e devolve o que gravou.

    Só o que a tela mostra: identifier, textos e opção com tipo fechado. Sem `issue_id`
    e sem mapa de ids — isso o app resolve no clique (FRA-601)."""
    agora = time.time() if agora is None else agora
    st.setdefault("caixa_analise", {})
    st.setdefault("caixa_desde", {})
    itens, vistos = [], set()
    for ci in issues:
        if OWNER_LABEL not in labels_of(ci):
            continue
        ident = ci["identifier"]
        vistos.add(ident)
        desde = st["caixa_desde"].setdefault(ident, agora)
        an = st["caixa_analise"].get(ident) or {}
        origem, motivo = origem_e_motivo(ci)
        nomes = labels_of(ci)
        pergunta = f"{ident}:{an.get('imp') or int(desde)}"
        itens.append({"card": ident, "titulo": ci.get("title") or "", "url": ci.get("url") or "",
                      "desde": datetime.fromtimestamp(desde).isoformat(timespec="seconds"),
                      "origem": origem, "motivo": motivo, "pergunta_id": pergunta,
                      "pendencia": an.get("pendencia") or "", "opcoes": an.get("opcoes") or [],
                      "recomenda": an.get("recomenda") or "", "porque": an.get("porque") or "",
                      "esforco": next((e for e in ESFORCOS if e in nomes), ""),
                      # Outras etiquetas que seguram o card: liberar o dono não o devolve à fila sozinho.
                      "outras_travas": [lb for lb in ("lane:falhou", "lane:parada") if lb in nomes],
                      "lane": next((l for l in catalogo.lanes_por_prioridade() if l in nomes), "")})
    for ident in list(st["caixa_desde"]):
        if ident not in vistos:
            st["caixa_desde"].pop(ident, None)
    dados = {"atualizado_em": datetime.fromtimestamp(agora).isoformat(timespec="seconds"),
             "rotulo_dono": OWNER_LABEL,
             "itens": sorted(itens, key=lambda i: i["desde"]),
             "cancelados": sorted((st.get("cancelados_limpos") or {}).keys())}
    CAIXA_ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    tmp = CAIXA_ARQUIVO.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CAIXA_ARQUIVO)
    return dados


def estado_cancelado_id(st: dict) -> str:
    """Id do estado do tipo `canceled` do time do projeto (cache no estado do vigia)."""
    if st.get("estado_cancelado_id"):
        return st["estado_cancelado_id"]
    time_id = linear_ids.time_do_projeto(lambda q, v: linear(q, v), projeto_linear())
    if not time_id:
        return ""
    nos = ((linear(proxy_linear.consulta("estados_time_tipo"), {"id": time_id})
            .get("team") or {}).get("states") or {}).get("nodes") or []
    st["estado_cancelado_id"] = next((n["id"] for n in nos if n.get("type") == "canceled"), "")
    return st["estado_cancelado_id"]


def cancelados_recentes() -> list[dict]:
    return [em_ordem(n) for n in linear(proxy_linear.consulta("cancelados"), {"p": projeto_linear()})["issues"]["nodes"]]


def limpar_cancelados(cancelados: list[dict], st: dict, diary: list[str]) -> None:
    """Card cancelado com pendência: tira as etiquetas que seguram o card, os blocos de
    Retomada e o contador de paradas, e comenta o que limpou. Worktree e branch ficam."""
    st.setdefault("cancelados_limpos", {})
    for ci in cancelados:
        ident = ci["identifier"]
        presos = [lb for lb in (OWNER_LABEL, "lane:falhou", "lane:parada") if lb in labels_of(ci)]
        nova, tirados = limpar_retomadas(ci.get("description") or "")
        if not presos and not tirados:
            continue
        for lb in presos:
            remove_label(ci["id"], lb)
        if tirados:
            set_description(ci, nova)
        st["stops"].pop(ident, None)
        st.setdefault("caixa_analise", {}).pop(ident, None)
        st.setdefault("caixa_desde", {}).pop(ident, None)
        st["cancelados_limpos"][ident] = datetime.now().isoformat(timespec="seconds")
        partes = ([f"etiquetas {', '.join(f'`{x}`' for x in presos)}"] if presos else []) + \
                 ([f"{len(tirados)} instrução(ões) de retomada"] if tirados else [])
        comment(ci["id"], f"[Gestor] Card cancelado: limpei {' e '.join(partes)}. O worktree e a branch "
                          "ficaram; apagar é decisão do dono.")
        diary.append(f"Gestor · {ident} cancelado → pendências limpas ({', '.join(partes)})")
    corte = time.time() - 7 * 86400
    for ident, quando in list(st["cancelados_limpos"].items()):
        try:
            if datetime.fromisoformat(quando).timestamp() < corte:
                st["cancelados_limpos"].pop(ident, None)
        except ValueError:
            st["cancelados_limpos"].pop(ident, None)


def caixa_do_ciclo(issues: list[dict], st: dict, diary: list[str]) -> None:
    try:
        estado_cancelado_id(st)
        limpar_cancelados(cancelados_recentes(), st, diary)
    except Exception as exc:  # noqa: BLE001 — a limpeza é acessória; a caixa sai mesmo assim
        log(f"cancelados: {exc}")
    escrever_caixa(issues, st)


# ---------- 5. fila ----------
# Decisão escrita na descrição que segura o card fora das lanes (FRA-283, 12/10: o vigia
# promoveu um card cuja descrição dizia «Não vai para lane até ser retomado»).
HOLD_RE = re.compile(r"n[ãa]o vai para (a )?lane", re.I)

# --- FRA-471: freio legível por máquina na promoção Backlog→Todo ---
# E19 promoveu card que não estava pronto (18/10: FRA-407 voltou da lane; FRA-454 alto
# subiu com decisão de produto pendente). Os dois erros estavam escritos no card e
# precisavam de regra mecânica. As regras abaixo leem a convenção que a triagem já
# usa, em vez de caçar palavras soltas — procurar «decisão pendente» em qualquer
# parte do texto pegava quase todo card preparado, porque o cabeçalho da seção
# existe mesmo quando ela diz que não há nada pendente.

# Cabeçalho de seção de decisão, com a linha inteira. A seção só segura o card
# enquanto o próprio cabeçalho não disser que foi resolvida.
CABECALHO_DECISAO_RE = re.compile(r"(?m)^#{1,6}\s*Decis[aã]o\b[^\n]*$")
RESOLVIDO_RE = re.compile(r"RESOLVID", re.I)

# Aceite observável em checkbox. `alto` sem caixa de marcação não é verificável
# por ninguém — nem por quem lê, nem por quem roda.
CHECKLIST_RE = re.compile(r"^\s*[-*]\s*\[[ xX]\]", re.M)

# A linha de aceite, para o caso "a pessoa escreveu o aceite mas não em checkbox".
ACEITE_RE = re.compile(r"^\s*#*\s*(aceite|criterio de aceite|crit[ée]rios de aceite|prova)\b",
                       re.I | re.M)


def decisao_pendente(ci: dict) -> Optional[str]:
    """Trecho do card que segura a promoção, se houver decisão de produto aberta.

    A regra é a convenção do time, não um matcher de palavras: uma seção de
    decisão com cabeçalho `# Decisão …` segura o card até o cabeçalho dizer
    RESOLVIDA. Seção sem cabeçalho resolvido **e** sem texto abaixo é só o
    template, e não segura nada.
    """
    descricao = ci.get("description") or ""
    for m in CABECALHO_DECISAO_RE.finditer(descricao):
        cabecalho = m.group(0)
        if RESOLVIDO_RE.search(cabecalho):
            continue
        # o que vem depois do cabeçalho, até o próximo cabeçalho
        resto = descricao[m.end():]
        proximo = re.search(r"(?m)^#{1,6}\s", resto)
        conteudo = (resto[:proximo.start()] if proximo else resto).strip()
        if conteudo:
            return f"decisão aberta: «{cabecalho.strip('# ').strip()}»"
    return None


def motivo_do_freio(ci: dict) -> Optional[str]:
    """Por que este card não sobe do Backlog para o Todo. None = pode subir.

    Três gates, na ordem em que são explicados no log:
      - seção de decisão de produto ainda aberta;
      - esforço `alto` sem aceite observável em checkbox;
      - aceite observável ausente de todo (qualquer esforço).

    A lista existe para o card não subir por acidente. Ela não diz o que fazer:
    quem escreve o card é que escreve o aceite, e a triagem decide se a decisão é
    dela ou do dono.
    """
    if (aberta := decisao_pendente(ci)) is not None:
        return aberta
    if "[BLOQUEADA]" in (ci.get("title") or "").upper():
        return "título marcado como BLOQUEADA"

    descricao = ci.get("description") or ""
    if not CHECKLIST_RE.search(descricao):
        if not ACEITE_RE.search(descricao):
            return "sem aceite observável (nenhuma linha de aceite nem checkbox)"
        return "sem aceite observável em checkbox"

    return None


def held_by_description(ci: dict) -> bool:
    return bool(HOLD_RE.search(ci.get("description") or ""))


def is_ready(ci: dict) -> bool:
    """Pronto = tem label de lane ou de esforço, sem label de bloqueio, sem BLOQUEADA no título e sem bloqueio aberto."""
    groups = {(n.get("parent") or {}).get("name") for n in ci["labels"]["nodes"]}
    return bool(groups & {"lane", "esforco"}) and not (labels_of(ci) & BLOCKING) and "BLOQUEADA" not in ci["title"].upper() \
        and not open_blockers(ci) and not held_by_description(ci)


def open_blockers(ci: dict) -> list[str]:
    """Cards que bloqueiam este e ainda não estão em Done/Canceled."""
    return [n["issue"]["identifier"] for n in (ci.get("inverseRelations") or {}).get("nodes", [])
            if n.get("type") == "blocks" and n["issue"]["state"]["type"] not in ("completed", "canceled")]


def promotable(issues: list[dict]) -> list[dict]:
    """Backlog que já está pronto: tem esforço ou lane, sem label de bloqueio, sem BLOQUEADA no
    título e com todos os bloqueios em Done. Ordem: prioridade, depois a ordem do Linear.

    Além disso passa pelo freio do FRA-471: card com decisão pendente escrita ou sem
    aceite observável não sobe, por mais que tenha effort e lane."""
    c = [ci for ci in issues if ci["state"]["type"] == "backlog" and is_ready(ci) and not open_blockers(ci)]
    return sorted(c, key=lambda c: (c.get("priority") or 5, c.get("sortOrder") or 0))


def travados_pelo_freio(issues: list[dict]) -> list[tuple[dict, str]]:
    """Cards que `promotable` deixaria de fora por causa do freio do FRA-471."""
    out = []
    for ci in issues:
        if ci["state"]["type"] != "backlog" or not is_ready(ci) or open_blockers(ci):
            continue
        if motivo := motivo_do_freio(ci):
            out.append((ci, motivo))
    return out


def weight(ci: dict) -> tuple:
    """Peso da task (maior = mergeia primeiro): esforço, depois prioridade do Linear, depois o
    que começou antes. Regra de 11/10: no conflito, o mais pesado vai primeiro e o mais
    leve rebaseia, porque rebasear o leve custa menos."""
    eff = max((EFFORT_WEIGHT.get(n["name"], 0) for n in ci["labels"]["nodes"]
               if (n.get("parent") or {}).get("name") == "esforco"), default=EFFORT_WEIGHT["medio"])
    prio = ci.get("priority") or 0
    prio_rank = 5 - prio if prio > 0 else 0          # Urgent(1)=4 … Low(4)=1, sem prioridade=0
    started = ci.get("startedAt") or "9999"
    return (eff, prio_rank, tuple(-ord(c) for c in started))  # mais antigo pesa mais no empate


# Arquivos da infraestrutura das lanes citados nas instruções dos cards; não são código do app.
LANE_FILES = {"result.json", "settings.json", "settings.local.json", ".mcp.json", "mcp.json"}


def card_files(ci: dict) -> set[str]:
    """Nomes de arquivo citados na descrição do card (comparação por nome, sem pasta). Ignora a
    infraestrutura das lanes (.lane/, result.json…): em 11/10 o result.json citado nas instruções
    gerou conflito falso FRA-162 × FRA-319."""
    out = set()
    for m in FILE_RE.finditer(ci.get("description") or ""):
        path = m.group(1)
        name = path.rsplit("/", 1)[-1]
        if path.startswith(".lane") or "/.lane/" in path or name in LANE_FILES:
            continue
        out.add(name)
    return out


def conflicts(ci: dict, files: set[str], others: list[tuple[dict, set[str]]]) -> list[tuple[dict, set[str]]]:
    """Outros cards ativos que tocam algum dos mesmos arquivos."""
    return [(o, files & of) for o, of in others if o["identifier"] != ci["identifier"] and files & of]


def heavier_conflict(ci: dict, files: set[str], others: list[tuple[dict, set[str]]]) -> tuple | None:
    """O card mais pesado que conflita com este e deve mergear antes, ou None."""
    heavy = [(o, f) for o, f in conflicts(ci, files, others) if weight(o) > weight(ci)]
    return max(heavy, key=lambda x: weight(x[0])) if heavy else None


def busy_lanes() -> set[str]:
    return {str(st.get("lane")) for _arq, st in _estados_de_lane()}


def lanes_ativas() -> set[str]:
    """Lanes ativas: ligadas no `enabled` E executáveis — a mesma regra do
    `lane_runnable` do dispatcher: só as implementadas no manifesto."""
    try:
        # Mesmo formato que o dispatcher e o notch gravam: nomes separados por espaço
        # ou por linha (`split()` cobre os dois). Com `splitlines()` a linha
        # «claude opencode opencode-go» virava um nome só e o vigia via 0 lanes ativas.
        enabled = {l.strip() for l in (LANES_DIR / "enabled").read_text().split() if l.strip()}
    except OSError:
        enabled = set()
    return (enabled | catalogo.instancias_ligadas()) & set(IMPLEMENTED_LANES)


def contexto_card(ci: dict) -> dict:
    """Contexto do card; o vigia acrescenta os arquivos citados (para conflito)."""
    ctx = fila.contexto_card(ci)
    ctx["files"] = card_files(ci)
    return ctx


def card_em_cooldown(ci: dict, st: dict) -> bool:
    return fila.card_em_cooldown(ci, st, FAIL_COOLDOWN_S)


def lane_em_cooldown(st: dict, lane: str) -> bool:
    return fila.lane_em_cooldown(st, lane, LANE_FAIL_COOLDOWN_S)


def viewer_linear(st: dict) -> str:
    """Id do usuário do token do Linear, para não puxar card atribuído a outra pessoa."""
    if st.get("viewer_id"):
        return str(st["viewer_id"])
    try:
        viewer = (linear(proxy_linear.consulta("viewer"), {}).get("viewer") or {})
        st["viewer_id"] = viewer.get("id") or ""
    except RuntimeError as exc:
        log(f"fila: não li o viewer do Linear ({exc})")
        st["viewer_id"] = ""
    return str(st.get("viewer_id") or "")


def atribuido_a_outro(ci: dict, viewer: str) -> bool:
    return fila.atribuido_a_outro(ci, viewer)


def held_by_comments(ci: dict) -> bool:
    """Comentário recente também pode segurar o card; antes só a descrição contava."""
    for n in (ci.get("comments") or {}).get("nodes", [])[-6:]:
        if HOLD_RE.search(n.get("body") or ""):
            return True
    return False


def cap_esforco(effort: str, janela: str) -> int:
    return fila.cap_esforco(effort, janela)


def cota_ok(lane: str, effort: str, medidas: dict) -> bool:
    return fila.cota_ok(lane, effort, medidas)


def esforco_suportado(lane: str, effort: str) -> bool:
    return fila.esforco_suportado(lane, effort, catalogo.dados_lane(lane))


def conflita_com_rodando(ci: dict, running_cards: set[str], issues: list[dict]) -> bool:
    files = card_files(ci)
    if not files:
        return False
    ativos = [(c, card_files(c)) for c in issues if c.get("identifier") in running_cards]
    return bool(conflicts(ci, files, ativos))


def lane_para_card(ci: dict, com_folga: set[str], medidas: dict, usados: dict,
                   running_cards: set[str], issues: list[dict]) -> Optional[str]:
    """Lane que consegue rodar o card agora; freios de comentário e conflito ficam aqui."""
    if held_by_comments(ci) or conflita_com_rodando(ci, running_cards, issues):
        return None
    return fila.escolher_lane(
        ci, com_folga, medidas, usados, MAX_PER_LANE,
        lambda lane: catalogo.dados_lane(lane),
        # Instância (`claude-sonnet`) herda a preferência do agente dela (PRD lanes-v2).
        risco_alto=LANES_RISCO_ALTO | {l for l in com_folga
                                       if catalogo.perfil_da_lane(l) in LANES_RISCO_ALTO},
    )

def keep_lanes_busy(issues: list[dict], st: dict, diary: list[str]) -> None:
    """Serializa a promoção com o dispatcher (mesmo fila.lock do outro processo)."""
    LANES_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = LANES_DIR / "fila.lock"
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            panel("fila: dispatcher decidindo agora; adio a promoção")
            return
        try:
            _keep_lanes_busy(issues, st, diary)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _keep_lanes_busy(issues: list[dict], st: dict, diary: list[str]) -> None:
    queue = [c for c in issues if c["state"]["id"] == STATE_IN_PROGRESS_ID and is_ready(c)]
    ativas = lanes_ativas()
    # Vaga é por lane com folga de cota, não por lane só habilitada: Claude/Codex
    # no limite e OpenCode sem medida não podem segurar 2 cards cada no Todo.
    # Lane que acabou de falhar (ex.: modelo indisponível) sai da fila por um tempo.
    for lane, quando in (st.get("lane_falhas") or {}).items():
        fila.marcar_falha_lane(SAUDE_LANES, lane, "lane:falhou", LANE_FAIL_COOLDOWN_S, quando)
    saude = fila.ler_saude(SAUDE_LANES)
    com_folga = {lane for lane in lanes_com_folga()
                 if not lane_em_cooldown(st, lane) and fila.lane_saudavel(saude, lane)}
    medidas = medidas_contas()
    running = busy_lanes() & ativas
    running_cards: set[str] = set()
    for lane in running:
        st = _estado_da_lane(lane)
        if st and st.get("card"):
            running_cards.add(st["card"])
        elif st is None:
            log(f"fila: estado da lane {lane} ilegível; não conto como ocupada")
    waiting = [c for c in queue if c["identifier"] not in running_cards]
    todo = sorted([c for c in issues if c["state"]["name"] == "Todo" and is_ready(c)],
                  key=lambda c: (c.get("priority") or 5, c.get("sortOrder") or 0))
    usados = {lane: 0 for lane in com_folga}
    for lane in running:
        if lane in usados:
            usados[lane] += 1
    for card in waiting + todo:
        lane = contexto_card(card)["lane"]
        if lane in usados:
            usados[lane] += 1
    # Teto por lane com folga: MAX_PER_LANE (1 RUN + (N-1) WAIT) por lane.
    # Todo também ocupa vaga: o teto é o total, não 2 no Todo + 2 rodando por lane.
    SLOTS = MAX_PER_LANE * len(com_folga)
    todo_n = len(todo)
    capacidade = max(0, SLOTS - len(running) - len(waiting) - todo_n)
    READY_TARGET = min(_cfg("watch.prontos_no_todo", 2), todo_n + capacidade) if com_folga else 0
    # Contramedida 11/10: fila vazia por 11 h porque ninguém promovia do Backlog. Card com
    # esforço e bloqueios resolvidos sobe sozinho para o Todo, até a meta de prontos.
    # O freio só decide o que sobe; o card que ele segura aparece no log com o motivo
    # (FRA-471), para o card não sumir sem explicação.
    candidatos = [c for c in promotable(issues) if not motivo_do_freio(c)]
    viewer = viewer_linear(st) if any((c.get("assignee") or {}).get("id") for c in candidatos) else ""
    for ci, motivo in travados_pelo_freio(issues):
        panel(f"freio: {ci['identifier']} não sobe do Backlog — {motivo}")
    for nxt in candidatos:
        if len(todo) >= READY_TARGET:
            break
        if card_em_cooldown(nxt, st) or atribuido_a_outro(nxt, viewer):
            continue
        lane = lane_para_card(nxt, com_folga, medidas, usados, running_cards, issues)
        if not lane:
            continue
        set_state(nxt["id"], STATE_TODO_ID)
        effort = ", ".join(sorted(n["name"] for n in nxt["labels"]["nodes"]
                                  if (n.get("parent") or {}).get("name") in ("esforco", "lane")))
        comment(nxt["id"], f"[Triagem] Promovido do Backlog para o Todo: pronto ({effort}) e sem bloqueio aberto; "
                           f"há lane com folga e vaga ({lane}). Fila abaixo da meta de cards prontos.")
        panel(f"fila: {nxt['identifier']} promovido do Backlog para o Todo ({effort}; lane {lane})")
        active = [(c, card_files(c)) for c in issues
                  if c["state"]["name"] in ("In Progress", "In Review", "Todo") and c["id"] != nxt["id"]]
        for other, shared in conflicts(nxt, card_files(nxt), active):
            first, second = (other, nxt) if weight(other) > weight(nxt) else (nxt, other)
            note = (f"[Gestor] Conflito previsto entre {nxt['identifier']} e {other['identifier']} "
                    f"({', '.join(sorted(shared)[:6])}). Ordem de merge pelo peso: **{first['identifier']} "
                    f"primeiro**; {second['identifier']} espera e rebaseia na main depois. As duas rodam em paralelo.")
            comment(nxt["id"], note)
            panel(f"conflito previsto {nxt['identifier']} × {other['identifier']}: merge {first['identifier']} "
                  f"primeiro, {second['identifier']} rebaseia")
        diary.append(f"Triagem · {nxt['identifier']} Backlog → Todo (pronto, com lane {lane})")
        todo.append(nxt)
        usados[lane] += 1
    free = max(0, SLOTS - len(running) - len(waiting) - len(todo))
    if free > 0 and not todo and time.time() - st.get("painel_fila", 0) > EMPTY_QUEUE_PANEL_S:
        st["painel_fila"] = time.time()
        panel(f"fila vazia: {free} lane(s) ociosa(s) e nenhum card pronto no Todo nem no Backlog "
              "(precisa de esforço e bloqueios em Done); precisa de card pronto")
    if TRIAGEM_PEDIDOS_CARD and len(todo) < READY_TARGET and time.time() - st.get("pedido_triagem", 0) > TRIAGEM_PEDIDOS_S:
        target = issue(TRIAGEM_PEDIDOS_CARD)
        if target:
            comment(target["id"], f"[Gestor] triagem, só há {len(todo)} card(s) pronto(s) no Todo; a regra é manter "
                                  f"{READY_TARGET}. Preciso de mais um card pronto (lane ou esforço, aceite claro, "
                                  "erros conhecidos colados).")
            st["pedido_triagem"] = time.time()
            diary.append(f"Gestor · pediu card pronto à triagem ({len(todo)} no Todo)")


# ---------- 6. revisão ----------
# Melhoria 3 (21/10/2026): quem revisa sai dos Settings (`revisores.pr.*`), não do
# código, e pode ser QUALQUER agente do catálogo que tenha o bloco `revisao` no manifesto
# (agents.d/*.json: comando só leitura, flags de modelo e esforço, entrada e saída).
# O vigia só decide QUANDO revisar (PR sem [Revisor] no head) e publica. Com
# `independente`, o revisor nunca é do mesmo fornecedor da lane que escreveu o PR: vale o
# `reserva` (ou, em `auto`, a conta com mais folga abaixo de `folga_pct`, só entre os
# manifestos com `auto: true`). Papel `segunda_opiniao`: o AJUSTES dele bloqueia, mas o
# APROVADO precisa ser confirmado por um revisor que aprova sozinho.
# Reserva quando o revisor escolhido falha (FRA-532: era o Claude; agora o opencode free, e o Claude
# fica por último na `watch.ordem_revisao`). Configurável em `watch.adaptador_fallback`.
ADAPTADOR_FALLBACK = str(_cfg("watch.adaptador_fallback", "opencode") or "opencode")
MEDIDA_CACHE = LANES_DIR / "medida-cache.json"
REVISOR_VEREDITOS = HOME / "Library" / "Logs" / "TranscentIA" / "revisor-vereditos.jsonl"
REVISOR_PADRAO = {"lane": "claude", "independente": True, "reserva": "auto", "folga_pct": 85, "teto_usd": 4}
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def manifesto_revisao(agente: str) -> dict | None:
    """Bloco `revisao` do manifesto do agente (agents.d), ou None se ele não revisa."""
    return (catalogo.catalogo().get(agente) or {}).get("revisao")


def revisores_catalogo() -> tuple:
    """Quem pode revisar: todo agente do catálogo com `revisao` (adicionar = 1 JSON)."""
    return catalogo.revisores()


def conf_revisor() -> dict:
    """Ajustes do revisor (`revisores.pr.*`) com os padrões do código."""
    c = _cfg("revisores.pr", {}) or {}
    out = dict(REVISOR_PADRAO)
    out.update({k: v for k, v in c.items() if not isinstance(v, dict) and v not in (None, "")})
    return out


def papel(agente: str, conf: dict) -> str:
    m = manifesto_revisao(agente) or {}
    return "segunda_opiniao" if m.get("papel") == "segunda_opiniao" else "sozinho"


def fornecedor(agente: str) -> str:
    d = catalogo.catalogo().get(agente) or {}
    return (d.get("uso") or {}).get("tipo") or agente


def medidas_contas() -> dict:
    try:
        dados = json.loads(MEDIDA_CACHE.read_text())
        if time.time() - dados.get("at", 0) > 300:  # mesma validade do dispatcher
            return {}
        return catalogo.medidas_com_contas(dict(dados.get("m") or {}))
    except (OSError, ValueError, AttributeError):
        return {}


def lanes_com_folga() -> set[str]:
    """Lanes candidatas: sem limite vigente e com alguma folga de cota.

    O teto aqui é o mais permissivo (`baixo`); o encaixe fino por esforço é feito
    em `cota_ok`, card a card. Sem medida também não conta.
    """
    medidas = medidas_contas()
    livres: set[str] = set()
    for lane in lanes_ativas():
        limite = LANES_DIR / f"limite-{lane}.json"
        try:
            if float(json.loads(limite.read_text()).get("until", 0)) > time.time():
                continue
        except (OSError, ValueError, AttributeError):
            pass
        medida = medidas.get(lane)
        if not medida or medida[0] is None:
            continue
        try:
            pct = float(medida[0])
        except (TypeError, ValueError):
            continue
        janela = str(medida[1] if len(medida) > 1 else "")
        cap = HEADROOM_PCT_LONGA["baixo"] if JANELA_LONGA_RE.search(janela) else HEADROOM_PCT["baixo"]
        if pct < cap:
            livres.add(lane)
    return livres


def cli_instalado(cli: str) -> str | None:
    """CLI no PATH que o vigia usa para rodar os agentes (PATH_ENV), não no do processo.

    Sob o launchd do app o PATH do processo é só /usr/bin:/bin:/usr/sbin:/sbin: com
    `shutil.which` puro nenhum CLI aparecia e toda revisão dava «nenhum revisor
    disponível» (PRs #7 a #10, 28–29/10), embora o `sh` rodasse os CLIs com PATH_ENV."""
    return shutil.which(cli, path=PATH_ENV)


_ESFORCO_ORDEM = {"baixo": 1, "medio": 2, "alto": 3,
                  "low": 1, "medium": 2, "high": 3, "xhigh": 4}


def escolher_revisor(autor: str, conf: dict | None = None, medidas: dict | None = None,
                     instalado=None, so_sozinho: bool = False,
                     esforco_tarefa: str | None = None) -> tuple[str, str]:
    """(agente revisor, observação).

    Candidatos: os agentes do catálogo com `revisao` e CLI instalado. O preferido dos
    Ajustes vale se servir; senão a reserva (`auto` = só quem tem `auto: true` no
    manifesto, pela menor % abaixo de `folga_pct`). `so_sozinho` filtra quem pode
    aprovar sozinho (confirmação de uma segunda opinião). Sem nenhum, o preferido (ou o
    primeiro que aprova sozinho) com a observação "mesmo fornecedor"."""
    conf = conf or conf_revisor()
    instalado = instalado or cli_instalado
    nomes = [a for a in revisores_catalogo() if instalado(AGENTES.get(a, {}).get("cli") or a)
             and privacidade_ok(a, str((conf.get(a) or {}).get("modelo") or ""))[0]]
    if so_sozinho:
        nomes = [a for a in nomes if papel(a, conf) == "sozinho"]
    pref = conf.get("lane")
    indep = bool(conf.get("independente", True)) and autor in AGENTES

    def serve(a: str) -> bool:
        return a in nomes and (not indep or fornecedor(a) != fornecedor(autor))
    if pref and serve(pref):
        return pref, ""
    medidas = medidas_contas() if medidas is None else medidas
    folga = float(conf.get("folga_pct", 85))

    def pct(a: str):
        v = medidas.get(fornecedor(a)) or medidas.get(a)
        try:
            return float(v[0]) if v and v[0] is not None else None
        except (TypeError, ValueError, IndexError):
            return None
    reserva = conf.get("reserva") or "auto"
    if reserva == "auto":
        cands = [a for a in nomes if serve(a) and (manifesto_revisao(a) or {}).get("auto", True)]
    else:
        cands = [a for a in nomes if a == reserva and serve(a)]

    # Revisor reserva: tenta mesmo esforço da task, depois esforço >= da task.
    esf_tarefa = esforco_tarefa or ""
    mesmo_esforco = [a for a in cands if (manifesto_revisao(a) or {}).get("esforco_padrao") == esf_tarefa]
    if mesmo_esforco:
        cands = mesmo_esforco
    elif esf_tarefa:
        acima = [a for a in cands
                 if _ESFORCO_ORDEM.get((manifesto_revisao(a) or {}).get("esforco_padrao") or "", 0)
                 >= _ESFORCO_ORDEM.get(esf_tarefa, 0)]
        if acima:
            cands = acima

    livres = [a for a in cands if pct(a) is None or pct(a) < folga]
    livres.sort(key=lambda a: (50.0 if pct(a) is None else pct(a), a))
    if livres:
        return livres[0], ""
    if pref in nomes:
        return pref, "mesmo fornecedor"
    return (nomes[0] if nomes else ADAPTADOR_FALLBACK), "mesmo fornecedor"


def comando_revisao(agente: str, conf: dict, ctx: dict, esforco: str | None = None) -> tuple[list[str], str | None]:
    """(argv, texto para o stdin) a partir do manifesto. `ctx` traz prompt, saida, settings, mcp.
    `esforco` vem da task do card (não da lane)."""
    m = manifesto_revisao(agente)
    if not m:
        raise RuntimeError(f"{agente} não tem `revisao` no manifesto")
    c = conf.get(agente) or {}
    modelo = str(c.get("modelo") or m.get("modelo_padrao") or "")
    esforco = str(esforco or c.get("esforco") or m.get("esforco_padrao") or "")
    # A task fala baixo/medio/alto; os manifestos de revisão falam low/medium/high.
    esforco = {"baixo": "low", "medio": "medium", "alto": "high"}.get(esforco, esforco)
    vals = {**ctx, "modelo": modelo, "esforco": esforco, "teto": str(conf.get("teto_usd") or CLAUDE_BUDGET_USD)}
    flags: list[str] = []
    if modelo and modelo not in ("padrao", "padrão", "default"):
        flags += list(m["flag_modelo"])
    if esforco and m["flag_esforco"]:
        flags += list(m["flag_esforco"])
    argv: list[str] = []
    for parte in m["comando"]:
        if parte == "{flags}":
            argv += [f.format(**vals) for f in flags]
        elif parte == "{prompt}":
            argv.append(ctx["prompt"])
        else:
            argv.append(parte.format(**vals))
    return argv, (ctx["prompt"] if m["entrada"] == "stdin" else None)


def limpar_saida(out: str) -> str:
    """Tira cor de terminal e o que vem antes do `[Revisor]` (cabeçalho e rodapé do CLI)."""
    out = ANSI_RE.sub("", out)
    i = achar_tag(out, TAG_REVISOR)
    return normalizar_tag((out[i:] if i >= 0 else out).strip(), TAG_REVISOR)


def run_revisor(agente: str, texto: str, cwd: Path, tag: str, conf: dict,
                esforco: str | None = None) -> str:
    """Revisão com as travas de leitura do CLI (manifesto): Grok `read_file,grep,list_dir`,
    Codex `--sandbox read-only`, Claude `--settings` só leitura, OpenCode `--agent plan`.
    Os revisores de nuvem rodam fora da caixa sem rede (precisam de rede e do login da home);
    só o que é local (`"local": true` no bloco `revisao` do manifesto) roda dentro dela."""
    RUN_LOG_DIR.mkdir(parents=True, exist_ok=True)
    m = manifesto_revisao(agente) or {}
    scratch = Path(tempfile.mkdtemp(prefix="revisor-"))
    settings = scratch / "settings.json"
    saida = scratch / "saida.md"
    mcp = scratch / "mcp.json"
    settings.write_text(json.dumps(READ_ONLY_SETTINGS), encoding="utf-8")
    saida.write_text("", encoding="utf-8")
    mcp.write_text('{"mcpServers":{}}', encoding="utf-8")
    argv, entrada = comando_revisao(agente, conf, {"prompt": texto, "saida": str(saida),
                                                    "settings": str(settings), "mcp": str(mcp)},
                                     esforco=esforco)
    started = time.time()
    out = ""
    try:
        if m.get("local"):
            proc = caixa.executar(argv, cwd, timeout=CLAUDE_TIMEOUT_S, inp=entrada, escritas=[scratch])
        else:
            proc = caixa.executar_com_rede(argv, cwd, timeout=CLAUDE_TIMEOUT_S, inp=entrada)
        out = proc.stdout or ""
        err = proc.stderr or ""
        if m.get("saida") == "arquivo":
            out = saida.read_text(encoding="utf-8", errors="replace")
        if caixa.tem_segredo(out) or caixa.tem_segredo(err):
            _log_saida_agente(tag, out + "\n" + err)
        if proc.returncode != 0:
            # O `claude -p` deslogado escreve «Not logged in · Please run /login» no
            # stdout e sai com 1. Olhar só o stderr deixava o log em «(1): » — vazio —
            # e a causa real ia parar no `needs:dono` do card como «sem APROVADO».
            detalhe = " | ".join(t for t in (caixa.redigir(err).strip(),
                                             caixa.redigir(out).strip()) if t)
            raise RuntimeError(f"{' '.join(argv[:3])}… ({proc.returncode}): {detalhe[:300]}")
    except caixa.SegredoDetectado:
        raise
    except Exception as exc:  # noqa: BLE001
        if caixa.tem_segredo(str(exc)):
            _log_saida_agente(tag, str(exc))
        if agente == "claude":
            note_agent_failure(exc)
        raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    _log_saida_agente(tag, out)
    # FRA-590: o log usa `m` (padrão do manifesto). `{... or {} }.get(...)` na
    # f-string não compila no Python 3.9 do Mac.
    log(f"agente {tag} [{agente}/{m.get('modelo_padrao', 'padrao')}/{esforco or '-'}]: "
        f"{int(time.time() - started)} s, {len(out)} chars")
    return limpar_saida(out)


def adaptador_fallback() -> str:
    return str(_cfg("watch.adaptador_fallback", ADAPTADOR_FALLBACK) or ADAPTADOR_FALLBACK)


def ordem_revisao(revisor: str, conf: dict, so_sozinho: bool = False, instalado=None) -> list[str]:
    """Quem tenta revisar, em ordem: `escolhido` (o revisor de hoje), `fallback` (watch.adaptador_fallback)
    e os agentes listados em `watch.ordem_revisao`. Só quem revisa, tem o CLI e passa na privacidade."""
    instalado = instalado or cli_instalado  # na hora da chamada (o teste troca o shutil.which)
    fb = adaptador_fallback()
    out: list[str] = []
    for e in ordem("revisao"):
        a = revisor if e == "escolhido" else fb if e == "fallback" else e
        if a and a not in out:
            out.append(a)
    if revisor not in out:
        out.insert(0, revisor)
    validos = set(revisores_catalogo())
    out = [a for a in out if a in validos and instalado(AGENTES.get(a, {}).get("cli") or a)
           and privacidade_ok(a, str((conf.get(a) or {}).get("modelo") or ""))[0]]
    if so_sozinho:
        out = [a for a in out if papel(a, conf) == "sozinho"]
    return reserva_automatica(out, conf, instalado)


def reserva_automatica(out: list[str], conf: dict, instalado) -> list[str]:
    """Completa a lista de revisores com quem aprova sozinho, no fim.

    `watch.ordem_revisao` com um nome só é uma preferência, não uma lista fechada.
    Em 18/11 a config dizia só `claude`: o login do CLI expirou e a revisão parou
    de vez — todo PR ficou sem `[Revisor] APROVADO` e o gestor abriu `needs:dono`
    depois de 6 h. Com dois ou mais nomes, a lista é intencional e não muda.
    """
    if len(out) >= 2:
        return out
    for a in revisores_catalogo():
        if a in out or papel(a, conf) != "sozinho":
            continue
        if not instalado(AGENTES.get(a, {}).get("cli") or a):
            continue
        if not privacidade_ok(a, str((conf.get(a) or {}).get("modelo") or ""))[0]:
            continue
        out.append(a)
    return out


def revisar(texto: str, cwd: Path, tag: str, revisor: str, conf: dict, so_sozinho: bool = False,
            esforco: str | None = None) -> tuple[str, str]:
    """Roda a revisão na ordem de `ordem_revisao`; Claude no limite é pulado. (texto, quem revisou)."""
    erros: list[str] = []
    for a in ordem_revisao(revisor, conf, so_sozinho):
        if a == "claude" and agent_paused():
            erros.append("claude: conta no limite")
            continue
        try:
            out = run_revisor(a, texto, cwd, tag, conf, esforco=esforco)
        except caixa.SegredoDetectado:
            raise
        except Exception as exc:  # noqa: BLE001
            log(f"{tag}: revisor {a} falhou ({str(exc)[:160]}); tento o próximo")
            erros.append(f"{a}: {str(exc)[:80]}")
            continue
        if a != revisor:
            panel(f"{tag}: revisão feita por {a} (o escolhido, {revisor}, não respondeu)")
        return out, a
    raise RuntimeError("nenhum revisor respondeu (" + ("; ".join(erros) or "nenhum disponível") + ")")


def veredito_de(text: str) -> str:
    primeira = text.splitlines()[0] if text else ""
    return "APROVADO" if "REVISOR: APROVADO" in primeira else "AJUSTES"


def rodape_revisor(revisor: str, conf: dict, extra: str = "") -> str:
    c = conf.get(revisor) or {}
    return (f"\n\n_Revisor: {revisor} ({c.get('modelo') or 'padrao'})"
            f"{' · ' + extra if extra else ''}._")


def registrar_veredito(reg: dict) -> None:
    try:
        REVISOR_VEREDITOS.parent.mkdir(parents=True, exist_ok=True)
        with REVISOR_VEREDITOS.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **reg}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def quem_confirma(lane: str, conf: dict) -> list[str]:
    """Quem aprova sozinho e pode rodar agora (Claude em pausa de limite não conta). Sem IA nem rede."""
    conf_rev, _ = escolher_revisor(lane, conf, so_sozinho=True)
    return [a for a in ordem_revisao(conf_rev, conf, so_sozinho=True)
            if not (a == "claude" and agent_paused())]


def avisar_espera_confirmacao(pr: dict, st: dict, guardada: bool) -> None:
    """Uma linha no painel por head enquanto a revisão espera quem confirma."""
    avisados = st.setdefault("espera_confirmacao", {})
    head = pr["headRefOid"]
    if head in avisados:
        return
    avisados[head] = time.time()
    ate, mensal = ler_pausa()
    quando = (f"sem cota mensal; nova tentativa às {datetime.fromtimestamp(ate):%H:%M}" if mensal
              else f"sem cota até {datetime.fromtimestamp(ate):%H:%M}") if ate else "sem cota"
    if guardada:
        panel(f"PR #{pr['number']}: segunda opinião APROVADO guardada; esperando a confirmação do Claude ({quando})")
    else:
        panel(f"PR #{pr['number']}: revisão espera o Claude ({quando}); a segunda opinião roda quando ele voltar")


def limpar_revisoes_fechadas(st: dict, heads_abertos: set[str]) -> None:
    """Segundas opiniões e avisos de espera só valem para heads de PR aberto."""
    for chave in ("segundas_opinioes", "espera_confirmacao", "sem_revisao", "hooks_dono"):
        d = st.get(chave) or {}
        for h in [h for h in d if h.split("|")[0] not in heads_abertos]:
            del d[h]


def avisar_pr_sem_card(pr: dict, st: dict, agora: float | None = None) -> None:
    """PR sem card não entra no merge automático (merge_ready anda pelos cards): depois de
    REVIEW_WAIT_MAX_S aberto, avisa o dono no painel uma vez por head."""
    if card_of(pr["title"], pr["headRefName"]):
        return
    agora = time.time() if agora is None else agora
    head = pr["headRefOid"]
    sem = st.setdefault("sem_revisao", {})
    desde = sem.setdefault(head, agora)
    if agora - desde < REVIEW_WAIT_MAX_S or sem.get(head + "|avisado"):
        return
    sem[head + "|avisado"] = agora
    horas = int((agora - desde) // 3600)
    if st["reviewed"].get(head) == "APROVADO":
        panel(f"PR #{pr['number']} sem card está APROVADO há {horas} h; o vigia não mergeia PR sem card: mergeie à mão")
    else:
        panel(f"PR #{pr['number']} sem card está sem APROVADO há {horas} h; revise ou mergeie à mão")


def review_pr(key: str, repo: dict, pr: dict, st: dict, diary: list[str]) -> bool | None:
    """Revisa o head do PR. False = não rodou IA (esperando quem confirma)."""
    rdir = repo["dir"]
    sh(["git", "fetch", "--quiet", "origin"], cwd=rdir, timeout=180)
    card = card_of(pr["title"], pr["headRefName"])
    ci = issue(card) if card else None
    stat = sh(["git", "diff", "--stat", f"origin/main...origin/{pr['headRefName']}"], cwd=rdir)[-4000:]
    lane = lane_of(ci)
    conf = conf_revisor()
    esforco = esforco_do_card(ci) if ci else "medio"
    revisor, obs = escolher_revisor(lane, conf, esforco_tarefa=esforco)

    def montar(rev: str) -> str:
        mesmo = lane in AGENTES and fornecedor(rev) == fornecedor(lane)
        return prompt("revisor").format(
            number=pr["number"], repo_slug=repo["slug"], title=pr["title"], branch=pr["headRefName"],
            # sha7 continua no format: prompt já instalado pedia {sha7}. Agora recebe os 40 hex.
            sha=pr["headRefOid"], sha7=pr["headRefOid"], merge_state=pr.get("mergeStateStatus"),
            card=card or "(nenhum no título/branch)", card_desc=(ci or {}).get("description", "")[:6000] or "(sem card)",
            card_comments=fmt_comments(ci), stat=stat, protected=", ".join(protected()), lane=lane,
            known_errors=known_errors(), norte=norte_para_revisor(rdir), revisor=nome_do_revisor(rev),
            same_model=(" O revisor é do mesmo fornecedor da lane que escreveu o PR: diga no topo que é "
                        "pré-review (mesmo fornecedor).") if mesmo else "",
        )
    tag = f"revisor-{key}-{pr['number']}"
    head = pr["headRefOid"]
    guardadas = st.setdefault("segundas_opinioes", {})
    if papel(revisor, conf) == "segunda_opiniao" and not quem_confirma(lane, conf):
        # Ninguém pode confirmar agora (Claude sem cota): nem chama a segunda opinião, que seria jogada fora.
        avisar_espera_confirmacao(pr, st, guardada=head in guardadas)
        return False
    if head in guardadas and papel(revisor, conf) == "segunda_opiniao":
        # Head já aprovado na segunda opinião: vai direto para a confirmação, sem revisar de novo.
        text, revisor = TAG_REVISOR + " REVISOR: APROVADO", guardadas[head]["revisor"]
    else:
        try:
            text, revisor = revisar(montar(revisor), rdir, tag, revisor, conf, esforco=esforco)
        except caixa.SegredoDetectado:
            chamar_dono_segredo(ci, diary, f"PR #{pr['number']} head {head[:7]}")
            st["reviewed"][head] = "segredo"
            return
        if caixa.tem_segredo(text):
            chamar_dono_segredo(ci, diary, f"PR #{pr['number']} head {head[:7]}")
            st["reviewed"][head] = "segredo"
            return
        if text.startswith(TAG_REVISOR) and papel(revisor, conf) == "segunda_opiniao" and veredito_de(text) == "APROVADO":
            guardadas[head] = {"revisor": revisor, "quando": time.time(), "pr": pr["number"]}
            save_state(st)  # uma falha da confirmação não apaga a segunda opinião
            registrar_veredito({"repo": key, "pr": pr["number"], "head": head[:7], "card": card,
                                "autor": lane, "revisor": revisor, "obs": "segunda opinião, não publicada",
                                "veredito": "APROVADO"})
    extra = obs
    if text.startswith(TAG_REVISOR) and papel(revisor, conf) == "segunda_opiniao" and veredito_de(text) == "APROVADO":
        # Segunda opinião só bloqueia; aprovar exige um revisor que aprova sozinho.
        primeiro = revisor
        conf_rev, obs2 = escolher_revisor(lane, conf, so_sozinho=True)
        try:
            text, revisor = revisar(montar(conf_rev), rdir, tag + "-confirma", conf_rev, conf, so_sozinho=True,
                                    esforco=esforco)
        except caixa.SegredoDetectado:
            chamar_dono_segredo(ci, diary, f"PR #{pr['number']} head {head[:7]}")
            st["reviewed"][head] = "segredo"
            return
        extra = f"confirmou a aprovação de {primeiro}" + (f"; {obs2}" if obs2 else "")
    if caixa.tem_segredo(text):
        chamar_dono_segredo(ci, diary, f"PR #{pr['number']} head {head[:7]}")
        st["reviewed"][head] = "segredo"
        return
    if not text.startswith(TAG_REVISOR):
        sha = pr["headRefOid"]
        if not format_failure(st, sha):
            log(f"PR #{pr['number']}: saída fora do formato; tento de novo no próximo ciclo")
            panel(f"PR #{pr['number']} revisão saiu fora do formato; nova tentativa no próximo ciclo")
            return
        log(f"PR #{pr['number']}: saída fora do formato de novo; desisto e aviso")
        st["reviewed"][sha] = "formato-invalido"
        msg = (f"PR #{pr['number']} head {sha[:7]}: revisão saiu fora do formato "
               f"{FORMAT_RETRIES + 1}x; PR parado sem revisão, precisa do gestor")
        panel(msg)
        diary.append(f"Revisor · {card or ''} {msg}")
        if ci:
            comment(ci["id"], f"[Gestor] ⚠️ {msg}. Saída bruta em ~/Library/Logs/TranscentIA/bots/revisor-{key}-{pr['number']}-*.md.")
        return
    if papel(revisor, conf) == "segunda_opiniao":
        extra = "segunda opinião" + (f"; {extra}" if extra else "")
    text = text + rodape_revisor(revisor, conf, extra)
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
        fh.write(text)
        body = fh.name
    try:
        sh(["gh", "pr", "comment", str(pr["number"]), "--body-file", body], cwd=rdir)
    finally:
        os.unlink(body)
    if ci:
        comment(ci["id"], text)
    verdict = veredito_de(text)
    st["reviewed"][pr["headRefOid"]] = verdict
    registrar_veredito({"repo": key, "pr": pr["number"], "head": pr["headRefOid"][:7], "card": card,
                        "autor": lane, "revisor": revisor, "obs": extra, "veredito": verdict})
    diary.append(f"Revisor · {card or ''} PR #{pr['number']} head `{pr['headRefOid'][:7]}` → {verdict}")
    log(f"PR #{pr['number']} {verdict} (revisor {revisor}, autor {lane}{', ' + extra if extra else ''})")


# ---------- worktrees fora da pasta de branches (regra do dono, 29/10/2026) ----------
# `<repo>` é a main alinhada com o GitHub; qualquer outro checkout é branch e fica em
# `<worktrees>` do projeto (~/Developer/tuttidash-branches). O vigia só AVISA: não apaga nada.
WORKTREE_AVISO_S = 24 * 3600


def ler_worktrees(porcelain: str) -> list[dict]:
    """`git worktree list --porcelain` → [{path, head, branch}] (branch vazio = detached)."""
    out: list[dict] = []
    atual: dict = {}
    for linha in porcelain.splitlines() + [""]:
        if not linha.strip():
            if atual.get("path"):
                out.append({"path": atual["path"], "head": atual.get("head", ""),
                            "branch": atual.get("branch", "")})
            atual = {}
            continue
        chave, _, valor = linha.partition(" ")
        if chave == "worktree":
            atual["path"] = valor
        elif chave == "HEAD":
            atual["head"] = valor
        elif chave == "branch":
            atual["branch"] = valor.removeprefix("refs/heads/")
    return out


def _dentro(caminho: Path, raiz: Path) -> bool:
    try:
        caminho.resolve().relative_to(raiz.resolve())
        return True
    except (ValueError, OSError):
        return False


def worktrees_fora(lista: list[dict], repo: Path, branches: Path) -> list[dict]:
    """Os que não são o checkout principal nem ficam dentro da pasta de branches."""
    fora = []
    for wt in lista:
        p = Path(wt["path"])
        if p.resolve() == repo.resolve():
            continue
        if str(branches) and _dentro(p, branches):
            continue
        fora.append(wt)
    return fora


def avisar_worktrees_fora(st: dict, diary: list[str], agora: float | None = None) -> None:
    """Uma linha no painel por worktree fora do lugar, no máximo uma vez por dia cada."""
    p = projeto()
    if not str(p.repo) or not Path(p.repo).exists():
        return
    agora = time.time() if agora is None else agora
    lista = ler_worktrees(sh(["git", "worktree", "list", "--porcelain"], cwd=Path(p.repo), check=False))
    avisados = st.setdefault("worktrees_avisados", {})
    vistos = set()
    for wt in worktrees_fora(lista, Path(p.repo), Path(p.worktrees)):
        vistos.add(wt["path"])
        if wt["path"] in avisados and agora - float(avisados[wt["path"]]) < WORKTREE_AVISO_S:
            continue
        avisados[wt["path"]] = agora
        qual = wt["branch"] or f"detached {wt['head'][:7]}"
        panel(f"worktree fora da pasta de branches: {wt['path']} ({qual}); o lugar é {p.worktrees}")
    for velho in [k for k in avisados if k not in vistos]:
        del avisados[velho]


# Mapa do projeto (PRD do norte): a parte gerada do docs/produto/mapa.md acompanha a árvore.
MAPA_A_CADA_S = _cfg("watch.mapa_a_cada_h", 6) * 3600
MAPA_CAMINHO = "docs/produto/mapa.md"


def instalador_norte() -> Path:
    """`tools/instalar-norte` ao lado desta cópia (bundle assinado ou repositório)."""
    return Path(__file__).resolve().parent.parent / "tools" / "instalar-norte"


def manter_mapa(st: dict, diary: list[str], agora: float | None = None) -> None:
    """No máximo a cada `watch.mapa_a_cada_h` horas, e só em projeto que já adotou o mapa
    (o arquivo está na origin/main): `instalar-norte --mapa --pr`. Em dia, não abre nada;
    a árvore mudou, abre (ou atualiza) um PR só com a parte gerada, que segue o fluxo normal
    de prova e revisão. Nunca toca o norte nem a parte escrita do mapa."""
    agora = time.time() if agora is None else agora
    if agora - float(st.get("mapa_em", 0) or 0) < MAPA_A_CADA_S:
        return
    st["mapa_em"] = agora
    p = projeto()
    repo = Path(str(p.repo))
    if not p.id or not str(p.repo) or not (repo / ".git").exists():
        return
    sh(["git", "fetch", "-q", "origin", "main"], cwd=repo, timeout=60, check=False)
    if sh(["git", "cat-file", "-t", f"origin/main:{MAPA_CAMINHO}"], cwd=repo, check=False).strip() != "blob":
        return  # projeto sem mapa: o wizard do norte é quem cria
    script = instalador_norte()
    if not script.is_file():
        log(f"mapa: {script} não existe; nada feito")
        return
    saida = sh(["/usr/bin/python3", str(script), p.id, "--mapa", "--pr"], cwd=repo, timeout=300, check=False).strip()
    linha = saida.splitlines()[0] if saida else ""
    if "github.com" in linha or linha.startswith("PR atualizado"):
        panel(f"mapa do projeto mudou: {linha}")
        diary.append(f"mapa: {linha}")
    elif linha.startswith("erro"):
        log(f"mapa: {linha}")


def step(name: str, fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001
        log(f"{name} falhou: {exc}")


def pausado_pelo_dono() -> bool:
    """A pausa do dono (`PAUSE.manual`) para o vigia.

    O `PAUSE` automático saiu do TuttiDash (FRA-700). Um arquivo
    deixado por instalações antigas não pode congelar o vigia em silêncio:
    só `PAUSE.manual` conta.
    """
    return (STATE_DIR / "PAUSE.manual").exists()


def main(projeto_especifico=None, _lock: bool = True) -> int:
    if not app_aberta():
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    projetos.recarregar()   # cadastro lido uma vez por ciclo
    if not projetos.configurado():
        return 0  # sem projeto cadastrado: nada a vigiar
    if pausado_pelo_dono():
        return 0  # pausa do dono
    lock = None
    if _lock:
        lock = open(STATE_DIR / "watch.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return 0
    global REPOS, STATE_FILE
    definir_projeto(projeto_especifico or selecionar_projeto())
    STATE_FILE = _estado_do_projeto(projeto())
    REPOS = _repos_do_ciclo(projeto())
    _aplicar_ids(linear_ids.carregar(_cfg, project_id=projeto().id))
    garantir_ids()
    first_run = not STATE_FILE.exists()
    st = load_state()
    diary: list[str] = []
    runs = 0
    try:
        if first_run:
            for key, repo in REPOS.items():
                raw = sh(["gh", "pr", "list", "--state", "merged", "--limit", "10", "--json", "number"], cwd=repo["dir"])
                for pr in json.loads(raw):
                    st["done_moves"][f"{key}#{pr['number']}"] = "historico"
        step("instalação", check_install, st, diary)

        # Garantir revisão ANTES do merge (remoto + fallback local).
        # Isso assegura que projetos sem workflow (documentação, TranscentIA etc.)
        # e mudanças puramente de docs sempre passem por revisão.
        heads_abertos: set[str] = set()
        for repo in REPOS.values():
            prs_abertos = open_prs(repo)
            heads_abertos |= {p["headRefOid"] for p in prs_abertos}
            for pr in prs_abertos:
                avisar_pr_sem_card(pr, st)
            step("revisao (remota + fallback)", garantir_revisao, repo, st, diary)
        limpar_revisoes_fechadas(st, heads_abertos)

        for repo_key, repo_dict in REPOS.items():
            step(f"merge {repo_key}", merge_ready, st, diary, repo_key, repo_dict)
            step(f"conflito {repo_key}", rebase_dirty, st, diary, repo_key, repo_dict)
        step("instalar main", install_main_if_pending, st, diary)
        step("mergeado e não Done", merged_not_done, st, diary)
        issues = project_issues()
        step("retomadas", expirar_retomadas, issues, st, diary)
        for ci in issues:
            if runs >= MAX_RUNS_PER_TICK:
                break
            names = labels_of(ci)
            try:
                for label in STOP_LABELS:
                    if label in names and OWNER_LABEL not in names:
                        runs += handle_stops(ci, label, st, diary)
                        break
                else:
                    if OWNER_LABEL in names:
                        runs += recheck_needs(ci, st, diary)
            except Exception as exc:  # noqa: BLE001
                log(f"{ci['identifier']}: {exc}")
        atuais = project_issues()  # uma leitura para a caixa do dono e para a fila
        step("caixa do dono", caixa_do_ciclo, atuais, st, diary)
        step("worktrees", avisar_worktrees_fora, st, diary)
        step("mapa", manter_mapa, st, diary)
        step("fila", keep_lanes_busy, atuais, st, diary)
    except Exception as exc:  # noqa: BLE001
        log(f"tick falhou: {exc}")
    finally:
        save_state(st)
        diary_append(diary)
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            except OSError:
                pass
            lock.close()
    return 0


def main_todos() -> int:
    """Um tick para todos os projetos ativos (ou só o principal, sem agenda).

    O lock é tomado uma vez; cada projeto tem seu state.json e seu repo. Uma
    falha em um projeto não impede os outros.
    """
    if not app_aberta():
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    projetos.recarregar()
    if not projetos.configurado():
        return 0
    if pausado_pelo_dono():
        return 0
    lock = open(STATE_DIR / "watch.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return 0
    try:
        lista = projetos.ativos() if agenda_ligada() else [selecionar_projeto()]
        for p in lista:
            try:
                main(p, _lock=False)
            except Exception as exc:  # noqa: BLE001 — um projeto não para os outros
                log(f"{getattr(p, 'nome', p)}: tick falhou: {exc}")
    finally:
        try:
            fcntl.flock(lock, fcntl.LOCK_UN)
        except OSError:
            pass
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main_todos())
