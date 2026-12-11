"""Windows Job Object PoC, restricted to a fixed synthetic workload.

No admin actions, firewall changes, SDK authentication or user commands.
The trusted Python worker waits for a gate before spawning its one child.
This demonstrates process containment, not network or filesystem isolation.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time

from .dedicated_policy import require

KILL_ON_CLOSE = 0x2000
BREAKAWAY_MASK = 0x0800 | 0x1000
JOB_EXTENDED_LIMIT = 9
JOB_BASIC_ACCOUNTING = 1
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WORKER = r"""
import subprocess, sys, time
if sys.stdin.readline().strip() != "HERDR_JOB_GO":
    raise SystemExit(2)
child = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
time.sleep(60)
"""


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IOCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", BasicLimits),
        ("IoInfo", IOCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class Accounting(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


def bind_kernel():
    require(os.name == "nt", "WINDOWS_JOB_REQUIRED")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int,
                                     ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
        "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "IsProcessInJob": ([wintypes.HANDLE, wintypes.HANDLE,
                            ctypes.POINTER(wintypes.BOOL)], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes = arguments
        function.restype = result
    return kernel


def check(ok, code):
    require(bool(ok), code)


def limit_flags_valid(flags):
    return bool(flags & KILL_ON_CLOSE) and not bool(flags & BREAKAWAY_MASK)


def query(kernel, job, information_class, structure):
    value = structure()
    check(kernel.QueryInformationJobObject(job, information_class,
          ctypes.byref(value), ctypes.sizeof(value), None), "JOB_QUERY_FAILED")
    return value


def wait_count(kernel, job, predicate, timeout):
    deadline = time.monotonic() + timeout
    while True:
        count = query(kernel, job, JOB_BASIC_ACCOUNTING, Accounting)
        if predicate(count.ActiveProcesses):
            return count
        require(time.monotonic() < deadline, "JOB_ACCOUNTING_TIMEOUT")
        time.sleep(0.05)


def run_job_probe(env, cwd):
    kernel = bind_kernel()
    job = kernel.CreateJobObjectW(None, None)  # private, unnamed, noninheritable
    check(job, "JOB_CREATE_FAILED")
    worker = None
    assigned = False
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = KILL_ON_CLOSE
        check(kernel.SetInformationJobObject(job, JOB_EXTENDED_LIMIT,
              ctypes.byref(limits), ctypes.sizeof(limits)), "JOB_LIMIT_FAILED")
        actual = query(kernel, job, JOB_EXTENDED_LIMIT, ExtendedLimits)
        require(limit_flags_valid(actual.BasicLimitInformation.LimitFlags),
                "JOB_LIMIT_MISMATCH")
        # Use the base interpreter: the Windows venv redirector may create
        # another process before the trusted worker reaches its stdin gate.
        base_python = getattr(sys, "_base_executable", None)
        require(bool(base_python) and os.path.isabs(base_python)
                and os.path.isfile(base_python), "BASE_PYTHON_UNKNOWN")
        worker = subprocess.Popen(
            [base_python, "-I", "-S", "-c", WORKER], cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, close_fds=True,
        )
        process = kernel.OpenProcess(
            PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
            False, worker.pid)
        check(process, "JOB_OPEN_WORKER_FAILED")
        try:
            check(kernel.AssignProcessToJobObject(job, process), "JOB_ASSIGN_FAILED")
            assigned = True
            member = wintypes.BOOL()
            check(kernel.IsProcessInJob(process, job, ctypes.byref(member)),
                  "JOB_MEMBERSHIP_QUERY_FAILED")
            require(bool(member.value), "JOB_MEMBERSHIP_MISSING")
        finally:
            kernel.CloseHandle(process)
        # The fixed trusted script cannot spawn before membership confirmation.
        worker.stdin.write("HERDR_JOB_GO\n")
        worker.stdin.flush()
        worker.stdin.close()
        before = wait_count(kernel, job, lambda n: n >= 2, 10)
        check(kernel.TerminateJobObject(job, 79), "JOB_TERMINATE_FAILED")
        after = wait_count(kernel, job, lambda n: n == 0, 10)
        require(worker.wait(timeout=5) == 79, "JOB_WORKER_EXIT_MISMATCH")
        return {
            "kill_on_close_configured": True,
            "breakaway_disabled": True,
            "worker_membership_confirmed": True,
            "active_before_termination": int(before.ActiveProcesses),
            "active_after_termination": int(after.ActiveProcesses),
            "worker_exit_confirmed": True,
        }
    finally:
        # Last handle closure is the fallback for this private job only.
        if assigned:
            kernel.TerminateJobObject(job, 79)
        kernel.CloseHandle(job)
        if worker is not None:
            if worker.stdin and not worker.stdin.closed:
                worker.stdin.close()
            if worker.poll() is None:
                # If assignment failed the trusted worker never received GO.
                worker.kill()
            worker.wait(timeout=5)
