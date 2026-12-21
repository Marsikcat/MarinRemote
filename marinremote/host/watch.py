"""Chat-only sessions use the existing authenticated control stream."""
from ..protocol import WATCH
from ..watch import Inbox, checked
from .core import Service


class WatchService(Service):
    def __init__(self, core):
        self.core = core
        self.inboxes = {}

    def session_started(self, s):
        if s.rights == [WATCH]:
            self.inboxes[s.sid] = Inbox()

    def session_ended(self, s):
        self.inboxes.pop(s.sid, None)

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
                self.core.events.watch_message(s.sid, data)
        return True

    def send(self, sid, msg):
        self.core.net.call(self._send, sid, msg)

    def _send(self, sid, msg):
        session = self.core.sessions.get(sid)
        if session and session.rights == [WATCH] and sid in self.inboxes:
            data = checked(msg)
            if data:
                session.post(data)
