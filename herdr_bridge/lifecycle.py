"""Project-oriented session lifecycle, shared by TUI and MCP.

The local operator authorizes projects/sessions. Discovery never authorizes
unregistered terminals by inference, and no active process is killed on a
timer or just because it reports idle.
"""
from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .audit import LifecycleAudit, profile_label, safe_snapshot
from .core import (
    Bridge, BridgeError, _agent, _clean_screen, _foreground_is_shell,
    _is_local_address, _path_is_allowed, _state,
)
from .native_sessions import (
    ConversationStore, codex_session_files, effective_profile,
    new_claude_session, new_codex_sessions, recovery_command,
)
from .profiles import PROFILE_ENV, profile_command


@contextmanager
def launch_lock(config: Path):
    """Serialize launch decisions across processes using the same config."""
    path = config.resolve().with_name(config.name + ".launch.lock")
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BridgeError("Outro pedido está iniciando um agente. Atualize o painel.") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise BridgeError("Outro pedido está iniciando um agente. Atualize o painel.") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def project_sessions(bridge: Bridge, project: str, agent: str) -> list[dict]:
    if project not in bridge.projects or agent not in bridge.projects[project]["agents"]:
        raise BridgeError("Projeto ou agente não autorizado.")
    return [row for row in bridge.list_sessions()
            if row["project"] == project and row["agent"] == agent]


def _append_cli_args(agent: str, configured: list[str], native_args: list[str]) -> list[str]:
    """Add native lifecycle flags while retaining configured profile wrappers."""
    if configured and Path(configured[0]).name.casefold() in {
        "powershell", "powershell.exe", "pwsh", "pwsh.exe",
    }:
        script = configured[-1]
        pattern = re.compile(rf"&\s*{re.escape(agent)}(?=\s*(?:;|$))", re.I)
        if not pattern.search(script):
            raise BridgeError("Comando customizado não permite anexar argumentos de sessão com segurança.")
        quoted = " ".join("'" + arg.replace("'", "''") + "'" for arg in native_args)
        return [*configured[:-1], pattern.sub(f"& {agent} {quoted}", script, count=1)]
    return [*configured, *native_args]


def _profiled_command(agent: str, configured: list[str], native_args: list[str],
                      profile: str | None) -> list[str]:
    if profile and configured == [agent]:
        return profile_command(agent, profile, windows=os.name == "nt",
                               cli_args=native_args)
    return _append_cli_args(agent, configured, native_args)


def _launched_address(bridge: Bridge, launch: dict) -> str | None:
    result = launch.get("result")
    address = result.get("address") if isinstance(result, dict) else None
    if _is_local_address(address):
        return address
    name = launch.get("name")
    try:
        return next((row.get("address") for row in bridge._ls()
                     if row.get("name") == name), None)
    except BridgeError:
        return None


def _confirm_launched_agent(bridge: Bridge, address: str | None,
                            name: str, agent: str, seconds: float = 3.0) -> dict:
    """Wait out wrapper startup; a transient shell is not evidence of failure."""
    deadline = time.monotonic() + seconds
    last_record = None
    shell_seen = False
    while True:
        try:
            if not address:
                address = next((row.get("address") for row in bridge._ls()
                                if row.get("name") == name), None)
            if address:
                rec = bridge._get(address)
                last_record = rec
                if _state(rec) == "finished":
                    return {"state": "exited", "record": rec, "reason": "terminal_finished"}
                if _agent(rec) == agent and not _foreground_is_shell(rec):
                    return {"state": "confirmed", "record": rec}
                if _foreground_is_shell(rec):
                    shell_seen = True
        except BridgeError:
            pass
        if time.monotonic() >= deadline:
            return {"state": "exited" if shell_seen else "pending",
                    "record": last_record,
                    "reason": "returned_to_shell" if shell_seen else "identity_not_observed"}
        time.sleep(0.1)


