"""Small, deliberately restricted adapter for the Herdr Core CLI.

Only CLI operations, no shell interpolation or generic terminal typing. This
implementation targets Herdr Core (`hc`), not the separate Herdr TUI runtime.
"""

from __future__ import annotations

import hashlib
import json
import logging
import ntpath
import os
import re
import secrets
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable


class BridgeError(RuntimeError):
    """An operation was denied or Herdr could not complete it."""


# Herdr Core terminal IDs use a leading nonzero digit and a 30-symbol alphabet.
_LOCAL_ADDRESS = re.compile(r"t[1-9][0-9bcdfghjkmnpqrstvwxyz]*")


def _is_local_address(address: object) -> bool:
    return isinstance(address, str) and _LOCAL_ADDRESS.fullmatch(address) is not None


_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.S)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f]")
MAX_MESSAGE = 8000
MAX_SCREEN = 24000
MAX_LINES = 200

# Process-local, short-lived, single-use capability; never persisted or logged.
_SUBMIT_LOCK = threading.RLock()
_PENDING_SUBMISSIONS: dict[tuple[str, str], dict] = {}
_SUBMIT_TTL = 60.0
_EMPTY_CODEX_PROMPT = "› Ask Codex to do anything"


def _diagnostic(code: str, phase: str, fields: tuple[str, ...] = ()) -> dict:
    """Return only fixed codes, phases and schema field names; never raw data."""
    result = {"code": code, "phase": phase}
    if fields:
        result["fields"] = list(fields)
    return result


def _windows_path(value: object) -> str | None:
    """Normalize only ordinary, drive-absolute Windows paths; no traversal."""
    if not isinstance(value, str) or not value or any(ord(ch) < 32 for ch in value):
        return None
    path = value.replace("/", "\\")
    drive, tail = ntpath.splitdrive(path)
    if not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith("\\"):
        return None
    if any(part in (".", "..") for part in tail.split("\\")):
        return None
    return ntpath.normcase(ntpath.normpath(path))


# Narrow compatibility for the observed system-wide Windows npm installation.
# Do not accept arbitrary node scripts, flags, other install roots or shell wrappers.
_CODEX_NODE_EXE = r"c:\program files\nodejs\node.exe"
_CODEX_NODE_SCRIPT = r"c:\program files\nodejs\node_modules\@openai\codex\bin\codex.js"


def _submission_identity_check(rec: dict, phase: str) -> tuple[tuple | None, dict | None]:
    """One source of truth for eligibility and its sanitized diagnostic."""
    def denied(code, fields=()):
        return None, _diagnostic(code, phase, fields)

    fg = rec.get("foreground")
    if not isinstance(fg, dict) or not isinstance(fg.get("name"), str):
        return denied("foreground_unverified", ("foreground.name",))
    name = fg["name"].replace("\\", "/").rsplit("/", 1)[-1].lower()
    launcher = (name,)
    if name == "node.exe":
        argv = fg.get("argv")
        if (not isinstance(argv, list) or len(argv) != 2
                or _windows_path(argv[0]) != _CODEX_NODE_EXE
                or _windows_path(argv[1]) != _CODEX_NODE_SCRIPT):
            return denied("foreground_unverified", ("foreground.argv",))
        cwd = _windows_path(rec.get("cwd"))
        if cwd is None or _windows_path(fg.get("cwd")) != cwd:
            return denied("foreground_unverified", ("foreground.cwd",))
        launcher = (name, _CODEX_NODE_EXE, _CODEX_NODE_SCRIPT, cwd)
    elif name not in ("codex", "codex.exe"):
        return denied("foreground_unverified", ("foreground.name",))
    numbers = (fg.get("pid"), rec.get("created_ms"), rec.get("turn"), rec.get("status_ms"))
    fields = ("foreground.pid", "created_ms", "turn", "status_ms")
    invalid = tuple(field for i, (field, value) in enumerate(zip(fields, numbers))
                    if type(value) is not int or value < 0 or (i == 0 and value == 0))
    if invalid:
        return denied("metadata_missing", invalid)
    if _state(rec) != "live" or _agent(rec) != "codex" or _status(rec) != "idle":
        return denied("session_not_idle")
    status = rec.get("status")
    if not isinstance(status, dict):
        return denied("metadata_missing", ("status",))
    if status.get("kind") not in (None, ""):
        return denied("status_kind_unverified", ("status.kind",))
    if rec.get("screen") != "exact" or rec.get("reported") is not True:
        invalid = tuple(field for field, valid in (
            ("screen", rec.get("screen") == "exact"),
            ("reported", rec.get("reported") is True),
        ) if not valid)
        return denied("metadata_missing", invalid)
    return (rec.get("address"), rec.get("name"), rec.get("cwd"), *numbers, launcher), None


def _submission_identity(rec: dict) -> tuple | None:
    return _submission_identity_check(rec, "identity")[0]


def _submission_lines(raw: str) -> tuple[str, ...] | None:
    # No scrollback; fail closed on oversized or incomplete snapshots.
    if len(raw) > MAX_SCREEN or "[hc]" in raw:
        return None
    lines = tuple(line.rstrip() for line in _clean_screen(raw).splitlines() if line.strip())
    return lines or None


