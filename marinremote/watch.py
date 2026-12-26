"""A two-person chat and synchronized, locally played media. No browser data on the wire."""
from collections import deque
from dataclasses import dataclass
import re
import secrets
import time
from .party import REACTIONS
from urllib.parse import urlsplit, urlunsplit

MAX_TEXT = 4096
MAX_TIME = 31536000
_ID = re.compile(r"[0-9a-f]{24}")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LINK = re.compile(r'https://[^\s<>"«»]+', re.I)
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\\\s\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def public_url(text):
    """Only explicit HTTPS site links. Show the ASCII host, including IDN punycode, before consent."""
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT or _UNSAFE.search(text):
        return None
    try:
        p = urlsplit(text)
        if p.scheme != "https" or not p.hostname or p.port not in (443, None) or "@" in p.netloc:
            return None
        host = p.hostname.encode("idna").decode("ascii").lower()
        labels = host.split(".")
        if (len(host) > 253 or len(labels) < 2 or not all(_LABEL.fullmatch(s) for s in labels)
                or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", labels[-1])
                or labels[-1] in ("localhost", "internal", "local", "lan", "home", "arpa")):
            return None
        url = urlunsplit(("https", host, p.path, p.query, p.fragment))
        url.encode("utf-8")
        return url if len(url) <= MAX_TEXT else None
    except (UnicodeError, ValueError):
        return None


def links(text):
    for match in _LINK.finditer(text):
        url = public_url(match.group().rstrip(".,!;:"))
        if url:
            yield url


def number(value, lower, upper):
    return type(value) in (float, int) and lower <= value <= upper


@dataclass(frozen=True)
class Media:
    at: float
    playing: bool
    rate: float = 1.0

    @classmethod
    def parse(cls, obj):
        if (isinstance(obj, dict) and number(obj.get("at"), 0, MAX_TIME)
                and type(obj.get("playing")) is bool and number(obj.get("rate"), 0.25, 4)):
            return cls(obj["at"], obj["playing"], obj["rate"])

    def after(self, elapsed):
        pos = self.at + (max(0, elapsed) * self.rate if self.playing else 0)
        return Media(min(pos, MAX_TIME), self.playing, self.rate)

    def differs(self, other, tolerance):
        return (self.playing != other.playing or abs(self.rate - other.rate) > 0.01
                or abs(self.at - other.at) > tolerance)


def checked(msg):
    """Rebuild only recognized fields. The protocol cannot carry script, browser or OS commands."""
    if not isinstance(msg, dict) or msg.get("t") != "watch":
        return None
    op = msg.get("op")
    if op == "react" and msg.get("emoji") in REACTIONS:
        return dict(t="watch", op=op, emoji=msg["emoji"])
    if op == "enqueue" and (url := public_url(msg.get("url"))):
        return dict(t="watch", op=op, url=url)
    if op == "playlist":
        items = msg.get("items")
        if isinstance(items, list) and len(items) <= 16 and all(public_url(u) for u in items):
            return dict(t="watch", op=op, items=[public_url(u) for u in items])
    if op == "policy":
        if all(type(msg.get(k)) is bool for k in ("host_only", "locked", "muted")):
            return dict(t="watch", op=op, locked=msg["locked"], host_only=msg["host_only"], muted=msg["muted"])
        return None
    if op == "roster":
        names = msg.get("names")
        if isinstance(names, list) and len(names) <= 6 and all(isinstance(n, str) for n in names):
            return dict(t="watch", op=op, names=[n[:24] for n in names])
    if op == "chat":
        body = msg.get("text")
        if isinstance(body, str) and 0 < len(body) <= MAX_TEXT:
            body = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", "", body).strip()
            if body:
                return dict(t="watch", op=op, text=body)
        return None
    key = msg.get("id")
    if not isinstance(key, str) or not _ID.fullmatch(key):
        return None
    msg_out = dict(t="watch", op=op, id=key)
    if op == "offer":
        url = public_url(msg.get("url"))
        if url:
            return dict(msg_out, url=url)
    elif op in ("accept", "decline", "stop", "sync"):
        return msg_out
    elif op in ("state", "tick"):
        media = Media.parse(msg)
        seq = msg.get("seq")
        if media and type(seq) is int and 0 < seq < 2**53:
            if op == "state" and not media.playing and msg.get("hold") is True:
                msg_out["hold"] = True
            return dict(msg_out, seq=seq, **vars(media))
    return None


class Inbox:
    """Bound notifications before crossing to the GUI thread."""
    def __init__(self):
        self.recent = deque()

    def take(self, msg):
        now = time.monotonic()
        while self.recent and self.recent[0] < now - 2:
            self.recent.popleft()
        if len(self.recent) >= 40:
            return None
        self.recent.append(now)
        return checked(msg)


