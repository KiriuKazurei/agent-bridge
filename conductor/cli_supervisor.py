"""Observe one attempt's cancellation file independently of the MCP process."""
import os
import ctypes
from contextlib import contextmanager
from pathlib import Path
import signal
import subprocess
import sys


def supervised_command(marker, command):
    return [getattr(sys, "_base_executable", sys.executable), "-I", str(Path(__file__).resolve()), str(marker.resolve()), *command]


@contextmanager
def worker_group(marker, command):
    kwargs = dict(stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr)
    if os.name != "nt":
        with subprocess.Popen(command, start_new_session=True, **kwargs) as worker:
            yield worker, lambda: os.killpg(worker.pid, signal.SIGKILL)
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    job = ctypes.c_void_p(handle)
    try:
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


def run(marker, command):
    stopped = marker.with_suffix(".stopped")
    if marker.exists():
        stopped.touch()
        return 1
    with worker_group(marker, command) as (worker, terminate):
        while True:
            try:
                code = worker.wait(timeout=0.1)
                if marker.exists():
                    stopped.touch()
                return code
            except subprocess.TimeoutExpired:
                if not marker.exists():
                    continue
            try:
                terminate()
            except ProcessLookupError:
                pass
            code = worker.wait()
            stopped.touch()
            return code


if __name__ == "__main__":
    if sys.argv[1] == "--join-job":
        # Join before launching the CLI so even its earliest children belong
        # to this attempt. Only this helper inherits the private job handle.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        job = ctypes.c_void_p(int(sys.argv[2]))
        if not kernel.AssignProcessToJobObject(job, ctypes.c_void_p(-1)):
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(job)
        if Path(sys.argv[3]).exists():
            sys.exit(1)
        sys.exit(subprocess.call(sys.argv[4:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))
    sys.exit(run(Path(sys.argv[1]), sys.argv[2:]))
