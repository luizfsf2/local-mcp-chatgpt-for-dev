"""P08.3 native Windows launcher. Only the fixed synthetic probe uses it."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import subprocess
from pathlib import Path
from contextlib import contextmanager

from sdk_poc_policy import require
from sdk_poc_windows_job import (
    Accounting, ExtendedLimits, JOB_BASIC_ACCOUNTING, JOB_EXTENDED_LIMIT,
    KILL_ON_CLOSE, bind_kernel, limit_flags_valid, query, wait_count,
)

SECURITY_CAPABILITIES_ATTRIBUTE = 0x00020009
CREATE_FLAGS = 0x00080000 | 0x00000004 | 0x00000400 | 0x08000000
TOKEN_QUERY = 8
TOKEN_IS_APPCONTAINER = 29
TOKEN_CAPABILITIES = 30
TOKEN_APPCONTAINER_SID = 31


class SecurityCapabilities(C.Structure):
    _fields_ = [("AppContainerSid", C.c_void_p), ("Capabilities", C.c_void_p),
                ("CapabilityCount", W.DWORD), ("Reserved", W.DWORD)]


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


class StartupInfoEx(C.Structure):
    _fields_ = [("StartupInfo", StartupInfo), ("lpAttributeList", C.c_void_p)]


class ProcessInformation(C.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


def bind(dll, signatures):
    for name, args, result in signatures:
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
    return dll


def native():
    k = bind_kernel()
    bind(k, [
        ("InitializeProcThreadAttributeList", [C.c_void_p, W.DWORD, W.DWORD,
                                               C.POINTER(C.c_size_t)], W.BOOL),
        ("UpdateProcThreadAttribute", [C.c_void_p, W.DWORD, C.c_size_t,
                                        C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p], W.BOOL),
        ("DeleteProcThreadAttributeList", [C.c_void_p], None),
        ("CreateProcessW", [W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL,
                             W.DWORD, C.c_void_p, W.LPCWSTR, C.c_void_p,
                             C.POINTER(ProcessInformation)], W.BOOL),
        ("ResumeThread", [W.HANDLE], W.DWORD),
        ("WaitForSingleObject", [W.HANDLE, W.DWORD], W.DWORD),
        ("GetExitCodeProcess", [W.HANDLE, C.POINTER(W.DWORD)], W.BOOL),
        ("TerminateProcess", [W.HANDLE, W.UINT], W.BOOL),
        ("LocalFree", [C.c_void_p], C.c_void_p),
    ])
    a = bind(C.WinDLL("advapi32", use_last_error=True), [
        ("OpenProcessToken", [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)], W.BOOL),
        ("GetTokenInformation", [W.HANDLE, C.c_int, C.c_void_p, W.DWORD,
                                  C.POINTER(W.DWORD)], W.BOOL),
        ("EqualSid", [C.c_void_p, C.c_void_p], W.BOOL),
        ("ConvertSidToStringSidW", [C.c_void_p, C.POINTER(C.c_void_p)], W.BOOL),
        ("FreeSid", [C.c_void_p], C.c_void_p),
    ])
    u = bind(C.WinDLL("userenv", use_last_error=True), [
        ("CreateAppContainerProfile", [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR,
                                       C.c_void_p, W.DWORD, C.POINTER(C.c_void_p)], C.c_long),
        ("DeleteAppContainerProfile", [W.LPCWSTR], C.c_long),
        ("GetAppContainerFolderPath", [W.LPCWSTR, C.POINTER(C.c_void_p)], C.c_long),
    ])
    return k, a, u


def ok(value, code):
    require(bool(value), code)


@contextmanager
def fresh_profile(k, a, u, name):
    # Never reuse an existing profile; no network exemptions are installed.
    sid = C.c_void_p()
    require(u.CreateAppContainerProfile(name, name, name, None, 0,
                                       C.byref(sid)) == 0 and sid.value,
            "APPCONTAINER_PROFILE_CREATE_FAILED")
    text = C.c_void_p()
    try:
        ok(a.ConvertSidToStringSidW(sid, C.byref(text)), "APP_SID_STRING_FAILED")
        yield sid, C.wstring_at(text)
    finally:
        if text.value:
            k.LocalFree(text)
        a.FreeSid(sid)
        require(u.DeleteAppContainerProfile(name) == 0, "APP_PROFILE_CLEANUP_FAILED")


def profile_environment(u, sid_text, base):
    """Resolve the new container's own local-data folder through Windows."""
    path = C.c_void_p()
    require(u.GetAppContainerFolderPath(sid_text, C.byref(path)) == 0 and path.value,
            "APP_PROFILE_FOLDER_FAILED")
    ole = bind(C.WinDLL("ole32", use_last_error=True),
               [("CoTaskMemFree", [C.c_void_p], None)])
    try:
        folder = Path(C.wstring_at(path))
        require(folder.is_absolute(), "APP_PROFILE_FOLDER_INVALID")
        env = dict(base)
        env.update(LOCALAPPDATA=str(folder), APPDATA=str(folder),
                   USERPROFILE=str(folder), TEMP=str(folder / "Temp"),
                   TMP=str(folder / "Temp"))
        return env
    finally:
        ole.CoTaskMemFree(path)


