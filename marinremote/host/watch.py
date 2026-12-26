"""Chat-only sessions use the existing authenticated control stream."""
from .. import audio
from ..party import Party, MAX_GUESTS
from ..protocol import WATCH
from ..watch import Inbox, checked
from .core import Service


class WatchService(Service):
    def __init__(self, core):
        self.core = core
        self.inboxes = {}

    def create(self, key):
        self.core.net.call(self._create, key)

    def _create(self, key):
        self.core.rooms[key] = Party(lambda msg: self.core.events.watch_message("room:" + key, msg))

    def close(self, key):
        self.core.net.call(self._close, key)

    def _close(self, key):
        party = self.core.rooms.pop(key, None)
        if party:
            for sid in list(party.members):
                self.core.disconnect(sid)

    def moderate(self, key, action, sid=None, enabled=False):
        """Only reachable from the local organizer UI, never the chat command parser."""
        self.core.net.call(self._moderate, key, action, sid, enabled)

    def _moderate(self, key, action, sid, enabled):
        party = self.core.rooms.get(key)
        if not party:
            return
        if action == "remove" and sid in party.members:
            device = party.members[sid].key
            party.removed.add(device)
            for other, s in list(party.members.items()):
                if s.key == device:
                    party.leave(other)
                    self.core._disconnect(other)
            return
        party.moderate(action, sid, enabled)

    def session_started(self, s):
        if s.rights == [WATCH]:
            self.inboxes[s.sid] = Inbox()
            if s.room:
                party = self.core.rooms.get(s.room)
                if (not party or len(party.members) >= MAX_GUESTS
                        or not party.can_enter(s.key, s.how == "resume")):
                    self.core.disconnect(s.sid)
                else:
                    party.join(s)

    def session_ended(self, s):
        self.inboxes.pop(s.sid, None)
        party = self.core.rooms.get(s.room)
        if party:
            party.leave(s.sid)

    def rights_changed(self, s, old):
        if s.has(WATCH):
            self.session_started(s)
        else:
            self.session_ended(s)

    def on_message(self, s, msg):
        if msg["t"] != "watch":
            return False
        inbox = self.inboxes.get(s.sid)
        if inbox and s.rights == [WATCH]:
            data = inbox.take(msg)
            if data:
                if s.room:
                    party = self.core.rooms.get(s.room)
                    if party:
                        party.route(data, s.sid)
                elif data["op"] not in ("roster", "playlist", "policy"):
                    self.core.events.watch_message(s.sid, data)
        return True

    def on_datagram(self, s, data):
        if data[0] != audio.VOICE:
            return False
        if ("watch.voice" not in s.caps or s.sid not in self.inboxes
                or not audio.unpack(data[6:]) or not audio.voice_allowed(s)):
            return True
        party = self.core.rooms.get(s.room)
        if party and s.sid in party.members:
            if s.key in party.muted:
                return True
            payload = bytes([party.numbers[s.sid]]) + data[6:]
            for sid, peer in party.members.items():
                if sid != s.sid and "watch.voice" in peer.caps:
                    audio.send(peer.conn, peer.sid, audio.VOICE, payload)
            self.core.events.watch_message("room:" + s.room, {"voice": payload})
        elif not s.room:
            self.core.events.watch_message(s.sid, {"voice": bytes([1]) + data[6:]})
        return True

    def voice(self, sid, body):
        self.core.net.call(self._voice, sid, body)

    def _voice(self, sid, body):
        party = self.core.rooms.get(sid[5:]) if sid.startswith("room:") else None
        for peer in (party.members.values() if party else [self.core.sessions.get(sid)]):
            if peer and peer.sid in self.inboxes and "watch.voice" in peer.caps:
                audio.send(peer.conn, peer.sid, audio.VOICE, bytes([0]) + body)

    def send(self, sid, msg):
        self.core.net.call(self._send, sid, msg)

    def _send(self, sid, msg):
        if sid.startswith("room:"):
            party = self.core.rooms.get(sid[5:])
            if party and (data := checked(msg)):
                party.route(data)
            return
        session = self.core.sessions.get(sid)
        if session and session.rights == [WATCH] and sid in self.inboxes:
            data = checked(msg)
            if data:
                session.post(data)
