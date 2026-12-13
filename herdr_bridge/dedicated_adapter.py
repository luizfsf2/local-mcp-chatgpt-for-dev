"""Local-only Codex SDK adapter. No MCP or legacy fallback."""
from __future__ import annotations

from contextlib import contextmanager
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import time
import uuid

from .dedicated_registry import canonical_directory, require, RegistryError
from .dedicated_profiles import selected_profile
from .dedicated_trace import event, exception_facts, duration
from .dedicated_policy import (
    VERSION, FLAGS, POLICIES, child_env, cli_flags, verify_cli_flags, verify_config, verify_account,
    strict_path, GateError, exception_code,
)

REPOSITORY = Path(__file__).resolve().parents[1]
ORIGINS = {
    "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev.git",
    "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev",
    "git@github.com:luizfsf2/local-mcp-chatgpt-for-dev.git",
    # Explicit operator-provided SSH host alias; no wildcard hosts.
    "git@github.com-luizfsf2:luizfsf2/local-mcp-chatgpt-for-dev.git",
    "ssh://git@github.com/luizfsf2/local-mcp-chatgpt-for-dev.git",
}
MAX_PROMPT = 16000
MAX_RESPONSE = 128000


@contextmanager
def diagnostic_step(step):
    """Expose a fixed stage and exception category, never the raw message."""
    start = time.monotonic()
    event(step, "start")
    try:
        yield
    except (RegistryError, GateError) as exc:
        event(step, "fail", code=str(exc), elapsed_ms=duration(start))
        raise
    except Exception as exc:
        category = exception_code(exc)
        if isinstance(exc, metadata.PackageNotFoundError):
            category = "SDK_PACKAGE_MISSING"
        elif isinstance(exc, ImportError):
            category = "IMPORT_FAILED"
            if step == "SDK_IMPORT":
                module = getattr(exc, "name", None) or ""
                if isinstance(exc, ModuleNotFoundError):
                    reason = ("SDK_MODULE_MISSING" if module == "openai_codex"
                              else "SDK_SUBMODULE_MISSING" if module.startswith("openai_codex.")
                              else "DEPENDENCY_MODULE_MISSING")
                elif "dll load failed" in str(exc).lower():
                    reason = "DLL_LOAD_FAILED"
                else:
                    reason = "IMPORT_SYMBOL_OR_INITIALIZATION_FAILED"
                event(step, "inspect", reason=reason)
        elif isinstance(exc, tomllib.TOMLDecodeError):
            category = "INVALID_TOML"
        elif isinstance(exc, subprocess.TimeoutExpired):
            category = "COMMAND_TIMEOUT"
        elif isinstance(exc, FileNotFoundError):
            category = "FILE_NOT_FOUND"
        elif isinstance(exc, PermissionError):
            category = "PERMISSION_DENIED"
        elif isinstance(exc, OSError):
            category = "OS_ERROR"
        elif category == "UNEXPECTED_ERROR":
            if type(exc).__name__ == "BridgeError":
                category = "HERDR_ERROR"
            elif type(exc).__name__ == "ValidationError":
                category = "SDK_VALIDATION_ERROR"
            elif isinstance(exc, (TypeError, AttributeError, KeyError, ValueError)):
                category = type(exc).__name__.upper()
        event(step, "fail", category=category, elapsed_ms=duration(start), **exception_facts(exc))
        raise RegistryError(f"{step}:{category}") from None
    else:
        event(step, "pass", elapsed_ms=duration(start))


def native_id(value):
    try:
        require(isinstance(value, str) and str(uuid.UUID(value)) == value,
                "THREAD_ID_INVALID")
    except (ValueError, AttributeError, TypeError):
        raise RegistryError("THREAD_ID_INVALID") from None
    return value


def fixed_command(executable, arguments, cwd, env):
    result = subprocess.run([str(executable), *arguments], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=15, check=False)
    require(result.returncode == 0 and len(result.stdout) <= 65536,
            "PREFLIGHT_COMMAND_FAILED")
    return result.stdout.strip()


