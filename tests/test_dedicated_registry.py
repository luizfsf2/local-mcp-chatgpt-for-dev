import copy
import json
from pathlib import Path
import tempfile
import unittest

from herdr_bridge.dedicated_registry import (
    RegistryError, SDK_VERSION, load_registry, parse_registry,
)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.record = self.fixture("pilot")
        self.data = {"schema_version": 1, "pilot_enabled": True,
                     "agents": [self.record]}

    def fixture(self, name):
        dirs = {key: self.root / (name + "-" + key)
                for key in ("worktree", "profile", "artifacts")}
        for path in dirs.values():
            path.mkdir()
        # Structural marker only. Real Git identity is adapter preflight.
        (dirs["worktree"] / ".git").write_text("gitdir: synthetic\n")
        return {"id": name, "runtime": "codex", "sdk_version": SDK_VERSION,
                "enabled": True, "branch": "pilot/" + name,
                "operations": ["task"], **{k: str(v) for k, v in dirs.items()}}

    def reject(self, code, modify):
        data = copy.deepcopy(self.data)
        modify(data)
        with self.assertRaisesRegex(RegistryError, code):
            parse_registry(data)

    def test_disabled_example(self):
        registry = parse_registry({"schema_version": 1, "pilot_enabled": False,
                                   "agents": []})
        with self.assertRaisesRegex(RegistryError, "PILOT_DISABLED"):
            registry.resolve("pilot", "task")

    def test_exact_lookup_and_operation(self):
        registry = parse_registry(self.data)
        self.assertEqual(registry.resolve("pilot", "task").branch, "pilot/pilot")
        for agent, operation in (("unknown", "task"), ("pilot", "git_pull"),
                                 ("pilot", "shell")):
            with self.assertRaises(RegistryError):
                registry.resolve(agent, operation)

    def test_disabled_agent(self):
        self.record["enabled"] = False
        with self.assertRaisesRegex(RegistryError, "OPERATION_NOT_ALLOWED"):
            parse_registry(self.data).resolve("pilot", "task")

    def test_registry_immutable(self):
        registry = parse_registry(self.data)
        with self.assertRaises(TypeError):
            registry.agents["another"] = registry.agents["pilot"]

    def test_duplicate_id_and_branch(self):
        other = self.fixture("another")
        self.reject("REGISTRY_AGENT_ID", lambda d: d["agents"].append(
            {**other, "id": "pilot"}))
        self.reject("REGISTRY_BRANCH_INVALID_OR_SHARED", lambda d: d["agents"].append(
            {**other, "branch": self.record["branch"]}))

    def test_no_overlapping_roots(self):
        self.reject("REGISTRY_PATH_OVERLAP", lambda d: d["agents"][0].update(
            artifacts=self.record["worktree"]))
        nested = Path(self.record["worktree"]) / "nested"
        nested.mkdir()
        self.reject("REGISTRY_PATH_OVERLAP", lambda d: d["agents"][0].update(
            artifacts=str(nested)))

    def test_no_relative_paths_or_primary_branch(self):
        self.reject("REGISTRY_PATH_INVALID", lambda d: d["agents"][0].update(profile="."))
        self.reject("REGISTRY_BRANCH_INVALID_OR_SHARED",
                    lambda d: d["agents"][0].update(branch="main"))

    def test_reject_unknown_schema_runtime_and_fields(self):
        self.reject("REGISTRY_VERSION", lambda d: d.update(schema_version=True))
        self.reject("REGISTRY_RUNTIME_UNSUPPORTED",
                    lambda d: d["agents"][0].update(runtime="claude"))
        self.reject("REGISTRY_FIELDS", lambda d: d["agents"][0].update(command="shell"))
        self.reject("REGISTRY_OPERATIONS_INVALID",
                    lambda d: d["agents"][0].update(operations=["shell"]))

    def test_ordinary_checkout_allowed(self):
        marker = Path(self.record["worktree"]) / ".git"
        marker.unlink()
        marker.mkdir()
        self.assertEqual(parse_registry(self.data).resolve("pilot", "task").agent_id, "pilot")

    def test_git_marker_missing_or_redirected(self):
        marker = Path(self.record["worktree"]) / ".git"
        marker.unlink()
        self.reject("REGISTRY_GIT_CHECKOUT_REQUIRED", lambda d: None)
        try:
            marker.symlink_to(Path(self.record["profile"]), target_is_directory=True)
        except OSError:
            return
        self.reject("REGISTRY_GIT_CHECKOUT_REQUIRED", lambda d: None)

    def test_path_revalidated_after_load(self):
        registry = parse_registry(self.data)
        Path(self.record["artifacts"]).rmdir()
        with self.assertRaisesRegex(RegistryError, "REGISTRY_PATH_UNAVAILABLE"):
            registry.resolve("pilot", "task")

    def test_symlink_rejected(self):
        alias = self.root / "alias"
        try:
            alias.symlink_to(Path(self.record["profile"]), target_is_directory=True)
        except OSError:
            self.skipTest("symlink privilege unavailable")
        self.reject("REGISTRY_PATH_REDIRECTED",
                    lambda d: d["agents"][0].update(profile=str(alias)))

    def test_load_bounded_json_and_duplicates(self):
        path = self.root / "registry.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        self.assertEqual(load_registry(path).resolve("pilot", "task").agent_id, "pilot")
        path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        with self.assertRaisesRegex(RegistryError, "REGISTRY_DUPLICATE_KEY"):
            load_registry(path)
        path.write_bytes(b" " * 65537)
        with self.assertRaisesRegex(RegistryError, "REGISTRY_TOO_LARGE"):
            load_registry(path)


if __name__ == "__main__":
    unittest.main()
