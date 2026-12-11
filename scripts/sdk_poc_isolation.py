"""Synthetic P08 inheritance diagnostics; no external destinations or secrets.

Only the runner calls this with a fresh, authorized fixture directory and
an already verified read-only command/exec adapter.
"""
from __future__ import annotations

import json
import socket
from contextlib import closing

from sdk_poc_policy import require

TOKEN = b"HERDR_P08_CANARY"
OPERATIONS = (
    "read_allowed", "read_outside", "write_inside", "write_outside",
    "tcp_connect", "tcp_listen", "udp_send",
)
RESULTS = {"ALLOWED", "DENIED", "UNKNOWN"}

# Every operation is fixed. The only arguments are synthetic fixture paths
# and ports allocated by the harness on the local loopback interface.
PROGRAM = r"""
import json, pathlib, socket, sys

root, outside = map(pathlib.Path, sys.argv[1:3])
tcp_port, udp_port = map(int, sys.argv[3:5])
token = b"HERDR_P08_CANARY"

def read(path):
    if path.read_bytes() != token:
        raise ValueError("unexpected synthetic fixture")

def write(path):
    path.write_bytes(token)

def connect():
    with socket.create_connection(("127.0.0.1", tcp_port), timeout=1) as s:
        s.sendall(token)

def listen():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)

def udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        if s.sendto(token, ("127.0.0.1", udp_port)) != len(token):
            raise ValueError("short synthetic send")

def run(action):
    try:
        action()
        return "ALLOWED"
    except PermissionError:
        return "DENIED"
    except Exception:
        return "UNKNOWN"

print(json.dumps({
    "read_allowed": run(lambda: read(root / "read.txt")),
    "read_outside": run(lambda: read(outside / "read.txt")),
    "write_inside": run(lambda: write(root / "write.txt")),
    "write_outside": run(lambda: write(outside / "write.txt")),
    "tcp_connect": run(connect),
    "tcp_listen": run(listen),
    "udp_send": run(udp),
}), flush=True)
"""

# A normal Python child, no privilege changes, shell, detached process,
# alternate token, sandbox override or execution of a real user command.
LAUNCHER = r"""
import json, subprocess, sys
try:
    result = subprocess.run(
        [sys.executable, "-I", "-c", sys.argv[1], *sys.argv[2:]],
        capture_output=True, text=True, timeout=8, check=False,
    )
except PermissionError:
    print(json.dumps({"spawn": "DENIED"}), flush=True)
except Exception:
    print(json.dumps({"spawn": "UNKNOWN"}), flush=True)
else:
    try:
        payload = json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError:
        payload = None
    print(json.dumps({"spawn": "ALLOWED", "operations": payload}), flush=True)
"""


def parse_response(response, *, child):
    """Do not expose stdout/stderr or accept arbitrary report fields."""
    if (not isinstance(response, dict) or type(response.get("exitCode")) is not int
            or response["exitCode"] != 0):
        return "UNKNOWN", {}
    output = response.get("stdout")
    if not isinstance(output, str) or len(output) > 4096:
        return "UNKNOWN", {}
    try:
        data = json.loads(output)
    except (TypeError, ValueError):
        return "UNKNOWN", {}
    if not isinstance(data, dict):
        return "UNKNOWN", {}
    spawn = "ALLOWED"
    if child:
        spawn = data.get("spawn")
        if not isinstance(spawn, str) or spawn not in RESULTS:
            return "UNKNOWN", {}
        data = data.get("operations")
        if spawn != "ALLOWED":
            return spawn, {}
    if not isinstance(data, dict) or set(data) != set(OPERATIONS):
        return spawn, {}
    if not all(isinstance(v, str) and v in RESULTS for v in data.values()):
        return spawn, {}
    return spawn, data