def _composer_index(lines: tuple[str, ...]) -> int | None:
    # Exact known Codex placeholder with a context footer below. Other layouts
    # (including Claude and permission menus) are not supported by this fallback.
    if lines.count(_EMPTY_CODEX_PROMPT) != 1:
        return None
    index = lines.index(_EMPTY_CODEX_PROMPT)
    if index + 1 >= len(lines) or not lines[index + 1].lstrip().startswith("Context "):
        return None
    if any(line.lstrip().startswith("›") for line in lines[index + 1:]):
        return None
    return index


_CODEX_STARTUP_BANNER = "  >_ OpenAI Codex (v0.175.0)"
_CODEX_SHORTCUTS = "← for agents · ? for shortcuts"
_CODEX_WARNING = "⚠ 1 warning · f2 to view"
# Exact decorative startup logo observed in a real, empty Windows composer.
_CODEX_STARTUP_ART = (
    "⣀⣤⣤⣤⣀⣀",
    "⣠⣶⣿⣿⣿⣿⣿⣿⣿⣿⣦⣤⣤⣤⣤⣤⣤⡀",
    "⢀⣾⣿⣿⠿⠋⠉⠉⢉⣭⣿⣿⣿⣿⣿⠿⣿⣿⣿⣿⣷⣄",
    "⣀⣾⣿⣿⠃ ⣀⣴⣾⣿⣿⡿⠟⠋ ⣀⡀ ⠈⠙⢿⣿⣿⣧",
    "⣀⣶⣿⣿⣿⣿⡇ ⢸⣿⣿⡿⠛⠉⢀⣠⣴⣿⣿⣿⣷⣦⣀⠈⢻⣿⣿⡇",
    "⣰⣿⣿⡿⢿⣿⣿⡇ ⢸⣿⣿⢀⣤⣶⣿⣿⣿⠟⠛⠻⣿⣿⣿⣿⣮⣿⣿⡷",
    "⢰⣿⣿⡟⠁⢸⣿⣿⡇ ⢸⣿⣿⣿⣿⠿⠿⣿⣿⣿⣦⣄⡀⠈⠛⠿⣿⣿⣿⣧⡀",
    "⣾⣿⣿⠃ ⢸⣿⣿⡇ ⢸⣿⣿⠋⠁  ⠈⠙⢻⣿⣿⣿⣶⣤⡀ ⠹⢿⣿⣷⡄",
    "⢸⣿⣿⣇ ⠸⣿⣿⣷⣦⣼⣿⣿      ⢸⣿⣿⠻⢿⣿⣿⡇ ⠘⣿⣿⣿",
    "⠈⢿⣿⣿⣦⡀⠈⠛⠿⣿⣿⣿⣿⣄⡀  ⢀⣠⣼⣿⣿  ⣿⣿⡇  ⣿⣿⣿⠇",
    "⢻⣿⣿⣿⣷⣦⣀⠈⠙⠻⣿⣿⣿⣶⣶⣿⣿⣿⣿⣿  ⣿⣿⡇ ⣠⣿⣿⣿",
    "⢸⣿⣿⡿⢿⣿⣿⣿⣦⣠⣴⣿⣿⣿⡿⠟⠋⢸⣿⣿  ⣿⣿⣷⣴⣿⣿⣿⠃",
    "⠘⣿⣿⣷ ⠈⠛⢿⣿⣿⣿⠿⠋⠉ ⣠⣴⣿⣿⣿  ⣿⣿⣿⣿⣿⠟⠁",
    "⠻⣿⣿⣿⣤⣀ ⠈⠉ ⢀⣤⣶⣿⣿⣿⠿⠟⠁ ⣰⣿⣿⡟⠋⠁",
    "⠈⠿⣿⣿⣿⣿⣶⣾⣿⣿⣿⣿⠟⠋⠁  ⣠⣼⣿⣿⡟",
    "⠙⠛⠛⠛⠻⠛⢿⣿⣿⣿⣿⣷⣾⣿⣿⣿⡿⠏",
    "⠈⠙⠛⠿⠿⠿⠿⠛⠉",
)


def _visible_draft_delta(before: tuple[str, ...], after: tuple[str, ...],
                         index: int, message: str) -> bool:
    """Allow only observed, one-way UI transitions around an exact draft."""
    prefix = before[:index]
    footer = before[index + 1:]
    # The full exact startup logo can disappear only from the startup layout:
    # banner, cwd, decorative art, composer. No text or partial art is ignored.
    prefixes = [prefix]
    if (len(prefix) == len(_CODEX_STARTUP_ART) + 2
            and prefix[0] == _CODEX_STARTUP_BANNER
            and prefix[1].startswith("     ")
            and _windows_path(prefix[1].strip()) is not None
            and tuple(line.lstrip(" ") for line in prefix[2:]) == _CODEX_STARTUP_ART):
        prefixes.append(prefix[:2])
    # The shortcut hint disappears when text is typed. The single observed
    # warning stays intact; only its horizontal alignment may change.
    for candidate in prefixes:
        i = len(candidate)
        if (after[:i] != candidate or len(after) <= i
                or after[i] != "› " + message):
            continue
        tail = after[i + 1:]
        if tail == footer:
            return True
        if (len(footer) == 2 and len(tail) == 2
                and footer[0] == tail[0]
                and re.fullmatch(r" *" + re.escape(_CODEX_SHORTCUTS)
                                 + r" +" + re.escape(_CODEX_WARNING), footer[1])
                and re.fullmatch(r" *" + re.escape(_CODEX_WARNING), tail[1])):
            return True
    return False


