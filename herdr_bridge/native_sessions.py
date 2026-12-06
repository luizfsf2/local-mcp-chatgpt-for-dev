"""Extract native session identifiers without retaining transcript content."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from .profiles import PROFILE_ENV, profile_command

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$")


def _is_uuid(value) -> bool:
    return isinstance(value, str) and bool(_UUID.fullmatch(value))


def extract_codex_session_id(path: Path) -> str | None:
    """Read only the Codex session_meta record; do not return transcript data."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") == "session_meta":
                    payload = row.get("payload")
                    value = payload.get("id") if isinstance(payload, dict) else None
                    return value if _is_uuid(value) else None
    except OSError:
        return None
    return None


def codex_session_files(codex_home: str | Path) -> dict[str, Path]:
    """Index rollout files by session ID, reading only their session_meta row."""
    root = Path(codex_home).expanduser() / "sessions"
    found = {}
    if not root.is_dir():
        return found
    for path in root.rglob("rollout-*.jsonl"):
        session_id = extract_codex_session_id(path)
        if session_id:
            found[session_id] = path
    return found


def new_codex_sessions(codex_home: str | Path, before: set[str],
                       cwd: str | Path) -> list[str]:
    """Return new Codex IDs whose session metadata matches this exact worktree."""
    root = Path(codex_home).expanduser() / "sessions"
    wanted_cwd = str(Path(cwd).resolve())
    found = []
    if not root.is_dir():
        return found
    for path in root.rglob("rollout-*.jsonl"):
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("type") != "session_meta":
                        continue
                    payload = row.get("payload")
                    if not isinstance(payload, dict):
                        break
                    session_id, session_cwd = payload.get("id"), payload.get("cwd")
                    if (_is_uuid(session_id) and session_id not in before
                            and isinstance(session_cwd, str)
                            and str(Path(session_cwd).resolve()) == wanted_cwd):
                        found.append(session_id)
                    break
        except OSError:
            continue
    return found


