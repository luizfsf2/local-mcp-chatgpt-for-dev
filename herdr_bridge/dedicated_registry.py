"""Operator-owned dedicated-agent registry for the restricted v0.5 pilot.

Not exposed as an MCP tool. Loading/looking up a record does not launch a
runtime, authorize inference, or grant OS-level access. No legacy fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType
from typing import Mapping

SDK_VERSION = "0.175.0"
MAX_REGISTRY_BYTES = 65536
AGENT_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}\Z")
OPERATIONS = frozenset({"task", "git_pull", "run_tests"})


class RegistryError(ValueError):
    """Only fixed diagnostic codes; no paths, config content or credentials."""


def require(ok, code):
    if not ok:
        raise RegistryError(code)


def exact_fields(obj, fields):
    require(isinstance(obj, dict) and set(obj) == set(fields), "REGISTRY_FIELDS")


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "REGISTRY_DUPLICATE_KEY")
        obj[key] = value
    return obj


def canonical_directory(value):
    require(isinstance(value, str) and bool(value) and "\0" not in value,
            "REGISTRY_PATH_INVALID")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "REGISTRY_PATH_INVALID")
    # Do not authorize UNC/device paths or paths using alternate data streams.
    if os.name == "nt":
        require(not value.startswith(("\\\\", "//")) and
                ":" not in str(path)[len(path.drive):], "REGISTRY_PATH_INVALID")
    try:
        for part in (path, *path.parents):
            info = part.lstat()
            require(not stat.S_ISLNK(info.st_mode) and
                    not (getattr(info, "st_file_attributes", 0) & 0x400),
                    "REGISTRY_PATH_REDIRECTED")
        actual = path.resolve(strict=True)
        require(actual.is_dir() and os.path.normcase(str(actual)) ==
                os.path.normcase(str(path)), "REGISTRY_PATH_INVALID")
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, RegistryError):
            raise
        raise RegistryError("REGISTRY_PATH_UNAVAILABLE") from None
    return actual


def overlaps(a, b):
    return a == b or a in b.parents or b in a.parents


def validate_git_marker(worktree):
    """Both ordinary and linked Git checkouts are allowed, not redirects.

    Actual repository and branch identity must still be checked by Git.
    """
    marker = worktree / ".git"
    try:
        info = marker.lstat()
    except OSError:
        raise RegistryError("REGISTRY_GIT_CHECKOUT_REQUIRED") from None
    require((stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            and not (getattr(info, "st_file_attributes", 0) & 0x400),
            "REGISTRY_GIT_CHECKOUT_REQUIRED")


def valid_branch(value):
    return (isinstance(value, str) and BRANCH.fullmatch(value) is not None
            and ".." not in value and "//" not in value
            and not value.endswith(("/", "."))
            and all(not part.startswith(".") and not part.endswith(".lock")
                    for part in value.split("/"))
            and value not in {"HEAD", "main", "master", "dev"})


@dataclass(frozen=True)
class DedicatedAgent:
    agent_id: str
    worktree: Path
    branch: str
    profile: Path
    artifacts: Path
    operations: frozenset[str]
    enabled: bool

    def permits(self, operation):
        return self.enabled and operation in self.operations


@dataclass(frozen=True)
class Registry:
    pilot_enabled: bool
    agents: Mapping[str, DedicatedAgent]

    def resolve(self, agent_id, operation):
        require(self.pilot_enabled, "PILOT_DISABLED")
        require(isinstance(agent_id, str) and agent_id in self.agents,
                "AGENT_UNKNOWN")
        agent = self.agents[agent_id]
        require(isinstance(operation, str) and agent.permits(operation),
                "OPERATION_NOT_ALLOWED")
        # Revalidate paths at use. Adapter still must validate branch,
        # repository identity, profile policies and process containment.
        for path in (agent.worktree, agent.profile, agent.artifacts):
            require(canonical_directory(str(path)) == path, "REGISTRY_PATH_CHANGED")
        validate_git_marker(agent.worktree)
        return agent


def parse_registry(data):
    exact_fields(data, {"schema_version", "pilot_enabled", "agents"})
    require(type(data["schema_version"]) is int and data["schema_version"] == 1,
            "REGISTRY_VERSION")
    require(type(data["pilot_enabled"]) is bool, "REGISTRY_ENABLED_INVALID")
    require(isinstance(data["agents"], list) and len(data["agents"]) <= 32,
            "REGISTRY_AGENTS_INVALID")
    agents = {}
    exclusive_roots = []
    profiles = set()
    branches = set()
    for item in data["agents"]:
        exact_fields(item, {"id", "runtime", "sdk_version", "enabled", "worktree",
                            "branch", "profile", "artifacts", "operations"})
        identifier = item["id"]
        require(isinstance(identifier, str) and AGENT_ID.fullmatch(identifier) and
                identifier not in agents, "REGISTRY_AGENT_ID")
        require(item["runtime"] == "codex" and item["sdk_version"] == SDK_VERSION,
                "REGISTRY_RUNTIME_UNSUPPORTED")
        require(type(item["enabled"]) is bool, "REGISTRY_ENABLED_INVALID")
        require(valid_branch(item["branch"]) and item["branch"] not in branches,
                "REGISTRY_BRANCH_INVALID_OR_SHARED")
        paths = tuple(canonical_directory(item[key])
                      for key in ("worktree", "profile", "artifacts"))
        worktree, profile, artifacts = paths
        for path in (worktree, artifacts):
            require(path != Path(path.anchor) and
                    not any(overlaps(path, previous)
                            for previous in [*exclusive_roots, *profiles, profile]),
                    "REGISTRY_PATH_OVERLAP")
            exclusive_roots.append(path)
        # Exact profile reuse is permitted; nesting or overlap with an
        # exclusive root is not. Same directory is one selected account slot.
        require(profile != Path(profile.anchor) and
                not any(overlaps(profile, previous) for previous in exclusive_roots) and
                not any(profile != previous and overlaps(profile, previous)
                        for previous in profiles), "REGISTRY_PATH_OVERLAP")
        profiles.add(profile)
        validate_git_marker(worktree)
        operations = item["operations"]
        require(isinstance(operations, list) and
                all(isinstance(x, str) and x in OPERATIONS for x in operations) and
                len(set(operations)) == len(operations),
                "REGISTRY_OPERATIONS_INVALID")
        branches.add(item["branch"])
        agents[identifier] = DedicatedAgent(identifier, worktree, item["branch"],
                                             profile, artifacts, frozenset(operations),
                                             item["enabled"])
    return Registry(data["pilot_enabled"], MappingProxyType(agents))


def load_registry(path):
    """Read a bounded local JSON file. Missing/malformed is fail-closed."""
    try:
        path = Path(path)
        with path.open("rb") as handle:
            raw = handle.read(MAX_REGISTRY_BYTES + 1)
        require(len(raw) <= MAX_REGISTRY_BYTES, "REGISTRY_TOO_LARGE")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        return parse_registry(data)
    except RegistryError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        raise RegistryError("REGISTRY_UNAVAILABLE") from None
