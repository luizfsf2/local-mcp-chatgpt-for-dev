import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from herdr_bridge.dedicated_profiles import discover_profiles, selected_profile
from herdr_bridge.dedicated_adapter import check_profile_config, pilot_overrides, override_arguments
from herdr_bridge.dedicated_policy import FLAGS, POLICIES
from herdr_bridge.dedicated_registry import RegistryError, parse_registry, SDK_VERSION


class ProfilesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.managed = self.root / "managed"
        (self.managed / "codex").mkdir(parents=True)
        self.profile = self.home / ".codex"
        self.profile.mkdir()
        (self.home / ".claude-work").mkdir()
        (self.home / ".codex-not-directory").write_text("not a profile")
        (self.managed / "codex" / "account-one").mkdir()

    def test_discover_existing_and_managed_without_reading_files(self):
        with patch.object(Path, "open", side_effect=AssertionError("must not read files")):
            profiles = discover_profiles(self.home, self.managed)
        self.assertEqual({(p.runtime, p.name, p.source) for p in profiles}, {
            ("codex", ".codex", "existing"),
            ("claude", ".claude-work", "existing"),
            ("codex", "account-one", "managed"),
        })

    def test_selection_is_explicit_and_runtime_specific(self):
        profiles = discover_profiles(self.home, self.managed)
        with patch("herdr_bridge.dedicated_profiles.discover_profiles", return_value=profiles):
            self.assertEqual(selected_profile(self.profile), self.profile)
            with self.assertRaisesRegex(RegistryError, "PILOT_PROFILE_NOT_DISCOVERED"):
                selected_profile(self.home / ".claude-work")
            with self.assertRaisesRegex(RegistryError, "PILOT_PROFILE_NOT_DISCOVERED"):
                selected_profile(self.root)

    def test_discovery_skips_link(self):
        try:
            (self.home / ".codex-alias").symlink_to(self.profile, target_is_directory=True)
        except OSError:
            self.skipTest("symlink privilege unavailable")
        self.assertNotIn(".codex-alias", {p.name for p in discover_profiles(self.home, self.managed)})

    def test_policy_overrides_are_fixed_and_do_not_disable_updates(self):
        overrides = pilot_overrides()
        for key, value in POLICIES.items():
            self.assertIn(f'{key}="{value}"', overrides)
        for key in FLAGS:
            self.assertIn(f"features.{key}=false", overrides)
        self.assertIn('model_provider="openai"', overrides)
        self.assertFalse(any("daemon_updates" in v for v in overrides))
        self.assertEqual(override_arguments()[1::2], list(overrides))

    def test_personal_preferences_can_be_overridden_without_editing(self):
        data = {"approval_policy": "on-request", "sandbox_mode": "workspace-write",
                "features": {"apps": True}, "model": "example"}
        original = copy.deepcopy(data)
        check_profile_config(data)
        self.assertEqual(data, original)

    def test_unsafe_profile_configuration_is_rejected(self):
        for data in (
            {"mcp_servers": {"example": {}}},
            {"model_provider": "custom"},
            {"openai_base_url": "https://example.invalid"},
            {"profiles": {}},
            {"hooks": {}},
            {"plugins": {"test": {"enabled": True}}},
        ):
            with self.subTest(data=data), self.assertRaises(RegistryError):
                check_profile_config(data)

    def agent(self, identifier):
        worktree = self.root / (identifier + "-worktree")
        artifacts = self.root / (identifier + "-artifacts")
        worktree.mkdir()
        artifacts.mkdir()
        (worktree / ".git").write_text("gitdir: synthetic\n")
        return dict(id=identifier, runtime="codex", sdk_version=SDK_VERSION,
                    enabled=True, branch="pilot/" + identifier, worktree=str(worktree),
                    artifacts=str(artifacts), profile=str(self.profile), operations=["task"])

    def test_shared_profile_distinct_agent_roots(self):
        a, b = self.agent("first"), self.agent("second")
        data = {"schema_version": 1, "pilot_enabled": True, "agents": [a, b]}
        registry = parse_registry(data)
        first = registry.resolve("first", "task")
        second = registry.resolve("second", "task")
        self.assertEqual(first.profile, second.profile)
        self.assertNotEqual(first.worktree, second.worktree)
        self.assertNotEqual(first.artifacts, second.artifacts)
        self.assertNotEqual(first.branch, second.branch)
        b["artifacts"] = a["artifacts"]
        with self.assertRaisesRegex(RegistryError, "REGISTRY_PATH_OVERLAP"):
            parse_registry(data)

    def test_nested_profiles_not_allowed(self):
        a, b = self.agent("first"), self.agent("second")
        nested = self.profile / "nested"
        nested.mkdir()
        b["profile"] = str(nested)
        with self.assertRaisesRegex(RegistryError, "REGISTRY_PATH_OVERLAP"):
            parse_registry({"schema_version": 1, "pilot_enabled": True, "agents": [a, b]})

    def test_profile_must_not_overlap_other_worktree(self):
        a, b = self.agent("first"), self.agent("second")
        b["profile"] = a["worktree"]
        with self.assertRaisesRegex(RegistryError, "REGISTRY_PATH_OVERLAP"):
            parse_registry({"schema_version": 1, "pilot_enabled": True, "agents": [a, b]})
