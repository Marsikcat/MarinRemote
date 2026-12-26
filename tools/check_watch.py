"""Opt-in Windows smoke test. Two local chats play MDN's sample movie through real WebView2."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PAGE = "https://interactive-examples.mdn.mozilla.net/pages/tabbed/video.html"
DIRECT = "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4"


def test_movie(path):
    import av
    with av.open("testsrc2=size=480x270:rate=24:duration=12", format="lavfi") as src, av.open(str(path), "w") as out:
        stream = out.add_stream("libx264", rate=24)
        stream.width, stream.height, stream.pix_fmt = 480, 270, "yuv420p"
        stream.options = {"preset": "ultrafast"}
        for frame in src.decode(video=0):
            out.mux(stream.encode(frame))
        out.mux(stream.encode())


def check(folder, url, packaged):
    os.environ["MARINREMOTE_DATA"] = str(folder)
    os.environ["QT_QPA_PLATFORM"] = "windows"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from marinremote.config import Settings
    from marinremote.host.core import Approver, HostCore
    from marinremote.host.watch import WatchService
    from marinremote.journal import Journal
    from marinremote.net import Node
    from marinremote.ui import player
    from marinremote.ui.bridge import HostBridge
    from marinremote.ui.watch_window import WatchWindow

    if packaged:
        player.FROZEN = True
        player.BUNDLE = ROOT / "dist" / "MarinRemote" / "_internal"

    class AllowChat(Approver):
        async def ask(self, request):
            assert request["want"] == ["watch"]
            return dict(allow=True, rights=["watch"])

    app = QApplication([])
    windows = []

    def show(*args, **kwargs):
        win = WatchWindow(*args, **kwargs)
        windows.append(win)
        win.setAttribute(Qt.WA_ShowWithoutActivating, True)
        win.move(-12000, -12000)
        win.show()
        win.move(-12000, -12000)
        return win

    def wait(step, ready, timeout=12):
        deadline = time.monotonic() + timeout
        while not ready():
            app.processEvents()
            if time.monotonic() >= deadline:
                raise TimeoutError((step, [(w.status.text(), w.media_status.text(), w.room.last) for w in windows]))
            time.sleep(0.01)
        print("OK", step, flush=True)

    a, b = Settings(folder / "a"), Settings(folder / "b")
    host, guest = (Node(s.secret_key, port=0, mode="lan", bind_host="127.0.0.1", lan=False) for s in (a, b))
    host.start()
    guest.start()
    bridge = HostBridge()
    core = HostCore(a, host, Journal(folder / "journal"), AllowChat(), events=bridge)
    service = WatchService(core)
    core.services.append(service)
    try:
        g = show(b, guest, {"id": host.id, "addrs": [f"127.0.0.1:{host.port}"]})
        wait("connected", lambda: g.live and core.sessions)
        sid = next(iter(core.sessions))
        h = show(a, host, {"id": guest.id}, service=service, sid=sid)
        bridge.watch.connect(lambda key, msg: h.receive(msg) if key == sid else None)
        if url:
            g.edit.setText(url)
            g.watch_now.click()
            wait("message and invitation", lambda: h.invite.isVisible() and h.messages.count() > 1)
            assert not g.player.process and not h.player.process
            h.accept.click()
        else:
            from unittest.mock import patch
            from PySide6.QtWidgets import QFileDialog
            path = folder / "Тест со звёздами.mp4"
            test_movie(path)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                assert g._local_movie()
                wait("local file invitation", h.invite.isVisible)
                assert not g.player.process and not h.player.process
                h.accept.click()
        wait("both playing", lambda: all(w.room.last and w.room.last.playing for w in windows), 30)
        processes = [w.player.process for w in windows]
        h.play.click()
        wait("pause", lambda: all(not w.room.last.playing for w in windows))
        h.room.control(2 - h.room.last.at)
        wait("seek", lambda: all(abs(w.room.last.at - 2) < 0.3 for w in windows))
        g.play.click()
        wait("resume", lambda: all(w.room.last.playing and w.room.last.at > 2.6 for w in windows))
        g.room.stop()
        wait("players closed", lambda: not h.room.active and all(p.poll() is not None for p in processes))
        assert g.live and h.live
    finally:
        for win in windows:
            win.close()
        core.shutdown()
        guest.stop()
        host.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", action="store_true", help="use the packaged player")
    parser.add_argument("--direct", action="store_true", help="use a direct MP4 instead of an HTML page")
    parser.add_argument("--local", action="store_true", help="use two local copies of a generated test pattern")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="marinremote-watch-", ignore_cleanup_errors=True) as tmp:
        check(Path(tmp), None if args.local else DIRECT if args.direct else PAGE, args.dist)
