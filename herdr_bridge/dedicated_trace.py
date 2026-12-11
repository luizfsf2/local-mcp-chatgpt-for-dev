"""Per-run local diagnostics. Never record raw exceptions, prompts or output."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

from .dedicated_policy import strict_path

_sink = ContextVar("pilot_trace", default=None)
MAX_LOG = 65536


@contextmanager
def trace_file(folder, role):
    if role not in {"parent", "worker"}:
        raise ValueError("TRACE_ROLE_INVALID")
    path = strict_path(folder) / (role + ".jsonl")
    with path.open("x", encoding="utf-8") as stream:
        token = _sink.set(stream)
        try:
            yield
        finally:
            _sink.reset(token)


def event(step, state, **fields):
    stream = _sink.get()
    if stream is None:
        return
    # Only caller-authored fixed labels and numeric/bool facts are allowed.
    # No arbitrary strings from external processes, configs or model output.
    entry = {"time": datetime.now(timezone.utc).isoformat(),
             "step": step, "state": state}
    for key, value in fields.items():
        if type(value) in (int, bool) or value is None:
            entry[key] = value
        elif key in {"code", "reason", "category"} and isinstance(value, str):
            if re.fullmatch(r"[A-Za-z0-9_:.-]{1,128}", value):
                entry[key] = value
    if stream.tell() < MAX_LOG:
        stream.write(json.dumps(entry, ensure_ascii=True) + "\n")
        stream.flush()


def exception_facts(exc):
    facts = {}
    for key in ("errno", "winerror", "returncode"):
        value = getattr(exc, key, None)
        if type(value) is int:
            facts[key] = value
    return facts


def duration(start):
    return round((time.monotonic() - start) * 1000)


def read_trace(folder):
    folder = strict_path(folder)
    output = []
    for role in ("parent", "worker"):
        path = folder / (role + ".jsonl")
        if not path.exists() and not path.is_symlink():
            continue
        path = strict_path(path)
        if not path.is_file() or path.stat().st_size > MAX_LOG + 1024:
            continue
        output.append("=== " + role + " ===")
        with path.open(encoding="utf-8") as handle:
            output.append(handle.read().strip())
    return "\n".join(output) or "Nenhum log disponível."
