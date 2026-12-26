"""20 ms Opus packets. Audio devices are opened on demand, never on import or login."""
from fractions import Fraction
import queue
import struct
import threading
import time

from . import protocol as P

HEADER = struct.Struct("<IQ")
RATE, SAMPLES = 48000, 960
DESKTOP, VOICE = 4, 5


def encode_context(voice=False):
    import av
    ctx = av.CodecContext.create("libopus", "w")
    ctx.sample_rate, ctx.layout, ctx.format = RATE, "stereo", "s16"
    ctx.time_base = Fraction(1, RATE)
    ctx.bit_rate = 48000 if voice else 128000
    ctx.options = {"application": "voip" if voice else "audio", "frame_duration": "20"}
    ctx.open()
    return ctx


def decode_context():
    import av
    ctx = av.CodecContext.create("opus", "r")
    ctx.layout, ctx.sample_rate = "stereo", RATE
    ctx.open()
    return ctx


def packet(seq, stamp, body):
    return HEADER.pack(seq & 0xffffffff, stamp) + body


def unpack(body):
    if not HEADER.size < len(body) <= 1150:
        return None
    return (*HEADER.unpack_from(body), body[HEADER.size:])


def send(conn, sid, kind, body):
    if conn and sid and len(body) <= 1150:
        try:
            conn.send_datagram(P.dgram(kind, sid, body))
        except Exception:
            pass


def voice_allowed(session, source=0):
    now = time.monotonic()
    if not hasattr(session, "voice_windows"):
        session.voice_windows = {}
    stamp, count = session.voice_windows.get(source, (now, 0))
    if now - stamp >= 1:
        stamp, count = now, 0
    session.voice_windows[source] = stamp, count + 1
    return count < 75


class VoiceClient:
    def __init__(self, session, deliver):
        self.session, self.deliver = session, deliver
        session.handlers.append(self)

    def connected(self, session):
        pass

    def on_datagram(self, data):
        s = self.session
        if data[0] != VOICE:
            return False
        if ("watch.voice" in s.caps and s.rights == [P.WATCH] and unpack(data[6:])
                and data[5] <= (6 if s.start_options.get('room') else 1) and voice_allowed(s, data[5])):
            self.deliver(data[5:])
        return True

    async def on_stream(self, *args):
        return False

    def send(self, body):
        s = self.session
        if s.state == "connected" and s.rights == [P.WATCH] and "watch.voice" in s.caps:
            send(s.conn, s.sid, VOICE, bytes([0]) + body)


class Device:
    def __init__(self, fail):
        self.stopped = threading.Event()
        self.fail = fail

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="opus-" + type(self).__name__).start()
        return self

    def stop(self):
        self.stopped.set()

    def _run(self):
        try:
            import pyaudiowpatch as pa
            with pa.PyAudio() as api:
                self.run(api, pa)
        except Exception as exc:
            if not self.stopped.is_set():
                self.fail(type(exc).__name__)
        finally:
            self.stop()


class Capture(Device):
    def __init__(self, emit, fail, voice=False):
        super().__init__(fail)
        self.emit, self.voice = emit, voice

    def run(self, api, pa):
        import av
        import numpy as np
        info = api.get_default_input_device_info() if self.voice else api.get_default_wasapi_loopback()
        channels = 1 if self.voice else int(info["maxInputChannels"])
        rate = int(info["defaultSampleRate"])
        n = rate // 50
        codec = encode_context(self.voice)
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE, frame_size=SAMPLES)
        stream = api.open(input_device_index=info["index"], input=True, channels=channels,
                          format=pa.paInt16, rate=rate, frames_per_buffer=n)
        seq = int(time.monotonic() * 50)
        try:
            while not self.stopped.is_set():
                if stream.get_read_available() < n:
                    self.stopped.wait(.005)
                    continue
                data = stream.read(n, exception_on_overflow=False)
                stamp = time.perf_counter_ns() // 1000
                pcm = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
                pcm = np.repeat(pcm, 2, axis=1) if channels == 1 else pcm[:, :2]
                frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(pcm.reshape(1, -1)),
                                                   format="s16", layout="stereo")
                frame.sample_rate = rate
                for chunk in resampler.resample(frame):
                    for pkt in codec.encode(chunk):
                        if not self.stopped.is_set():
                            self.emit(packet(seq, stamp, bytes(pkt)))
                        seq += 1
        finally:
            stream.close()


