"""An attended, star-shaped watch room. Only the organizer can invite everyone to a URL."""
import re
import secrets
from urllib.parse import parse_qs, urlsplit

from .codes import make_link

MAX_GUESTS = 6
REACTIONS = ("👍", "❤️", "😂", "😮", "👏", "🔥")


def room_id():
    return secrets.token_hex(12)


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{24}", value))


def invite_link(node, room):
    return make_link(node.id, node.addr.get("relay")) + "?room=" + room


def from_link(text):
    if "?room=" not in text:
        return None
    room = parse_qs(urlsplit(text).query).get("room", [""])[0]
    if not valid_id(room):
        raise ValueError("Неверная ссылка комнаты")
    return room


class Party:
    def __init__(self, notify):
        self.notify = notify
        self.members = {}
        self.numbers = {}
        self.accepted = set()
        self.pending = set()
        self.offer = self.playlist = None
        self.started = False
        self.sequence = 0

    def broadcast(self, msg, sender=None, members=None):
        for sid, s in self.members.items():
            if sid != sender and (members is None or sid in members):
                s.post(msg)

    def roster(self):
        names = [s.name[:24] for s in self.members.values()]
        msg = dict(t="watch", op="roster", names=names)
        self.notify(msg)
        self.broadcast(msg)

    def join(self, s):
        self.members[s.sid] = s
        self.numbers[s.sid] = next(n for n in range(1, MAX_GUESTS+1) if n not in self.numbers.values())
        self.roster()
        if self.playlist:
            s.post(self.playlist)
        if self.offer:
            self.pending.add(s.sid)
            s.post(self.offer)

    def leave(self, sid):
        self.members.pop(sid, None)
        self.numbers.pop(sid, None)
        self.accepted.discard(sid)
        self.pending.discard(sid)
        self.roster()
        self._empty()

    def _empty(self):
        if self.offer and not self.started and not self.pending:
            self.notify(dict(t="watch", op="decline", id=self.offer["id"]))
            self.offer = None

    def _stop(self):
        if self.offer:
            self.broadcast(dict(t="watch", op="stop", id=self.offer["id"]), members=self.accepted)
            self.broadcast(dict(t="watch", op="decline", id=self.offer["id"]), members=self.pending)
        self.offer, self.started = None, False
        self.accepted.clear()
        self.pending.clear()

    def route(self, msg, sender=None):
        if sender is not None and sender not in self.members:
            return
        op = msg["op"]
        if op in ("chat", "react", "enqueue"):
            if sender is not None:
                if op == "chat":
                    msg = dict(msg, text=(self.members[sender].name[:24] + " · " + msg["text"])[:4096])
                self.notify(msg)
            if op != "enqueue":
                self.broadcast(msg, sender)
            return
        if op == "playlist" and sender is None:
            self.playlist = msg
            self.broadcast(msg)
            return
        if op == "offer":
            if sender is not None:
                self.members[sender].post(dict(t="watch", op="decline", id=msg["id"]))
                return
            self._stop()
            self.sequence = 0
            self.offer, self.pending = msg, set(self.members)
            self.broadcast(msg)
            self._empty()
            return
        if not self.offer or msg.get("id") != self.offer["id"]:
            return
        if op == "state" and (sender is None or sender in self.accepted):
            if msg["seq"] <= self.sequence:
                # Two controls crossed. Ask the organizer to publish one authoritative update.
                self.notify(dict(t="watch", op="sync", id=msg["id"]))
                return
            self.sequence = msg["seq"]
        if sender is None:
            if op in ("decline", "stop"):
                self._stop()
            elif op in ("state", "tick", "sync"):
                self.broadcast(msg, members=self.accepted)
        elif sender in self.pending and op in ("accept", "decline"):
            self.pending.remove(sender)
            if op == "accept":
                self.accepted.add(sender)
                if self.started:
                    self.notify(dict(t="watch", op="sync", id=msg["id"]))
                else:
                    self.started = True
                    self.notify(msg)
            self._empty()
        elif sender in self.accepted:
            if op == "stop":
                self.accepted.discard(sender)
            elif op in ("state", "tick", "sync"):
                self.notify(msg)
                if op != "sync":
                    self.broadcast(msg, sender, self.accepted)
