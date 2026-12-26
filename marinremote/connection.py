"""Per-connection ownership, transport metrics and pacing. All mutating methods run on NetLoop."""
import asyncio
from collections import deque
from dataclasses import dataclass
import time

from .net import path_info


class Outbox:
    """Bound the backlog. Only state snapshots can replace an older pending snapshot."""
    REPLACE = {"clip", "clock", "video.quality", "video.key", "ping", "video.pause", "audio.listen"}

    def __init__(self, fail):
        self.fail = fail
        self.queue = asyncio.Queue(256)
        self.pending = {}
        self.failed = False

    def put_nowait(self, msg):
        if self.failed:
            return
        kind = msg.get("t") if msg else None
        if kind in self.REPLACE:
            if kind in self.pending:
                self.pending[kind] = msg
                return
            self.pending[kind] = msg
            msg = kind
        if self.queue.full():
            self.failed = True
            self.fail()
            return
        self.queue.put_nowait(msg)

    async def get(self):
        item = await self.queue.get()
        return self.pending.pop(item) if isinstance(item, str) else item


@dataclass(frozen=True)
class Sample:
    rtt: float
    jitter: float
    loss: float
    up: float
    down: float
    relay: bool
    paced: float
    changes: int


class BandwidthController:
    """Let QUIC control the path. Pace bulk writes when interactive traffic suffers."""
    def __init__(self):
        self.history = deque(maxlen=60)
        self.base = deque(maxlen=30)
        self.route = self.previous = None
        self.changes = 0
        self.limit = self.next_write = self.congested_until = 0
        self.video_bytes = self.last_video = 0
        self.audio = False

    def congestion(self):
        self.congested_until = time.monotonic() + 2

    def sample(self, stats, path, now):
        route = (path["via_relay"], path["via"])
        if self.route != route:
            self.changes += int(self.route is not None)
            self.base.clear()
            self.previous = None
            self.limit = self.next_write = 0
            self.route = route
        rtt = max(0, path.get("rtt") or 0)
        jitter = abs(rtt - self.base[-1]) if self.base else 0
        if rtt:
            self.base.append(rtt)
        up = down = loss = 0
        if self.previous:
            old, stamp = self.previous
            dt = max(0.01, now - stamp)
            up = max(0, stats.udp_tx_bytes - old.udp_tx_bytes) / dt
            down = max(0, stats.udp_rx_bytes - old.udp_rx_bytes) / dt
            lost = max(0, stats.lost_bytes - old.lost_bytes)
            loss = min(100, 100 * lost / max(1, up * dt))
            video = max(0, self.video_bytes - self.last_video) / dt
            floor = min(self.base, default=rtt)
            busy = now < self.congested_until or rtt > floor * 1.4 + 12 or (loss > 2 and up > 64000)
            if busy:
                room = 0.8 * up - video - (32000 if self.audio else 0)
                self.limit = max(64000, min(self.limit * 0.7 if self.limit else up, room))
            elif self.limit:
                # Probe upwards without limiting an idle desktop forever.
                self.limit = 0 if self.limit > max(up * 2, 512000) else self.limit * 1.3 + 32000
        self.previous = stats, now
        self.last_video = self.video_bytes
        self.history.append(Sample(rtt, jitter, loss, up, down, route[0], self.limit, self.changes))

    async def monitor(self, conn):
        while True:
            try:
                self.sample(conn.stats(), path_info(conn), time.monotonic())
            except (RuntimeError, AttributeError, OSError):
                return
            await asyncio.sleep(1)

    async def write_bulk(self, stream, data):
        # One shared clock across simultaneous transfers in this direction.
        pos = 0
        while pos < len(data):
            if not self.limit:
                await stream.write_all(data[pos:])
                return
            n = min(len(data) - pos, max(4096, min(65536, int(self.limit / 25))))
            now = time.monotonic()
            start = max(now, self.next_write)
            self.next_write = start + n / self.limit
            if start > now:
                await asyncio.sleep(start - now)
            await stream.write_all(data[pos:pos+n])
            pos += n


class SessionTasks:
    """Own readers and stream handlers for exactly one connection, including on reconnect."""
    def __init__(self, net):
        self.net = net
        self.tasks = set()
        self.closed = False

    def start(self, coro):
        if self.closed:
            coro.close()
            return
        task = self.net.spawn(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def finish(self):
        self.closed = True
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def retry_delay(node, delay):
    """Retry early after an interface change or resume."""
    generation = getattr(node, "generation", 0)
    end = time.monotonic() + delay
    while time.monotonic() < end and generation == getattr(node, "generation", 0):
        await asyncio.sleep(min(0.25, max(0, end - time.monotonic())))