def git_identity(agent, git, env, source_root=REPOSITORY):
    def read(cwd, *args):
        return fixed_command(git, ["--no-optional-locks", *args], cwd, env)

    require(canonical_directory(read(agent.worktree, "rev-parse", "--show-toplevel"))
            == agent.worktree, "GIT_WORKTREE_MISMATCH")
    common = canonical_directory(read(agent.worktree, "rev-parse",
                                      "--path-format=absolute", "--git-common-dir"))
    expected = canonical_directory(read(source_root, "rev-parse",
                                        "--path-format=absolute", "--git-common-dir"))
    require(common == expected, "GIT_REPOSITORY_MISMATCH")
    require(read(agent.worktree, "symbolic-ref", "--short", "HEAD") == agent.branch,
            "GIT_BRANCH_MISMATCH")
    require(read(agent.worktree, "config", "--local", "--get", "remote.origin.url")
            in ORIGINS, "GIT_ORIGIN_NOT_AUTHORIZED")
    return common


def resolve_binaries():
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    for package in ("openai-codex", "openai-codex-cli-bin"):
        require(metadata.version(package) == VERSION, "SDK_VERSION_MISMATCH")
    distribution = metadata.distribution("openai-codex-cli-bin")
    candidates = [distribution.locate_file(f) for f in distribution.files or ()
                  if Path(str(f)).name.lower() == "codex.exe"]
    require(len(candidates) == 1, "SDK_BINARY_NOT_UNIQUE")
    codex = strict_path(candidates[0])
    git_path = shutil.which("git.exe")
    require(bool(git_path), "GIT_BINARY_NOT_FOUND")
    git = strict_path(git_path)
    require(codex.is_file() and git.is_file(), "PREFLIGHT_BINARY_MISSING")
    return git, codex


# Process-scoped overrides; never write the selected profile's config.toml.
# The exact same overrides are used for CLI feature inspection and SDK startup.
def pilot_overrides():
    return tuple(f"{key}={json.dumps(value)}" for key, value in POLICIES.items()) + (
        "model_provider=\"openai\"",
        *(f"features.{name}=false" for name in FLAGS),
    )


def override_arguments():
    return [part for value in pilot_overrides() for part in ("--config", value)]


def check_profile_config(data):
    require(isinstance(data, dict), "PILOT_CONFIG_INVALID")
    # Do not assume table overrides erase inherited servers or custom
    # endpoints. Reject them before starting the app-server.
    require(isinstance(data.get("mcp_servers", {}), dict)
            and not data.get("mcp_servers"), "PILOT_PROFILE_MCP_INCOMPATIBLE")
    require(data.get("model_provider", "openai") == "openai" and
            not any(key in data for key in (
                "model_providers", "openai_base_url", "chatgpt_base_url",
                "profiles", "profile", "hooks", "permissions",
                "default_permissions", "experimental_instructions_file",
                "experimental_compact_prompt_file", "model_instructions_file",
            )), "PILOT_PROFILE_CUSTOM_CONFIG_INCOMPATIBLE")
    # Plugins may be configured in the selected profile, but do not launch
    # a pilot with enabled/unknown entries before effective validation.
    plugins = data.get("plugins", {})
    require(isinstance(plugins, dict) and all(isinstance(entry, dict)
            and entry.get("enabled") is False for entry in plugins.values()),
            "PILOT_PROFILE_PLUGINS_INCOMPATIBLE")


def local_preflight(agent):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    with diagnostic_step("PROFILE_DISCOVERY"):
        selected_profile(agent.profile)
    # Never inherit API credentials, other CODEX_HOME, git injection variables.
    env = child_env(os.environ, agent.profile)
    with diagnostic_step("SDK_BINARIES"):
        git, codex = resolve_binaries()
    with diagnostic_step("GIT_IDENTITY"):
        git_identity(agent, git, env)
    with diagnostic_step("PROFILE_CONFIG"):
        config_path = agent.profile / "config.toml"
        if config_path.exists() or config_path.is_symlink():
            config_path = strict_path(config_path)
            require(config_path.is_file() and config_path.stat().st_size <= 65536,
                    "PILOT_CONFIG_INVALID")
            with config_path.open("rb") as handle:
                check_profile_config(tomllib.load(handle))
    with diagnostic_step("CLI_POLICY"):
        require(fixed_command(codex, ["--version"], agent.worktree, env)
                == "codex-cli " + VERSION, "CLI_VERSION_MISMATCH")
        flags = cli_flags(fixed_command(codex, [*override_arguments(), "features", "list"],
                                       agent.worktree, env))
        verify_cli_flags(flags)
    return codex, env, flags