_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)\b(api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password)\b(\s*[:=]\s*)[^\s,;]+"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)(ANTHROPIC_API_KEY|OPENAI_API_KEY|CLAUDE_CODE_OAUTH_TOKEN)=([^\s]+)"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)\bC:\\Users\\[^\\\s]+"), r"C:\\Users\\[USER]"),
    (re.compile(r"(?i)/home/[^/\s]+"), "/home/[USER]"),
    (re.compile(r"(?i)/Users/[^/\s]+"), "/Users/[USER]"),
    (re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@"), r"\1[REDACTED]@"),
)

_ERROR_LINE = re.compile(
    r"(?i)(error|failed|failure|not found|cannot find|invalid|unknown option|"
    r"unauthorized|authentication|credential|permission denied|missing|exception|"
    r"traceback|enoent|eacces|api error|fatal|could not|unable to)"
)


def sanitize_startup_message(text: str, limit: int = 2400) -> str:
    """Keep a short CLI startup error while removing common credential forms."""
    value = _clean_screen(str(text))
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    value = value.strip()
    return value[-limit:]


def _startup_failure(bridge: Bridge, record: dict | None, address: str | None,
                     reason: str) -> dict:
    record = record or {}
    exit_code = record.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        exit_code = None
    output = ""
    if address:
        try:
            output = bridge._call("read", "--lines", "80", address, timeout=20)
        except (BridgeError, OSError):
            output = ""
    # A terminal screen can include prompts or conversation text. Keep only
    # lines that resemble startup diagnostics before storing anything.
    diagnostics = "\n".join(line for line in output.splitlines()
                            if _ERROR_LINE.search(line))
    message = sanitize_startup_message(diagnostics) or "O Herdr não forneceu uma mensagem de erro de inicialização."
    combined = message.casefold()
    if any(term in combined for term in ("not recognized", "not found", "cannot find", "command not found")):
        probable = "Executável Claude ausente ou não acessível pelo PATH do Herdr."
    elif any(term in combined for term in ("unknown option", "unrecognized option", "invalid option")):
        probable = "O CLI rejeitou os argumentos de inicialização."
    elif any(term in combined for term in ("auth", "login", "credential", "token")):
        probable = "Falha de autenticação ou configuração do perfil Claude."
    elif reason == "returned_to_shell":
        probable = "O wrapper PowerShell retornou ao shell antes da confirmação do Claude."
    else:
        probable = "O processo Claude encerrou antes de reportar sua identidade ao Herdr."
    return {"exit_code": exit_code, "message": message, "probable_reason": probable,
            "reason": reason, "terminal": address,
            "terminal_name": record.get("name")}


def _record_attempt(store: ConversationStore, session_id: str, failure: dict) -> None:
    if not session_id:
        return
    record = next((item for item in store.records()
                   if item.get("session_id") == session_id), None)
    attempts = list(record.get("attempts", [])) if record else []
    attempts.append({key: failure.get(key) for key in (
        "exit_code", "message", "probable_reason", "reason", "terminal", "terminal_name"
    )})
    store.update(session_id, status="unavailable", failure=failure, attempts=attempts)


