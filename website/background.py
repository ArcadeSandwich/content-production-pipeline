"""Keep the website running on Windows without a window: pythonw -m website.background

For a Task Scheduler task that starts when the person logs in. If the website stops, it is started
again after a few seconds. Its messages are in website.log in the private folder .content-pipeline.
Unlike website.autoupdate it never downloads anything. Extra options go to the website, e.g. --port 8080.
"""
import argparse
import ctypes
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = Path.home() / ".content-pipeline" / "website.log"
BIGGEST_LOG = 5 * 1024 * 1024


def taken(port):
    """Windows lets two programs share a port by accident, so look first."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        return True
    except OSError:
        return False


def stop_together():
    """When this program ends, Windows also ends the website it started. Otherwise that would stay behind."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = ctypes.c_void_p
    job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))   # stays open as long as this program runs
    limits = ctypes.create_string_buffer(144)                    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000       # KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, limits, len(limits))
            and kernel.AssignProcessToJobObject(job, ctypes.c_void_p(kernel.GetCurrentProcess()))):
        raise ctypes.WinError(ctypes.get_last_error())


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8080)
    args, options = parser.parse_known_args()
    python = Path(sys.executable).with_name("python.exe")   # not pythonw: that one has no messages to save
    LOG.parent.mkdir(exist_ok=True)
    stop_together()
    while True:
        if not taken(args.port):
            if LOG.exists() and LOG.stat().st_size > BIGGEST_LOG:
                LOG.replace(LOG.with_suffix(".old.log"))
            with open(LOG, "ab") as log:
                log.write(time.strftime("\n%Y-%m-%d %H:%M:%S Starting the website\n").encode())
                log.flush()
                subprocess.run([python, "-m", "website", "--port", str(args.port), *options], cwd=ROOT,
                               stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(5)


if __name__ == "__main__":
    main()