def dump(value):
    return value.model_dump(mode="json", by_alias=True)


def prepare_adapter(agent, thread_id=None):
    """Read-only preflight; no writer or model turn acquired."""
    with diagnostic_step("SDK_IMPORT"):
        try:
            sdk_version = metadata.version("openai-codex")
        except metadata.PackageNotFoundError:
            sdk_version = None
        event("SDK_IMPORT_ENV", "inspect", venv=sys.prefix != sys.base_prefix,
              expected_venv=Path(sys.prefix) == REPOSITORY / ".venv",
              sdk_distribution_present=sdk_version is not None,
              sdk_version_matches=sdk_version == VERSION)
        from openai_codex import CodexConfig
        from openai_codex.client import CodexClient
        from openai_codex.generated.v2_all import ConfigReadResponse

    codex, env, flags = local_preflight(agent)
    with diagnostic_step("SDK_CLIENT"):
        config = CodexConfig(codex_bin=str(codex), cwd=str(agent.worktree), env=env,
                             config_overrides=pilot_overrides())
        rpc = CodexClient(config)
    try:
        with diagnostic_step("SDK_START"):
            rpc.start()
        with diagnostic_step("SDK_INITIALIZE"):
            rpc.initialize()
        with diagnostic_step("SDK_ACCOUNT"):
            verify_account(dump(rpc.account_read({"refreshToken": False})))
        with diagnostic_step("SDK_CONFIG"):
            response = rpc.request("config/read",
                               {"includeLayers": False, "cwd": str(agent.worktree)},
                               response_model=ConfigReadResponse)
            effective = dump(response)["config"]
            verify_config(effective, effective=True, cli=flags)
            require(effective.get("model_provider") == "openai", "PILOT_MODEL_PROVIDER_UNKNOWN")
        if thread_id is not None:
            data = dump(rpc.thread_read(native_id(thread_id), include_turns=True))["thread"]
            require(data.get("id") == thread_id, "THREAD_ID_MISMATCH")
            require(canonical_directory(data.get("cwd")) == agent.worktree,
                    "THREAD_WORKTREE_MISMATCH")
            turns = data.get("turns")
            require(isinstance(turns, list) and all(isinstance(t, dict) and
                    t.get("status") in {"completed", "failed", "interrupted"}
                    for t in turns), "THREAD_STATE_UNKNOWN")
    finally:
        with diagnostic_step("SDK_CLOSE"):
            rpc.close()

    return config


@contextmanager
def open_writer(agent, config, thread_id=None):
    """Acquire the exact writer only after successful preflight."""
    from openai_codex import Codex, ApprovalMode, Sandbox
    restrictions = {"approval_mode": ApprovalMode.deny_all, "sandbox": Sandbox.read_only}
    with Codex(config) as client:
        verify_account(dump(client.account(refresh_token=False)))
        if thread_id is None:
            thread = client.thread_start(cwd=str(agent.worktree), ephemeral=False,
                                         **restrictions)
        else:
            thread = client.thread_resume(thread_id, cwd=str(agent.worktree), **restrictions)
            require(thread.id == thread_id, "THREAD_ID_MISMATCH")
        native_id(thread.id)
        yield thread, restrictions


def execute_turn(thread, restrictions, prompt):
    require(isinstance(prompt, str) and 0 < len(prompt) <= MAX_PROMPT
            and bool(prompt.strip()), "PROMPT_INVALID")
    result = thread.run(prompt, **restrictions)
    status = getattr(result.status, "value", result.status)
    require(status in {"completed", "interrupted", "failed"}, "TURN_STATE_UNKNOWN")
    require(result.error is None and status == "completed", "TURN_NOT_COMPLETED")
    text = result.final_response
    require(isinstance(text, str) and bool(text.strip()) and len(text) <= MAX_RESPONSE,
            "TURN_RESPONSE_INVALID")
    return text
