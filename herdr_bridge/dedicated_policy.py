"""Shared safety checks for the Codex SDK pilot and experimental harness.

No SDK imports, credentials, subprocesses or I/O at import time.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

VERSION = "0.175.0"
POLICIES = {
    "forced_login_method": "chatgpt",
    "approval_policy": "never",
    "sandbox_mode": "read-only",
    "web_search": "disabled",
}
FLAGS = (
    "apps", "plugins", "remote_plugin", "multi_agent", "multi_agent_v2",
    "hooks", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "computer_use", "image_generation",
    "goals", "skill_mcp_dependency_install", "memories",
    "network_proxy", "daemon_auto_start",
)
TERMINAL = {"completed", "interrupted", "failed"}
MESSAGE_TYPES = {"userMessage", "agentMessage"}
ENV_ALLOW = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
    "COMSPEC", "TEMP", "TMP", "TMPDIR", "LOCALAPPDATA", "APPDATA",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS",
    "LANG", "LC_ALL", "TERM", "COLORTERM",
}


class GateError(Exception):
    """A fixed diagnostic code, never an exception message from the runtime."""


def require(condition, code):
    if not condition:
        raise GateError(code)


def disabled(value):
    return value is False or (
        isinstance(value, dict) and value.get("enabled") is False
    )


def cli_flags(output):
    result = {}
    for line in output.splitlines():
        match = re.fullmatch(r"\s*(\S+)\s+.+?\s+(true|false)\s*", line)
        if match:
            name, value = match.groups()
            if name in FLAGS:
                require(name not in result, "DUPLICATE_FEATURE")
                result[name] = value == "true"
    return result


def verify_config(config, *, effective, cli=None, defer_unset=False):
    """Defer only absent local TOML flags, never explicit unsafe values.

    The caller must verify every flag via CLI before opening a runtime.
    Effective SDK verification remains mandatory before any model turn.
    """
    require(not (effective and defer_unset), "INVALID_CONFIG_VALIDATION_MODE")
    require(isinstance(config, dict), "CONFIG_SHAPE")
    for key, value in POLICIES.items():
        require(config.get(key) == value, f"POLICY_MISMATCH:{key}")
    mcp = config.get("mcp_servers", {} if not effective else None)
    require(isinstance(mcp, dict) and not mcp, "MCP_NOT_EMPTY_OR_UNKNOWN")
    features = config.get("features")
    require(isinstance(features, dict), "FEATURES_UNKNOWN")
    for name in FLAGS:
        if not effective and defer_unset and name not in features:
            continue
        value = features.get(name)
        # Only the observed 0.175.0 network_proxy serialization discrepancy
        # is accepted in the PoC, with an explicit independent CLI reading.
        if effective and name == "network_proxy" and value is None:
            require(cli is not None and cli.get(name) is False,
                    "NETWORK_PROXY_UNKNOWN")
        else:
            layer = "SDK" if effective else "TOML"
            reason = "MISSING" if name not in features else "NOT_DISABLED"
            require(disabled(value), f"FEATURE_{layer}_{reason}:{name}")
    if effective:
        verify_cli_flags(cli)


def verify_cli_flags(flags):
    require(isinstance(flags, dict), "CLI_FEATURES_UNKNOWN")
    for name in FLAGS:
        require(flags.get(name) is False,
                f"FEATURE_CLI_NOT_DISABLED:{name}")


def verify_account(data):
    account = data.get("account") if isinstance(data, dict) else None
    require(isinstance(account, dict) and account.get("type") == "chatgpt",
            "CHATGPT_ACCOUNT_REQUIRED")


def child_env(source, home):
    # Allowlist rather than copying arbitrary tokens, API keys, SDK settings,
    # Python injection variables or proxy settings into the test subprocess.
    result = {k: v for k, v in source.items() if k.upper() in ENV_ALLOW}
    result["CODEX_HOME"] = str(home)
    result["PYTHONIOENCODING"] = "utf-8"
    return result


def strict_path(path):
    path = Path(path).absolute()
    resolved = path.resolve(strict=True)
    require(os.path.normcase(str(path)) == os.path.normcase(str(resolved)),
            "PATH_REDIRECTED")
    for part in (path, *path.parents):
        require(not part.is_symlink() and not (
            hasattr(part, "is_junction") and part.is_junction()
        ), "PATH_REDIRECTED")
    return resolved


def message_turn(turn, expected):
    require(turn.get("status") == "completed", "TURN_NOT_COMPLETED")
    require(turn.get("error") is None, "TURN_ERROR")
    items = turn.get("items")
    require(isinstance(items, list) and bool(items), "ITEMS_UNKNOWN")
    require(all(isinstance(item, dict) and item.get("type") in MESSAGE_TYPES
                for item in items), "UNEXPECTED_TOOL_OR_ITEM")
    messages = [item.get("text", "") for item in items
                if item.get("type") == "agentMessage"]
    require(bool(messages) and isinstance(messages[-1], str)
            and messages[-1].strip() == expected, "RESPONSE_MISMATCH")


def terminal_status(event, turn_id):
    if event.method != "turn/completed":
        return None
    turn = event.payload.turn
    require(turn.id == turn_id, "TURN_ID_MISMATCH")
    status = getattr(turn.status, "value", turn.status)
    require(status in TERMINAL, "TERMINAL_STATUS_UNKNOWN")
    return status


def exception_code(exc):
    # Only known categories are exposed, never raw messages, paths, IDs or repr.
    if isinstance(exc, GateError):
        return str(exc)
    if type(exc).__name__ == "InvalidRequestError":
        if "active writer" in str(exc).lower():
            return "ACTIVE_WRITER"
        if "no active turn to interrupt" in str(exc).lower():
            return "NO_ACTIVE_TURN"
        return "INVALID_REQUEST"
    if type(exc).__name__ == "InternalRpcError":
        return "INTERNAL_RPC"
    if type(exc).__name__ == "TransportClosedError":
        return "TRANSPORT_CLOSED"
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    return "UNEXPECTED_ERROR"