def manage_conversation(bridge: Bridge, project: str, agent: str, *,
                        new_conversation: bool = False,
                        retry_failed: bool = False,
                        codex_wait_seconds: float = 2.0) -> dict:
    """Shared conversation lifecycle used by local TUI and MCP entry points."""
    if project not in bridge.projects or agent not in bridge.projects[project]["agents"]:
        raise BridgeError("Projeto ou agente não autorizado.")
    audit = LifecycleAudit(bridge.path)
    store = ConversationStore(bridge.path)
    root = bridge.projects[project]["path"]
    configured = bridge.projects[project]["commands"].get(agent, bridge.commands[agent])
    profile = effective_profile(agent, configured)
    profile_name = profile_label(agent, configured)

    with launch_lock(bridge.path):
        try:
            rows = project_sessions(bridge, project, agent)
        except (BridgeError, OSError) as exc:
            audit.write("conversation_unavailable", project=project, agent=agent,
                        reason="herdr_unavailable", error_type=type(exc).__name__)
            return {"action": "unavailable", "recovery_state": "herdr_unavailable",
                    "message": "Herdr indisponível; nenhuma conversa foi iniciada."}
        live = [row for row in rows if row["state"] == "live"]
        if live and not new_conversation:
            confirmed = []
            for row in live:
                try:
                    rec = bridge._get(row["address"])
                except BridgeError:
                    continue
                if _agent(rec) == agent and not _foreground_is_shell(rec):
                    confirmed.append((row, rec))
            if len(confirmed) > 1:
                return {"action": "choose", "sessions": [item[0] for item in confirmed],
                        "recovery_state": "multiple_active"}
            if len(confirmed) == 1:
                row, rec = confirmed[0]
                known = next((item for item in store.records(project, agent)
                              if item.get("terminal") == row["address"]
                              or (item.get("terminal_name") and
                                  item.get("terminal_name") == row.get("name"))), None)
                conversation_id = known.get("session_id") if known else None
                state = "active" if conversation_id else "legacy_id_unknown"
                if (agent == "codex" and known and not conversation_id
                        and known.get("launch_token")):
                    candidates = new_codex_sessions(
                        profile or os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"),
                        set(known.get("baseline_ids", [])), root)
                    if len(candidates) == 1:
                        conversation_id = candidates[0]
                        store.update_token(known["launch_token"],
                                           session_id=conversation_id, status="active")
                        state = "active"
                    elif known.get("status") in ("identifying_id", "unavailable_id"):
                        state = "codex_id_pending" if not candidates else "codex_id_ambiguous"
                if known and conversation_id and known.get("profile") != store._profile(profile):
                    state = "active_profile_differs_from_config"
                elif known and conversation_id:
                    store.update(conversation_id, status="active")
                audit.write("conversation_reconnected", project=project,
                            conversation_id=conversation_id,
                            **safe_snapshot(rec, profile=profile_name), recovery_state=state)
                return {"action": "reconnected", "session": row["address"],
                        "conversation_id": conversation_id, "recovery_state": state}
            if not retry_failed:
                return {"action": "unavailable", "recovery_state": "active_identity_unconfirmed",
                        "message": "Há terminal ativo, mas o agente em primeiro plano não foi confirmado."}

        try:
            saved = store.get(project, agent, profile)
        except ValueError as exc:
            return {"action": "unavailable", "recovery_state": "profile_mismatch",
                    "message": str(exc)}

        if not new_conversation and saved:
            if saved.get("status") in ("launching", "launching_new", "recovering"):
                return {"action": "unavailable", "recovery_state": "launch_in_progress",
                        "conversation_id": saved["session_id"]}
            if saved.get("status") in ("launch_pending", "recovering_process"):
                associated = next((row for row in rows
                                   if row.get("address") == saved.get("terminal")
                                   or row.get("name") == saved.get("terminal_name")), None)
                if associated and associated.get("state") == "finished":
                    store.update(saved["session_id"], status="active")
                else:
                    return {"action": "unavailable", "recovery_state": "launch_in_progress",
                            "conversation_id": saved["session_id"],
                            "message": "A inicialização anterior ainda não foi confirmada; nenhum duplicado foi iniciado."}
            if saved.get("status") == "unavailable" and retry_failed:
                cid = saved["session_id"]
                old_terminal = next((row for row in rows
                                     if row.get("address") == saved.get("terminal")
                                     or row.get("name") == saved.get("terminal_name")), None)
                if old_terminal and old_terminal.get("state") != "finished":
                    return {"action": "unavailable", "recovery_state": "retry_blocked_terminal_active",
                            "conversation_id": cid, "failure": saved.get("failure"),
                            "message": "O terminal anterior ainda pode estar ativo; retry bloqueado para evitar duplicação."}
                if agent != "claude" or not cid or saved.get("launch_mode") != "new":
                    return {"action": "unavailable", "recovery_state": "retry_id_unknown",
                            "conversation_id": cid, "failure": saved.get("failure"),
                            "message": "A tentativa não foi uma criação nova confirmada; retry bloqueado para evitar duplicação."}
                command = _profiled_command(agent, configured, ["--session-id", cid], profile)
                store.update(cid, status="launching_new")
                try:
                    launch = bridge.start_agent(project, agent, command=command)
                except (BridgeError, OSError) as exc:
                    failure = {"exit_code": None, "message": sanitize_startup_message(str(exc)),
                               "probable_reason": "Herdr recusou ou não conseguiu criar o terminal.",
                               "reason": "launch_failed", "terminal": None, "terminal_name": None}
                    _record_attempt(store, cid, failure)
                    return {"action": "unavailable", "recovery_state": "launch_failed",
                            "conversation_id": cid, "failure": failure,
                            "message": failure["message"], "retry_safe": True}
                address = _launched_address(bridge, launch)
                verified = _confirm_launched_agent(bridge, address, launch["name"], agent)
                if verified["state"] == "confirmed":
                    store.update(cid, status="active", terminal=address,
                                 terminal_name=launch["name"], failure=None)
                    return {"action": "created", "session": address, "name": launch["name"],
                            "conversation_id": cid, "recovery_state": "retry_succeeded"}
                failure = _startup_failure(bridge, verified.get("record"), address,
                                           verified.get("reason", "identity_not_observed"))
                _record_attempt(store, cid, failure)
                return {"action": "unavailable", "session": address, "name": launch["name"],
                        "conversation_id": cid, "recovery_state": "agent_exited_on_start",
                        "failure": failure, "message": "Retry não confirmou o agente.", "retry_safe": True}
            if saved.get("status") == "unavailable":
                failed_terminal = next((row for row in rows
                                        if row.get("address") == saved.get("terminal")
                                        or row.get("name") == saved.get("terminal_name")), None)
                can_retry = (agent == "claude" and saved.get("launch_mode") == "new"
                             and (failed_terminal is None or failed_terminal.get("state") == "finished"))
                return {"action": "unavailable", "recovery_state": "previous_launch_failed",
                        "conversation_id": saved["session_id"],
                        "message": "A última tentativa falhou. Use a opção de retry para repetir com segurança.",
                        "failure": saved.get("failure"), "retry_safe": can_retry}
            if not root.is_dir():
                raise BridgeError("Pasta do projeto indisponível.")
            if saved.get("worktree", saved.get("cwd")) != str(root.resolve()):
                return {"action": "unavailable", "recovery_state": "worktree_mismatch",
                        "conversation_id": saved["session_id"],
                        "message": "A conversa foi registrada em outro worktree; a retomada automática foi bloqueada."}
            conversation_id = saved["session_id"]
            audit.write("conversation_recovery", decision="recover", project=project,
                        agent=agent, conversation_id=conversation_id,
                        terminal=saved.get("terminal"), cwd=str(root), profile=profile_name)
            store.update(conversation_id, status="recovering", launch_mode="resume")
            if configured == [agent]:
                command = recovery_command(agent, conversation_id, profile,
                                           windows=os.name == "nt")
            elif (profile and configured ==
                  ["env", f"{PROFILE_ENV[agent]}={profile}", agent]):
                command = recovery_command(agent, conversation_id, profile,
                                           windows=False)
            else:
                command = _append_cli_args(
                    agent, configured,
                    ["--resume", conversation_id] if agent == "claude"
                    else ["resume", conversation_id])
            try:
                launch = bridge.start_agent(project, agent, command=command)
            except (BridgeError, OSError) as exc:
                failure = {"exit_code": None, "message": sanitize_startup_message(str(exc)),
                           "probable_reason": "Herdr recusou ou não conseguiu criar o terminal de recuperação.",
                           "reason": "launch_failed", "terminal": saved.get("terminal"),
                           "terminal_name": saved.get("terminal_name")}
                store.update(conversation_id, status="unavailable", failure=failure,
                             last_error=type(exc).__name__)
                return {"action": "unavailable", "recovery_state": "launch_failed",
                        "conversation_id": conversation_id, "message": failure["message"],
                        "failure": failure, "retry_safe": False}
            address = _launched_address(bridge, launch)
            verified = _confirm_launched_agent(bridge, address, launch["name"], agent)
            state = "active" if verified["state"] == "confirmed" else (
                "unavailable" if verified["state"] == "exited" else "recovering_process")
            store.update(conversation_id, status=state,
                         terminal=address, terminal_name=launch["name"])
            if verified["state"] != "confirmed":
                failure = _startup_failure(bridge, verified.get("record"), address,
                                           verified.get("reason", "identity_not_observed"))
                _record_attempt(store, conversation_id, failure)
                return {"action": "unavailable", "session": address,
                        "conversation_id": conversation_id,
                        "recovery_state": "resume_process_exited" if verified["state"] == "exited" else "resume_identity_pending",
                        "message": "O terminal foi solicitado, mas o agente não confirmou a retomada.",
                        "failure": failure}
            audit.write("conversation_recovered", project=project, agent=agent,
                        conversation_id=conversation_id, terminal=address,
                        profile=profile_name, cwd=str(root))
            return {"action": "recovered", "session": address,
                    "conversation_id": conversation_id, "name": launch["name"],
                    "recovery_state": "resumed_exact_id"}

        finished = [row for row in rows if row["state"] == "finished"]
        legacy = [row for row in store.records(project, agent) if not row.get("session_id")]
        if not new_conversation and (finished or legacy):
            return {"action": "unavailable", "recovery_state": "legacy_id_unknown",
                    "message": "Há conversa anterior sem ID nativo registrado. Use Nova conversa para iniciar outra."}
        if not root.is_dir():
            raise BridgeError("Pasta do projeto indisponível.")

        # Explicitly new conversations may coexist with known, confirmed live agents.
        registered_live = {row["address"] for row in live}
        ambiguous = [rec for rec in bridge._ls()
                     if _state(rec) in ("live", "unknown")
                     and _path_is_allowed(rec.get("cwd"), root)
                     and (rec.get("address") not in registered_live
                          or _agent(rec) != agent)]
        if ambiguous:
            audit.write("conversation_unavailable", project=project, agent=agent,
                        reason="ambiguous_terminal", count=len(ambiguous))
            return {"action": "unavailable", "recovery_state": "ambiguous_terminal",
                    "message": "Há terminal não classificado neste worktree; lançamento bloqueado para evitar duplicação."}

        codex_home = profile or os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
        before_ids = set(codex_session_files(codex_home)) if agent == "codex" else set()
        token = store.pending(project, agent, root, profile,
                              status="launching_new" if new_conversation else "launching",
                              baseline_ids=sorted(before_ids))
        store.update_token(token, launch_mode="new")
        if agent == "claude":
            use_windows = os.name == "nt" and Path(configured[0]).name.casefold() != "env"
            conversation_id, explicit_command = new_claude_session(
                profile, windows=use_windows)
            store.update_token(token, session_id=conversation_id)
            native_args = ["--session-id", conversation_id]
        else:
            conversation_id = None
            native_args = []
        if agent == "claude" and configured == [agent]:
            command = explicit_command
        elif agent == "claude" and profile and configured == [
                "env", f"{PROFILE_ENV[agent]}={profile}", agent]:
            command = explicit_command
        else:
            command = _profiled_command(agent, configured, native_args, profile)
        audit.write("conversation_create", project=project, agent=agent,
                    conversation_id=conversation_id, cwd=str(root),
                    profile=profile_name, explicit_new=new_conversation)
        try:
            launch = bridge.start_agent(project, agent, command=command)
        except (BridgeError, OSError) as exc:
            failure = {"exit_code": None, "message": sanitize_startup_message(str(exc)),
                       "probable_reason": "Herdr recusou ou não conseguiu criar o terminal.",
                       "reason": "launch_failed", "terminal": None, "terminal_name": None}
            store.update_token(token, status="unavailable", failure=failure,
                               last_error=type(exc).__name__)
            audit.write("conversation_unavailable", project=project, agent=agent,
                        conversation_id=conversation_id, reason="launch_failed",
                        error_type=type(exc).__name__)
            return {"action": "unavailable", "recovery_state": "launch_failed",
                    "conversation_id": conversation_id, "message": failure["message"],
                    "failure": failure, "retry_safe": agent == "claude" and bool(conversation_id)}
        address = _launched_address(bridge, launch)
        store.update_token(token, terminal=address, terminal_name=launch["name"],
                           launch_mode="new")
        verified = _confirm_launched_agent(bridge, address, launch["name"], agent)
        if agent == "codex":
            store.update_token(token, status="identifying_id" if verified["state"] == "confirmed" else
                               "launch_pending" if verified["state"] == "pending" else "unavailable")
            deadline = time.monotonic() + max(0.0, codex_wait_seconds)
            candidates = []
            while time.monotonic() < deadline:
                candidates = new_codex_sessions(codex_home, before_ids, root)
                if candidates:
                    break
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
            if len(candidates) == 1:
                conversation_id = candidates[0]
                store.update_token(token, session_id=conversation_id,
                                   status="active" if verified["state"] == "confirmed" else
                                   "launch_pending" if verified["state"] == "pending" else "unavailable")
            else:
                store.update_token(token, status="unavailable_id",
                                   id_candidates=len(candidates))
        else:
            store.update_token(token, status="active" if verified["state"] == "confirmed" else
                               "launch_pending" if verified["state"] == "pending" else "unavailable")
        audit.write("conversation_created", project=project, agent=agent,
                    conversation_id=conversation_id, terminal=address,
                    terminal_name=launch["name"], cwd=str(root), profile=profile_name)
        if verified["state"] == "exited":
            failure = _startup_failure(bridge, verified.get("record"), address,
                                       verified.get("reason", "agent_exited_on_start"))
            _record_attempt(store, conversation_id, failure)
            return {"action": "unavailable", "session": address, "name": launch["name"],
                    "conversation_id": conversation_id, "recovery_state": "agent_exited_on_start",
                    "message": "O CLI terminou antes de confirmar uma conversa ativa.",
                    "failure": failure,
                    "retry_safe": (agent == "claude" and bool(conversation_id)
                                   and _state(verified.get("record") or {}) == "finished")}
        if verified["state"] == "pending":
            return {"action": "unavailable", "session": address, "name": launch["name"],
                    "conversation_id": conversation_id, "recovery_state": "identity_pending",
                    "message": "O terminal foi criado; a identidade ainda não foi confirmada pelo Herdr."}
        if agent == "codex" and conversation_id is None:
            return {"action": "created", "session": address, "name": launch["name"],
                    "conversation_id": None, "recovery_state": "unavailable_id",
                    "message": "Terminal iniciado, mas não foi possível identificar um único ID Codex para este worktree."}
        return {"action": "created", "session": address, "name": launch["name"],
                "conversation_id": conversation_id, "recovery_state": "registered"}


