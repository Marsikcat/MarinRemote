"""Opt-in Windows process-loopback smoke test. Only target silent children created here."""
import argparse
import ctypes
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]


def identity(child):
    times = [ctypes.c_ulonglong() for _ in range(4)]
    if not ctypes.windll.kernel32.GetProcessTimes(ctypes.c_void_p(int(child._handle)),
                                                 *(ctypes.byref(t) for t in times)):
        raise ctypes.WinError()
    return f"{child.pid}:{times[0].value}"


def silent_child():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"],
                            creationflags=subprocess.CREATE_NO_WINDOW)


def check(exe, children):
    args = [identity(p) for p in children]
    for count in (1, 2):
        with subprocess.Popen([exe, *args[:count]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as helper:
            deadline = threading.Timer(10, helper.kill)
            deadline.start()
            try:
                samples = helper.stdout.read(3840 * 6)
                assert len(samples) == 3840 * 6
                # Allow one PCM unit of dither per silent source.
                assert max(map(abs, memoryview(samples).cast("h"))) <= count
                if count == 1:
                    helper.stdin.close()
                    assert helper.wait(4) == 0
                else:
                    children[1].terminate()
                    children[1].wait(4)
                    # Drain the output so the helper can observe process termination.
                    helper.stdout.read()
                    assert helper.wait(4) == 3 and children[0].poll() is None
            finally:
                deadline.cancel()
                if helper.poll() is None:
                    helper.kill()
    stale = subprocess.run([exe, f"{children[0].pid}:1"], input=b"", capture_output=True,
                           timeout=7, creationflags=subprocess.CREATE_NO_WINDOW)
    assert stale.returncode != 0 and not stale.stdout
    print("PASS: single source, two-source mix, shutdown on source exit, stale process identity")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", action="store_true", help="use packaged MarinAudio.exe")
    folder = "dist/MarinRemote/_internal" if parser.parse_args().dist else "build"
    with silent_child() as a, silent_child() as b:
        try:
            check(ROOT / folder / "audio" / "MarinAudio.exe", [a, b])
        finally:
            for child in (a, b):
                if child.poll() is None:
                    child.terminate()
