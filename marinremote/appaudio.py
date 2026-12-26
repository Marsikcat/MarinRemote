"""Host-only application identities and isolated WASAPI capture. Never serialized on the wire."""
from dataclasses import dataclass
import json
import subprocess
import sys
import time

from . import audio
from .config import BUNDLE, FROZEN
from .winapi import tie_to_us

EXE = (BUNDLE if FROZEN else BUNDLE / "build") / "audio" / "MarinAudio.exe"
MAX_APPS = 4


def supported():
    return sys.platform == "win32" and sys.getwindowsversion().build >= 20348 and EXE.is_file()


@dataclass(frozen=True)
class Application:
    pid: int
    created: int
    name: str
    parents: tuple = ()
    playing: bool = False

    @property
    def key(self):
        return self.pid, self.created


def inventory(data):
    items = [Application(row["pid"], row["created"], row["name"][:100], tuple(row["parents"]), row["playing"])
             for row in json.loads(data)]
    # A browser's output is frequently rendered by a separate audio service child.
    active = {pid for app in items if app.playing for pid in (app.pid, *app.parents)}
    roots = {item.pid: item for item in items}
    result = []
    for app in items:
        if any(pid in roots and roots[pid].name == app.name and roots[pid].created <= app.created
               for pid in app.parents):
            continue
        result.append(Application(app.pid, app.created, app.name, app.parents, app.pid in active))
    return sorted(result, key=lambda a: (not a.playing, a.name.casefold(), a.pid))


def selection(apps):
    if not 1 <= len(apps) <= MAX_APPS:
        raise ValueError(f"Выберите от 1 до {MAX_APPS} приложений.")
    ids = {app.pid for app in apps}
    if len(ids) != len(apps) or any(ids.intersection(app.parents) for app in apps):
        raise ValueError("Одно приложение уже входит в другое. Выберите только родительское.")
    return tuple(sorted(apps, key=lambda a: a.pid))


class AppCapture(audio.Device):
    """One PCM mix per identical selection. No automatic fallback to desktop loopback."""
    def __init__(self, apps, emit, fail):
        super().__init__(fail)
        self.apps, self.emit = selection(apps), emit
        self.proc = None

    def stop(self):
        super().stop()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass

    def _run(self):
        import av
        import numpy as np
        p = None
        try:
            if not supported():
                raise OSError("Application loopback unavailable")
            codec = audio.encode_context()
            if self.stopped.is_set():
                return
            p = self.proc = subprocess.Popen(
                [str(EXE), *(f"{a.pid}:{a.created}" for a in self.apps)], cwd=EXE.parent,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            tie_to_us(p)
            seq = int(time.monotonic() * 50)
            while not self.stopped.is_set():
                buf = p.stdout.read(audio.SAMPLES * 4)
                if len(buf) != audio.SAMPLES * 4:
                    raise OSError("Application audio stopped")
                stamp = time.perf_counter_ns() // 1000
                pcm = np.frombuffer(buf, dtype=np.int16).reshape(1, -1)
                frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="stereo")
                frame.sample_rate = audio.RATE
                for packet in codec.encode(frame):
                    if not self.stopped.is_set():
                        self.emit(audio.packet(seq, stamp, bytes(packet)))
                    seq += 1
        except Exception as exc:
            if not self.stopped.is_set():
                self.fail(type(exc).__name__)
        finally:
            self.stop()
            if p is not None:
                p.stdin.close()
                p.stdout.close()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            self.proc = None
