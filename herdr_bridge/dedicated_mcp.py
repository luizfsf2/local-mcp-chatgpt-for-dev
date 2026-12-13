"""Restricted remote task service. No terminal, shell, file or profile selection.

Local pilot opt-in is separate from remote authorization. This is an
experimental service for the trusted non-sensitive pilot repository only.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import wraps
import hashlib
import os
import re
import stat
from threading import Lock

from .dedicated_adapter import MAX_PROMPT, native_id
from .dedicated_pilot import perform, run_directory, safe_code
from .dedicated_projects import remote_registry, remote_project
from .dedicated_registry import require
from .dedicated_session import SessionStore
from .dedicated_policy import strict_path

TASK_PREFIX = (
    "Tarefa remota autorizada exclusivamente para o projeto de trabalho cadastrado. "
    "Analise em modo somente leitura. Não altere arquivos, configuração, Git ou "
    "credenciais; não acesse outros diretórios, contas, rede ou ferramentas externas. "
    "Não solicite ampliação de permissões. Se não puder concluir dentro dessas "
    "restrições, explique a limitação. Responda em texto.\n\nTarefa:\n"
)
MAX_INSTRUCTION = MAX_PROMPT - len(TASK_PREFIX)
MAX_ARTIFACT_BYTES = 512000
MAX_CHUNK = 16000
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="herdr-pilot")
_active = {}
_lock = Lock()


def public_code(exc):
    code = safe_code(exc)
    return code if re.fullmatch(r"[A-Za-z0-9_:.-]{1,128}", code) else "UNEXPECTED_ERROR"


def public_tool(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return {"ok": False, "code": public_code(exc)}
    return call


def agent_view(agent):
    state = SessionStore(agent).status()
    return {"agent_id": agent.agent_id, "runtime": "codex",
            "branch": agent.branch, "operations": ["task", "read_artifact"],
            **state, "available": state["phase"] == "idle",
            "experimental": True}


def list_agents():
    return {"ok": True, "agents": [agent_view(agent)
                                    for agent in remote_registry().values()]}


def get_agent(agent_id):
    return {"ok": True, **agent_view(remote_project(agent_id))}


def task_view(agent, task_id):
    task = SessionStore(agent).remote_task(task_id)
    if task["phase"] in {"accepted", "running"}:
        with _lock:
            future = _active.get((agent.agent_id, task_id))
            if future is None or future.done():
                # Completion can commit between the initial SQLite read and
                # inspection of the process-local future. Re-read rather
                # than misclassify a completed task as uncertain.
                task = SessionStore(agent).remote_task(task_id)
                if task["phase"] in {"accepted", "running"}:
                    task["phase"] = "unconfirmed"
    return {"ok": True, "agent_id": agent.agent_id, **task}


def _execute(agent, task_id, instruction):
    store = SessionStore(agent)
    try:
        require(remote_project(agent.agent_id) == agent, "REMOTE_AGENT_NOT_AUTHORIZED")
    except Exception as exc:
        store.finish_remote(task_id, phase="failed", code=public_code(exc),
                            stage="preflight", blocked=False)
        return
    try:
        store.start_remote(task_id)
        result = perform(agent, "run", TASK_PREFIX + instruction,
                         allow_inference=True, remote_task_id=task_id)
        store.finish_remote(task_id,
                            phase="completed" if result["status"] == "PASS" else "failed",
                            code=result["code"], stage=result["stage"],
                            blocked=result["session_blocked"])
    except Exception as exc:
        # Uncertain execution is never retried or automatically unlocked.
        store.finish_remote(task_id, phase="unknown", code=public_code(exc),
                            stage=None, blocked=True)


def submit_task(agent_id, request_id, instruction):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    require(not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS")),
            "PILOT_LIVE_CI_FORBIDDEN")
    agent = remote_project(agent_id)
    native_id(request_id)
    require(isinstance(instruction, str) and bool(instruction.strip())
            and len(instruction) <= MAX_INSTRUCTION and "\0" not in instruction,
            "PROMPT_INVALID")
    digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    store = SessionStore(agent)
    key = (agent_id, request_id)
    with _lock:
        accepted = store.reserve_remote(request_id, digest)
        if accepted:
            try:
                future = _executor.submit(_execute, agent, request_id, instruction)
            except Exception:
                store.finish_remote(request_id, phase="failed", code="TASK_SCHEDULE_FAILED",
                                    stage="preflight", blocked=False)
            else:
                _active[key] = future
        # Prune completed futures; history remains in the durable ledger.
        for old_key, future in list(_active.items()):
            if future.done():
                _active.pop(old_key, None)
    return {**task_view(agent, request_id), "new_task": accepted}


def get_task(agent_id, task_id):
    return task_view(remote_project(agent_id), task_id)


def _response(agent, task_id):
    task = SessionStore(agent).remote_task(task_id)
    require(task["phase"] == "completed" and task["stage"] == "writer"
            and task["code"] == "PILOT_FINISHED" and task["session_blocked"] is False,
            "ARTIFACT_NOT_AVAILABLE")
    path = run_directory(agent, task_id) / "response.txt"
    strict_path(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400
            and 0 < info.st_size <= MAX_ARTIFACT_BYTES, "ARTIFACT_INVALID")
    with path.open("rb") as stream:
        data = stream.read(MAX_ARTIFACT_BYTES + 1)
    require(0 < len(data) <= MAX_ARTIFACT_BYTES, "ARTIFACT_INVALID")
    return data.decode("utf-8")


def list_artifacts(agent_id, task_id):
    agent = remote_project(agent_id)
    task = SessionStore(agent).remote_task(task_id)
    artifacts = []
    if task["phase"] == "completed":
        content = _response(agent, task_id)
        artifacts.append({"artifact_id": "response", "media_type": "text/plain",
                          "characters": len(content)})
    return {"ok": True, "task_id": task_id, "artifacts": artifacts}


def read_artifact(agent_id, task_id, artifact_id, offset=0, limit=MAX_CHUNK):
    agent = remote_project(agent_id)
    require(artifact_id == "response", "ARTIFACT_UNKNOWN")
    require(type(offset) is int and 0 <= offset <= MAX_ARTIFACT_BYTES
            and type(limit) is int and 1 <= limit <= MAX_CHUNK, "ARTIFACT_RANGE_INVALID")
    content = _response(agent, task_id)
    require(offset <= len(content), "ARTIFACT_RANGE_INVALID")
    end = min(offset + limit, len(content))
    # Avoid the MCP protocol envelope name "content" inside a tool result;
    # some remote adapters interpret it as protocol content blocks.
    return {"ok": True, "task_id": task_id, "artifact_id": artifact_id,
            "response_text": content[offset:end], "next_offset": end,
            "eof": end == len(content)}