def token_info(a, token, cls):
    size = W.DWORD()
    a.GetTokenInformation(token, cls, None, 0, C.byref(size))
    require(0 < size.value <= 65536, "APP_TOKEN_INFO_SIZE")
    buffer = C.create_string_buffer(size.value)
    ok(a.GetTokenInformation(token, cls, buffer, size.value, C.byref(size)),
       "APP_TOKEN_INFO_FAILED")
    return buffer


def verify_token(k, a, process, sid):
    token = W.HANDLE()
    ok(a.OpenProcessToken(process, TOKEN_QUERY, C.byref(token)), "APP_TOKEN_OPEN_FAILED")
    try:
        flag = token_info(a, token, TOKEN_IS_APPCONTAINER)
        caps = token_info(a, token, TOKEN_CAPABILITIES)
        sid_info = token_info(a, token, TOKEN_APPCONTAINER_SID)
        require(W.DWORD.from_buffer(flag).value == 1, "APP_TOKEN_NOT_CONTAINER")
        require(W.DWORD.from_buffer(caps).value == 0, "APP_TOKEN_CAPABILITIES_PRESENT")
        actual = C.c_void_p.from_buffer(sid_info).value
        require(bool(actual) and bool(a.EqualSid(actual, sid)), "APP_TOKEN_SID_MISMATCH")
    finally:
        k.CloseHandle(token)


def environment_block(env):
    # Unicode environment, with no inherited host credentials or SDK profile.
    require(all(isinstance(k, str) and isinstance(v, str) and
                k and "=" not in k and "\0" not in k and "\0" not in v
                for k, v in env.items()), "APP_ENV_INVALID")
    return C.create_unicode_buffer(
        "\0".join(k + "=" + env[k] for k in sorted(env, key=str.upper)) + "\0\0"
    )


def run_suspended(k, a, sid, executable, arguments, cwd, env):
    """Create with no inherited handles, verify containment before resume."""
    job = k.CreateJobObjectW(None, None)
    ok(job, "APP_JOB_CREATE_FAILED")
    info = ProcessInformation()
    attributes = None
    initialized = False
    assigned = False
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = KILL_ON_CLOSE
        ok(k.SetInformationJobObject(job, JOB_EXTENDED_LIMIT, C.byref(limits),
                                     C.sizeof(limits)), "APP_JOB_LIMIT_FAILED")
        actual = query(k, job, JOB_EXTENDED_LIMIT, ExtendedLimits)
        require(limit_flags_valid(actual.BasicLimitInformation.LimitFlags),
                "APP_JOB_LIMIT_MISMATCH")
        size = C.c_size_t()
        k.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
        require(0 < size.value <= 65536, "APP_ATTRIBUTE_SIZE")
        attributes = C.create_string_buffer(size.value)
        ok(k.InitializeProcThreadAttributeList(attributes, 1, 0, C.byref(size)),
           "APP_ATTRIBUTE_INIT_FAILED")
        initialized = True
        capabilities = SecurityCapabilities(sid, None, 0, 0)
        ok(k.UpdateProcThreadAttribute(attributes, 0, SECURITY_CAPABILITIES_ATTRIBUTE,
                                       C.byref(capabilities), C.sizeof(capabilities),
                                       None, None), "APP_ATTRIBUTE_SECURITY_FAILED")
        startup = StartupInfoEx()
        startup.StartupInfo.cb = C.sizeof(startup)
        startup.lpAttributeList = C.cast(attributes, C.c_void_p)
        cmd = C.create_unicode_buffer(subprocess.list2cmdline([str(executable), *arguments]))
        block = environment_block(env)
        created = k.CreateProcessW(str(executable), cmd, None, None, False, CREATE_FLAGS,
                                   block, str(cwd), C.byref(startup), C.byref(info))
        if not created:
            error = C.get_last_error()
            require(False, f"APP_PROCESS_CREATE_FAILED:WIN32_{error}")
        ok(k.AssignProcessToJobObject(job, info.hProcess), "APP_JOB_ASSIGN_FAILED")
        assigned = True
        member = W.BOOL()
        ok(k.IsProcessInJob(info.hProcess, job, C.byref(member)), "APP_JOB_QUERY_FAILED")
        require(bool(member.value), "APP_JOB_MEMBERSHIP_MISSING")
        verify_token(k, a, info.hProcess, sid)
        require(k.ResumeThread(info.hThread) == 1, "APP_RESUME_FAILED")
        require(k.WaitForSingleObject(info.hProcess, 25000) == 0, "APP_PROCESS_TIMEOUT")
        status = W.DWORD()
        ok(k.GetExitCodeProcess(info.hProcess, C.byref(status)), "APP_EXIT_QUERY_FAILED")
        accounting = wait_count(k, job, lambda n: n == 0, 3)
        return {"exit_code": int(status.value),
                "total_processes": int(accounting.TotalProcesses),
                "active_processes": int(accounting.ActiveProcesses),
                "token_verified": True, "job_verified": True}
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
        if initialized:
            k.DeleteProcThreadAttributeList(attributes)