def extract_claude_session_id(path: Path) -> str | None:
    """Find a Claude transcript sessionId field while discarding all other data."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                value = row.get("sessionId")
                if _is_uuid(value):
                    return value
    except OSError:
        return None
    return None


def recovery_command(agent: str, session_id: str, profile: str | Path | None = None,
                     *, windows: bool | None = None) -> list[str]:
    """Return exact native recovery arguments; never use last/continue selectors."""
    if not _is_uuid(session_id):
        raise ValueError("session_id must be a UUID")
    if agent == "claude":
        args = ["--resume", session_id]
    elif agent == "codex":
        args = ["resume", session_id]
    else:
        raise ValueError("unsupported agent")
    return profile_command(agent, profile, windows=windows, cli_args=args)


def new_claude_session(profile: str | Path | None = None, *,
                       windows: bool | None = None) -> tuple[str, list[str]]:
    """Prepare an explicit UUID and launch argv for a new Claude conversation."""
    session_id = str(uuid.uuid4())
    return session_id, profile_command("claude", profile, windows=windows,
                                       cli_args=["--session-id", session_id])


def effective_profile(agent: str, argv: list[str]) -> str | None:
    """Resolve only the selected profile directory, never credential content."""
    variable = PROFILE_ENV[agent]
    joined = " ".join(argv)
    match = re.search(rf"\$env:{variable}\s*=\s*'((?:''|[^'])*)'", joined, re.I)
    if match:
        return str(Path(match.group(1).replace("''", "'")).expanduser().resolve())
    match = re.search(rf"(?:^|\s){variable}=([^\s]+)", joined)
    if match:
        return str(Path(match.group(1)).expanduser().resolve())
    inherited = os.environ.get(variable)
    if inherited:
        return str(Path(inherited).expanduser().resolve())
    return None


class ConversationStore:
    """Persist native IDs and non-secret launch metadata beside Bridge config."""

    def __init__(self, config_path: Path):
        self.path = Path(config_path).resolve().with_name("conversations.json")

    @staticmethod
    def _profile(profile: str | Path | None) -> str:
        return str(Path(profile).expanduser().resolve()) if profile else "default"

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "records": []}
        except (OSError, ValueError) as exc:
            raise ValueError("conversation registry is unreadable") from exc
        if not isinstance(data, dict):
            raise ValueError("conversation registry has invalid format")
        if "records" not in data:
            # Previous PoC keyed one record by project:agent. Preserve those
            # entries as explicitly untracked legacy rows; never invent IDs.
            legacy = []
            for key, value in data.items():
                if isinstance(value, dict):
                    session_id = value.get("session_id")
                    valid_id = session_id if _is_uuid(session_id) else None
                    legacy.append({**value, "legacy_key": key,
                                   "worktree": value.get("worktree", value.get("cwd")),
                                   "status": "registered" if valid_id else "legacy_untracked",
                                   "session_id": valid_id})
            data = {"schema_version": 1, "records": legacy}
        if not isinstance(data.get("records"), list):
            raise ValueError("conversation registry has invalid format")
        return data

    def records(self, project: str | None = None, agent: str | None = None) -> list[dict]:
        rows = self._read()["records"]
        return [dict(row) for row in rows if isinstance(row, dict)
                and (project is None or row.get("project") == project)
                and (agent is None or row.get("agent") == agent)]

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            Path(temp).replace(self.path)
        finally:
            Path(temp).unlink(missing_ok=True)

    def save(self, project: str, agent: str, session_id: str,
             cwd: str | Path, profile: str | Path | None = None, *,
             terminal: str | None = None, status: str = "registered") -> None:
        recovery_command(agent, session_id)
        data = self._read()
        rows = data["records"]
        if any(row.get("session_id") == session_id for row in rows if isinstance(row, dict)):
            raise ValueError("conversation ID is already registered")
        row = {
            "project": project, "agent": agent, "session_id": session_id,
            "worktree": str(Path(cwd).resolve()), "cwd": str(Path(cwd).resolve()),
            "profile": self._profile(profile), "terminal": terminal, "status": status,
            "created_at": time.time(),
        }
        rows.append(row)
        data["schema_version"] = 1
        self._write(data)

    def pending(self, project: str, agent: str, cwd: str | Path,
                profile: str | Path | None, *, status: str = "launching",
                baseline_ids: list[str] | None = None) -> str:
        data = self._read()
        token = str(uuid.uuid4())
        root = str(Path(cwd).resolve())
        data["records"].append({
            "launch_token": token, "project": project, "agent": agent,
            "session_id": None, "worktree": root, "cwd": root,
            "profile": self._profile(profile), "terminal": None,
            "status": status, "created_at": time.time(),
            "baseline_ids": baseline_ids or [],
        })
        data["schema_version"] = 1
        self._write(data)
        return token

    def update_token(self, token: str, **changes) -> dict:
        data = self._read()
        matches = [row for row in data["records"] if isinstance(row, dict)
                   and row.get("launch_token") == token]
        if len(matches) != 1:
            raise ValueError("launch record is unknown or ambiguous")
        matches[0].update(changes)
        self._write(data)
        return dict(matches[0])

    def update(self, session_id: str, **changes) -> dict:
        data = self._read()
        matches = [row for row in data["records"] if isinstance(row, dict)
                   and row.get("session_id") == session_id]
        if len(matches) != 1:
            raise ValueError("conversation ID is unknown or ambiguous")
        matches[0].update(changes)
        self._write(data)
        return dict(matches[0])

    def get(self, project: str, agent: str,
            profile: str | Path | None = None) -> dict | None:
        rows = self.records(project, agent)
        rows = [row for row in rows if row.get("session_id")]
        if not rows:
            return None
        if any(row.get("agent") != agent or not _is_uuid(row.get("session_id"))
               for row in rows):
            raise ValueError("stored native session metadata is invalid")
        profile_key = self._profile(profile)
        matching = [row for row in rows if row.get("profile", "default") == profile_key]
        if not matching:
            raise ValueError("saved conversation belongs to a different auth profile")
        return dict(max(matching, key=lambda value: value.get("created_at", 0)))