def open_agent(bridge: Bridge, project: str, agent: str, *,
               new_conversation: bool = False, retry_failed: bool = False) -> dict:
    outcome = manage_conversation(bridge, project, agent,
                                  new_conversation=new_conversation,
                                  retry_failed=retry_failed)
    # New and resumed terminals receive placement labels at launch.
    # Reconnecting an existing confirmed agent also adopts legacy terminals.
    if outcome.get("action") == "reconnected" and outcome.get("session"):
        bridge._ensure_herdr_app(outcome["session"])
    return outcome


def lifecycle_diagnostics(bridge: Bridge, limit: int = 40) -> dict:
    """Return recent local audit entries and current authorized terminal snapshots."""
    audit = LifecycleAudit(bridge.path)
    current = []
    for row in bridge.list_sessions():
        try:
            rec = bridge._get(row["address"])
            profile = profile_label(row["agent"],
                                    bridge.projects[row["project"]]["commands"].get(
                                        row["agent"], bridge.commands[row["agent"]]))
            current.append(safe_snapshot(rec, profile=profile))
        except BridgeError:
            current.append(safe_snapshot(None, address=row["address"]))
    return {"log_path": str(audit.path), "events": audit.read(limit),
            "current_authorized_terminals": current,
            "conversations": ConversationStore(bridge.path).records(),
            "pipe_validation": [
                "No painel, selecione Diagnóstico local para testar hc --version e hc ls.",
                "Em cada projeto, escolha Continuar conversa para reusar/recuperar.",
                "Use Nova conversa apenas para criar outra conversa explicitamente.",
                "Confira os estados registrados aqui e o lifecycle.jsonl ao lado do config.json.",
            ]}