class Room:
    """Both participants control the player. The most recent editor sends periodic sync points."""
    def __init__(self, send, event, host=False, clock=time.monotonic):
        self.send, self.event, self.host, self.clock = send, event, host, clock
        self.pending = self.active = None
        self.can_control = True
        self.reset()

    def reset(self):
        self.active = self.last = self.expected = self.deferred = None
        self.leader = self.autoplay = False
        self.stamp = self.sent = self.applied = 0
        self.seq = 0
        self.waiting_since = None
        self.buffer_hold = False
        self.duration = 0

    def _emit(self, op, **fields):
        self.send(dict(t="watch", op=op, id=self.active, **fields))

    def chat(self, text):
        msg = checked(dict(t="watch", op="chat", text=text))
        if msg:
            self.send(msg)
            self.event("mine", msg["text"])

    def offer(self, url):
        url = public_url(url)
        if not url or self.pending:
            return
        key = secrets.token_hex(12)
        self.pending = (key, url, True)
        self.send(dict(t="watch", op="offer", id=key, url=url))
        self.event("pending", url)

    def answer(self, accept):
        if not self.pending:
            return
        key, url, mine = self.pending
        if accept and mine:
            return
        self.pending = None
        self.send(dict(t="watch", op="accept" if accept else "decline", id=key))
        if accept:
            self._open(key, url, False)
        else:
            self.event("dismiss", None)

    def _open(self, key, url, leader):
        self.reset()
        self.active, self.leader = key, leader
        self.autoplay = leader
        self.event("open", url)

    def loading(self):
        self.last = self.expected = None
        self.duration = 0

    def stop(self):
        if self.active:
            self._emit("stop")
            self.event("before_stop", None)
            self.reset()
            self.event("stop", None)

    def sync(self):
        if self.active:
            self._emit("sync")

    def receive(self, msg, rtt=0):
        op = msg["op"]
        if op == "chat":
            self.event("chat", msg["text"])
            return
        key = msg["id"]
        if op == "offer":
            if key == self.active:
                return
            if self.pending:
                # Crossed invitations converge on the host's choice. Still require local acceptance.
                if self.host or not self.pending[2]:
                    self.send(dict(t="watch", op="decline", id=key))
                    return
                self.answer(False)
            self.pending = (key, msg["url"], False)
            self.event("invite", msg["url"])
        elif op in ("accept", "decline"):
            if not self.pending or key != self.pending[0]:
                return
            _, url, mine = self.pending
            if op == "accept" and not mine:
                return
            self.pending = None
            if op == "accept":
                self._open(key, url, True)
            else:
                self.event("dismiss", None)
        elif key == self.active:
            if op == "stop":
                self.event("before_stop", None)
                self.reset()
                self.event("stop", None)
            elif op == "sync":
                if self.last:
                    self._publish(self._current())
            elif op in ("state", "tick"):
                seq = msg["seq"]
                if op == "tick" and (seq != self.seq or self.leader):
                    return
                if op == "state" and (seq < self.seq or (seq == self.seq and (self.host or not self.leader))):
                    return
                self.seq, self.leader, self.autoplay = seq, False, False
                target = Media.parse(msg).after(min(0.5, max(0, rtt or 0) / 2000))
                if msg.get("hold"):
                    self.event("hold", None)
                if self.last is None:
                    self.deferred = target, self.clock()
                elif self._differs(target, self._current(), 0.8 if op == "tick" else 0.2):
                    self._apply(target)

    def _current(self):
        if self.expected:
            return self.expected.after(self.clock() - self.applied)
        return self.last.after(self.clock() - self.stamp)

    def _differs(self, media, other, tolerance):
        # Live streams on different PCs may have unrelated time origins.
        return media.differs(other, tolerance if self.duration else MAX_TIME)

    def _apply(self, target):
        self.expected = target
        self.applied = self.clock()
        self.event("apply", target)

    def _publish(self, media, tick=False, hold=False):
        if not self.can_control:
            self.leader = False
            if self.clock() - self.sent >= 1:
                self.sent = self.clock()
                self.sync()
            return
        if not tick:
            self.seq += 1
        self.sent, self.leader = self.clock(), True
        flags = {"hold": True} if hold else {}
        self._emit("tick" if tick else "state", seq=self.seq, **vars(media), **flags)

    def control(self, offset=None):
        if not self.active or not self.last or not self.can_control:
            return
        m = self._current()
        if offset is None:
            m = Media(0 if self.duration and m.at >= self.duration else m.at, not m.playing, m.rate)
        elif self.duration:
            m = Media(max(0, min(self.duration, m.at + offset)), m.playing, m.rate)
        else:
            return
        self._apply(m)
        self._publish(m)

    def sample(self, obj):
        """Detect actions in the site's own controls without reflecting applied changes back."""
        media = Media.parse(obj)
        if not self.active or not media or not number(obj.get("duration"), 0, MAX_TIME):
            return
        if obj.get("waiting") and not obj.get("seeking"):
            now = self.clock()
            if self.waiting_since is None:
                self.waiting_since = now
            elif now - self.waiting_since >= 1.0 and not self.buffer_hold:
                self.buffer_hold = True
                self._publish(Media(media.at, False, media.rate), hold=True)
                if self.can_control:
                    self.event("buffering", None)
            return
        self.waiting_since = None
        if obj.get("seeking"):
            return
        if self.buffer_hold:
            self.buffer_hold = False
            if self.leader and media.playing:
                self._publish(media)
        now = self.clock()
        self.duration = obj["duration"]
        old, elapsed = self.last, now - self.stamp
        self.last, self.stamp = media, now
        if self.expected:
            if not self._differs(media, self._current(), 0.65):
                self.expected = None
            elif now - self.applied >= 1.3:
                # If the site requires a local gesture, keep the other person from watching ahead.
                if self.expected.playing and not media.playing:
                    self._publish(media, hold=True)
                self.expected = None
                self.event("blocked", None)
            return
        if self.deferred:
            target, when = self.deferred
            self.deferred = None
            self._apply(target.after(now - when))
        elif old is None:
            if self.autoplay and not media.playing:
                self.control()
            elif self.leader:
                self._publish(media)
            else:
                self._emit("sync")
            self.autoplay = False
        elif self._differs(media, old.after(elapsed), 0.7) and (
                elapsed < 1 or media.playing != old.playing or abs(media.at - old.at) > 1):
            self._publish(media)
        elif self.leader and media.playing and now - self.sent >= 2:
            self._publish(media, tick=True)
