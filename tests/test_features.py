import asyncio
from types import SimpleNamespace as Obj

import av
import numpy as np
import pytest

from marinremote import audio
from marinremote import protocol as P
from marinremote.auth import ResumeTokens
from marinremote.host.audio import AudioService
from marinremote.images import valid
from marinremote.media import choices, wire_codec
from marinremote.party import Party, from_link, invite_link, room_id
from marinremote.ui.profile import magic_packet
from marinremote.ui.watch_features import video_id
from marinremote.viewer.sync import snapshot
from marinremote.watch import Room, checked


def test_opus_round_trip_and_buffer():
    ctx = audio.encode_context()
    pcm = np.zeros((1, 1920), dtype=np.int16)
    pcm[:, 10:50] = 1000
    f = av.AudioFrame.from_ndarray(pcm, format="s16", layout="stereo")
    f.sample_rate = 48000
    payload = bytes(ctx.encode(f)[0])
    body = audio.packet(1, 55000, payload)
    assert audio.unpack(body) == (1, 55000, payload)
    assert audio.unpack(body[:5]) is None
    decoded = audio.decode_context().decode(av.Packet(payload))
    assert decoded[0].samples == 960 and decoded[0].sample_rate == 48000
    jitter = audio.JitterBuffer()
    jitter.put((2, 20000, b"second"), 1.0)
    jitter.put((1, 0, b"first"), 1.01)
    assert jitter.pop(1.02) is None
    assert jitter.pop(1.1) == b"first"
    assert jitter.pop(1.11) == b"second"
    jitter.put((1, 0, b"late"), 1.12)
    assert jitter.pop(1.2) is None
    jitter.put((3, 0, payload), 1.22)
    assert jitter.pop(1.6) is None


def test_no_audio_without_capability_and_explicit_grant(monkeypatch):
    active = []
    class Fake:
        def __init__(self, *args):
            pass

        def start(self):
            active.append(self)

        def stop(self):
            active.remove(self)
    monkeypatch.setattr(audio, "Capture", Fake)
    svc = AudioService(Obj())
    s = Obj(sid="xyz", caps=[], flow=Obj(audio=False), has=lambda r: r in s.rights, rights=[])
    listen = dict(t="audio.listen", on=True)
    svc.on_message(s, listen)
    s.rights = ["audio"]
    svc.on_message(s, listen)
    assert not active
    s.caps = ["audio.opus"]
    svc.on_message(s, listen)
    assert len(active) == 1
    s.rights = []
    svc.rights_changed(s, ["audio"])
    assert not active and not svc.listeners


def test_negotiation_and_media():
    assert choices({}, []) == ["h264"]
    assert choices({"codec": "hevc"}, ["av1", "hevc"]) == ["hevc", "h264"]
    assert wire_codec("av1_nvenc") == "av1"
    assert wire_codec("hevc_amf") == "hevc"
    assert P.needed_right("audio.listen") == "audio"
    assert len(magic_packet("20:22:33:44:55:66")) == 102
    with pytest.raises(ValueError):
        magic_packet("invalid")
    assert not valid(b"not png")


def test_room_isolation_and_late_join():
    organizer, a, b = [], [], []
    party = Party(organizer.append)
    party.join(Obj(sid="a", name="A", post=a.append))
    req = dict(t="watch", op="offer", url="https://example.org/a", id=room_id())
    party.route(req, "a")
    assert not party.offer
    party.route(req)
    party.route(dict(t="watch", op="accept", id=req["id"]), "a")
    assert organizer[-1]["op"] == "accept"
    party.join(Obj(sid="b", name="B", post=b.append))
    assert b[-1] == req
    state = dict(t="watch", op="state", id=req["id"], at=12, rate=1, playing=True, seq=1)
    party.route(state)
    assert a[-1] == state and b[-1] == req
    party.route(dict(t="watch", op="accept", id=req["id"]), "b")
    assert organizer[-1]["op"] == "sync"
    party.route(state, "a")
    assert b[-1] == req and organizer[-1]["op"] == "sync"
    newer = dict(state, seq=2)
    party.route(newer, "a")
    assert b[-1] == newer
    party.leave("a")
    party.route(dict(t="watch", op="chat", text="late"), "a")
    assert organizer[-1]["op"] == "roster"
    assert checked(dict(t="watch", op="playlist", items=["file:///bad"])) is None
    assert checked(dict(t="watch", op="react", emoji="🔥"))