def attach_local(bridge: Bridge, session: str, *, observe: bool = False) -> int:
    """Attach to an authorized terminal and audit safe snapshots on both sides."""
    audit = LifecycleAudit(bridge.path)
    try:
        permit, before = bridge._authorize(session)
    except (BridgeError, OSError) as exc:
        audit.write("attach_before", decision="attach_blocked", terminal=session,
                    state="unavailable", error_type=type(exc).__name__)
        raise
    profile = profile_label(permit["agent"],
                            bridge.projects[permit["project"]]["commands"].get(
                                permit["agent"], bridge.commands[permit["agent"]]))
    before_snapshot = safe_snapshot(before, profile=profile)
    audit.write("attach_before", decision="attach", **before_snapshot)
    args = [bridge.hc, "attach"]
    if observe:
        args.append("--observe")
    result_code = -1
    error_type = None
    try:
        import subprocess
        result = subprocess.run([*args, permit["address"]], shell=False, check=False)
        result_code = result.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        error_type = type(exc).__name__
    try:
        after = bridge._get(permit["address"])
        after_snapshot = safe_snapshot(after, profile=profile)
    except BridgeError:
        after_snapshot = safe_snapshot(None, address=permit["address"], profile=profile)
    audit.write("attach_after", decision="attach_returned", **after_snapshot,
                return_code=result_code, error_type=error_type)
    return result_code


