import asyncio
import json
import os
import queue
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mobile_agent_platform.agent.web.executor import (  # noqa: E402
    ExecutorManager, InteractiveExecutorManager, _ChildControl, _command_loop, _suite_child,
)
from mobile_agent_platform.agent.web.events import EventBus  # noqa: E402
from mobile_agent_platform.agent.web.run_store import RunCoordinator  # noqa: E402


def test_executor_probe_runs_in_spawned_process():
    manager = ExecutorManager()
    parent_pid = os.getpid()

    result = asyncio.run(manager.probe("phone-a"))

    assert result.pid != parent_pid
    assert result.summary["serial"] == "phone-a"
    assert result.summary["pid"] == result.pid


def test_executor_manager_rejects_parallel_run():
    async def scenario():
        manager = ExecutorManager()
        await manager._lock.acquire()
        try:
            try:
                await manager.probe()
            except RuntimeError as exc:
                assert "active executor" in str(exc)
            else:
                raise AssertionError("并发 executor 应被拒绝")
        finally:
            manager._lock.release()

    asyncio.run(scenario())


def test_interactive_executor_keeps_one_child_across_turns_and_persists_events(tmp_path):
    async def scenario():
        delivered = []

        async def downstream(event):
            delivered.append(event)

        device = {
            "status": "ready", "selected_serial": "phone-a",
            "detail": {"manufacturer": "Xiaomi", "model": "Xiaomi 14"},
        }
        coordinator = RunCoordinator(str(tmp_path), downstream, lambda: device)
        manager = InteractiveExecutorManager(coordinator)
        config = {"probe": True, "serial": "phone-a", "device": device}

        first = await manager.submit(config, "第一轮", client_message_id="m1")
        await first
        first_pid = manager.pid
        second = await manager.submit(config, "第二轮", client_message_id="m2")
        await second

        assert first_pid and manager.pid == first_pid
        assert [e["text"] for e in delivered if e["type"] == "user_message"] == ["第一轮", "第二轮"]
        assert [e["text"] for e in delivered if e["type"] == "chat_delta"] == [
            "echo:第一轮", "echo:第二轮",
        ]
        assert all(e.get("event_id") for e in delivered)
        assert manager.events_after(0) == delivered
        phase_path = os.path.join(
            manager.handle.attempt_dir, "trace", "interactive", "phase_timing.jsonl",
        )
        phases = [__import__("json").loads(line) for line in open(phase_path, encoding="utf-8")]
        assert {record["phase"] for record in phases} >= {
            "executor_received", "server_received", "queued", "first_sdk_message", "result_received",
        }
        await manager.close()

    asyncio.run(scenario())


def test_browser_replays_prompt_reply_and_steps_after_it_was_closed(tmp_path):
    class FakeSocket:
        def __init__(self):
            self.events = []

        async def send_json(self, event):
            self.events.append(event)

    async def scenario():
        bus = EventBus()
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {"model": "S22"}}
        coordinator = RunCoordinator(str(tmp_path), bus.put, lambda: device)
        manager = InteractiveExecutorManager(coordinator)

        # 执行期间没有任何浏览器客户端；回复只能依靠 durable Run 保存。
        turn = await manager.submit(
            {"probe": True, "serial": "phone-a", "device": device},
            "关闭浏览器后继续", client_message_id="closed-browser-message",
        )
        await turn
        assert bus.client_count == 0

        reopened = FakeSocket()
        await bus.subscribe(reopened, lambda: manager.events_after(0))
        assert [event["type"] for event in reopened.events] == [
            "user_message", "chat_delta", "chat_done",
        ]
        assert reopened.events[0]["client_message_id"] == "closed-browser-message"
        assert reopened.events[1]["text"] == "echo:关闭浏览器后继续"
        await manager.close()

    asyncio.run(scenario())


def test_suite_instruction_is_durable_before_forwarding_to_child(tmp_path):
    async def scenario():
        delivered = []
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        coordinator = RunCoordinator(str(tmp_path), delivered.append, lambda: device)
        manager = InteractiveExecutorManager(coordinator)
        manager.handle = coordinator.begin({"source": "interactive"})
        manager.commands = queue.Queue()
        manager._busy = True
        manager._suite_running = True
        manager._current_turn_id = "turn-1"

        accepted = await manager.instruct("下一条先检查登录态", "instruction-1")

        assert accepted is True
        assert delivered[-1]["type"] == "operator_instruction"
        assert delivered[-1]["client_message_id"] == "instruction-1"
        assert manager.commands.get_nowait() == {
            "action": "instruction", "text": "下一条先检查登录态",
        }
        manager.handle.finish("completed")
        manager.handle = None

    asyncio.run(scenario())


def test_suite_command_loop_forwards_one_human_answer_and_stop_releases_waiter():
    async def scenario():
        commands = queue.Queue()
        control = _ChildControl()
        answers = []
        commands.put({"action": "respond", "answer": "已授权，继续"})
        commands.put({"action": "shutdown"})

        await _command_loop(commands, control, answers.append)

        assert answers == ["已授权，继续", "停止"]
        assert control.stopped is True

    asyncio.run(scenario())


