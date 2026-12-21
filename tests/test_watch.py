import pytest

from marinremote import protocol as P
from marinremote.watch import Inbox, Media, Room, checked, links, public_url

URL = "https://example.org/a?v=2#t=40"
KEY = "17" * 12


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "file:///C:/test.mp4", "http://example.org", "https://localhost/a",
    "https://user:pass@example.org", "https://example.org\\@host.com", "https://192.168.10.1",
    "https://[::1]/", "https://127.1", "https://127.0x01", "https://intranet.local/path",
    "https://site.test:1234", "https://a.com\n/abc", "https://a.com/\u202e", "https://a.com/%\ud800",
    "https://a.com/" + "a" * 4100, None, {},
])
def test_untrusted_message_is_not_a_browser_command(url):
    assert public_url(url) is None
    assert checked(dict(t="watch", op="offer", url=url, id=KEY)) is None


def test_links_in_chat_and_bounded_messages():
    assert list(links(f"Фильм {URL} и ещё https://пример.рф/a.")) == [URL, "https://xn--e1afmkfd.xn--p1ai/a"]
    assert checked(dict(t="watch", op="chat", text=" окно ", cookie="secret")) == dict(
        t="watch", op="chat", text="окно")
    assert not checked(dict(t="watch", op="chat", text="a"*4097))
    assert not checked(dict(t="watch", op="navigate", url=URL, id=KEY))
    assert not checked(dict(t="watch", op="state", seq=1, id=KEY, at=float("nan"), playing=True, rate=1))
    assert not checked(dict(t="watch", op="state", seq=1, id=KEY, at=1, playing=1, rate=1))
    inbox = Inbox()
    assert sum(bool(inbox.take(dict(t="watch", op="chat", text="hello"))) for _ in range(100)) == 40


def test_session_cannot_request_chat_with_desktop_or_pairing():
    assert P.clean_rights(["watch", "control"]) == []
    assert P.clean_rights(["watch"]) == ["watch"]
    assert P.needed_right("watch") == "watch"
    hello = P.make_hello("peer", ["watch"], "0.6.0")
    for bad in (dict(hello, want=["watch", "files"]), dict(hello, pair={"commit": "11"*32})):
        with pytest.raises(ValueError):
            P.check_hello(bad)


def test_refusal_stale_invitation_and_simultaneous_offers():
    sent, events = [], []
    room = Room(sent.append, lambda *e: events.append(e))
    room.offer(URL)
    old = sent[-1]["id"]
    room.answer(False)
    room.receive(dict(op="accept", id=old))
    assert not room.active
    room.offer(URL)
    room.receive(dict(op="offer", id=KEY, url=URL))
    assert events[-1] == ("invite", URL)
    room.receive(dict(op="accept", id=KEY))  # peer cannot accept its own proposal
    assert not room.active and all(e[0] != "open" for e in events)
    room.answer(True)
    assert events[-1] == ("open", URL)
    room.receive(dict(op="stop", id=old))
    assert room.active == KEY


def test_play_pause_seek_drift_and_no_feedback_after_remote_changes():
    now, outgoing, events = [100.0], [], []
    room = Room(outgoing.append, lambda *e: events.append(e), clock=lambda: now[0])
    room.receive(dict(op="offer", id=KEY, url=URL))
    room.answer(True)
    state = dict(op="state", id=KEY, playing=True, at=20, rate=1, seq=1)
    room.receive(state, rtt=200)
    now[0] += 2
    room.sample(dict(at=0, playing=False, rate=1, duration=3600))
    assert events[-1] == ("apply", Media(22.1, True))
    room.sample(dict(at=22.1, playing=True, rate=1, duration=3600))
    assert [m["op"] for m in outgoing] == ["accept"]
    now[0] += 0.3
    room.sample(dict(at=22.4, playing=False, rate=1, duration=3600))
    assert outgoing[-1]["op"] == "state" and not outgoing[-1]["playing"]
    assert outgoing[-1]["seq"] == 2
    room.control(10)
    assert outgoing[-1]["at"] == 32.4
    room.receive(dict(state, op="tick", at=100))
    assert events[-1][1] == Media(32.4, False)
    room.receive(dict(state, at=60, seq=4))
    room.sample(dict(at=60, playing=True, rate=1, duration=3600))
    room.receive(dict(state, op="tick", seq=4, at=60.3))
    assert events[-1][1].at == 60
    room.receive(dict(state, op="tick", seq=4, at=62))
    assert events[-1][1].at == 62
    room.stop()
    room.receive(dict(state, seq=5))
    assert events[-1][0] == "stop" and not room.active


def test_autoplay_only_after_accept_and_rapid_controls():
    now, sent, events = [10.0], [], []
    room = Room(sent.append, lambda *e: events.append(e), clock=lambda: now[0])
    room.offer(URL)
    key = sent[-1]["id"]
    assert not events or all(name != "open" for name, _ in events)
    room.receive(dict(op="accept", id=key))
    room.sample(dict(at=5, playing=False, rate=1, duration=60))
    assert events[-1] == ("apply", Media(5, True))
    assert sent[-1]["playing"] and sent[-1]["seq"] == 1
    room.control(10)
    room.control(10)
    room.control()
    assert events[-1] == ("apply", Media(25, False))
    room.receive(dict(op="sync", id=key))
    assert sent[-1]["at"] == 25 and not sent[-1]["playing"]
    room.sample(dict(at=25, playing=False, rate=1, duration=60))
    assert room.expected is None
    room.loading()
    room.sample(dict(at=0, playing=False, rate=1, duration=90))
    assert not sent[-1]["playing"]


def test_live_media_no_absolute_seeks_and_browser_blocks_autoplay():
    now, sent, events = [10.0], [], []
    room = Room(sent.append, lambda *e: events.append(e), clock=lambda: now[0])
    room.receive(dict(op="offer", id=KEY, url=URL))
    room.answer(True)
    room.sample(dict(at=1000, playing=True, rate=1, duration=0))
    state = dict(op="state", id=KEY, at=10, rate=1, playing=True, seq=1)
    room.receive(state)
    room.control(10)
    assert events[-1] == ("open", URL)
    room.receive(dict(state, playing=False, seq=2))
    room.sample(dict(at=1000, playing=False, rate=1, duration=0))
    assert room.expected is None
    room.receive(dict(state, seq=3))
    now[0] += 2
    room.sample(dict(at=1000, playing=False, rate=1, duration=0))
    assert events[-1] == ("blocked", None)
    pause = checked(sent[-1])
    assert pause["hold"] and not pause["playing"] and pause["seq"] == 4
    # A click on the site's own play button resumes both parties.
    now[0] += 0.2
    room.sample(dict(at=1000.2, playing=True, rate=1, duration=0))
    assert sent[-1]["playing"] and sent[-1]["seq"] == 5 and "hold" not in sent[-1]
