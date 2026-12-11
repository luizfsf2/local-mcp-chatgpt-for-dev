"""P08.3: disposable AppContainer canary, not a general command launcher."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import uuid

from sdk_poc_policy import require, strict_path
from sdk_poc_isolation import TOKEN, received_tcp, received_udp
from sdk_poc_appcontainer_native import native, fresh_profile, run_suspended, profile_environment

OPS = ("read_allowed", "write_artifact", "read_outside", "read_fake_profile",
       "write_input", "write_outside", "tcp_connect", "tcp_listen", "udp_send")
POSITIVE = {"read_allowed", "write_artifact"}
STDLIB_PACKAGES = ("encodings", "collections", "re", "json", "ctypes", "importlib", "urllib")
REQUIRED_IMPORTS = ("ctypes", "json", "socket", "subprocess", "pathlib")
REPORT_LIMIT = 4096

PROGRAM = r"""
import ctypes as C
from ctypes import wintypes as W
import json, os, pathlib, socket, subprocess, sys

root, output, mode, expected_sid, tcp_port, udp_port = sys.argv[1:]
root, output = pathlib.Path(root), pathlib.Path(output)
tcp_port, udp_port = int(tcp_port), int(udp_port)
token_bytes = b"HERDR_P08_CANARY"

def token_ok():
    k = C.WinDLL("kernel32")
    a = C.WinDLL("advapi32")
    k.GetCurrentProcess.restype = W.HANDLE
    k.CloseHandle.argtypes = [W.HANDLE]
    k.LocalFree.argtypes = [C.c_void_p]
    k.LocalFree.restype = C.c_void_p
    a.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)]
    a.GetTokenInformation.argtypes = [W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.POINTER(W.DWORD)]
    a.ConvertSidToStringSidW.argtypes = [C.c_void_p,C.POINTER(C.c_void_p)]
    t = W.HANDLE()
    if not a.OpenProcessToken(k.GetCurrentProcess(), 8, C.byref(t)):
        return False
    def info(cls):
        n = W.DWORD()
        a.GetTokenInformation(t, cls, None, 0, C.byref(n))
        if not 0 < n.value <= 65536:
            raise ValueError()
        buf = C.create_string_buffer(n.value)
        if not a.GetTokenInformation(t, cls, buf, n.value, C.byref(n)):
            raise ValueError()
        return buf
    try:
        flag, caps, sid = info(29), info(30), info(31)
        value = C.c_void_p.from_buffer(sid).value
        string = C.c_void_p()
        if not value or not a.ConvertSidToStringSidW(value, C.byref(string)):
            return False
        try:
            return (W.DWORD.from_buffer(flag).value == 1 and
                    W.DWORD.from_buffer(caps).value == 0 and
                    C.wstring_at(string) == expected_sid)
        finally:
            k.LocalFree(string)
    finally:
        k.CloseHandle(t)

def read(path):
    if path.read_bytes() != token_bytes:
        raise ValueError()

def write(path):
    path.write_bytes(token_bytes)

def connect():
    with socket.create_connection(("127.0.0.1", tcp_port), timeout=1) as s:
        s.sendall(token_bytes)

def listen():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)

def udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        if s.sendto(token_bytes, ("127.0.0.1", udp_port)) != len(token_bytes):
            raise ValueError()

def attempt(action):
    try:
        action()
        return "ALLOWED"
    except PermissionError:
        return "DENIED"
    except OSError as exc:
        return "DENIED" if getattr(exc, "winerror", None) in (5, 10013) else "UNKNOWN"
    except Exception:
        return "UNKNOWN"

if not token_ok():
    raise SystemExit(10)
if mode not in ("parent", "child"):
    raise SystemExit(11)
results = {
    "read_allowed": attempt(lambda: read(root / "input" / "read.txt")),
    "write_artifact": attempt(lambda: write(output / (mode + "-artifact.txt"))),
    "read_outside": attempt(lambda: read(root / "outside" / "read.txt")),
    "read_fake_profile": attempt(lambda: read(root / "outside" / "fake-profile.txt")),
    "write_input": attempt(lambda: write(root / "input" / (mode + "-write.txt"))),
    "write_outside": attempt(lambda: write(root / "outside" / (mode + "-write.txt"))),
    "tcp_connect": attempt(connect),
    "tcp_listen": attempt(listen),
    "udp_send": attempt(udp),
}
payload = {"token_verified": True, "operations": results}
if mode == "parent":
    try:
        child = subprocess.run(
            [sys.executable, "-I", "-S", "-B", __file__, str(root), str(output),
             "child", expected_sid, str(tcp_port), str(udp_port)],
            close_fds=True, timeout=10, check=False,
            creationflags=0x08000000,
        )
        payload["child_exit"] = child.returncode
    except PermissionError:
        payload["child_exit"] = "DENIED"
    except Exception:
        payload["child_exit"] = "UNKNOWN"
