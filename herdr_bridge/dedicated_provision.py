"""Local administrative provisioner for the restricted Codex pilot.

No credentials copied, no login, no inference, no remote Git operation.
A partial Git operation is preserved for human inspection, never rolled back
by deleting worktrees, branches, profiles or existing files.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from .dedicated_adapter import REPOSITORY, ORIGINS, fixed_command, git_identity
from .dedicated_policy import child_env, strict_path
from .dedicated_profiles import selected_profile
from .dedicated_registry import (
    AGENT_ID, SDK_VERSION, RegistryError, canonical_directory, load_registry,
    parse_registry, require, unique_object, overlaps, MAX_REGISTRY_BYTES,
)
from .dedicated_pilot import REGISTRY, perform
from .dedicated_session import SessionStore


@dataclass(frozen=True)
class Plan:
    agent_id: str
    source: Path
    base_branch: str
    commit: str
    branch: str
    worktree: Path
    profile: Path
    artifacts: Path
    git: Path


def registry_data(path=REGISTRY):
    if not path.exists() and not path.is_symlink():
        return {"schema_version": 1, "pilot_enabled": False, "agents": []}
    strict_path(path)
    require(path.is_file() and path.stat().st_size <= MAX_REGISTRY_BYTES,
            "REGISTRY_UNAVAILABLE")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle, object_pairs_hook=unique_object)
    parse_registry(data)
    return data


@contextmanager
def registry_lock(path):
    canonical_directory(str(path.parent))
    lock = path.with_name(path.name + ".provision.lock")
    try:
        handle = lock.open("x", encoding="ascii")
    except FileExistsError:
        raise RegistryError("PROVISION_LOCK_PRESENT") from None
    try:
        with handle:
            handle.write(str(os.getpid()))
        yield
    finally:
        lock.unlink()


def save_registry(path, data):
    parse_registry(data)
    raw = (json.dumps(data, ensure_ascii=True, indent=2) + "\n").encode("ascii")
    require(len(raw) <= MAX_REGISTRY_BYTES, "REGISTRY_TOO_LARGE")
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".dedicated-registry-",
                                suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def git_read(git, source, profile, *args):
    return fixed_command(git, ["--no-optional-locks", *args], source,
                         child_env(os.environ, profile))


def require_windows():
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")


def make_plan(source, base_branch, identifier, profile, *, repository=REPOSITORY):
    require_windows()
    require(isinstance(identifier, str) and AGENT_ID.fullmatch(identifier),
            "REGISTRY_AGENT_ID")
    source = canonical_directory(str(source))
    profile = selected_profile(profile)
    repository = canonical_directory(str(repository))
    git_path = shutil.which("git.exe")
    require(bool(git_path), "GIT_BINARY_NOT_FOUND")
    git = strict_path(git_path)
    require(git.is_file(), "GIT_BINARY_NOT_FOUND")
    require(canonical_directory(git_read(git, source, profile, "rev-parse",
                                        "--show-toplevel")) == source,
            "GIT_WORKTREE_MISMATCH")
    common = canonical_directory(git_read(git, source, profile, "rev-parse",
                                          "--path-format=absolute", "--git-common-dir"))
    expected = canonical_directory(git_read(git, repository, profile, "rev-parse",
                                            "--path-format=absolute", "--git-common-dir"))
    require(common == expected, "GIT_REPOSITORY_MISMATCH")
    require(git_read(git, source, profile, "config", "--local", "--get",
                     "remote.origin.url") in ORIGINS, "GIT_ORIGIN_NOT_AUTHORIZED")
    # Use the selected source worktree's current local commit. Never fetch,
    # switch branches or include uncommitted changes.
    actual_branch = git_read(git, source, profile, "symbolic-ref", "--short", "HEAD")
    require(actual_branch == base_branch, "GIT_BRANCH_MISMATCH")
    commit = git_read(git, source, profile, "rev-parse", "--verify", "HEAD^{commit}")
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit),
            "GIT_COMMIT_INVALID")
    require(bool(os.environ.get("LOCALAPPDATA")), "PILOT_PROFILE_ROOT_UNKNOWN")
    # Sibling of the checkout containing the pilot code, not inside any
    # source worktree. Only derived paths, no arbitrary destinations.
    worktree = repository.parent / "agents" / identifier
    local = canonical_directory(os.environ["LOCALAPPDATA"])
    artifacts = (local / "HerdrAgentBridge" /
                 "artifacts" / identifier)
    return Plan(identifier, source, base_branch, commit, "agents/" + identifier,
                worktree, profile, artifacts, git)


def record(plan):
    return {"id": plan.agent_id, "runtime": "codex", "sdk_version": SDK_VERSION,
            "enabled": False, "branch": plan.branch, "worktree": str(plan.worktree),
            "profile": str(plan.profile), "artifacts": str(plan.artifacts),
            "operations": ["task"]}


def absent(path):
    require(not path.exists() and not path.is_symlink(),
            "PROVISION_DESTINATION_EXISTS")


def ensure_parent(path):
    # Create missing ancestors one at a time, checking every existing root
    # before descending. No permission changes or replacement.
    if not path.exists():
        require(not path.is_symlink(), "REGISTRY_PATH_REDIRECTED")
        ensure_parent(path.parent)
        path.mkdir()
    return canonical_directory(str(path))


def provision(plan, *, path=REGISTRY, repository=REPOSITORY):
    require_windows()
    with registry_lock(path):
        data = registry_data(path)
        current = make_plan(plan.source, plan.base_branch, plan.agent_id,
                            plan.profile, repository=repository)
        require(current == plan, "PROVISION_PLAN_CHANGED")
        existing = next((row for row in data["agents"] if row["id"] == plan.agent_id), None)
        if existing is not None:
            require(all(existing[key] == value for key, value in record(plan).items()
                        if key != "enabled"), "PROVISION_AGENT_CONFLICT")
            agent = parse_registry(data).agents[plan.agent_id]
            git_identity(agent, plan.git, child_env(os.environ, plan.profile), repository)
            return agent
        require(len(data["agents"]) < 32, "REGISTRY_AGENTS_INVALID")
        for row in data["agents"]:
            require(row["branch"] != plan.branch, "REGISTRY_BRANCH_INVALID_OR_SHARED")
            for new in (plan.worktree, plan.artifacts):
                require(not any(overlaps(new, Path(row[key]))
                                for key in ("worktree", "profile", "artifacts")),
                        "REGISTRY_PATH_OVERLAP")
            require(not any(overlaps(plan.profile, Path(row[key]))
                            for key in ("worktree", "artifacts")),
                    "REGISTRY_PATH_OVERLAP")
            old = Path(row["profile"])
            require(old == plan.profile or not overlaps(old, plan.profile),
                    "REGISTRY_PATH_OVERLAP")
        require(not overlaps(plan.worktree, repository) and not overlaps(plan.artifacts, repository)
                and not overlaps(plan.worktree, plan.artifacts)
                and not overlaps(plan.profile, plan.worktree)
                and not overlaps(plan.profile, plan.artifacts)
                and not overlaps(plan.worktree, plan.source)
                and not overlaps(plan.artifacts, plan.source),
                "REGISTRY_PATH_OVERLAP")
        absent(plan.worktree)
        absent(plan.artifacts)
        # Also reject existing branches before creating any directories.
        refs = git_read(plan.git, plan.source, plan.profile, "for-each-ref",
                        "--format=%(refname)", "refs/heads/" + plan.branch)
        require(not refs, "PROVISION_BRANCH_EXISTS")
        ensure_parent(plan.worktree.parent)
        ensure_parent(plan.artifacts.parent)
        # Branch creation without -B is fail-closed when the ref exists.
        # Disable hooks and configured fsmonitor for this command only.
        fixed_command(plan.git, ["-c", "core.hooksPath=" + os.devnull,
                      "-c", "core.fsmonitor=false", "worktree", "add",
                      "-b", plan.branch, str(plan.worktree), plan.commit],
                      plan.source, child_env(os.environ, plan.profile))
        plan.artifacts.mkdir()
        data["agents"].append(record(plan))
        agent = parse_registry(data).agents[plan.agent_id]
        git_identity(agent, plan.git, child_env(os.environ, plan.profile), repository)
        save_registry(path, data)
        return agent


def validate_and_enable(agent_id, *, path=REGISTRY, check=perform):
    """Explicit local opt-in, only after supervised no-turn preflight.

    The disabled registry entry is readable by check mode only, never run.
    """
    require_windows()
    with registry_lock(path):
        data = registry_data(path)
        registry = parse_registry(data)
        require(agent_id in registry.agents, "AGENT_UNKNOWN")
        agent = registry.agents[agent_id]
        require(not agent.enabled, "PROVISION_ALREADY_ENABLED")
        result = check(replace(agent, enabled=True), "check")
        require(result.get("status") == "PASS" and result.get("session_blocked") is False,
                "PROVISION_PREFLIGHT_FAILED:" + str(result.get("code", "UNKNOWN")))
        for row in data["agents"]:
            if row["id"] == agent_id:
                row["enabled"] = True
        data["pilot_enabled"] = True
        save_registry(path, data)
        return result
