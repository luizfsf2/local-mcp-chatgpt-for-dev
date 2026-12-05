"""Privacy-conscious local lifecycle diagnostics."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .core import _agent, _state, _status


def profile_label(agent: str | None, argv: list[str] | None) -> str:
    """Describe the selected profile without recording command arguments or secrets."""
    if not agent or not argv:
        return "unknown"
    variable = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}.get(agent)
    if not variable:
        return "unknown"
    joined = " ".join(argv)
    match = re.search(rf"\$env:{variable}\s*=\s*'((?:''|[^'])*)'", joined, re.I)
    if match:
        path = match.group(1).replace("''", "'")
        return f"{Path(path).name} ({path})"
    match = re.search(rf"(?:^|\s){variable}=([^\s]+)", joined)
    if match:
        path = match.group(1)
        return f"{Path(path).name} ({path})"
    return "default"


def safe_snapshot(record: dict | None, *, address: str | None = None,
                  profile: str = "unknown") -> dict:
    record = record or {}
    foreground = record.get("foreground")
    process = record.get("process")
    pid = None
    for candidate in (record.get("pid"), record.get("process_id"),
                      process.get("pid") if isinstance(process, dict) else None,
                      foreground.get("pid") if isinstance(foreground, dict) else None):
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            pid = candidate
            break
    return {
        "terminal": record.get("address") if isinstance(record.get("address"), str) else address,
        "name": record.get("name") if isinstance(record.get("name"), str) else None,
        "pid": pid,
        "agent": _agent(record),
        "status": _status(record),
        "state": _state(record),
        "foreground": foreground.get("name") if isinstance(foreground, dict) and isinstance(foreground.get("name"), str) else None,
        "cwd": record.get("cwd") if isinstance(record.get("cwd"), str) else None,
        "profile": profile,
    }


class LifecycleAudit:
    def __init__(self, config_path: Path):
        self.path = Path(config_path).resolve().with_name("lifecycle.jsonl")

    def write(self, event: str, **fields) -> None:
        entry = {"time": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            # Diagnostics must never prevent a user-authorized lifecycle action.
            pass

    def read(self, limit: int = 100) -> list[dict]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-limit:]
        except OSError:
            return []
        output = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                output.append(value)
        return output
