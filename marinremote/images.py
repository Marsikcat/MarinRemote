"""Bounded PNG streams. Reject out-of-order images and check the grant again on completion."""
import asyncio
import struct
from . import protocol as P
from .net import stop_stream, BufferedStream

LIMIT = 8 << 20
PIXELS = 16_000_000


def valid(data):
    if not (24 <= len(data) <= LIMIT and data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")):
        return False
    w, h = struct.unpack_from(">II", data, 16)
    return 0 < w <= 8192 and 0 < h <= 8192 and w*h <= PIXELS


def send_text(s, text):
    if "clipboard" not in s.rights:
        return
    msg = {"t": "clip", "text": text}
    if getattr(s, "image_serial", 0):
        s.image_serial += 1
        msg["seq"] = s.image_serial
        if getattr(s, "sending_image", None):
            s.sending_image.cancel()
    s.post(msg)


def accept_text(s, msg):
    seq = msg.get("seq")
    if seq is None:
        return True
    if type(seq) is not int or seq <= getattr(s, "last_image", 0):
        return False
    s.last_image = seq
    return True


def send_image(session, data):
    if "clip.png" not in session.caps or "clipboard" not in session.rights or not valid(data):
        return
    old = getattr(session, "sending_image", None)
    if old:
        old.cancel()
    session.image_serial = getattr(session, "image_serial", 0) + 1
    session.sending_image = session.tasks.start(_send(session, data, session.image_serial))


async def _send(s, data, seq):
    stream = None
    try:
        stream = await s.conn.open_uni()
        await stream.set_priority(0)
        await stream.write_all(P.stream_header("clip.png", s.sid, size=len(data), seq=seq))
        for i in range(0, len(data), 65536):
            if "clipboard" not in s.rights:
                await stream.reset(0)
                return
            await stream.write_all(data[i:i+65536])
        await stream.finish()
    except (Exception, asyncio.CancelledError):
        if stream is not None:
            try:
                await stream.reset(0)
            except Exception:
                pass


async def receive_image(s, head, rest, rs, apply):
    if head.get("t") != "clip.png":
        return False
    n, seq = head.get("size"), head.get("seq")
    if ("clipboard" not in s.rights or "clip.png" not in s.caps or not apply
            or type(n) is not int or not 24 <= n <= LIMIT or type(seq) is not int
            or seq <= getattr(s, "last_image", 0) or getattr(s, "reading_image", 0) >= 2):
        await stop_stream(rs)
        return True
    s.last_image, s.reading_image = seq, getattr(s, 'reading_image', 0) + 1
    try:
        data = await asyncio.wait_for(BufferedStream(rs, rest).read_exact(n), 15)
        if "clipboard" in s.rights and seq == s.last_image and valid(data):
            apply(data)
    except Exception:
        await stop_stream(rs)
    finally:
        s.reading_image -= 1
    return True


class ImageClient:
    def __init__(self, session, apply):
        self.session, self.apply = session, apply
        session.handlers.append(self)

    def connected(self, session):
        session.last_image = 0

    def on_message(self, msg):
        return msg["t"] == "clip" and not accept_text(self.session, msg)

    def on_datagram(self, data):
        return False

    async def on_stream(self, head, rest, rs):
        return await receive_image(self.session, head, rest, rs, self.apply)
