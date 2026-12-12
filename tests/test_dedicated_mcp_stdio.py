"""Real stdio MCP protocol smoke test, no authorized agent or inference."""
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("HERDR_CI_MCP_SMOKE") == "1",
                     "explicit installed MCP smoke job")
class StdioMCPTests(unittest.TestCase):
    def test_only_dedicated_tools_and_empty_default_registry(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text('{"projects": {}}', encoding="utf-8")
            env = dict(os.environ, HERDR_BRIDGE_CONFIG=str(config))
            with tempfile.TemporaryFile() as stderr:
                process = subprocess.Popen(
                    [sys.executable, str(ROOT / "dedicated_server.py")],
                    cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=stderr, text=True, encoding="utf-8")
                queue = Queue()
                def reader():
                    for line in process.stdout:
                        queue.put(line)
                    queue.put(None)
                thread = Thread(target=reader, daemon=True)
                thread.start()

                def send(method, params=None, identifier=None):
                    msg = {"jsonrpc": "2.0", "method": method}
                    if params is not None:
                        msg["params"] = params
                    if identifier is not None:
                        msg["id"] = identifier
                    process.stdin.write(json.dumps(msg) + "\n")
                    process.stdin.flush()
                    if identifier is None:
                        return
                    for _ in range(30):
                        line = queue.get(timeout=15)
                        self.assertIsNotNone(line, "MCP closed stdout unexpectedly")
                        response = json.loads(line)
                        if response.get("id") == identifier:
                            self.assertNotIn("error", response)
                            return response["result"]
                    self.fail("MCP response not received")

                try:
                    send("initialize", {"protocolVersion": "2025-11-25",
                         "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"}}, 1)
                    send("notifications/initialized")
                    result = send("tools/list", {}, 2)
                    tools = {t["name"]: t for t in result["tools"]}
                    self.assertEqual(set(tools), {"list_agents", "get_agent", "submit_task",
                                     "get_task", "list_artifacts", "read_artifact"})
                    self.assertEqual(set(tools["submit_task"]["inputSchema"]["properties"]),
                                     {"agent_id", "request_id", "instruction"})
                    self.assertEqual(set(tools["read_artifact"]["inputSchema"]["properties"]),
                                     {"agent_id", "task_id", "artifact_id", "offset", "limit"})
                    call = send("tools/call", {"name": "list_agents", "arguments": {}}, 3)
                    self.assertFalse(call.get("isError", False))
                    actual = call.get("structuredContent")
                    if not isinstance(actual, dict) or "agents" not in actual:
                        actual = json.loads(call["content"][0]["text"])
                    self.assertEqual(actual, {"ok": True, "agents": []})
                finally:
                    process.stdin.close()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
                    thread.join(timeout=2)
                    process.stdout.close()

    def test_operator_probe_default_no_inference(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text('{"projects": {}}', encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "verify_dedicated_mcp.py")],
                cwd=ROOT, env=dict(os.environ, HERDR_BRIDGE_CONFIG=str(config)),
                capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout)
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "PASS")
            self.assertEqual(report["authorized_agents"], [])
            self.assertNotIn("task_id", report)
