import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402


class _FakeInteractiveManager:
    def __init__(self, history=None):
        self.history = list(history or [])
        self.busy = False
        self.active = bool(history)
        self.run_id = "interactive-run"
        self.submitted = None
        self.instruction = None

    def events_after(self, after=0):
        return [event for event in self.history if event.get("event_seq", 0) > after]

    async def submit(self, config, text, file=None, effort="high", client_message_id="",
                     received_perf_ns=None, received_utc=""):
        self.submitted = {
            "config": config, "text": text, "file": file,
            "effort": effort, "client_message_id": client_message_id,
            "received_perf_ns": received_perf_ns, "received_utc": received_utc,
        }
        return asyncio.create_task(asyncio.sleep(0))

    async def instruct(self, text, client_message_id=""):
        self.instruction = {"text": text, "client_message_id": client_message_id}
        return True


def test_snapshot_returns_durable_history_for_refresh(monkeypatch):
    history = [
        {"type": "user_message", "event_seq": 1, "event_id": "e1", "text": "第一轮"},
        {"type": "chat_delta", "event_seq": 2, "event_id": "e2", "text": "收到"},
        {"type": "tool_event", "event_seq": 3, "event_id": "e3", "name": "tap"},
    ]
    manager = _FakeInteractiveManager(history)
    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", manager)
    monkeypatch.setattr(A.DEVICE_SUPERVISOR, "snapshot", lambda: {"status": "ready"})

    result = asyncio.run(A.snapshot(after=1))

    assert result["events"] == history[1:]
    assert result["last_event_seq"] == 3
    assert result["run_id"] == "interactive-run"


def test_message_passes_stable_client_id_to_interactive_executor(monkeypatch):
    manager = _FakeInteractiveManager()
    device = {"status": "ready", "selected_serial": "phone-a", "detail": {"model": "S22"}}
    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", manager)
    monkeypatch.setattr(A, "TURN_TASK", None)
    monkeypatch.setattr(A, "PROVIDER_CONFIGURED", True)
    monkeypatch.setattr(A, "PROVIDER_ENV", {"ANTHROPIC_API_KEY": "in-memory-only"})
    monkeypatch.setattr(A.DEVICE_SUPERVISOR, "snapshot", lambda: device)
    monkeypatch.setattr(A.tools, "RUN_CONTEXT", {})

    result = asyncio.run(A.message({
        "text": "打开设置", "client_message_id": "browser-message-1", "effort": "high",
    }))

    assert result["ok"] is True
    assert manager.submitted["text"] == "打开设置"
    assert manager.submitted["client_message_id"] == "browser-message-1"
    assert manager.submitted["config"]["serial"] == "phone-a"
    assert manager.submitted["config"]["provider_env"]["ANTHROPIC_API_KEY"] == "in-memory-only"
    assert manager.submitted["config"]["key_fingerprint"]
    assert manager.submitted["received_perf_ns"] > 0
    assert manager.submitted["received_utc"].endswith("Z")


def test_message_queues_instruction_while_suite_is_busy(monkeypatch):
    manager = _FakeInteractiveManager()
    manager.busy = True
    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", manager)
    monkeypatch.setattr(A, "TURN_TASK", None)
    monkeypatch.setattr(A, "PROVIDER_CONFIGURED", True)
    monkeypatch.setattr(A, "PROVIDER_ENV", {"ANTHROPIC_API_KEY": "memory"})

    result = asyncio.run(A.message({
        "text": "下一条先检查登录态", "client_message_id": "instruction-1",
    }))

    assert result["queued_instruction"] is True
    assert manager.instruction == {
        "text": "下一条先检查登录态", "client_message_id": "instruction-1",
    }