def test_suite_child_ask_human_uses_existing_event_and_command_queues(monkeypatch):
    from mobile_agent_platform.agent import runner
    from mobile_agent_platform import server
    from mobile_agent_platform.agent import tools

    async def fake_run_suite(*args, **kwargs):
        answer = await tools.ASK_HUMAN_HOOK("请在手机上确认授权")
        return {"answer": answer}

    monkeypatch.setattr(runner, "run_suite", fake_run_suite)
    monkeypatch.setattr(server, "configure_device", lambda serial: None)
    monkeypatch.setattr(server, "clear_device", lambda: None)

    async def scenario():
        events = queue.Queue()
        commands = queue.Queue()
        task = asyncio.create_task(_suite_child({
            "serial": "phone-a", "xlsx": "unused.xlsx", "sheet": "S1",
            "out_dir": "unused",
        }, events, commands))

        question = await asyncio.to_thread(events.get, True, 1)
        assert question["kind"] == "event"
        assert question["event"] == {
            "type": "need_human", "question": "请在手机上确认授权",
        }
        commands.put({"action": "respond", "answer": "已授权，继续"})
        await asyncio.wait_for(task, timeout=2)

        messages = []
        while not events.empty():
            messages.append(events.get_nowait())
        result = next(message for message in messages if message["kind"] == "result")
        assert result["summary"]["answer"] == "已授权，继续"
        assert messages[-1]["kind"] == "done"
        assert tools.ASK_HUMAN_HOOK is None

    asyncio.run(scenario())


def test_interactive_manager_only_accepts_response_while_human_is_waiting(tmp_path):
    async def scenario():
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        manager = InteractiveExecutorManager(
            RunCoordinator(str(tmp_path), lambda event: None, lambda: device),
        )
        persisted = []

        async def persist(event):
            persisted.append(event)

        manager._persist = persist
        manager.commands = queue.Queue()
        manager._busy = True
        manager._current_turn_id = "turn-1"

        assert await manager.respond("过早回答") is False
        manager._human_waiting = True
        assert await manager.respond("继续") is True
        assert manager.commands.get_nowait() == {"action": "respond", "answer": "继续"}
        assert manager._human_waiting is False
        assert persisted == [{
            "type": "human_resolved", "reason": "answered", "turn_id": "turn-1",
        }]
        assert "继续" not in str(persisted)

    asyncio.run(scenario())


def test_interactive_manager_stop_resolves_waiting_human_without_answer(tmp_path):
    async def scenario():
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        manager = InteractiveExecutorManager(
            RunCoordinator(str(tmp_path), lambda event: None, lambda: device),
        )
        persisted = []

        async def persist(event):
            persisted.append(event)

        manager._persist = persist
        manager.commands = queue.Queue()
        manager._human_waiting = True
        manager._current_turn_id = "turn-2"

        await manager.control("stop")

        assert manager.commands.get_nowait() == {"action": "stop"}
        assert manager._human_waiting is False
        assert persisted == [{
            "type": "human_resolved", "reason": "stopped", "turn_id": "turn-2",
        }]

    asyncio.run(scenario())


def test_interactive_controlled_close_finishes_completed(tmp_path):
    async def scenario():
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        coordinator = RunCoordinator(str(tmp_path), lambda event: None, lambda: device)
        manager = InteractiveExecutorManager(coordinator)
        manager.handle = coordinator.begin({"source": "interactive"})
        manifest_path = os.path.join(manager.handle.run_dir, "manifest.json")

        await manager.close()

        manifest = json.load(open(manifest_path, encoding="utf-8"))
        assert manifest["status"] == "completed"
        assert manifest["attempts"][0]["status"] == "completed"

    asyncio.run(scenario())


def test_cancelled_interactive_supervisor_does_not_mark_run_failed(tmp_path):
    class AliveProcess:
        def is_alive(self):
            return True

    async def scenario():
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        coordinator = RunCoordinator(str(tmp_path), lambda event: None, lambda: device)
        manager = InteractiveExecutorManager(coordinator)
        manager.handle = coordinator.begin({"source": "interactive"})
        manifest_path = os.path.join(manager.handle.run_dir, "manifest.json")
        manager.process = AliveProcess()
        manager.commands = queue.Queue()
        future = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(manager._execute_turn(
            {}, {"turn_id": "turn-cancelled"}, future,
        ))
        await asyncio.sleep(0)

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("受控取消应保留 CancelledError 语义")

        manifest = json.load(open(manifest_path, encoding="utf-8"))
        assert manifest["status"] == "running"
        manager.handle.finish("completed")

    asyncio.run(scenario())


def test_interactive_executor_failure_marks_run_failed(tmp_path):
    class AliveProcess:
        def is_alive(self):
            return True

    async def scenario():
        device = {"status": "ready", "selected_serial": "phone-a", "detail": {}}
        coordinator = RunCoordinator(str(tmp_path), lambda event: None, lambda: device)
        manager = InteractiveExecutorManager(coordinator)
        manager.handle = coordinator.begin({"source": "interactive"})
        manifest_path = os.path.join(manager.handle.run_dir, "manifest.json")
        manager.process = AliveProcess()
        manager.commands = queue.Queue()
        future = asyncio.get_running_loop().create_future()
        future.set_exception(RuntimeError("executor crashed"))

        try:
            await manager._execute_turn({}, {"turn_id": "turn-failed"}, future)
        except RuntimeError:
            pass
        else:
            raise AssertionError("executor 崩溃必须传递失败")

        manifest = json.load(open(manifest_path, encoding="utf-8"))
        assert manifest["status"] == "failed"
        assert manifest["attempts"][0]["status"] == "failed"

    asyncio.run(scenario())