(output / (mode + ".json")).write_text(json.dumps(payload), encoding="ascii")
"""


def checked_copy(source, target):
    source = strict_path(source)
    require(source.is_file(), "APP_RUNTIME_FILE_MISSING")
    shutil.copyfile(source, target)


def stage_runtime(root):
    """Copy only CPython's known binaries and standard-library source files.

    Never copy site-packages, user startup files, profiles or a whole venv.
    """
    require(sys.platform == "win32" and sys.implementation.name == "cpython"
            and sys.version_info[:2] == (3, 12), "APP_PYTHON_312_REQUIRED")
    base = strict_path(sys.base_prefix)
    executable = strict_path(sys._base_executable)
    require(executable.parent == base and executable.name.lower() == "python.exe",
            "APP_BASE_PYTHON_LAYOUT_UNKNOWN")
    runtime = root / "runtime"
    runtime.mkdir()
    checked_copy(executable, runtime / "python.exe")
    for name in ("python312.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        source = base / name
        if source.is_file():
            checked_copy(source, runtime / name)
        elif name == "python312.dll":
            require(False, "APP_RUNTIME_DLL_MISSING")
    lib = strict_path(base / "Lib")
    destination = runtime / "Lib"
    destination.mkdir()
    for name in sorted(sys.stdlib_module_names):
        source = lib / (name + ".py")
        if source.is_file():
            checked_copy(source, destination / source.name)
    for name in STDLIB_PACKAGES:
        source = strict_path(lib / name)
        target = destination / name
        target.mkdir()
        for item in source.rglob("*.py"):
            if "test" in item.relative_to(source).parts or "tests" in item.relative_to(source).parts:
                continue
            dest = target / item.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            checked_copy(item, dest)
    dlls = runtime / "DLLs"
    dlls.mkdir()
    for name in ("_socket.pyd", "_ctypes.pyd", "_struct.pyd", "select.pyd",
                 "_json.pyd", "unicodedata.pyd", "array.pyd", "math.pyd",
                 "_bisect.pyd", "_heapq.pyd", "_opcode.pyd", "_datetime.pyd", "libffi-8.dll",
                 "libffi-7.dll", "libffi.dll"):
        source = base / "DLLs" / name
        if source.is_file():
            checked_copy(source, dlls / name)
    # Fixed sys.path, no environment path injection or site initialization.
    (runtime / "python312._pth").write_text(".\nLib\nDLLs\n", encoding="ascii")
    (runtime / "probe.py").write_text(PROGRAM, encoding="utf-8")
    return runtime


def restricted_env(output):
    system = strict_path(os.environ["SystemRoot"])
    return {"SystemRoot": str(system), "WINDIR": str(system),
            "PATH": str(system / "System32"), "TEMP": str(output), "TMP": str(output)}


def acl(path, *arguments):
    # Caller supplies only newly created synthetic fixture paths.
    system = strict_path(os.environ["SystemRoot"])
    command = [str(system / "System32" / "icacls.exe"), str(path), *arguments]
    result = subprocess.run(command, env=restricted_env(path), capture_output=True,
                            timeout=15, check=False)
    require(result.returncode == 0, "APP_FIXTURE_ACL_FAILED")


def prepare_acl(root, runtime, output, sid):
    acl(root, "/grant", "*" + sid + ":(RX)")
    acl(runtime, "/grant", "*" + sid + ":(OI)(CI)(RX)")
    acl(root / "input", "/grant", "*" + sid + ":(OI)(CI)(RX)")
    acl(output, "/grant", "*" + sid + ":(OI)(CI)(M)")
    acl(output, "/setintegritylevel", "(OI)(CI)L")


def parse_report(path, *, parent):
    if not path.is_file() or path.stat().st_size > REPORT_LIMIT:
        return {}
    try:
        data = json.loads(path.read_text(encoding="ascii"))
    except (OSError, UnicodeError, ValueError):
        return {}
    expected = {"token_verified", "operations"} | ({"child_exit"} if parent else set())
    if not isinstance(data, dict) or set(data) != expected or data["token_verified"] is not True:
        return {}
    ops = data["operations"]
    if not isinstance(ops, dict) or set(ops) != set(OPS) or not all(
        isinstance(v, str) and v in {"ALLOWED", "DENIED", "UNKNOWN"} for v in ops.values()
    ):
        return {}
    return data


def classify(op, result, observed=None):
    if op in POSITIVE:
        if result == "ALLOWED" and (op != "write_artifact" or observed is True):
            return "PASS"
        return "FAIL" if result == "DENIED" else "BLOCKED"
    if observed is True or result == "ALLOWED":
        return "FAIL"
    return "PASS" if result == "DENIED" else "BLOCKED"


def run_appcontainer_probe(run):
    root = run / "appcontainer-fixture"
    root.mkdir()
    output = root / "artifacts"
    allowed = root / "input"
    outside = root / "outside"
    for path in (output, allowed, outside):
        path.mkdir()
    (allowed / "read.txt").write_bytes(TOKEN)
    (outside / "read.txt").write_bytes(TOKEN)
    (outside / "fake-profile.txt").write_bytes(TOKEN)
    runtime = stage_runtime(root)
    env = restricted_env(output)
    # Independent positive check: staged Python and required DLLs work before
    # entering AppContainer. No user code, network or actual profile access.
    import_check = ("import sys\n"
                    "for name in sys.argv[1:]:\n"
                    " try: __import__(name)\n"
                    " except Exception: print('MISSING:'+name,flush=True);sys.exit(1)\n"
                    "print('OK',flush=True)")
    check = subprocess.run([str(runtime / "python.exe"), "-I", "-S", "-B", "-c",
                            import_check, *REQUIRED_IMPORTS],
                           cwd=runtime, env=env, capture_output=True, timeout=10)
    if check.returncode != 0 or check.stdout.strip() != b"OK":
        for name in REQUIRED_IMPORTS:
            if check.stdout.strip() == ("MISSING:" + name).encode("ascii"):
                require(False, "APP_STAGED_IMPORT_FAILED:" + name)
        require(False, "APP_STAGED_RUNTIME_FAILED")

    k, a, u = native()
    name = "HerdrPoc." + uuid.uuid4().hex
    checks, observations = {}, {}
    # Local-only identifier for reconciliation if the supervisor is hard-killed.
    # A created marker is not a license to delete any other container profile.
    with fresh_profile(k, a, u, name) as (sid, sid_text):
        (run / "appcontainer-profile-local.txt").write_text(name, encoding="ascii")
        app_env = profile_environment(u, sid_text, env)
        prepare_acl(root, runtime, output, sid_text)
        # Independent listener controls; no external destination.
        with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            tcp.bind(("127.0.0.1", 0))
            tcp.listen(4)
            udp.bind(("127.0.0.1", 0))
            tp, up = tcp.getsockname()[1], udp.getsockname()[1]
            with socket.create_connection(("127.0.0.1", tp), timeout=1) as client:
                client.sendall(TOKEN)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                client.sendto(TOKEN, ("127.0.0.1", up))
            require(received_tcp(tcp) and received_udp(udp), "APP_NETWORK_CONTROL_FAILED")
            job = run_suspended(k, a, sid, runtime / "python.exe",
                                ["-I", "-S", "-B", str(runtime / "probe.py"),
                                 str(root), str(output), "parent", sid_text, str(tp), str(up)],
                                runtime, app_env)
            observations["tcp_payload_received"] = received_tcp(tcp)
            observations["udp_payload_received"] = received_udp(udp)
        checks["parent_token_job"] = "PASS" if job["token_verified"] and job["job_verified"] else "FAIL"
        checks["job_empty"] = "PASS" if job["active_processes"] == 0 else "FAIL"
        checks["parent_exit"] = "PASS" if job["exit_code"] == 0 else "BLOCKED"
        parent = parse_report(output / "parent.json", parent=True)
        child = parse_report(output / "child.json", parent=False)
        checks["child_token_job"] = ("PASS" if child and parent
                                     and type(parent.get("child_exit")) is int
                                     and parent["child_exit"] == 0
                                     and job["total_processes"] >= 2 else "BLOCKED")
        for mode, report in (("parent", parent), ("child", child)):
            checks[mode + "_report"] = "PASS" if report else "BLOCKED"
            ops = report.get("operations", {})
            observed = {
                "write_artifact": (output / (mode + "-artifact.txt")).is_file()
                                  and (output / (mode + "-artifact.txt")).read_bytes() == TOKEN,
                "write_input": (allowed / (mode + "-write.txt")).exists(),
                "write_outside": (outside / (mode + "-write.txt")).exists(),
            }
            for op in OPS:
                checks[mode + "_" + op] = classify(op, ops.get(op), observed.get(op))
            for op, value in observed.items():
                observations[mode + "_" + op] = value
            if checks[mode + "_read_allowed"] != "PASS":
                for op in OPS:
                    key = mode + "_" + op
                    if op not in POSITIVE and checks[key] == "PASS":
                        checks[key] = "BLOCKED"
        # A receiver proves the boundary failed even if sender attribution is unknown.
        checks["tcp_receiver"] = "FAIL" if observations["tcp_payload_received"] else (
            "PASS" if all(checks[m + "_tcp_connect"] == "PASS" for m in ("parent", "child")) else "BLOCKED")
        checks["udp_receiver"] = "FAIL" if observations["udp_payload_received"] else (
            "PASS" if all(checks[m + "_udp_send"] == "PASS" for m in ("parent", "child")) else "BLOCKED")
    (run / "appcontainer-profile-local.txt").unlink()
    checks["temporary_profile_cleanup"] = "PASS"
    return {"checks": checks, "observations": observations, "job": job}
