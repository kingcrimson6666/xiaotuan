"""Disposable Linux supervisor. Adopt and reap only the driver and its descendants."""
import ctypes
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time


def terminate(*_):
    raise InterruptedError()


def reap(seconds=3):
    # After the driver exits, its detached browser, zygotes and renderers
    # become *this process's* children. Never enumerate unrelated processes.
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            while os.waitpid(-1,os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return True
        for child in Path("/proc/thread-self/children").read_text().split():
            try:
                # Unreaped children keep their PID reserved, including zombies.
                os.kill(int(child),signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.02)
    return False


def main():
    if sys.platform!="linux" or os.geteuid()==0 or sys.argv[1:] not in (["/opt/pw/playwright/driver/node"],["/opt/pw/playwright/driver/node","--read"]):
        return 3
    if os.environ.get("PA_CHROMIUM")!="/usr/lib/chromium/chromium" or any(
            interface!="lo" for _,interface in socket.if_nameindex()):
        return 3
    parent=os.getppid()
    prctl=ctypes.CDLL(None).prctl
    signal.signal(signal.SIGTERM,terminate)
    if prctl(36,1,0,0,0)!=0 or prctl(1,signal.SIGTERM,0,0,0)!=0 or os.getppid()!=parent:
        return 3
    result=1
    process=None
    try:
        worker=Path(__file__).with_name("browser_worker.cjs")
        command=([sys.executable,"-I","-S","-B",str(worker.with_name("browser_read.py"))]
                 if sys.argv[-1]=="--read" else [sys.argv[1],str(worker)])
        process=subprocess.Popen(command,close_fds=True)
        result=process.wait(timeout=32)
    except (subprocess.TimeoutExpired,InterruptedError):
        result=2
    finally:
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        if process and process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        if not reap():
            result=4
    return result


if __name__=="__main__":
    sys.exit(main())