def test_only_organizer_can_control_and_resume_does_not_restore_muted_voice():
    guest, organizer = [], []
    party = Party(organizer.append)
    peer = Obj(sid="guest", key="abc", caps=["watch.policy"], name="guest", post=guest.append)
    party.join(peer)
    party.moderate("locked", None, True)
    party.moderate("host_only", None, True)
    party.moderate("muted", "guest", True)
    assert party.can_enter("abc", True) and not party.can_enter("abc")
    k = room_id()
    party.route(dict(t="watch", op="offer", url="https://example.org/a", id=k))
    party.route(dict(t="watch", op="accept", id=k), "guest")
    party.route(dict(t="watch", op="state", id=k, at=10, rate=1, playing=True, seq=1), "guest")
    assert organizer[-1]["op"] == "accept" and party.sequence == 0
    party.leave("guest")
    peer.sid = "new"
    party.join(peer)
    assert [msg for msg in guest if msg["op"] == "policy"][-1]["muted"]
    assert all("details" not in msg for msg in guest)


def test_resume_token_is_scoped_to_room():
    token = room_id()
    link = invite_link(Obj(id="ab"*32, addr={}), token)
    assert from_link(link) == token
    store = ResumeTokens()
    key = store.issue("k", ["watch"], "s", room=token)
    assert not store.use("k", key, room=room_id())
    assert store.use("k", key, room=token)["sid"] == "s"


def test_hold_on_buffering_then_resume():
    now, sent = [12.0], []
    r = Room(sent.append, lambda *args: None, clock=lambda: now[0])
    r.active = room_id()
    media = dict(at=9, playing=True, rate=1, duration=120)
    r.sample(media)
    r.sample(dict(media, waiting=True))
    now[0] += 1.2
    r.sample(dict(media, waiting=True))
    assert sent[-1]["hold"] and not sent[-1]["playing"]
    r.sample(media)
    assert sent[-1]["playing"]


def test_local_match_no_path_and_folder_snapshot(tmp_path):
    a = tmp_path / "private.mp4"
    a.write_bytes(b"fixture")
    b = tmp_path / "other.webm"
    b.write_bytes(a.read_bytes())
    assert video_id(a) == video_id(b) and "private" not in video_id(a)
    b.write_bytes(b"different")
    assert video_id(a) != video_id(b)
    (tmp_path / "a.mrpart").touch()
    assert len(snapshot(tmp_path)) == 2


def test_text_and_image_order_across_streams():
    from marinremote.images import send_text, accept_text
    out = []
    sender = Obj(rights=["clipboard"], image_serial=1, post=out.append)
    target = Obj(last_image=1)
    send_text(sender, "new")
    assert accept_text(target, out[0])
    assert target.last_image == 2
    target.last_image = 3
    assert not accept_text(target, out[0])


def test_content_adjustment_preserves_budget():
    from marinremote.host.video import auto_params
    text, movie = auto_params(2, False), auto_params(2, True)
    assert text["h"] is None and movie["h"] == 1080
    assert text["fps"] == 30 and movie["fps"] == 60
    assert text["kbps"] == movie["kbps"]


def test_speakers_have_independent_voice_limits():
    s = Obj()
    assert all(audio.voice_allowed(s, n) for _ in range(60) for n in range(7))
    assert not all(audio.voice_allowed(s, 1) for _ in range(20))
    assert audio.voice_allowed(s, 2)


def test_no_waiter_after_disconnect():
    from marinremote.connection import SessionTasks
    async def verify():
        tasks = SessionTasks(Obj(spawn=asyncio.create_task))
        for _ in range(50):
            tasks.start(asyncio.sleep(600))
        await tasks.finish()
        assert not tasks.tasks
    asyncio.run(verify())
