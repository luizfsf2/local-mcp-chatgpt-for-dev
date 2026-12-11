"""Local discovery of existing runtime profiles. Never reads authentication."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from .dedicated_registry import canonical_directory, RegistryError, require


@dataclass(frozen=True)
class AccountProfile:
    runtime: str
    path: Path
    name: str
    source: str


def account_root():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return None
    return Path(base) / "HerdrAgentBridge" / "account-profiles"


def discover_profiles(home=None, managed=None):
    """Only immediate directories under known roots, no recursive traversal.

    Directory presence is not authentication or authorization evidence.
    The operator selects a profile; never select the first candidate.
    """
    home = Path.home() if home is None else Path(home)
    managed = account_root() if managed is None else Path(managed)
    found = {}
    for runtime in ("codex", "claude"):
        locations = [(home, "." + runtime + "*", "existing")]
        if managed is not None:
            locations.append((managed / runtime, "*", "managed"))
        for root, pattern, source in locations:
            try:
                root = canonical_directory(str(root))
                candidates = sorted(root.glob(pattern), key=lambda p: p.name.casefold())
            except (RegistryError, OSError):
                continue
            for candidate in candidates:
                try:
                    path = canonical_directory(str(candidate))
                except RegistryError:
                    continue
                found[(runtime, path)] = AccountProfile(runtime, path, path.name, source)
    return tuple(sorted(found.values(), key=lambda p: (p.runtime, p.source, p.name.casefold())))


def selected_profile(path, runtime="codex"):
    actual = canonical_directory(str(path))
    require(any(p.runtime == runtime and p.path == actual for p in discover_profiles()),
            "PILOT_PROFILE_NOT_DISCOVERED")
    return actual
