"""Bounded native Windows launcher for the dedicated pilot worker.

No arbitrary shell or process execution interface. The trusted parent creates
the Python worker suspended, associates the private job, then resumes it.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import os
import subprocess
import sys

from .dedicated_job import (
    bind_kernel, ExtendedLimits, JOB_EXTENDED_LIMIT, KILL_ON_CLOSE,
    limit_flags_valid, query, wait_count,
)
from .dedicated_registry import require
from .dedicated_adapter import REPOSITORY, native_id
from .dedicated_policy import child_env, strict_path
from .dedicated_projects import CONFIG_ENV, config_path
from .dedicated_trace import event

TIMEOUT_MS = 180000
CREATE_FLAGS = 0x00000004 | 0x00000400 | 0x08000000


class StartupInfo(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
        ("lpTitle", W.LPWSTR),
        *[(name, W.DWORD) for name in (
            "dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars",
            "dwYCountChars", "dwFillAttribute", "dwFlags")],
        ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
        ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE),
        ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE),
    ]


class ProcessInfo(C.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


BOOT = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
        "from herdr_bridge.dedicated_pilot import worker_entry; "
        "raise SystemExit(worker_entry(sys.argv[1:]))")


def native():
    k = bind_kernel()
    for name, arguments, result in [
        ("CreateProcessW", [W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p,
                             W.BOOL, W.DWORD, C.c_void_p, W.LPCWSTR,
                             C.POINTER(StartupInfo), C.POINTER(ProcessInfo)], W.BOOL),
        ("ResumeThread", [W.HANDLE], W.DWORD),
        ("WaitForSingleObject", [W.HANDLE, W.DWORD], W.DWORD),
        ("GetExitCodeProcess", [W.HANDLE, C.POINTER(W.DWORD)], W.BOOL),
        ("TerminateProcess", [W.HANDLE, W.UINT], W.BOOL),
    ]:
        function = getattr(k, name)
        function.argtypes, function.restype = arguments, result
    return k


def worker_command(agent, run_id, mode):
    native_id(run_id)
    require(mode in {"check", "run"}, "PILOT_MODE_INVALID")
    executable = strict_path(sys.executable)
    return [str(executable), "-I", "-B", "-c", BOOT, str(REPOSITORY),
            agent.agent_id, run_id, mode]


def run_worker(agent, run_id, mode):
    require(os.name == "nt", "PILOT_WINDOWS_REQUIRED")
    command = worker_command(agent, run_id, mode)
    env = child_env(os.environ, agent.profile)
    # Only the trusted local config location is propagated to the worker;
    # child_env used by the SDK strips this variable again.
    env[CONFIG_ENV] = str(config_path())
    event("SUPERVISOR_ENV", "inspect",
          parent_has_herdr_vars=any(k.upper().startswith(("HERDR_", "HC_"))
                                     and k != CONFIG_ENV for k in os.environ),
          worker_has_herdr_vars=any(k.upper().startswith(("HERDR_", "HC_"))
                                     and k != CONFIG_ENV for k in env))
    block = C.create_unicode_buffer(
        "\0".join(k + "=" + env[k] for k in sorted(env, key=str.upper)) + "\0\0")
    k = native()
    job = k.CreateJobObjectW(None, None)
    require(bool(job), "PILOT_JOB_CREATE_FAILED")
    info = ProcessInfo()
    assigned = False
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = KILL_ON_CLOSE
        require(bool(k.SetInformationJobObject(job, JOB_EXTENDED_LIMIT, C.byref(limits),
                     C.sizeof(limits))), "PILOT_JOB_LIMIT_FAILED")
        actual = query(k, job, JOB_EXTENDED_LIMIT, ExtendedLimits)
        require(limit_flags_valid(actual.BasicLimitInformation.LimitFlags),
                "PILOT_JOB_LIMIT_MISMATCH")
        startup = StartupInfo()
        startup.cb = C.sizeof(startup)
        cmd = C.create_unicode_buffer(subprocess.list2cmdline(command))
        created = k.CreateProcessW(command[0], cmd, None, None, False,
                                   CREATE_FLAGS, block, str(REPOSITORY),
                                   C.byref(startup), C.byref(info))
        if not created:
            event("SUPERVISOR_CREATE", "fail", winerror=C.get_last_error())
        require(bool(created), "PILOT_WORKER_CREATE_FAILED")
        event("SUPERVISOR_CREATE", "pass")
        require(bool(k.AssignProcessToJobObject(job, info.hProcess)),
                "PILOT_JOB_ASSIGN_FAILED")
        assigned = True
        member = W.BOOL()
        require(bool(k.IsProcessInJob(info.hProcess, job, C.byref(member))) and
                bool(member.value), "PILOT_JOB_MEMBERSHIP_MISSING")
        event("SUPERVISOR_JOB", "pass", member=True)
        require(k.ResumeThread(info.hThread) == 1, "PILOT_WORKER_RESUME_FAILED")
        require(k.WaitForSingleObject(info.hProcess, TIMEOUT_MS) == 0,
                "PILOT_WORKER_TIMEOUT_OR_WAIT_FAILED")
        status = W.DWORD()
        require(bool(k.GetExitCodeProcess(info.hProcess, C.byref(status))),
                "PILOT_WORKER_EXIT_UNKNOWN")
        counts = wait_count(k, job, lambda n: n == 0, 5)
        event("SUPERVISOR_JOB", "exit", active_processes=int(counts.ActiveProcesses),
              returncode=int(status.value))
        require(counts.ActiveProcesses == 0, "PILOT_JOB_NOT_EMPTY")
        return int(status.value)
    finally:
        if assigned:
            k.TerminateJobObject(job, 79)
        elif info.hProcess:
            k.TerminateProcess(info.hProcess, 79)
        k.CloseHandle(job)
        if info.hProcess:
            k.WaitForSingleObject(info.hProcess, 5000)
            k.CloseHandle(info.hProcess)
        if info.hThread:
            k.CloseHandle(info.hThread)
