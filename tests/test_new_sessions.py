"""Real loopback endpoints, scripted approvals, synthetic video and no desktop or microphone."""
import time
from types import SimpleNamespace as Obj

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from marinremote import audio
from marinremote.config import Settings
from marinremote.host.audio import AudioService
from marinremote.host.clipboard import ClipboardService
from marinremote.host.core import Approver, HostCore
from marinremote.host.video import VideoService
from marinremote.host.watch import WatchService
from marinremote.images import ImageClient, send_image
from marinremote.journal import Journal
from marinremote.net import Node
from marinremote.party import room_id
from marinremote.ui.bridge import HostBridge
from marinremote.ui.player import Player
from marinremote.ui.watch_window import WatchWindow
from marinremote.viewer.session import ViewerSession
from mobile.client import Mobile


class Allow(Approver):
    async def ask(self, request):
        return dict(allow=True, rights=request["want"])


def wait(cond, deadline=12):
    until = time.monotonic() + deadline
    while not cond():
        assert time.monotonic() < until, "timeout"
        QApplication.processEvents()
        time.sleep(.015)


def pair(tmp, n=2):
    profiles = [Settings(tmp / str(i)) for i in range(n)]
    nodes = [Node(s.secret_key, port=0, mode="lan", bind_host="127.0.0.1", lan=False) for s in profiles]
    for node in nodes:
        node.start()
    bridge = HostBridge()
    core = HostCore(profiles[0], nodes[0], Journal(tmp / "log"), Allow(), events=bridge)
    target = dict(id=nodes[0].id, addrs=[f"127.0.0.1:{nodes[0].port}"])
    return profiles, nodes, core, target, bridge


def shutdown(core, nodes):
    core.shutdown()
    for node in nodes[::-1]:
        node.stop()


def test_room_three_endpoints_separate_consent_and_voice(tmp_path, monkeypatch):
    ps, nodes, core, target, bridge = pair(tmp_path, 3)
    svc = WatchService(core)
    core.services.append(svc)
    token = room_id()
    svc.create(token)
    wait(lambda: token in core.rooms)
    opened = []
    monkeypatch.setattr(Player, "open", lambda self, url: opened.append(self))
    org = WatchWindow(ps[0], nodes[0], dict(id=nodes[0].id, room=token), service=svc, sid="room:"+token)
    bridge.watch.connect(lambda sid, data: org.receive(data))
    a, b = [WatchWindow(ps[i], nodes[i], dict(target, room=token)) for i in (1, 2)]
    try:
        wait(lambda: a.live and b.live and len(org.members) == 2)
        assert not a.mic and not b.mic and not org.mic
        a.room.chat("hello")
        wait(lambda: b.messages.count() == 2 and org.messages.count() == 2)
        a._queue_url("https://example.org/movie")
        wait(lambda: bool(org.queue_urls) and bool(b.queue_urls))
        org._play_next()
        wait(lambda: a.room.pending and b.room.pending)
        a.room.answer(True)
        wait(lambda: len(opened) == 2)
        assert b.player not in opened
        b.room.answer(True)
        wait(lambda: len(opened) == 3)
        heard = []
        b.voice_packet.connect(heard.append)
        nodes[1].net.call(a.voice_client.send, audio.packet(1, 1, b"synthetic"))
        wait(lambda: heard)
        assert audio.unpack(heard[0][1:]) == (1, 1, b"synthetic")
        org.room.stop()
        wait(lambda: not a.room.active and not b.room.active)
    finally:
        for w in (a, b, org):
            w.close()
        shutdown(core, nodes)


