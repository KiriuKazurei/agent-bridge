"""Observe one attempt's cancellation file and optional owner liveness independently of the MCP process."""

from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

if os.name == "nt":
    from ctypes import wintypes

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _SYNCHRONIZE = 0x00100000
    _WAIT_TIMEOUT = 0x00000102

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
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

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def _kernel32():
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, wintypes.UINT]
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        return kernel


def supervised_command(marker, command, owner_pid=0):
    return [
        getattr(sys, "_base_executable", sys.executable),
        "-I",
        str(Path(__file__).resolve()),
        str(marker.resolve()),
        str(int(owner_pid or 0)),
        *command,
    ]


def _write_exit_record(marker: Path, exit_code: int, reason: str) -> None:
    exit_path = marker.with_suffix(".exit.json")
    tmp_path = exit_path.with_suffix(".json.tmp")
    payload = {
        "exit_code": int(exit_code),
        "finished_at": time.time(),
        "reason": str(reason),
    }
    try:
        exit_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, exit_path)
    except OSError:
        pass


class _OwnerWatcher:
    """Track whether an attached owner process is still alive."""

    def __init__(self, owner_pid: int):
        self.owner_pid = int(owner_pid)
        self._handle = None
        self._kernel = None
        self._dead_on_init = False
        if os.name == "nt":
            self._kernel = _kernel32()
            handle = self._kernel.OpenProcess(_SYNCHRONIZE, False, self.owner_pid)
            if not handle:
                self._dead_on_init = True
            else:
                self._handle = ctypes.c_void_p(handle)
        else:
            self._initial_ppid = os.getppid()

    def alive(self) -> bool:
        if os.name == "nt":
            if self._dead_on_init or not self._handle:
                return False
            res = self._kernel.WaitForSingleObject(self._handle, 0)
            return res == _WAIT_TIMEOUT
        if self.owner_pid == self._initial_ppid:
            return os.getppid() == self.owner_pid
        try:
            os.kill(self.owner_pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def close(self) -> None:
        if os.name == "nt" and self._handle and self._kernel:
            self._kernel.CloseHandle(self._handle)
            self._handle = None


@contextmanager
def _owner_context(owner_pid: int):
    if owner_pid <= 0:
        yield None
        return
    watcher = _OwnerWatcher(owner_pid)
    try:
        yield watcher
    finally:
        watcher.close()


@contextmanager
def worker_group(marker, command):
    kwargs = dict(stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
    if os.name != "nt":
        with subprocess.Popen(command, start_new_session=True, **kwargs) as worker:
            yield worker, lambda: os.killpg(worker.pid, signal.SIGKILL)
        return
    kernel = _kernel32()
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    job = ctypes.c_void_p(handle)
    try:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

        os.set_handle_inheritable(handle, True)
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})
        args = [sys.executable, "-I", __file__, "--join-job", str(handle), str(marker), *command]

        def terminate():
            if not kernel.TerminateJobObject(job, 1):
                raise ctypes.WinError(ctypes.get_last_error())

        with subprocess.Popen(args, startupinfo=startup, **kwargs) as worker:
            yield worker, terminate
    finally:
        kernel.CloseHandle(job)


def run(marker: Path, owner_pid: int, command: list[str]) -> int:
    stopped = marker.with_suffix(".stopped")

    def finish(code: int, reason: str) -> int:
        if reason in {"cancelled", "owner_exited"}:
            try:
                stopped.touch()
            except OSError:
                pass
        _write_exit_record(marker, code, reason)
        return code

    with _owner_context(owner_pid) as owner:
        if marker.exists():
            return finish(1, "cancelled")
        if owner is not None and not owner.alive():
            return finish(1, "owner_exited")

        with worker_group(marker, command) as (worker, terminate):
            while True:
                try:
                    code = worker.wait(timeout=0.1)
                    return finish(code, "cancelled" if marker.exists() else "exited")
                except subprocess.TimeoutExpired:
                    pass
                if marker.exists():
                    reason = "cancelled"
                elif owner is not None and not owner.alive():
                    reason = "owner_exited"
                else:
                    continue
                try:
                    terminate()
                except (ProcessLookupError, OSError):
                    pass
                code = worker.wait()
                return finish(code, reason)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--join-job":
        # Join before launching the CLI so even its earliest children belong
        # to this attempt. Only this helper inherits the private job handle.
        kernel = _kernel32()
        job = ctypes.c_void_p(int(sys.argv[2]))
        if not kernel.AssignProcessToJobObject(job, ctypes.c_void_p(-1)):
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(job)
        if Path(sys.argv[3]).exists():
            sys.exit(1)
        sys.exit(subprocess.call(sys.argv[4:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))
    sys.exit(run(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3:]))
