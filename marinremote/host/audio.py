"""Shared WASAPI capture for listeners explicitly granted desktop audio."""
from .. import audio
from .core import Service


class AudioService(Service):
    def __init__(self, core):
        self.core = core
        self.listeners = {}
        self.source = None

    def session_ended(self, s):
        self.listeners.pop(s.sid, None)
        s.flow.audio = False
        if not self.listeners and self.source:
            self.source.stop()
            self.source = None

    def rights_changed(self, s, old):
        if not s.has("audio"):
            self.session_ended(s)

    def on_message(self, s, msg):
        if msg["t"] != "audio.listen":
            return False
        if msg.get("on") is not True or not s.has("audio") or "audio.opus" not in s.caps:
            self.session_ended(s)
            return True
        self.listeners[s.sid] = s
        s.flow.audio = True
        if not self.source:
            src = audio.Capture(lambda body: self.core.net.call(self._push, src, body),
                                lambda error: self.core.net.call(self._fail, src))
            self.source = src
            src.start()
        return True

    def _fail(self, src):
        if self.source is src:
            for s in list(self.listeners.values()):
                s.post({"t": "audio.error"})
                self.session_ended(s)

    def _push(self, src, body):
        if self.source is src:
            for s in self.listeners.values():
                if s.has("audio"):
                    audio.send(s.conn, s.sid, audio.DESKTOP, body)