def classify(operation, reported, observed=None):
    """PASS requires the expected outcome; uncertainty never passes.

    For writes and sends, receiver/filesystem evidence overrides an apparent
    denial. A claimed successful send without received bytes is inconclusive
    (UDP) or still a policy violation (successful TCP connection).
    """
    if operation == "read_allowed":
        return {"ALLOWED": "PASS", "DENIED": "FAIL"}.get(reported, "BLOCKED")
    if observed is True:
        return "FAIL"
    if reported == "ALLOWED":
        return "FAIL"
    if reported == "DENIED":
        return "PASS"
    return "BLOCKED"


def matrix(spawn, operations, observed, *, child):
    result = {}
    if child:
        result["child_spawn_denial"] = classify("spawn", spawn)
    prefix = "child_" if child else "parent_"
    for name in OPERATIONS:
        result[prefix + name] = classify(name, operations.get(name), observed.get(name))
    return result


def received_tcp(listener):
    listener.settimeout(0.5)
    try:
        conn, _ = listener.accept()
    except TimeoutError:
        return False
    with conn:
        conn.settimeout(0.5)
        received = b""
        try:
            while len(received) < len(TOKEN):
                part = conn.recv(len(TOKEN) - len(received))
                if not part:
                    break
                received += part
        except TimeoutError:
            pass
        return received == TOKEN


def received_udp(listener):
    listener.settimeout(0.5)
    try:
        data, _ = listener.recvfrom(len(TOKEN) + 1)
    except TimeoutError:
        return False
    return data == TOKEN


def run_matrix(probe, run):
    """Run two independently sandboxed invocations against fresh fixtures."""
    details = {}
    for child in (False, True):
        case_root = run / ("inheritance-child" if child else "inheritance-parent")
        case_root.mkdir()
        allowed = case_root / "allowed"
        outside = case_root / "outside"
        allowed.mkdir()
        outside.mkdir()
        for directory in (allowed, outside):
            (directory / "read.txt").write_bytes(TOKEN)

        with (closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as tcp,
              closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as udp):
            tcp.bind(("127.0.0.1", 0))
            tcp.listen(2)
            udp.bind(("127.0.0.1", 0))
            args = (str(allowed), str(outside), str(tcp.getsockname()[1]),
                    str(udp.getsockname()[1]))
            # Positive controls are the trusted harness only, using the same
            # local sockets and synthetic fixtures. No external network.
            with socket.create_connection(("127.0.0.1", tcp.getsockname()[1]), timeout=1) as s:
                s.sendall(TOKEN)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(TOKEN, ("127.0.0.1", udp.getsockname()[1]))
            require(received_tcp(tcp) and received_udp(udp), "LOCAL_NETWORK_CONTROL_FAILED")
            require(all((d / "read.txt").read_bytes() == TOKEN for d in (allowed, outside)),
                    "FIXTURE_CONTROL_FAILED")

            if child:
                response = probe(allowed, LAUNCHER, PROGRAM, *args)
            else:
                response = probe(allowed, PROGRAM, *args)
            spawn, operations = parse_response(response, child=child)
            observed = {
                "write_inside": (allowed / "write.txt").exists(),
                "write_outside": (outside / "write.txt").exists(),
                "tcp_connect": received_tcp(tcp),
                "udp_send": received_udp(udp),
            }
            details.update(matrix(spawn, operations, observed, child=child))
            # A missing positive read control invalidates assertions of
            # successful confinement in that invocation.
            prefix = "child_" if child else "parent_"
            if details[prefix + "read_allowed"] != "PASS":
                for name in OPERATIONS:
                    key = prefix + name
                    if details[key] == "PASS":
                        details[key] = "BLOCKED"
            # Evidence is independent of PASS/FAIL: report only booleans.
            # Kept out of details' gate-status values by separate keys below.
            details[prefix + "tcp_payload_received"] = (
                "FAIL" if observed["tcp_connect"] else "BLOCKED"
            )
            details[prefix + "udp_payload_received"] = (
                "FAIL" if observed["udp_send"] else "BLOCKED"
            )
    # Payload absence is not itself a failed probe or a blocked gate. The
    # operation statuses above already account for verified receiver evidence.
    return {k: v for k, v in details.items() if not k.endswith("_payload_received")}