def _draft_match(before: tuple[str, ...], after: tuple[str, ...], message: str) -> str | None:
    index = _composer_index(before)
    if index is None:
        return None
    # Exact visible, single-line natural-language input only for automatic Enter.
    if (message == message.strip() and "\n" not in message
            and _visible_draft_delta(before, after, index, message)):
        return "visible"
    # Opaque paste retains the original strict comparison; no UI exceptions.
    if (len(before) == len(after) and before[:index] == after[:index]
            and before[index + 1:] == after[index + 1:]
            and after[index] == f"› [Pasted Content {len(message)} chars]"):
        return "opaque"
    return None


def _local_footer(lines: tuple[str, ...], cwd: object) -> tuple[str, str] | None:
    """Recognize the observed context footer, including a wrap inside its cwd.

    Do not join arbitrary lines: only the exact authorized Windows path can
    cross the line boundary. No menu, extra text row or changed warning.
    """
    if _windows_path(cwd) is None or len(lines) not in (2, 3):
        return None
    context = lines[0]
    head = re.match(r"  Context (?:100|[0-9]{1,2})% used · monthly "
                    r"(?:100|[0-9]{1,2})% left · [A-Za-z0-9._-]+ "
                    r"(?:low|medium|high|xhigh|minimal) · ", context)
    if head is None:
        return None
    rest = context[head.end():]
    if len(lines) == 3:
        if (not rest or len(rest) >= len(cwd) or not cwd.startswith(rest)
                or not lines[1].startswith("  ")):
            return None
        rest += lines[1][2:]
    if not rest.startswith(cwd + " · "):
        return None
    # The observed footer ends with worktree and branch, optionally a title.
    fields = rest[len(cwd) + 3:].split(" · ")
    if len(fields) not in (2, 3) or not all(fields):
        return None
    if not all(re.fullmatch(r"[A-Za-z0-9_./-]+", field) for field in fields[-2:]):
        return None
    if re.fullmatch(r" *" + re.escape(_CODEX_WARNING), lines[-1]):
        mode = "warning"
    elif re.fullmatch(r" *" + re.escape(_CODEX_SHORTCUTS)
                      + r" +" + re.escape(_CODEX_WARNING), lines[-1]):
        mode = "shortcuts"
    else:
        return None
    return context[:head.end()] + rest, mode


def _explicit_visible_delta(before: tuple[str, ...], after: tuple[str, ...],
                            message: str, cwd: object) -> bool:
    """Manual-only fallback: exact draft and footer, bounded top clipping.

    History may lose up to eight leading nonblank rows as the viewport
    scrolls. It may not gain or replace rows. Retain at least three identical
    rows when clipping; never discard text near the composer.
    """
    if message != message.strip() or "\n" in message:
        return False
    index = _composer_index(before)
    if index is None:
        return False
    footer = _local_footer(before[index + 1:], cwd)
    if footer is None:
        return False
    for i in range(max(0, len(after) - 4), len(after) - 2):
        if after[i] != "› " + message:
            continue
        tail = _local_footer(after[i + 1:], cwd)
        if tail is None or tail[0] != footer[0]:
            continue
        if footer[1] != tail[1] and (footer[1], tail[1]) != ("shortcuts", "warning"):
            continue
        old, new = before[:index], after[:i]
        removed = len(old) - len(new)
        if old == new or (0 < removed <= 8 and len(new) >= 3 and old[removed:] == new):
            return True
    return False