def test_organizer_policies_and_room_lock(tmp_path):
    ps, nodes, core, target, bridge = pair(tmp_path, 3)
    svc = WatchService(core)
    core.services.append(svc)
    token = room_id()
    svc.create(token)
    wait(lambda: token in core.rooms)
    org = WatchWindow(ps[0], nodes[0], dict(id=nodes[0].id, room=token), service=svc, sid="room:"+token)
    bridge.watch.connect(lambda sid, data: org.receive(data))
    a = WatchWindow(ps[1], nodes[1], dict(target, room=token))
    b = None
    try:
        wait(lambda: a.live and org.details)
        org._people()
        org.people.actions()[0].trigger()
        org.people.actions()[1].trigger()
        wait(lambda: org.locked and not a.room.can_control)
        first = org.details[0]
        svc.moderate(token, "muted", first["sid"], True)
        wait(lambda: not a.mic_btn.isEnabled() and a.voice_muted)
        a._post(dict(t="watch", op="policy", locked=False, muted=False, host_only=False))
        a.room.chat("hello")
        wait(lambda: org.messages.count() == 2)
        assert not a.room.can_control and org.locked
        b = WatchWindow(ps[2], nodes[2], dict(target, room=token))
        wait(lambda: b.session.state == "closed")
        assert b.session.detail["auth"] == "room_locked"
        org._queue_url("https://example.org/one")
        org._queue_url("https://example.org/two")
        org._edit_queue(1)
        wait(lambda: a.queue_urls == ["https://example.org/two", "https://example.org/one"])
        org._edit_queue(0)
        wait(lambda: a.queue_urls == ["https://example.org/two"])
        svc.moderate(token, "remove", first["sid"])
        wait(lambda: not org.members and not a.live)
        assert nodes[1].id in core.rooms[token].removed
    finally:
        for w in (a, b, org):
            if w:
                w.close()
        shutdown(core, nodes)


def test_touch_viewer_receives_h264_without_control(tmp_path):
    ps, nodes, core, target, bridge = pair(tmp_path)
    svc = VideoService(core, monitors=lambda: [dict(id=0, dev="test", x=0, y=0, primary=True,
                                                       w=640, h=360, test=True, name="Test")], encoder="x264")
    core.services.append(svc)
    phone = Mobile(nodes[1])
    try:
        phone.connect_target(target, False)
        wait(lambda: phone.frames, 25)
        assert not phone.action({"op": "status"})["control"]
        frame = phone.frame()
        assert frame[8] == 1 and frame[9:12] == b"\0\0\0"
        assert not phone.inputs and phone.monitors
    finally:
        phone.close()
        shutdown(core, nodes)


def test_two_simultaneous_monitors_and_diagnostics(tmp_path):
    from marinremote.ui.session_window import SessionWindow
    profiles, nodes, core, target, _ = pair(tmp_path)
    displays = [dict(id=i, dev=f"test{i}", x=i*640, y=0, primary=not i,
                     w=640 if not i else 480, h=360, test=True, name=f"Test {i}") for i in range(2)]
    svc = VideoService(core, monitors=lambda: displays, encoder="x264")
    core.services.append(svc)
    win = SessionWindow(profiles[1], nodes[1], target, ["view"])
    try:
        win.show()
        wait(lambda: win.rx.frames and win.extra_btn.isVisible(), 20)
        win._show_monitor(1)
        second = win.extra_monitors[1]
        wait(lambda: second.rx.frames and len(win.session.flow.history) > 1, 25)
        assert win.rx.size == (640, 360) and second.rx.size == (480, 360)
        assert len(core.sessions) == 2 and all(s.rights == ["view"] for s in core.sessions.values())
        win.stats_btn.click()
        wait(lambda: win.diagnostic.plot.samples)
        assert win.diagnostic.plot.samples[-1].down > 0
        second.close()
        wait(lambda: len(svc.entries) == 1 and not win.extra_monitors)
        previous = win.rx.frames
        wait(lambda: win.rx.frames > previous)
    finally:
        win.close()
        shutdown(core, nodes)


