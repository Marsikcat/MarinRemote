"""One WASAPI source per selection, shared only by sessions with identical filters."""
from .. import audio, appaudio
from .core import Service


class AudioService(Service):
    def __init__(self, core):
        self.core = core
        self.listeners = {}
        self.sources = {}

    @property
    def source(self):
        return self.sources.get(None)

    def session_ended(self, s):
        self.listeners.pop(s.sid, None)
        s.flow.audio = False
        for key in list(self.sources):
            if not any(getattr(peer, "audio_apps", None) == key for peer in self.listeners.values()):
                self.sources.pop(key).stop()

    def rights_changed(self, s, old):
        if not s.has("audio"):
            self.session_ended(s)

    def select(self, sid, apps):
        """Only called locally. None is system audio, an empty tuple is mute."""
        self.core.net.call(self._select, sid, appaudio.selection(apps) if apps else apps)

    def _select(self, sid, apps):
        s = self.core.sessions.get(sid)
        if not s or not s.has("audio") or "audio.opus" not in s.caps:
            return
        listening = sid in self.listeners
        self.session_ended(s)
        s.audio_apps = apps
        self.core.tokens.set_audio(sid, apps)
        if listening:
            self._listen(s)
        self.core._changed()

    def on_message(self, s, msg):
        if msg["t"] != "audio.listen":
            return False
        if msg.get("on") is not True or not s.has("audio") or "audio.opus" not in s.caps:
            self.session_ended(s)
        else:
            self._listen(s)
        return True

    def _listen(self, s):
        apps = getattr(s, "audio_apps", None)
        self.listeners[s.sid] = s
        s.flow.audio = apps != ()
        if apps == () or apps in self.sources:
            return

        def emit(body):
            self.core.net.call(self._push, apps, src, body)

        def fail(reason):
            self.core.net.call(self._fail, apps, src)

        src = audio.Capture(emit, fail) if apps is None else appaudio.AppCapture(apps, emit, fail)
        self.sources[apps] = src
        src.start()

    def _fail(self, apps, src):
        if self.sources.get(apps) is not src:
            return
        self.sources.pop(apps).stop()
        for s in list(self.listeners.values()):
            if getattr(s, "audio_apps", None) != apps:
                continue
            if apps:
                # Remain subscribed but silent until the host explicitly chooses another source.
                s.audio_apps = ()
                s.flow.audio = False
                self.core.tokens.set_audio(s.sid, ())
                s.post({"t": "audio.paused"})
            else:
                s.post({"t": "audio.error"})
                self.session_ended(s)
        if apps:
            self.core._changed()

    def _push(self, apps, src, body):
        if self.sources.get(apps) is src:
            for s in self.listeners.values():
                if s.has("audio") and getattr(s, "audio_apps", None) == apps:
                    audio.send(s.conn, s.sid, audio.DESKTOP, body)
