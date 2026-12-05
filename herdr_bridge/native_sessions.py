"""Extract native session identifiers without retaining transcript content."""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from pathlib import Path

from .profiles import profile_command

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
            return {}
        except (OSError, ValueError) as exc:
            raise ValueError("conversation registry is unreadable") from exc
        if not isinstance(data, dict):
            raise ValueError("conversation registry has invalid format")
        return data

    def save(self, project: str, agent: str, session_id: str,
             cwd: str | Path, profile: str | Path | None = None) -> None:
        recovery_command(agent, session_id)
        rows = self._read()
        rows[f"{project}:{agent}"] = {
            "project": project, "agent": agent, "session_id": session_id,
            "cwd": str(Path(cwd).resolve()), "profile": self._profile(profile),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.path.parent, suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(rows, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            os.replace(temp, self.path)
        finally:
            Path(temp).unlink(missing_ok=True)

    def get(self, project: str, agent: str,
            profile: str | Path | None = None) -> dict | None:
        row = self._read().get(f"{project}:{agent}")
        if row is None:
            return None
        if row.get("agent") != agent or not _is_uuid(row.get("session_id")):
            raise ValueError("stored native session metadata is invalid")
        if row.get("profile") != self._profile(profile):
            raise ValueError("saved conversation belongs to a different auth profile")
        return dict(row)