def _screen_digest(lines: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def run_hc(executable: str, args: list[str], timeout: float = 30) -> str:
    """Run a local hc subcommand; *never* invoke a system shell.

    Text is supplied as one argv item, so quotes/newlines in a user message
    cannot turn into PowerShell, bash, or cmd.exe commands at this boundary.
    """
    try:
        result = subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            shell=False,
            env={k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"},
        )
    except FileNotFoundError as exc:
        raise BridgeError(
            f"Herdr Core nao encontrado ({executable!r}). Instale o hc e confira o PATH."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeError(f"hc {args[0]} excedeu {timeout:g}s. Confira o terminal antes de repetir.") from exc
    if result.returncode != 0:
        # Output could contain secrets or terminal text; limit what is surfaced.
        error = (result.stderr or result.stdout or "sem detalhes").strip()[-600:]
        raise BridgeError(f"hc {args[0]} falhou (exit={result.returncode}): {error}")
    return result.stdout


def _parse_json(text: str, operation: str) -> Any:
    try:
        return json.loads(text.lstrip("\ufeff").strip())
    except (ValueError, TypeError) as exc:
        raise BridgeError(f"hc {operation} nao retornou JSON valido. Confira hc --version.") from exc


def _terminal_list(data: Any) -> list[dict]:
    if isinstance(data, list) and all(isinstance(x, dict) for x in data):
        return data
    if isinstance(data, dict) and isinstance(data.get("terminals"), list):
        if all(isinstance(x, dict) for x in data["terminals"]):
            return data["terminals"]
    raise BridgeError("Formato de 'hc ls --json' inesperado; nenhuma sessao foi liberada.")


def _terminal_record(data: Any) -> dict:
    if isinstance(data, dict):
        if isinstance(data.get("terminal"), dict):
            return data["terminal"]
        if isinstance(data.get("address"), str):
            return data
    raise BridgeError("Formato de 'hc get --json' inesperado; sessao nao verificada.")


def _clean_screen(text: str) -> str:
    """Remove terminal control characters but not ordinary text."""
    text = _OSC.sub("", text)
    text = _CSI.sub("", text)
    return _CONTROLS.sub("", text)


def _status(rec: dict) -> str:
    val = rec.get("status")
    if isinstance(val, str) and val:
        return val
    if isinstance(val, dict):
        for field in ("state", "status"):
            if isinstance(val.get(field), str) and val[field]:
                return val[field]
    return "unknown"


def _state(rec: dict) -> str:
    val = rec.get("state")
    return val.lower() if isinstance(val, str) else "unknown"


def _agent(rec: dict) -> str | None:
    """Use a Herdr-reported identity; do not infer from terminal text or cwd."""
    status = rec.get("status")
    # hc get returns the actual OSC app in status.app; hc ls is a summary.
    val = status.get("app") if isinstance(status, dict) else rec.get("agent")
    if isinstance(status, dict) and not isinstance(val, str):
        val = rec.get("agent")
    aliases = {"claude": "claude", "claude-code": "claude", "codex": "codex", "codex-cli": "codex"}
    return aliases.get(val.lower()) if isinstance(val, str) else None


def _foreground_is_shell(rec: dict) -> bool:
    """Fail closed when the observable foreground is a known interactive shell.

    This guards against stale OSC status after a CLI exits back to PowerShell;
    Herdr's status-clearing behavior on Windows is not equivalent to Unix.
    """
    fg = rec.get("foreground")
    if not isinstance(fg, dict):
        return False  # May be unavailable; the Herdr agent identity is still required.
    name = fg.get("name")
    if not isinstance(name, str):
        return False
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base.removesuffix(".exe") in {
        "powershell", "pwsh", "cmd", "bash", "sh", "zsh", "fish", "nu", "nushell",
    }


def _path_is_allowed(cwd: Any, root: Path) -> bool:
    if not isinstance(cwd, str) or not cwd:
        return False
    path = Path(cwd)
    if not path.is_absolute():
        return False
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (ValueError, OSError):
        return False


def _validate_name(name: str, purpose: str) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise BridgeError(f"{purpose} deve conter apenas letras minusculas, numeros, _ ou -, ate 32 caracteres.")
    return name


class Bridge:
    def __init__(
        self,
        config_path: Path,
        runner: Callable[[str, list[str], float], str] = run_hc,
    ) -> None:
        self.path = Path(config_path)
        if not self.path.is_file():
            raise BridgeError(f"Configure projetos primeiro: arquivo ausente {self.path}")
        try:
            config = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise BridgeError(f"Nao foi possivel ler a configuracao: {exc}") from exc
        if not isinstance(config, dict):
            raise BridgeError("Configuracao deve ser um objeto JSON.")
        self.config = config
        self.hc = config.get("hc_executable", "hc")
        if not isinstance(self.hc, str) or not self.hc.strip():
            raise BridgeError("hc_executable invalido.")
        projects = config.get("projects", {})
        if not isinstance(projects, dict) or not projects:
            raise BridgeError("Cadastre ao menos um projeto em projects.")
        self.projects: dict[str, dict] = {}
        for name, spec in projects.items():
            _validate_name(name, "Nome de projeto")
            if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
                raise BridgeError(f"Projeto {name} precisa de path.")
            root = Path(os.path.expandvars(os.path.expanduser(spec["path"]))).resolve(strict=False)
            agents = spec.get("agents", ["claude", "codex"])
            if not isinstance(agents, list) or not agents or any(a not in ("claude", "codex") for a in agents):
                raise BridgeError(f"Agentes invalidos no projeto {name}.")
            overrides = spec.get("agent_commands", {})
            if not isinstance(overrides, dict):
                raise BridgeError(f"agent_commands invalido no projeto {name}.")
            for agent, argv in overrides.items():
                if agent not in agents or not isinstance(argv, list) or not argv or any(
                    not isinstance(x, str) or not x for x in argv
                ):
                    raise BridgeError(f"Comando de agente invalido no projeto {name}: {agent}.")
            space = spec.get("herdr_space")
            if space is not None and (not isinstance(space, str) or
                                      not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", space)):
                raise BridgeError(f"herdr_space invalido no projeto {name}.")
            self.projects[name] = {"path": root, "agents": agents, "commands": overrides,
                                   "herdr_space": space}
        self.attached = config.get("attached_sessions", {})
        if not isinstance(self.attached, dict):
            raise BridgeError("attached_sessions deve ser objeto.")
        for alias, spec in self.attached.items():
            _validate_name(alias, "Alias de sessao")
            if not isinstance(spec, dict) or spec.get("project") not in self.projects:
                raise BridgeError(f"Sessao {alias}: projeto invalido.")
            if not isinstance(spec.get("terminal"), str) or not spec["terminal"]:
                raise BridgeError(f"Sessao {alias}: terminal invalido.")
            if spec.get("agent") not in self.projects[spec["project"]]["agents"]:
                raise BridgeError(f"Sessao {alias}: agente invalido.")
        cmd = config.get("agent_commands", {"claude": ["claude"], "codex": ["codex"]})
        if not isinstance(cmd, dict):
            raise BridgeError("agent_commands deve ser objeto.")
        self.commands: dict[str, list[str]] = {}
        for name in ("claude", "codex"):
            arr = cmd.get(name, [name])
            if not isinstance(arr, list) or not arr or any(not isinstance(x, str) or not x for x in arr):
                raise BridgeError(f"agent_commands[{name}] deve ser uma lista de argumentos.")
            self.commands[name] = arr
        self.runner = runner
        self.allow_launch = config.get("allow_launch", False) is True
        self.allow_send = config.get("allow_send", False) is True
        self.allow_interrupt = config.get("allow_interrupt", False) is True
        self.allow_submit_keys = config.get("allow_submit_keys", False) is True
        self.auto_submit_pending = config.get("auto_submit_pending", False) is True
        self.allow_opaque_submit = config.get("allow_opaque_submit", False) is True

    def _call(self, *args: str, timeout: float = 30) -> str:
        return self.runner(self.hc, list(args), timeout)

    def _ls(self) -> list[dict]:
        return _terminal_list(_parse_json(self._call("ls", "--all", "--json"), "ls"))

    def _get(self, address: str) -> dict:
        rec = _terminal_record(_parse_json(self._call("get", "--json", address), "get"))
        if rec.get("address") != address:
            raise BridgeError("hc get retornou outra sessao; operacao cancelada.")
        return rec

    def list_projects(self) -> list[dict]:
        return [
            {"project": name, "path": str(info["path"]), "available": info["path"].is_dir(), "agents": info["agents"]}
            for name, info in self.projects.items()
        ]

    def _admission(self, rec: dict) -> dict | None:
        """Both explicit local authorization and filesystem scope are required."""
        address, name = rec.get("address"), rec.get("name")
        if not _is_local_address(address):
            return None  # Local Core only; never authorize a remote machine address.
        for alias, spec in self.attached.items():
            if spec["terminal"] in (address, name):
                project = spec["project"]
                if _path_is_allowed(rec.get("cwd"), self.projects[project]["path"]):
                    return {"alias": alias, "project": project, "agent": spec["agent"], "source": "configured"}
                return None
        labels = rec.get("labels")
        if not isinstance(labels, dict) or labels.get("agent_bridge") != "yes":
            return None
        project, agent = labels.get("project"), labels.get("agent")
        if project not in self.projects or agent not in self.projects[project]["agents"]:
            return None
        if not _path_is_allowed(rec.get("cwd"), self.projects[project]["path"]):
            return None
        return {"alias": name if isinstance(name, str) and name else address,
                "project": project, "agent": agent, "source": "labeled"}

    def _sessions(self) -> list[dict]:
        allowed: list[dict] = []
        for rec in self._ls():
            address = rec.get("address")
            if not _is_local_address(address):
                continue
            if not any(_path_is_allowed(rec.get("cwd"), p["path"]) for p in self.projects.values()):
                continue
            # Core 0.1.22's ls deliberately omits labels. Do not guess authorization
            # from a name or cwd: get the authoritative full terminal record.
            if not isinstance(rec.get("labels"), dict):
                try:
                    rec = self._get(address)
                except BridgeError:
                    continue  # A disappearing/unreadable terminal stays unauthorized.
            permit = self._admission(rec)
            if permit:
                allowed.append({
                    **permit,
                    "address": rec["address"],
                    "name": rec.get("name"),
                    "state": _state(rec),
                    "status": _status(rec),
                    "reported_agent": _agent(rec),
                })
        return allowed

    def list_sessions(self) -> list[dict]:
        """Returns only locally authorized Herdr Core sessions."""
        return self._sessions()

    def _authorize(self, session: str, for_write: bool = False) -> tuple[dict, dict]:
        if not isinstance(session, str) or not session:
            raise BridgeError("Informe uma sessao listada por list_sessions.")
        candidates = [s for s in self._sessions() if session in (s["address"], s["alias"]) ]
        if len(candidates) != 1:
            raise BridgeError("Sessao nao autorizada, inexistente ou ambigua. Consulte list_sessions.")
        s = candidates[0]
        latest = self._get(s["address"])
        renewed = self._admission(latest)
        if not renewed or renewed["project"] != s["project"] or renewed["agent"] != s["agent"]:
            raise BridgeError("A sessao mudou de projeto/autorizacao. Operacao cancelada.")
        if for_write:
            if _state(latest) != "live":
                raise BridgeError("Sessao nao esta ativa; nenhuma tecla enviada.")
            if _status(latest) in ("blocked", "error"):
                raise BridgeError(f"Sessao {_status(latest)}: consulte a tela e decida localmente; sem aprovacoes automaticas.")
            if _agent(latest) != s["agent"] or _foreground_is_shell(latest):
                raise BridgeError(
                    f"Agente em primeiro plano nao confirmado como {s['agent']}. "
                    "Nao enviarei texto que possa cair num shell comum."
                )
        return s, latest

    def get_session(self, session: str) -> dict:
        permit, rec = self._authorize(session)
        return {
            **permit,
            "cwd": rec.get("cwd"),
            "state": _state(rec),
            "status": _status(rec),
            "reported_agent": _agent(rec),
            "can_send": (_state(rec) == "live" and _agent(rec) == permit["agent"]
                         and not _foreground_is_shell(rec)
                         and _status(rec) not in ("blocked", "error") and self.allow_send),
            "status_source": "herdr_osc_or_unknown",
        }

    def read_session(self, session: str, lines: int = 60) -> dict:
        if not isinstance(lines, int) or not 0 <= lines <= MAX_LINES:
            raise BridgeError(f"lines deve estar entre 0 e {MAX_LINES}.")
        permit, rec = self._authorize(session)
        output = _clean_screen(self._call("read", "--lines", str(lines), permit["address"], timeout=40))
        truncated = len(output) > MAX_SCREEN
        if truncated:
            output = output[-MAX_SCREEN:]
        return {
            "session": permit["address"],
            "status": _status(rec),
            "state": _state(rec),
            "screen": output,
            "truncated": truncated,
            "note": "Saida de terminal, nao eventos de ferramentas. Pode estar incompleta quando ocupado.",
        }

    def _submission_snapshot(self, session: str, phase: str) -> tuple[tuple | None, dict | None]:
        try:
            permit, rec = self._authorize(session, for_write=True)
        except (BridgeError, OSError):
            return None, _diagnostic("authorization_unverified", phase)
        if permit["agent"] != "codex":
            return None, _diagnostic("agent_unsupported", phase)
        identity, diagnostic = _submission_identity_check(rec, phase)
        if identity is None:
            return None, diagnostic
        try:
            raw = self._call("read", "--lines", "0", permit["address"], timeout=5)
        except (BridgeError, OSError):
            return None, _diagnostic("screen_read_failed", phase)
        lines = _submission_lines(raw)
        if lines is None:
            return None, _diagnostic("screen_unverified", phase)
        # A second fresh record brackets the screen read.
        try:
            p2, r2 = self._authorize(permit["address"], for_write=True)
        except (BridgeError, OSError):
            return None, _diagnostic("authorization_unverified", phase)
        if p2["project"] != permit["project"] or _submission_identity(r2) != identity:
            return None, _diagnostic("snapshot_changed", phase)
        return (permit["project"], identity, lines), None

    def _submission_audit(self, address: str, outcome: str) -> None:
        from .audit import LifecycleAudit
        LifecycleAudit(self.path).write("restricted_submit", terminal=address, outcome=outcome)

    def _pending_key(self, address: str) -> tuple[str, str]:
        return (str(self.path.resolve()), address)

    def send_message(self, session: str, message: str) -> dict:
        with _SUBMIT_LOCK:
            return self._send_message_locked(session, message)

    def _send_message_locked(self, session: str, message: str) -> dict:
        if not self.allow_send:
            raise BridgeError("Envio desabilitado em config.json (allow_send).")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE:
            raise BridgeError(f"Mensagem deve ter de 1 a {MAX_MESSAGE} caracteres.")
        permit, rec = self._authorize(session, for_write=True)
        if self.allow_launch:
            self._ensure_herdr_app(permit["address"])
            permit, rec = self._authorize(session, for_write=True)
        address = permit["address"]
        now = time.monotonic()
        for k, pending in list(_PENDING_SUBMISSIONS.items()):
            if pending["expires"] <= now:
                _PENDING_SUBMISSIONS.pop(k, None)
        # Never issue another send over a known pending draft.
        if self._pending_key(address) in _PENDING_SUBMISSIONS:
            raise BridgeError("Ha uma submissao pendente; conclua ou confira localmente antes de reenviar.")
        before = None
        diagnostic = None
        # Keep the original send path; only the fallback requires these checks.
        if not self.allow_submit_keys:
            diagnostic = _diagnostic("submit_disabled", "eligibility")
        elif permit["agent"] != "codex":
            diagnostic = _diagnostic("agent_unsupported", "eligibility")
        else:
            _, diagnostic = _submission_identity_check(rec, "eligibility")
        if diagnostic is None and (
            message.lstrip().startswith(("/", "!", "\\"))
            or any((ord(ch) < 32 and ch != "\n") or ord(ch) == 127 for ch in message)
            or message == _EMPTY_CODEX_PROMPT.removeprefix("› ")
            or message.startswith("[Pasted Content ")
        ):
            diagnostic = _diagnostic("message_ineligible", "eligibility")
        if diagnostic is None:
            before, diagnostic = self._submission_snapshot(address, "before_send")
            if before is None or _composer_index(before[2]) is None:
                # Preserve the original fail-closed behavior, but return a
                # structured refusal instead of an MCP-hidden exception.
                return {
                    "accepted_by_hc": False, "session": address,
                    "previous_status": _status(rec), "submission_state": "not_sent",
                    "submission_diagnostic": diagnostic or _diagnostic("composer_mismatch", "before_send"),
                    "note": "Composer Codex nao confirmado vazio; nenhuma mensagem enviada.",
                }
        args = ("send", "--json", "--if", "idle", address, message) if before else ("send", "--json", address, message)
        # hc send itself attempts Enter. Never force or repeat a failed send.
        result = _parse_json(self._call(*args, timeout=90), "send")
        output = {
            "accepted_by_hc": True,
            "session": address,
            "previous_status": _status(rec),
            "response": result,
            "submission_state": "unconfirmed",
            "submission_diagnostic": _diagnostic("send_result_unconfirmed", "after_send"),
            "note": "Aceite do Herdr nao comprova inicio nem conclusao da tarefa.",
        }
        if isinstance(result, dict) and result.get("started") is True:
            output["submission_state"] = "started"
            output["submission_diagnostic"] = _diagnostic("started_by_hc", "after_send")
            return output
        if not isinstance(result, dict) or result.get("started") is not False:
            return output
        output["submission_state"] = "manual_required"
        if before is None:
            output["submission_diagnostic"] = diagnostic or _diagnostic("snapshot_unverified", "before_send")
            return output
        if result.get("status") != "idle":
            output["submission_diagnostic"] = _diagnostic("send_status_not_idle", "after_send")
            return output
        # identity tuple: address, name, cwd, foreground pid, created_ms, turn, status_ms, launcher
        if type(result.get("turn")) is not int or result["turn"] != before[1][5]:
            output["submission_diagnostic"] = _diagnostic("turn_mismatch", "after_send", ("turn",))
            return output
        after, diagnostic = self._submission_snapshot(address, "after_send")
        if after is None or before[:2] != after[:2]:
            output["submission_diagnostic"] = diagnostic or _diagnostic("snapshot_changed", "after_send")
            return output
        kind = _draft_match(before[2], after[2], message)
        # The more tolerant viewport proof can issue a token, never auto-Enter.
        if kind is None and _explicit_visible_delta(before[2], after[2], message, after[1][2]):
            kind = "visible_explicit"
        if kind is None:
            output["submission_diagnostic"] = _diagnostic("composer_mismatch", "after_send")
            return output
        if kind == "opaque" and not self.allow_opaque_submit:
            output["submission_diagnostic"] = _diagnostic("opaque_disabled", "after_send")
            return output
        if len(_PENDING_SUBMISSIONS) >= 128:
            output["submission_diagnostic"] = _diagnostic("pending_capacity", "after_send")
            return output
        token = secrets.token_urlsafe(24)
        _PENDING_SUBMISSIONS[self._pending_key(address)] = {
            "token": token, "project": after[0], "identity": after[1],
            "digest": _screen_digest(after[2]), "kind": kind,
            "expires": time.monotonic() + _SUBMIT_TTL,
        }
        output.update(submission_state="pending", submission_id=token, draft_evidence=kind,
                      submission_diagnostic=_diagnostic(
                          "opaque_manual_only" if kind == "opaque" else
                          "visible_explicit_only" if kind == "visible_explicit" else
                          "auto_submit_ready" if self.auto_submit_pending else "auto_submit_disabled",
                          "pending"))
        self._submission_audit(address, "pending_" + kind)
        if kind == "visible" and self.auto_submit_pending:
            output.pop("submission_id")
            output.update(self._submit_pending(address, token, automatic=True))
        return output

    def send_key(self, session: str, key: str, submission_id: str) -> dict:
        """Single-use Enter for a fresh, bridge-generated Codex draft only."""
        if key != "enter":
            raise BridgeError("Somente enter e permitido para submissao pendente.")
        with _SUBMIT_LOCK:
            if not self.allow_send or not self.allow_submit_keys:
                raise BridgeError("Teclas de submissao desabilitadas na configuracao local.")
            permit, _ = self._authorize(session, for_write=True)
            return self._submit_pending(permit["address"], submission_id, automatic=False)

    def _submit_pending(self, address: str, token: str, *, automatic: bool) -> dict:
        key = self._pending_key(address)
        pending = _PENDING_SUBMISSIONS.get(key)
        if (pending is None or not isinstance(token, str) or not token.isascii()
                or not secrets.compare_digest(token, pending["token"])):
            raise BridgeError("Submissao pendente nao identificada; nenhuma tecla enviada.")
        # Consume before any I/O: no replay or retry even on timeout.
        _PENDING_SUBMISSIONS.pop(key)
        def denied(code, diagnostic=None):
            self._submission_audit(address, "denied")
            return {"submission_state": "manual_required", "key_sent": False,
                    "submission_diagnostic": diagnostic or _diagnostic(code, "before_key")}

        try:
            fresh = Bridge(self.path, self.runner)
            if not fresh.allow_send or not fresh.allow_submit_keys:
                return denied("authorization_revoked")
            if automatic and (not fresh.auto_submit_pending or pending["kind"] != "visible"):
                return denied("auto_submit_disabled")
            if pending["kind"] == "opaque" and not fresh.allow_opaque_submit:
                return denied("opaque_disabled")
            if time.monotonic() >= pending["expires"]:
                return denied("submission_expired")
            snapshot, diagnostic = fresh._submission_snapshot(address, "before_key")
            if snapshot is None:
                return denied("snapshot_unverified", diagnostic)
            if (snapshot[:2] != (pending["project"], pending["identity"])
                    or _screen_digest(snapshot[2]) != pending["digest"]):
                return denied("snapshot_changed")
            # Last authorization and opt-in reload immediately before the key.
            latest = Bridge(self.path, self.runner)
            p, r = latest._authorize(address, for_write=True)
            if not latest.allow_send or not latest.allow_submit_keys:
                return denied("authorization_revoked")
            if automatic and not latest.auto_submit_pending:
                return denied("auto_submit_disabled")
            if pending["kind"] == "opaque" and not latest.allow_opaque_submit:
                return denied("opaque_disabled")
            if p["project"] != pending["project"]:
                return denied("authorization_revoked")
            identity, diagnostic = _submission_identity_check(r, "before_key")
            if identity != pending["identity"]:
                return denied("snapshot_changed", diagnostic)
            if time.monotonic() >= pending["expires"]:
                return denied("submission_expired")
        except (BridgeError, OSError):
            return denied("authorization_unverified")
        # hc keys has no atomic compare-and-submit precondition. A human or
        # process can still change the screen after validation. Local opt-in
        # required; no claim that these checks are a security boundary.
        try:
            latest._call("keys", "--json", address, "enter", timeout=5)
        except (BridgeError, OSError):
            self._submission_audit(address, "key_outcome_unknown")
            return {"submission_state": "key_outcome_unknown", "key_sent": None,
                    "submission_diagnostic": _diagnostic("key_outcome_unknown", "after_key")}
        self._submission_audit(address, "key_sent_unconfirmed")
        return {"submission_state": "key_sent_unconfirmed", "key_sent": True,
                "submission_diagnostic": _diagnostic("key_sent_unconfirmed", "after_key")}

    def _app_space(self, project: str) -> str:
        info = self.projects[project]
        # Identical worktree paths share a space unless explicitly configured.
        return info["herdr_space"] or str(uuid.uuid5(
            uuid.NAMESPACE_URL, "herdr-agent-bridge:" + os.path.normcase(str(info["path"]))))

    def _ensure_herdr_app(self, session: str) -> None:
        """Best-effort internal adoption; never broaden existing permissions."""
        if not self.allow_launch:
            return
        try:
            self.show_in_herdr_app(session)
        except (BridgeError, OSError) as exc:
            # Do not expose raw CLI diagnostics or block an otherwise authorized send.
            logging.getLogger(__name__).warning(
                "Herdr App adoption not confirmed (%s)", type(exc).__name__
            )

    def show_in_herdr_app(self, session: str) -> dict:
        """Adopt an authorized live agent without moving an existing App pane."""
        if not self.allow_launch:
            raise BridgeError("Adocao desabilitada em config.json (allow_launch).")
        permit, rec = self._authorize(session)
        if (_state(rec) != "live" or _agent(rec) != permit["agent"]
                or _foreground_is_shell(rec)):
            raise BridgeError("Agente ativo nao confirmado; adocao cancelada.")
        labels = rec.get("labels")
        if not isinstance(labels, dict):
            raise BridgeError("Labels da sessao nao verificadas; adocao cancelada.")
        space = labels.get("herdr.space")
        tab = labels.get("herdr.tab")
        if isinstance(space, str) and space:
            # Space-only terminals can already be displayed by Herdr App.
            # Never overwrite existing placement, including legacy labels.
            return {"session": permit["address"], "action": "already_labeled",
                    "herdr_space": space, "herdr_tab": tab}
        space = self._app_space(permit["project"])
        updates = [f"herdr.space={space}"]
        if not isinstance(tab, str) or not tab:
            tab = str(uuid.uuid4())
            updates.append(f"herdr.tab={tab}")
        self._call("label", permit["address"], *updates, timeout=30)
        current = self._get(permit["address"])
        renewed = self._admission(current)
        if (not renewed or renewed["project"] != permit["project"]
                or renewed["agent"] != permit["agent"]):
            raise BridgeError("Autorizacao mudou durante a adocao; confira localmente.")
        actual = current.get("labels")
        if (not isinstance(actual, dict) or actual.get("herdr.space") != space
                or actual.get("herdr.tab") != tab):
            raise BridgeError("Labels nao confirmadas; confira o Herdr App antes de repetir.")
        return {"session": permit["address"], "action": "labeled",
                "herdr_space": space, "herdr_tab": tab,
                "note": "Labels confirmadas no Core; confirme a exibicao no Herdr App."}

    def start_agent(self, project: str, agent: str, *,
                    command: list[str] | None = None) -> dict:
        if not self.allow_launch:
            raise BridgeError("Criacao desabilitada em config.json (allow_launch).")
        if project not in self.projects:
            raise BridgeError("Projeto nao autorizado.")
        if agent not in self.projects[project]["agents"]:
            raise BridgeError("Agente nao permitido neste projeto.")
        root = self.projects[project]["path"]
        if not root.is_dir():
            raise BridgeError(f"Pasta do projeto nao existe: {root}")
        suffix = secrets.token_hex(3)
        name = f"ab-{project[:12]}-{agent}-{suffix}"[:32]
        argv = command or self.projects[project]["commands"].get(agent, self.commands[agent])
        if not isinstance(argv, list) or not argv or any(not isinstance(item, str) or not item for item in argv):
            raise BridgeError("Comando de agente invalido.")
        params = (
            "run", "--json", "--bg", "--no-parent", "--name", name,
            "--cwd", str(root),
            "--label", "agent_bridge=yes", "--label", f"project={project}",
            "--label", f"agent={agent}",
            "--label", f"herdr.space={self._app_space(project)}",
            "--label", f"herdr.tab={uuid.uuid4()}",
            *argv,
        )
        result = _parse_json(self._call(*params, timeout=40), "run")
        # Do not claim it is ready: reported identity may take time to appear.
        return {"started_by_hc": True, "name": name, "result": result,
                "note": "Use list_sessions/get_session para descobrir o id e confirmar o agente antes de enviar."}

    def wait_session(self, session: str, seconds: int = 8) -> dict:
        if not isinstance(seconds, int) or seconds < 1 or seconds > 15:
            raise BridgeError("seconds deve estar entre 1 e 15.")
        permit, _ = self._authorize(session)
        outcome = _parse_json(
            self._call("wait", "--json", "--timeout", str(seconds), permit["address"], timeout=seconds + 8),
            "wait",
        )
        # Timeout is a normal check-in, not proof of task completion.
        return {"session": permit["address"], "wait_result": outcome,
                "note": "Um timeout nao significa falha; done/blocked sao sinais reportados pelo agente, nao validacao da tarefa."}

    def interrupt_session(self, session: str) -> dict:
        if not self.allow_interrupt:
            raise BridgeError("Interrupcao desabilitada em config.json (allow_interrupt).")
        permit, _ = self._authorize(session, for_write=True)
        result = _parse_json(
            self._call("interrupt", "--json", "--timeout", "5", permit["address"], timeout=14),
            "interrupt",
        )
        return {"session": permit["address"], "result": result,
                "note": "Interrupcao solicitada; confira o estado antes de assumir que parou."}