def test_selected_apps_pcm_over_quic_until_source_closes(tmp_path, monkeypatch):
    """Synthetic helper pipes and a memory-only speaker. Real Opus and QUIC."""
    import io
    import threading

    import av
    import numpy as np

    from marinremote import appaudio

    apps = (appaudio.Application(41, 101, "Film.exe"), appaudio.Application(43, 102, "Game.exe"))
    calls, heard, errors = [], [], []
    ended = threading.Event()
    pcm = np.zeros((audio.SAMPLES, 2), dtype=np.int16)
    pcm[120:240, :] = 7000

    class Pipe:
        def read(self, size):
            assert size == pcm.nbytes
            return b"" if ended.wait(.02) else pcm.tobytes()

        def close(self):
            ended.set()

    def launch(args, **kw):
        calls.append(args[1:])
        return Obj(stdin=io.BytesIO(), stdout=Pipe(), poll=lambda: 3 if ended.is_set() else None,
                   terminate=ended.set, wait=lambda timeout: 3)

    async def choose(self, request):
        return dict(allow=True, rights=request["want"], audio_apps=apps, remember="contact")

    monkeypatch.setattr(Allow, "ask", choose)
    monkeypatch.setattr(appaudio, "supported", lambda: True)
    monkeypatch.setattr(appaudio, "subprocess", Obj(Popen=launch, PIPE=1, DEVNULL=2, CREATE_NO_WINDOW=0))
    monkeypatch.setattr(appaudio, "tie_to_us", lambda p: None)
    monkeypatch.setattr(audio.Capture, "start", lambda self: errors.append("desktop"))
    monkeypatch.setattr(audio.Playback, "start", lambda self: self)
    monkeypatch.setattr(audio.Playback, "feed", lambda self, body: heard.append(body))
    ps, nodes, core, target, bridge = pair(tmp_path)
    svc = AudioService(core)
    core.services.append(svc)
    session = ViewerSession(nodes[1], target, ["view", "audio"], "guest")
    client = audio.AudioClient(session, errors.append)
    client.enabled = True
    try:
        session.start()
        wait(lambda: len(heard) >= 3)
        assert calls == [["41:101", "43:102"]]
        assert "audio" not in ps[0]["trusted"][nodes[1].id]["rights"]
        decoder = audio.decode_context()
        frames = [frame for data in heard[:3] for frame in decoder.decode(av.Packet(audio.unpack(data)[2]))]
        assert max(float(np.max(np.abs(f.to_ndarray()))) for f in frames) > .01
        ended.set()
        wait(lambda: core.sessions[session.sid].audio_apps == ())
        assert not errors and not svc.sources and session.state == "connected"
    finally:
        ended.set()
        session.stop()
        shutdown(core, nodes)


def test_image_stream_and_desktop_audio(tmp_path, monkeypatch):
    ps, nodes, core, target, bridge = pair(tmp_path)
    incoming, outgoing, voice = [], [], []
    board = Obj(set_image=incoming.append)
    src = AudioService(core)
    core.services.extend([ClipboardService(core, board), src])
    monkeypatch.setattr(audio.Capture, "start", lambda self: self)
    monkeypatch.setattr(audio.Playback, "start", lambda self: self)
    monkeypatch.setattr(audio.Playback, "feed", lambda self, body: voice.append(body))
    session = ViewerSession(nodes[1], target, ["clipboard", "audio"], "guest")
    ImageClient(session, outgoing.append)
    client = audio.AudioClient(session, lambda reason: None)
    client.enabled = True
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img = QImage(32, 32, QImage.Format_RGB32)
    img.fill(0x225599)
    assert img.save(buf, "PNG")
    data = bytes(buf.data())
    try:
        session.start()
        wait(lambda: src.source is not None)
        nodes[1].net.call(send_image, session, data)
        wait(lambda: incoming == [data])
        board.on_image(data)
        wait(lambda: outgoing == [data])
        src.source.emit(audio.packet(1, 1, b"audio"))
        wait(lambda: voice)
        assert voice[0].endswith(b"audio")
        core.set_rights(session.sid, ["clipboard"])
        wait(lambda: not src.source and not client.output)
    finally:
        session.stop()
        shutdown(core, nodes)
