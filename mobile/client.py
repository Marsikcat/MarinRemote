"""MarinRemote touch viewer. Local loopback UI, the normal authenticated QUIC session to Windows."""
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import struct
import sys
import threading
import time

from marinremote.codes import parse_code, fingerprint
from marinremote.net import Node
from marinremote.viewer.input import InputSender
from marinremote.viewer.session import ViewerEvents, ViewerSession, END_TEXT
from marinremote.viewer.video import VideoReceiver


class Mobile(ViewerEvents):
    def __init__(self, node):
        self.node = node
        self.session = None
        self.lock = threading.RLock()
        self.ready = threading.Condition(self.lock)
        self.frames = deque()
        self.last = time.monotonic()
        self.status = "Введите код ПК"
        self.monitors = []
        self.monitor = None
        self.shown_in_seg = 0
        self.need_key = True
        self.cursor_moved = self
        self.cursor = None

    def connect(self, code, control):
        if "?room=" in code:
            raise ValueError("Нужен код ПК")
        target = parse_code(code)
        if target["id"] == self.node.id:
            raise ValueError("Это код самого устройства")
        self.connect_target(target, control)

    def connect_target(self, target, control):
        self.close()
        self.status = "Подключаемся…"
        self.monitors = []
        self.fp = fingerprint(target["id"])
        want = ["view", "control"] if control else ["view"]
        s = self.session = ViewerSession(self.node, target, want, "MarinRemote · Android", self)
        s.start_options = {"quality": "low", "codec": "h264"}
        self.receiver = VideoReceiver(s, self)
        self.inputs = InputSender(s) if control else None
        s.start()

    def state_changed(self, session):
        with self.lock:
            if self.session is not session:
                return
            state = session.state
            self.status = {"connecting": "Подключаемся…", "waiting": "Подтвердите запрос на ПК",
                           "connected": "Управление" if "control" in session.rights else "Просмотр",
                           "reconnecting": "Восстанавливаем связь…"}.get(
                               state, END_TEXT.get(session.detail.get("reason"), "Отключено"))
            if state != "connected":
                self.frames.clear()
                self.need_key = True
                self.ready.notify_all()

    def message(self, session, msg):
        if self.session is session and msg["t"] == "monitors":
            self.monitor = msg.get("current")
            self.monitors = [{"id": m["id"], "name": m["name"]} for m in msg.get("list", [])[:16]
                             if isinstance(m, dict) and "id" in m and "name" in m]

    def emit(self):
        self.cursor = self.receiver.cursor

    def feed(self, seg, data, ts, key):
        with self.ready:
            if not self.session or self.session.sid != seg[0]:
                return
            if len(self.frames) >= 6:
                self.frames.clear()
                self.need_key = True
                self.ask_key()
            if key:
                self.need_key = False
                self.frames.clear()
            if not self.need_key:
                self.frames.append(struct.pack("<QB", ts, key) + data)
                self.ready.notify()

    def frame(self):
        with self.ready:
            if not self.frames:
                self.ready.wait(.8)
            if self.frames:
                self.shown_in_seg += 1
                return self.frames.popleft()
            return b""

    def action(self, msg):
        with self.lock:
            self.last = time.monotonic()
            action = msg.get("op")
            if action == "connect":
                self.connect(str(msg["code"])[:512], msg.get("control") is True)
            if action == "close":
                self.close()
            s = self.session
            if s and s.state == "connected":
                if action == "keyframe":
                    self.ask_key()
                elif action == "monitor":
                    s.post({"t": "monitor", "id": int(msg["id"])})
                elif "control" in s.rights and self.inputs:
                    self._input(action, msg)
            return {"status": self.status, "monitors": self.monitors, "current": self.monitor, "cursor": self.cursor,
                    "live": bool(s and s.state == "connected"), "fp": getattr(self, "fp", ""),
                    "control": bool(s and s.state == "connected" and "control" in s.rights)}

    def _input(self, action, msg):
        x, y = (min(65535, max(0, int(msg.get(k, 0)))) for k in ("x", "y"))
        if action == "move":
            self.inputs.move(x, y)
        elif action in ("down", "up"):
            self.inputs.button("left", action == "down", x, y)
        elif action == "right":
            for down in (True, False):
                self.inputs.button("right", down, x, y)
        elif action == "wheel":
            self.inputs.wheel(0, 120 if msg["up"] else -120, x, y)
        elif action == "key":
            scan = int(msg["scan"])
            if 1 <= scan <= 88:
                if msg.get("shift"):
                    self.inputs.key(42, False, True, 0)
                for down in (True, False):
                    self.inputs.key(scan, bool(msg.get("ext")), down, 0)
                if msg.get("shift"):
                    self.inputs.key(42, False, False, 0)
        elif action == "release":
            self.inputs.release_all()

    def close(self):
        with self.ready:
            if self.session:
                if self.inputs:
                    self.inputs.release_all()
                self.session.stop()
            self.session = self.cursor = None
            self.frames.clear()
            self.need_key = True
            self.status = "Отключено"
            self.ready.notify_all()


class LocalUI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host") != self.server.address:
            return self.send_error(404)
        self.respond(self.server.page, "text/html; charset=utf-8")

    def do_POST(self):
        if (self.headers.get("Host") != self.server.address or
                self.headers.get("Origin") != "http://" + self.server.address or
                not secrets.compare_digest(self.headers.get("Authorization", "").encode(), self.server.token.encode())):
            return self.send_error(403)
        if self.path == "/frame":
            return self.respond(self.server.mobile.frame(), "application/octet-stream")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if self.path != "/command" or not 1 <= n <= 2048:
                return self.send_error(400)
            result = self.server.mobile.action(json.loads(self.rfile.read(n)))
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.respond(b'{"error":true}', "application/json", 400)
        self.respond(json.dumps(result).encode(), "application/json")


def serve(page):
    node = Node(secrets.token_hex(32), port=0, lan=True,
                mode="lan" if "--lan" in sys.argv else "internet")
    node.start()
    mobile = Mobile(node)
    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalUI)
    server.page, server.mobile = page, mobile
    server.address = f"127.0.0.1:{server.server_port}"
    server.token = secrets.token_urlsafe(32)
    print("Откройте в браузере телефона. Ссылка действует до завершения программы.\n"
          f"http://{server.address}/#{server.token}", flush=True)
    server.timeout = 1
    try:
        while True:
            server.handle_request()
            if mobile.session and time.monotonic()-mobile.last > 12:
                mobile.close()
    except KeyboardInterrupt:
        pass
    finally:
        mobile.close()
        server.server_close()
        node.stop()