def close_local(bridge: Bridge, session: str, expected_name: str | None) -> dict:
    """Human-confirmed local operation only; never exported as an MCP tool."""
    permit, current = bridge._authorize(session)
    if current.get("name") != expected_name:
        raise BridgeError("A sessão mudou. Atualize antes de encerrar.")
    if _state(current) != "live":
        raise BridgeError("A sessão não está ativa; atualize o painel.")
    bridge._call("kill", "--json", permit["address"], timeout=30)
    return {"session": permit["address"], "requested": True}


def close_failed_startup_local(bridge: Bridge, session: str,
                               expected_name: str | None) -> dict:
    """Close only a failed Claude terminal that has verifiably returned to a shell."""
    permit, current = bridge._authorize(session)
    if (permit["agent"] != "claude" or current.get("name") != expected_name
            or _state(current) != "live" or not _foreground_is_shell(current)):
        raise BridgeError("O terminal mudou ou o shell não foi confirmado; retry cancelado.")
    bridge._call("kill", "--json", permit["address"], timeout=30)
    return {"session": permit["address"], "requested": True}


def remove_finished_local(bridge: Bridge, session: str, expected_name: str | None) -> None:
    permit, current = bridge._authorize(session)
    if current.get("name") != expected_name or _state(current) != "finished":
        raise BridgeError("A sessão mudou ou não está finalizada.")
    bridge._call("rm", "--json", permit["address"], timeout=30)
