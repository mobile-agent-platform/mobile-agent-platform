import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mobile_agent_platform.agent.web import events as e


def test_helpers_carry_type_and_payload():
    assert e.chat_delta("hi")["type"] == "chat_delta"
    assert e.chat_delta("hi")["text"] == "hi"
    assert e.user_message("打开应用", client_message_id="m1")["client_message_id"] == "m1"
    assert e.tool_call("tap", "539,1794", "ok") == {
        "type": "tool_call", "name": "tap", "summary": "539,1794", "status": "ok"}
    assert e.suite_start("r1", [{"seq": 1}])["run_id"] == "r1"
    assert e.download_ready("r1", "a.xlsx")["filename"] == "a.xlsx"
    assert e.case_result(seq=3, verdict="pass")["verdict"] == "pass"
    assert e.need_human("插好USB")["question"] == "插好USB"
    assert e.error("boom")["msg"] == "boom"


def test_event_bus_replays_before_live_events():
    import asyncio

    class FakeSocket:
        def __init__(self):
            self.sent = []

        async def send_json(self, event):
            self.sent.append(("json", event))

    async def scenario():
        bus = e.EventBus()
        socket = FakeSocket()
        await bus.subscribe(socket, lambda: [{"type": "user_message", "event_seq": 1}])
        reliable = asyncio.create_task(bus.broadcast_loop())
        await bus.put({"type": "chat_delta", "event_seq": 2})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        reliable.cancel()
        assert socket.sent[0] == ("json", {"type": "user_message", "event_seq": 1})
        assert ("json", {"type": "chat_delta", "event_seq": 2}) in socket.sent

    asyncio.run(scenario())
