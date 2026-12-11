"""Local-only Codex SDK adapter. No MCP or legacy fallback."""
from __future__ import annotations

from contextlib import contextmanager
import importlib.metadata as metadata
import os
from pathlib import Path
import shutil
import subprocess
import tomllib
import uuid

from .dedicated_registry import canonical_directory, require, RegistryError
from .dedicated_policy import (
    VERSION, child_env, cli_flags, verify_cli_flags, verify_config, verify_account,
    strict_path,
)

REPOSITORY = Path(__file__).resolve().parents[1]
ORIGINS = {
    "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev.git",
    "https://github.com/luizfsf2/local-mcp-chatgpt-for-dev",
    "git@github.com:luizfsf2/local-mcp-chatgpt-for-dev.git",
    "ssh://git@github.com/luizfsf2/local-mcp-chatgpt-for-dev.git",
}
MAX_PROMPT = 16000
MAX_RESPONSE = 128000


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


def local_preflight(agent):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    require(bool(os.environ.get("LOCALAPPDATA")), "PILOT_PROFILE_ROOT_UNKNOWN")
    expected = (Path(os.environ["LOCALAPPDATA"]) / "HerdrAgentBridge" /
                "pilot-profiles" / agent.agent_id)
    require(canonical_directory(str(expected)) == agent.profile,
            "PILOT_DEDICATED_PROFILE_REQUIRED")
    # Never inherit API credentials, other CODEX_HOME, git injection variables.
    env = child_env(os.environ, agent.profile)
    git, codex = resolve_binaries()
    git_identity(agent, git, env)
    config_path = strict_path(agent.profile / "config.toml")
    require(config_path.is_file() and config_path.stat().st_size <= 65536,
            "PILOT_CONFIG_INVALID")
    with config_path.open("rb") as handle:
        verify_config(tomllib.load(handle), effective=False, defer_unset=True)
    require(fixed_command(codex, ["--version"], agent.worktree, env)
            == "codex-cli " + VERSION, "CLI_VERSION_MISMATCH")
    flags = cli_flags(fixed_command(codex, ["features", "list"], agent.worktree, env))
    verify_cli_flags(flags)
    return codex, env, flags


def dump(value):
    return value.model_dump(mode="json", by_alias=True)


def prepare_adapter(agent, thread_id=None):
    """Read-only preflight; no writer or model turn acquired."""
    from openai_codex import CodexConfig
    from openai_codex.client import CodexClient
    from openai_codex.generated.v2_all import ConfigReadResponse

    codex, env, flags = local_preflight(agent)
    config = CodexConfig(codex_bin=str(codex), cwd=str(agent.worktree), env=env)
    rpc = CodexClient(config)
    try:
        rpc.start()
        rpc.initialize()
        verify_account(dump(rpc.account_read({"refreshToken": False})))
        response = rpc.request("config/read",
                               {"includeLayers": False, "cwd": str(agent.worktree)},
                               response_model=ConfigReadResponse)
        verify_config(dump(response)["config"], effective=True, cli=flags)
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
