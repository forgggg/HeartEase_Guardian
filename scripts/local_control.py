"""Control only the local supervisor holding this checkout's file lock (POSIX)."""
import os
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

RUN = Path(__file__).resolve().parents[1] / ".run"


def _open(name):
    RUN.mkdir(mode=0o700, exist_ok=True)
    info = RUN.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise RuntimeError("请检查 .run 目录所属用户与写权限。")
    fd = os.open(RUN / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        os.close(fd)
        raise RuntimeError("运行文件异常，请检查 .run 目录。")
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "r+b", buffering=0)


def _lock(control):
    import fcntl

    try:
        fcntl.flock(control, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def supervisor():
    if os.name != "posix":
        yield lambda: False
        return
    with _open("supervisor.lock") as control:
        if not _lock(control):
            raise RuntimeError("本目录已有统一启动器运行。")
        # Kernel releases the lock on exit. A stale file never identifies a PID.
        control.truncate(0)
        yield lambda: os.fstat(control.fileno()).st_size > 0


def request_stop(timeout=55):
    with _open("supervisor.lock") as control:
        if _lock(control):
            print("本目录没有受管理的服务，未停止其他进程。")
            return 0
        control.write(b"stop")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _lock(control):
                print("本次启动的服务均已停止。")
                return 0
            time.sleep(0.15)
    raise RuntimeError("等待停止超时，请查看 .run/stack.log。")


def background(script):
    # A private pipe signals success only after internal authorization probes.
    read_fd, write_fd = os.pipe()
    try:
        with _open("stack.log") as log:
            log.seek(0, os.SEEK_END)
            proc = subprocess.Popen(
                [sys.executable, str(script)], start_new_session=True, pass_fds=(write_fd,),
                env=dict(os.environ, CF_READY_PIPE=str(write_fd)),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
    except BaseException:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)
    try:
        with os.fdopen(read_fd, "rb") as pipe:
            if pipe.read(1) == b"1":
                return
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait()
        raise
    proc.wait()
    raise RuntimeError("启动失败，请检查 .run/stack.log。")
