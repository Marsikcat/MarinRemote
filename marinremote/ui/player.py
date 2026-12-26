"""The embedded site gets a native child HWND. The WebView2 host has no network session keys."""
import json
from pathlib import Path
import queue
import subprocess
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget

from ..config import BUNDLE, FROZEN


class Player(QWidget):
    event = Signal(object, dict)

    def __init__(self, folder):
        super().__init__()
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet("background: #16171b;")
        self.setMinimumSize(320, 160)
        self.profile = Path(folder) / "webview"
        self.process = None
        self.commands = None

    def open_file(self, path):
        self._start("local", Path(path).resolve().as_uri())

    def open(self, url):
        self._start("open", url)

    def _start(self, mode, url):
        self.stop()
        folder = BUNDLE / "watch" if FROZEN else BUNDLE / "build" / "watch"
        exe = folder / "MarinPlayer.exe"
        if not exe.exists():
            raise FileNotFoundError("Не найден плеер. Переустановите MarinRemote." if FROZEN else
                                    "Соберите плеер командой venv\\Scripts\\python tools\\watch_player.py")
        proc = subprocess.Popen([str(exe), str(int(self.winId())), str(self.profile)], cwd=folder,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.process, self.commands = proc, queue.Queue(32)
        self.command(mode, url=url)
        for fn in (self._read, self._write):
            threading.Thread(target=fn, args=(proc, self.commands), daemon=True).start()

    def _read(self, proc, commands):
        try:
            with proc.stdout:
                for line in proc.stdout:
                    if len(line) > 16384:
                        break
                    data = json.loads(line)
                    if isinstance(data, dict):
                        self.event.emit(proc, data)
        except (RuntimeError, ValueError, OSError):
            pass
        finally:
            if self.process is proc:
                try:
                    self.event.emit(proc, {"kind": "error"})
                except RuntimeError:
                    pass

    @staticmethod
    def _write(proc, commands):
        try:
            with proc.stdin:
                while True:
                    try:
                        cmd = commands.get(timeout=1)
                    except queue.Empty:
                        if proc.poll() is not None:
                            break
                        continue
                    proc.stdin.write((json.dumps(cmd, allow_nan=False) + "\n").encode())
                    proc.stdin.flush()
                    if cmd["kind"] == "close":
                        break
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def command(self, kind, **fields):
        if self.commands is not None:
            try:
                self.commands.put_nowait(dict(kind=kind, **fields))
            except queue.Full:
                if kind != "resize":
                    self.event.emit(self.process, {"kind": "error"})

    def stop(self):
        proc, self.process = self.process, None
        commands, self.commands = self.commands, None
        if proc:
            try:
                commands.put_nowait({"kind": "close"})
            except queue.Full:
                proc.kill()

    def resizeEvent(self, e):
        self.command("resize")
        super().resizeEvent(e)
