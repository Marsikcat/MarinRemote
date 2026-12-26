"""Only synthetic apps and fake capture devices. The UI never opens an audio endpoint."""
import json
from types import SimpleNamespace as Obj

import pytest
from PySide6.QtCore import Qt

from marinremote import appaudio, audio
from marinremote.appaudio import Application, selection
from marinremote.auth import ResumeTokens
from marinremote.host.audio import AudioService
from marinremote.ui.approve import ApproveDialog
from marinremote.ui.audio_picker import SourcePicker


def rows():
    return [dict(pid=1, created=10, name="Browser.exe", parents=[], playing=False),
            dict(pid=2, created=20, name="Browser.exe", parents=[1], playing=True),
            dict(pid=3, created=20, name="Game.exe", parents=[], playing=False)]


def test_browser_children_and_disjoint_sources():
    apps = appaudio.inventory(json.dumps(rows()))
    assert [a.pid for a in apps] == [1, 3] and apps[0].playing
    with pytest.raises(ValueError):
        selection([*apps, Application(12, 13, "Child", (1,))])
    with pytest.raises(ValueError):
        selection([])
    with pytest.raises(ValueError):
        selection([Application(i+1, 42, str(i)) for i in range(5)])
    assert selection(apps[::-1]) == tuple(apps)


def test_select_apps_when_approving(monkeypatch):
    apps = appaudio.inventory(json.dumps(rows()))
    monkeypatch.setattr(appaudio, "supported", lambda: True)
    monkeypatch.setattr(SourcePicker, "reload", lambda self: self.populate(apps))
    d = ApproveDialog(dict(id=1, key="ab"*32, fp="ABCD-EFGH", name="Test", want=["view", "audio"]))
    seen = []
    d.answered.connect(lambda k, data: seen.append(data))
    assert not d.boxes["audio"].isChecked()
    d.pick_audio.click()
    p = d.findChild(SourcePicker)
    assert not p.ok.isEnabled()
    p.items.item(0).setCheckState(Qt.Checked)
    p.search.setText("game")
    assert p.items.item(0).isHidden()
    p.items.item(1).setCheckState(Qt.Checked)
    p.ok.click()
    assert d.boxes["audio"].isChecked()
    d._allow()
    assert seen[0]["audio_apps"] == tuple(apps) and "audio" in seen[0]["rights"]


def test_selection_is_scoped_to_session_and_never_falls_back(monkeypatch):
    apps = selection(appaudio.inventory(json.dumps(rows())))
    packets = []

    class Device:
        def __init__(self, *args):
            self.emit, self.fail = args[-2:]
            self.stopped = False

        def start(self):
            pass

        def stop(self):
            self.stopped = True
    monkeypatch.setattr(appaudio, "AppCapture", Device)
    monkeypatch.setattr(audio, "Capture", Device)
    monkeypatch.setattr(audio, "send", lambda conn, sid, kind, body: packets.append((sid, body)))
    core = Obj(sessions={}, tokens=ResumeTokens(), net=Obj(call=lambda fn, *args: fn(*args)), _changed=lambda: None)
    service = AudioService(core)
    tokens = {}
    for sid, source in [("A", apps), ("B", None), ("C", apps)]:
        s = Obj(sid=sid, conn=1, flow=Obj(), caps=["audio.opus"], has=lambda right: True,
                audio_apps=source, post=lambda msg: None)
        core.sessions[sid] = s
        tokens[sid] = core.tokens.issue(sid, ["audio"], sid)
        service.on_message(s, {"t": "audio.listen", "on": True, "audio_apps": []})
    assert len(service.sources) == 2
    filtered = service.sources[apps]
    filtered.emit(b"game")
    service.source.emit(b"desktop")
    assert packets == [("A", b"game"), ("C", b"game"), ("B", b"desktop")]
    service.select("C", apps[:1])
    assert core.tokens.use("C", tokens["C"])["audio_apps"] == apps[:1]
    filtered.fail("gone")
    filtered.emit(b"late")
    service.source.emit(b"private")
    assert filtered.stopped and core.sessions["A"].audio_apps == ()
    assert packets[3:] == [("B", b"private")]
    assert core.tokens.use("A", tokens["A"])["audio_apps"] == ()
    service.select("A", None)
    assert len(service.sources) == 2
    service.select("A", ())
    for s in core.sessions.values():
        service.session_ended(s)
    assert not service.sources
