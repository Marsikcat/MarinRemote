import asyncio
from types import SimpleNamespace as Obj

from marinremote import protocol as P
from marinremote.connection import BandwidthController, Outbox
from marinremote.viewer.input import InputSender
from marinremote.viewer.video import VideoReceiver


def test_tail_ack_and_no_late_ack_in_next_session():
    async def check():
        sent = []
        session = Obj(sid="ab"*8, handlers=[], send_datagram=lambda b: sent.append(P.unpack_ack(b)))
        r = VideoReceiver(session, Obj(shown_in_seg=0))
        r.seg, r.received = 1, 1
        r._schedule_ack()
        r.received = 2
        r._schedule_ack()
        await asyncio.sleep(.2)
        assert [x[1] for x in sent] == [1, 2, 2]
        r.received = 3
        r._schedule_ack()
        r.disconnected(session)
        n = len(sent)
        await asyncio.sleep(.12)
        assert len(sent) == n
    asyncio.run(check())


def test_idle_input_writers_are_not_retained():
    async def check():
        class Stream:
            async def open_uni(self):
                return self

            async def set_priority(self, n):
                pass

            async def write_all(self, data):
                pass

        s = Obj(net=Obj(spawn=asyncio.create_task), handlers=[], sid="ab"*8, conn=Stream())
        i = InputSender(s)
        for _ in range(100):
            i.connected(s)
            await asyncio.sleep(0)
            writer = i._task
            i.disconnected(s)
            await asyncio.sleep(0)
            assert writer.done() and i._queue is None
    asyncio.run(check())


def test_traffic_control_and_routes():
    flow = BandwidthController()

    def sample(t, rtt, via="direct"):
        flow.sample(Obj(udp_tx_bytes=t*500000, udp_rx_bytes=t*30000, lost_bytes=0),
                    dict(via_relay=via=="relay", via=via, rtt=rtt), t)

    sample(1, 10)
    sample(2, 100)
    assert 0 < flow.limit < 500000
    for i in range(3, 10):
        sample(i, 10)
    assert flow.limit == 0
    sample(10, 110, "relay")
    assert flow.changes == 1 and not flow.limit


def test_session_limits_and_safe_report():
    from marinremote.ui.diagnostics import report
    flow = BandwidthController()
    flow.restrict(10)
    flow.limit = 200000
    assert flow.effective == 200000
    flow.reconnect()
    assert flow.effective == 1250000
    flow.receive_stats({"loss": 1.2, "paced": 1250000})
    flow.receive_stats({"loss": 200, "paced": -1})
    assert flow.remote_stats() == (1.2, 1250000)
    flow.sample(Obj(), {"via_relay": False, "via": "private-host", "rtt": 28}, 1)
    data = report(Obj(flow=flow, reconnects=1), Obj(accelerated=False, decode_ms=5))
    assert "private-host" not in repr(data)
    assert data["recent"][0]["paced"] == 1250000
    flow.restrict(False)
    assert not flow.effective


def test_outbox_limits_and_legacy_caps():
    assert P.capabilities(None) == [] and P.capabilities(["hevc", "bogus"]) == ["hevc"]
    async def check():
        failed = []
        q = Outbox(lambda: failed.append(True))
        for i in range(2000):
            q.put_nowait({"t": "clip", "text": str(i)})
        assert (await q.get())["text"] == "1999"
        for i in range(300):
            q.put_nowait({"t": "get", "x": i})
        assert failed == [True]
    asyncio.run(check())