class JitterBuffer:
    def __init__(self):
        self.frames = {}
        self.last = self.arrival = None
        self.jitter = 0
        self.delay = 0.04

    def put(self, decoded, now):
        seq, stamp, payload = decoded
        if self.arrival is not None and now - self.arrival > .5:
            self.frames.clear()
            self.arrival = self.last = None
        if self.last is not None and seq <= self.last:
            return
        if self.arrival is not None:
            err = abs((now - self.arrival) - .02)
            self.jitter = .9 * self.jitter + .1 * min(.1, err)
        self.arrival = now
        self.delay = min(.14, .04 + 3 * self.jitter)
        self.frames[seq] = (now, stamp, payload)
        while len(self.frames) > 12:
            self.frames.pop(min(self.frames))

    def pop(self, now, offset=None, latency=0):
        while self.frames:
            seq = min(self.frames)
            arrival, stamp, payload = self.frames[seq]
            wait = self.delay
            if offset is not None and latency:
                # Match video capture time, with a hard upper bound on buffering.
                wait = max(wait, min(.18, (stamp - offset) / 1e6 + latency / 1000 - arrival))
            if now - arrival < wait:
                return
            self.last = seq
            del self.frames[seq]
            if now - arrival < .25:
                return payload


class Playback(Device):
    def __init__(self, fail):
        super().__init__(fail)
        self.incoming = queue.Queue(16)
        self.volume = 75
        self.offset = None
        self.latency = 0

    def feed(self, body):
        item = unpack(body)
        if item and not self.stopped.is_set():
            try:
                self.incoming.put_nowait((item, time.perf_counter()))
            except queue.Full:
                pass

    def run(self, api, pa):
        import av
        import numpy as np
        codec = decode_context()
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE)
        buf = JitterBuffer()
        stream = api.open(output=True, channels=2, rate=RATE, format=pa.paInt16, frames_per_buffer=SAMPLES)
        try:
            while not self.stopped.is_set():
                try:
                    buf.put(*self.incoming.get(timeout=.005))
                    while not self.incoming.empty():
                        buf.put(*self.incoming.get_nowait())
                except queue.Empty:
                    pass
                data = buf.pop(time.perf_counter(), self.offset, self.latency)
                if data:
                    try:
                        frames = codec.decode(av.Packet(data))
                    except av.error.FFmpegError:
                        continue
                    for frame in frames:
                        for f in resampler.resample(frame):
                            pcm = f.to_ndarray()
                            stream.write((pcm * (self.volume / 100)).astype(np.int16).tobytes())
        finally:
            stream.close()


class AudioClient:
    def __init__(self, session, failed):
        self.session, self.failed = session, failed
        self.output = None
        self.volume = 75
        self.enabled = False
        session.handlers.append(self)

    def connected(self, session):
        self.configure(self.enabled)

    def disconnected(self, session):
        if self.output:
            self.output.stop()
            self.output = None

    def configure(self, enabled):
        s = self.session
        self.enabled = enabled
        active = enabled and "audio" in s.rights and "audio.opus" in s.caps
        if not active:
            self.disconnected(s)
        if s.state == "connected" and "audio" in s.rights:
            s.post({"t": "audio.listen", "on": active})

    def on_message(self, msg):
        if msg["t"] == "rights":
            self.configure(self.enabled)
        if msg["t"] == "audio.error":
            self.failed("capture")
            return True
        return False

    def on_datagram(self, data):
        if data[0] != DESKTOP:
            return False
        if self.enabled and "audio" in self.session.rights and "audio.opus" in self.session.caps:
            if self.output is None:
                self.output = Playback(self.failed).start()
                self.output.volume = self.volume
            self.output.feed(data[5:])
        return True

    async def on_stream(self, *args):
        return False
