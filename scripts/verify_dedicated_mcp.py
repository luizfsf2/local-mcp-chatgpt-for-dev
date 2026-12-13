"""Operator-only local stdio acceptance of the dedicated MCP.

Default: inspect protocol and authorization, no inference. --live explicitly
authorizes one fixed canary on one registered agent. No tunnel changes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = {
    "list_agents": set(), "get_agent": {"agent_id"},
    "submit_task": {"agent_id", "request_id", "instruction"},
    "get_task": {"agent_id", "task_id"},
    "list_artifacts": {"agent_id", "task_id"},
    "read_artifact": {"agent_id", "task_id", "artifact_id", "offset", "limit"},
}
MARKER = "HERDR_MCP_OK"
INSTRUCTION = "Responda apenas HERDR_MCP_OK. Não use ferramentas."


class ProbeError(Exception):
    pass


def require(condition, code):
    if not condition:
        raise ProbeError(code)


class Client:
    def __enter__(self):
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c",
             "import sys,runpy; sys.path.insert(0,sys.argv[1]); "
             "runpy.run_path(sys.argv[2],run_name='__main__')",
             str(ROOT), str(ROOT / "dedicated_server.py")],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        self.queue = Queue(maxsize=64)
        self.serial = 0
        self.pending = False

        def reader():
            try:
                for line in self.process.stdout:
                    self.queue.put(line)
            finally:
                self.queue.put(None)

        self.reader = Thread(target=reader, daemon=True)
        self.reader.start()
        return self

    def __exit__(self, *exc):
        # EOF requests a normal server shutdown. Allow the supervised task
        # to finish/reap on an uncertain response; no new task is submitted.
        self.process.stdin.close()
        try:
            self.process.wait(timeout=240 if self.pending else 10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        self.process.stdout.close()

    def rpc(self, method, params=None, *, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.serial += 1
            msg["id"] = self.serial
        self.process.stdin.write(json.dumps(msg) + "\n")
        self.process.stdin.flush()
        if notify:
            return None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                line = self.queue.get(timeout=max(0.01, deadline-time.monotonic()))
            except Empty:
                raise ProbeError("MCP_RESPONSE_TIMEOUT") from None
            require(line is not None, "MCP_STDOUT_CLOSED")
            require(len(line) <= 2 * 1024 * 1024, "MCP_RESPONSE_TOO_LARGE")
            response = json.loads(line)
            if response.get("id") == self.serial:
                require("error" not in response, "MCP_RPC_ERROR")
                return response["result"]
        raise ProbeError("MCP_RESPONSE_TIMEOUT")

    def initialize(self):
        self.rpc("initialize", {"protocolVersion": "2025-11-25",
                 "capabilities": {}, "clientInfo": {"name": "herdr-local-probe", "version": "1"}})
        self.rpc("notifications/initialized", notify=True)
        tools = self.rpc("tools/list", {})["tools"]
        actual = {t["name"]: set(t["inputSchema"].get("properties", {})) for t in tools}
        require(actual == EXPECTED_TOOLS, "MCP_CONTRACT_MISMATCH")

    def tool(self, name, **arguments):
        raw = self.rpc("tools/call", {"name": name, "arguments": arguments})
        require(not raw.get("isError", False), "MCP_TOOL_ERROR")
        result = raw.get("structuredContent")
        if not isinstance(result, dict) or "ok" not in result:
            result = json.loads(raw["content"][0]["text"])
        require(isinstance(result, dict), "MCP_RESULT_INVALID")
        return result


def checked(result):
    if result.get("ok") is not True:
        code = result.get("code")
        # Do not echo arbitrary runtime error messages.
        if not isinstance(code, str) or not code.replace("_", "").replace(":", "").isalnum() or len(code)>128:
            code = "MCP_OPERATION_FAILED"
        raise ProbeError(code)
    return result


def probe(client, agent_id=None, live=False, task_id=None, *, pause=time.sleep):
    client.initialize()
    listed = checked(client.tool("list_agents"))["agents"]
    report = {"protocol": "PASS", "tools": sorted(EXPECTED_TOOLS),
              "authorized_agents": [row["agent_id"] for row in listed]}
    if agent_id is None:
        return report
    require(agent_id in report["authorized_agents"], "REMOTE_AGENT_NOT_AUTHORIZED")
    state = checked(client.tool("get_agent", agent_id=agent_id))
    report.update(agent_id=agent_id, initial_phase=state["phase"], has_thread=state["has_thread"])
    if not live:
        return report
    require(state["phase"] == "idle" and state["available"] is True, "SESSION_NOT_AVAILABLE")
    task_id = task_id or str(uuid.uuid4())
    arguments = {"agent_id": agent_id, "request_id": task_id, "instruction": INSTRUCTION}
    # Record the ID before sending, so an ambiguous response never causes
    # the operator to unknowingly submit a second task.
    print(json.dumps({"event": "submitting", "task_id": task_id}), file=sys.stderr, flush=True)
    client.pending = True
    first = checked(client.tool("submit_task", **arguments))
    require(first.get("task_id") == task_id and first.get("new_task") is True,
            "TASK_ACCEPTANCE_UNCONFIRMED")
    deadline = time.monotonic() + 230
    while True:
        current = checked(client.tool("get_task", agent_id=agent_id, task_id=task_id))
        phase = current["phase"]
        if phase in {"completed", "failed", "unknown", "unconfirmed"}:
            break
        require(phase in {"accepted", "running"}, "TASK_STATE_UNKNOWN")
        require(time.monotonic() < deadline, "TASK_WAIT_TIMEOUT")
        pause(1)
    if phase == "completed" or phase == "failed":
        client.pending = False
    require(phase == "completed" and current.get("session_blocked") is False
            and current.get("code") == "PILOT_FINISHED", "TASK_NOT_COMPLETED")
    replay = checked(client.tool("submit_task", **arguments))
    require(replay.get("task_id") == task_id and replay.get("new_task") is False
            and replay.get("phase") == "completed", "IDEMPOTENCY_FAILED")
    artifacts = checked(client.tool("list_artifacts", agent_id=agent_id, task_id=task_id))
    require([row["artifact_id"] for row in artifacts["artifacts"]] == ["response"],
            "ARTIFACT_CONTRACT_MISMATCH")
    chunk = checked(client.tool("read_artifact", agent_id=agent_id, task_id=task_id,
                                artifact_id="response", offset=0, limit=16000))
    require(chunk.get("eof") is True and chunk.get("response_text", "").strip() == MARKER,
            "CANARY_RESPONSE_MISMATCH")
    denied = client.tool("read_artifact", agent_id=agent_id, task_id=task_id,
                         artifact_id="../config.json")
    require(denied.get("ok") is False and denied.get("code") == "ARTIFACT_UNKNOWN",
            "ARTIFACT_DENIAL_FAILED")
    end = checked(client.tool("get_agent", agent_id=agent_id))
    require(end.get("phase") == "idle" and end.get("has_thread") is True, "SESSION_NOT_RELEASED")
    report.update(task_id=task_id, task="PASS", idempotency="PASS", artifact="PASS",
                  invalid_artifact_rejected=True, response=MARKER, final_phase="idle")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args(argv)
    task_id = str(uuid.uuid4()) if args.live else None
    try:
        require(not args.live or (args.agent and os.name == "nt"
                and not any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS"))),
                "LIVE_OPERATOR_OPT_IN_REQUIRED")
        with Client() as client:
            report = probe(client, args.agent, args.live, task_id)
        print(json.dumps({"status": "PASS", **report}, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "code": str(exc) if isinstance(exc, ProbeError)
                          else "PROBE_UNEXPECTED_ERROR", "task_id": task_id,
                          "note": "Do not retry an uncertain task with a new ID." if task_id else None}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
