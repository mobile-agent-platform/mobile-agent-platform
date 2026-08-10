"""每个 active Run 一个独立 spawn 子进程；Windows 与 macOS 使用同一边界。"""

from __future__ import annotations

import asyncio
import inspect
import multiprocessing
import os
import queue
import time
import uuid
from dataclasses import dataclass

try:
    from mobile_agent_platform.agent.telemetry import PhaseTimer, environment_fingerprint, utc_ts_ms
except ModuleNotFoundError:
    from mobile_agent_platform.agent.telemetry import PhaseTimer, environment_fingerprint, utc_ts_ms


class _ChildControl:
    def __init__(self):
        self.stopped = False
        self.paused = asyncio.Event()
        self.paused.set()
        self.instructions: list[str] = []
        self.human_answers: list[str] = []


def _queue_get(channel, timeout=0.2):
    try:
        return channel.get(timeout=timeout)
    except queue.Empty:
        return None


async def _command_loop(channel, control: _ChildControl, respond=None):
    while True:
        command = await asyncio.to_thread(_queue_get, channel)
        if command is None:
            continue
        if isinstance(command, str):
            command = {"action": command}
        action = command.get("action")
        if action == "pause":
            control.paused.clear()
        elif action == "resume":
            control.paused.set()
        elif action == "instruction":
            text = str(command.get("text") or "").strip()
            if text:
                control.instructions.append(text)
        elif action == "respond" and respond is not None:
            respond(str(command.get("answer") or ""))
        elif action in ("stop", "shutdown"):
            control.stopped = True
            control.paused.set()
            if respond is not None:
                respond("停止")
            if action == "shutdown":
                return


async def _suite_child(config: dict, events, commands):
    from mobile_agent_platform.agent import runner
    from mobile_agent_platform import server
    from mobile_agent_platform.agent import tools

    serial = config["serial"]
    server.configure_device(serial)
    control = _ChildControl()
    tools.CONTROL = control
    human_future = None

    async def emit(event):
        events.put({"kind": "event", "event": event})

    async def ask_human(question):
        nonlocal human_future
        human_future = asyncio.get_running_loop().create_future()
        await emit({"type": "need_human", "question": str(question or "")})
        try:
            return await human_future
        finally:
            human_future = None

    def respond_human(answer):
        if human_future is not None and not human_future.done():
            human_future.set_result(answer)

    # 沿用原有单问题模型：现有 event queue 发问，command queue 收答。
    tools.ASK_HUMAN_HOOK = ask_human
    listener = asyncio.create_task(_command_loop(commands, control, respond_human))
    try:
        summary = await runner.run_suite(
            config["xlsx"], config["sheet"], config.get("app", ""), config["out_dir"],
            config.get("stop_on_fail", True), config.get("max_cases", 0),
            emit=emit, control=control, notes=config.get("notes", ""),
            start_seq=config.get("start_seq", 0), model=config.get("model", ""),
            effort=config.get("effort", ""), provider_env=config.get("provider_env"),
        )
        events.put({"kind": "result", "summary": summary})
    except BaseException as exc:
        events.put({"kind": "error", "error_type": type(exc).__name__,
                    "message": str(exc)[:500]})
    finally:
        tools.ASK_HUMAN_HOOK = None
        commands.put("shutdown")
        try:
            await asyncio.wait_for(listener, timeout=1.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            listener.cancel()
        server.clear_device()
        events.put({"kind": "done"})


async def _interactive_child(config: dict, channel, commands):
    """持久 interactive executor：一个子进程内保留多轮 SDK 会话和设备上下文。"""
    control = _ChildControl()
    active_turn_id = ""
    turn_chat_done = False
    current_turn = None
    human_future = None
    phase_path = os.path.join(config["attempt_dir"], "trace", "interactive", "phase_timing.jsonl")
    session_timing = PhaseTimer(
        phase_path,
        {"scope": "interactive_session"},
        origin_ns=config.get("executor_queued_perf_ns"),
        origin_utc=config.get("executor_queued_utc", ""),
    )
    session_timing.mark("executor_received", pid=os.getpid())

    async def emit(event):
        nonlocal turn_chat_done
        payload = dict(event or {})
        if payload.get("type") == "chat_done" and active_turn_id:
            turn_chat_done = True
        if active_turn_id and not payload.get("turn_id"):
            payload["turn_id"] = active_turn_id
        channel.put({"kind": "event", "event": payload})

    async def ask_human(question):
        nonlocal human_future
        human_future = asyncio.get_running_loop().create_future()
        await emit({"type": "need_human", "question": question})
        try:
            return await human_future
        finally:
            human_future = None

    session = None
    server = None
    tools = None
    try:
        if not config.get("probe"):
            from mobile_agent_platform import server as device_server
            from mobile_agent_platform.agent import tools as device_tools
            from mobile_agent_platform.agent.web.run_store import RunCoordinator
            from mobile_agent_platform.agent.web.session import ChatSession

            server = device_server
            tools = device_tools
            serial = config["serial"]
            server.configure_device(serial)
            tools.CONTROL = control
            tools.ASK_HUMAN_HOOK = ask_human
            tools.set_trace_dir(os.path.join(config["attempt_dir"], "trace", "interactive"))

            async def forward_nested(event):
                payload = dict(event or {})
                if payload.get("run_id"):
                    payload["nested_run_id"] = payload["run_id"]
                await emit(payload)

            fixed_device = dict(config["device"])
            nested_coordinator = RunCoordinator(
                config["runs_root"], forward_nested, lambda: fixed_device, recover=False,
            )
            nested_executor = ExecutorManager()
            tools.RUN_CONTEXT = {
                "uploads_dir": config["uploads_dir"],
                "out_base": config["attempt_dir"],
                "emit": emit,
                "control": control,
                "provider_env": config.get("provider_env"),
                "run_coordinator": nested_coordinator,
                "executor_manager": nested_executor,
                "model": config.get("model", ""),
                "effort": config.get("effort", "high"),
                "key_fingerprint": config.get("key_fingerprint", ""),
            }
            session = ChatSession(emit, provider_env=config.get("provider_env"))
            session_timing.mark("sdk_connect_started")
            await session.connect()
            session_timing.mark("sdk_connect_completed")
        channel.put({"kind": "ready", "pid": os.getpid()})

        async def run_turn(command):
            nonlocal active_turn_id, turn_chat_done
            active_turn_id = command["turn_id"]
            turn_chat_done = False
            control.stopped = False
            control.paused.set()
            turn_timing = PhaseTimer(
                phase_path,
                {"scope": "interactive_turn", "turn_id": active_turn_id},
                origin_ns=command.get("server_received_perf_ns"),
                origin_utc=command.get("server_received_utc", ""),
            )
            if command.get("server_received_perf_ns"):
                turn_timing.mark_at(
                    "server_received", command["server_received_perf_ns"],
                    command.get("server_received_utc", ""),
                )
            if command.get("queued_perf_ns"):
                turn_timing.mark_at(
                    "queued", command["queued_perf_ns"], command.get("queued_utc", ""),
                )
            turn_timing.mark("executor_received")
            try:
                if config.get("probe"):
                    turn_timing.mark("sdk_query_started")
                    await emit({"type": "chat_delta", "text": f"echo:{command.get('text', '')}"})
                    turn_timing.mark("first_sdk_message", message_type="probe")
                    turn_timing.mark("first_assistant_content", model="probe")
                    turn_timing.mark("result_received", model="probe", service_tier="local")
                    await emit({"type": "chat_done"})
                else:
                    tools.RUN_CONTEXT["effort"] = command.get("effort", "high")
                    await session.send(
                        command.get("text", ""), file=command.get("file"),
                        phase_timer=turn_timing,
                    )
            except BaseException as exc:
                if not control.stopped:
                    await emit({"type": "error", "msg": str(exc)[:500],
                                "error_type": type(exc).__name__})
            finally:
                if not turn_chat_done:
                    await emit({"type": "chat_done"})
                channel.put({"kind": "turn_done", "turn_id": active_turn_id})
                active_turn_id = ""

        shutting_down = False
        while not shutting_down:
            command = await asyncio.to_thread(_queue_get, commands)
            if command is None:
                continue
            if isinstance(command, str):
                command = {"action": command}
            action = command.get("action")
            if action == "send":
                if current_turn and not current_turn.done():
                    channel.put({"kind": "turn_error", "turn_id": command.get("turn_id", ""),
                                 "message": "上一轮仍在执行"})
                else:
                    current_turn = asyncio.create_task(run_turn(command))
            elif action == "pause":
                control.paused.clear()
            elif action == "resume":
                control.paused.set()
            elif action == "respond":
                if human_future and not human_future.done():
                    human_future.set_result(command.get("answer", ""))
                else:
                    # 嵌套套件的 ask_human 在另一子进程，由 ExecutorManager 继续转发。
                    control.human_answers.append(command.get("answer", ""))
            elif action == "instruction":
                text = str(command.get("text") or "").strip()
                if text:
                    control.instructions.append(text)
            elif action == "stop":
                control.stopped = True
                control.paused.set()
                if human_future and not human_future.done():
                    human_future.set_result("停止")
                if session:
                    await session.stop()
            elif action == "shutdown":
                shutting_down = True
                control.stopped = True
                control.paused.set()
                if human_future and not human_future.done():
                    human_future.set_result("停止")
                if session:
                    await session.stop()

        if current_turn and not current_turn.done():
            try:
                await asyncio.wait_for(current_turn, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                current_turn.cancel()
        if session:
            await session.close()
    except BaseException as exc:
        channel.put({"kind": "fatal", "error_type": type(exc).__name__,
                     "message": str(exc)[:500]})
    finally:
        if server:
            server.clear_device()
        channel.put({"kind": "closed"})


def _worker_main(config: dict, events, commands):
    if config.get("kind") == "probe":
        events.put({"kind": "result", "summary": {
            "pid": os.getpid(), "serial": config.get("serial", ""),
        }})
        events.put({"kind": "done"})
        return
    if config.get("kind") == "interactive":
        asyncio.run(_interactive_child(config, events, commands))
        return
    asyncio.run(_suite_child(config, events, commands))


@dataclass(frozen=True)
class ExecutorResult:
    summary: dict
    pid: int


class ExecutorManager:
    """同一 Companion 只允许一个 active executor；每次 Run 都重新 spawn。"""

    def __init__(self):
        self._lock = asyncio.Lock()

    async def _run(self, config: dict, emit=None, control=None) -> ExecutorResult:
        if self._lock.locked():
            raise RuntimeError("本机已有 active executor")
        async with self._lock:
            context = multiprocessing.get_context("spawn")
            events = context.Queue()
            commands = context.Queue()
            # 不能设 daemon=True：executor 内还需要启动 Claude Code CLI 子进程。
            process = context.Process(target=_worker_main, args=(config, events, commands), daemon=False)
            process.start()
            result = None
            error = None
            sent_state = None
            dead_empty_polls = 0
            try:
                while True:
                    if control is not None:
                        state = "stop" if getattr(control, "stopped", False) else (
                            "resume" if getattr(control, "paused", None) is None
                            or control.paused.is_set() else "pause"
                        )
                        if state != sent_state:
                            commands.put({"action": state})
                            sent_state = state
                        instructions = list(getattr(control, "instructions", []) or [])
                        for instruction in instructions:
                            commands.put({"action": "instruction",
                                          "text": instruction})
                        if instructions:
                            del control.instructions[:len(instructions)]
                        answers = list(getattr(control, "human_answers", []) or [])
                        for answer in answers:
                            commands.put({"action": "respond", "answer": answer})
                        if answers:
                            del control.human_answers[:len(answers)]
                    message = await asyncio.to_thread(_queue_get, events)
                    if message:
                        dead_empty_polls = 0
                        kind = message.get("kind")
                        if kind == "event" and emit:
                            delivered = emit(message["event"])
                            if inspect.isawaitable(delivered):
                                await delivered
                        elif kind == "result":
                            result = message.get("summary") or {}
                        elif kind == "error":
                            error = f"{message.get('error_type', 'ExecutorError')}: {message.get('message', '')}"
                        elif kind == "done":
                            break
                    if not process.is_alive() and message is None:
                        # multiprocessing.Queue 的 feeder 可能比进程退出信号稍晚；留 1 秒排空。
                        dead_empty_polls += 1
                        if dead_empty_polls >= 5:
                            break
                await asyncio.to_thread(process.join, 2.0)
                if error:
                    raise RuntimeError(error)
                if result is None:
                    raise RuntimeError(f"executor 异常退出(exitcode={process.exitcode})")
                return ExecutorResult(result, process.pid or 0)
            finally:
                if process.is_alive():
                    commands.put("stop")
                    await asyncio.to_thread(process.join, 2.0)
                if process.is_alive():
                    process.terminate()
                    await asyncio.to_thread(process.join, 2.0)
                events.close()
                commands.close()

    async def run_suite(self, config: dict, emit=None, control=None) -> ExecutorResult:
        return await self._run({**config, "kind": "suite"}, emit=emit, control=control)

    async def probe(self, serial: str = "probe-device") -> ExecutorResult:
        return await self._run({"kind": "probe", "serial": serial})


class InteractiveExecutorManager:
    """主进程 supervisor：持久子进程、多轮 turn、durable Run 与浏览器无关生命周期。"""

    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.handle = None
        self.process = None
        self.events = None
        self.commands = None
        self._pump_task = None
        self._ready = None
        self._turns: dict[str, asyncio.Future] = {}
        self._busy = False
        self._suite_running = False
        self._current_turn_id = ""
        self._closing = False
        self._human_waiting = False
        self.pid = 0

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def active(self) -> bool:
        return self.handle is not None

    @property
    def suite_running(self) -> bool:
        return self._suite_running

    @property
    def run_id(self) -> str:
        return self.handle.run_id if self.handle else ""

    def events_after(self, after_seq: int = 0) -> list[dict]:
        if not self.handle:
            return []
        return self.coordinator.store.read_events(self.handle.record, after_seq)

    async def _persist(self, event: dict):
        if self.handle:
            return await self.handle.emit(event)
        return event

    async def _pump(self):
        try:
            while True:
                message = await asyncio.to_thread(_queue_get, self.events)
                if message is None:
                    if self.process and not self.process.is_alive():
                        raise RuntimeError(f"interactive executor 异常退出(exitcode={self.process.exitcode})")
                    continue
                kind = message.get("kind")
                if kind == "event":
                    event = message.get("event") or {}
                    if event.get("type") == "suite_start":
                        self._suite_running = True
                    elif event.get("type") == "suite_done":
                        self._suite_running = False
                    if event.get("type") == "need_human":
                        self._human_waiting = True
                    await self._persist(event)
                elif kind == "ready":
                    self.pid = int(message.get("pid") or 0)
                    if self._ready and not self._ready.done():
                        self._ready.set_result(message)
                elif kind == "turn_done":
                    turn_id = message.get("turn_id", "")
                    future = self._turns.pop(turn_id, None)
                    if future and not future.done():
                        future.set_result(True)
                    self._busy = False
                    self._current_turn_id = ""
                    self._human_waiting = False
                elif kind == "turn_error":
                    turn_id = message.get("turn_id", "")
                    future = self._turns.pop(turn_id, None)
                    if future and not future.done():
                        future.set_exception(RuntimeError(message.get("message", "turn error")))
                    self._busy = False
                    self._current_turn_id = ""
                    self._human_waiting = False
                elif kind == "fatal":
                    raise RuntimeError(
                        f"{message.get('error_type', 'InteractiveExecutorError')}: {message.get('message', '')}"
                    )
                elif kind == "closed":
                    return
        except asyncio.CancelledError:
            # 事件泵受控取消不是 executor 崩溃；正常 close 写 completed，
            # 进程异常消失则由下次启动的 recover_incomplete 写 interrupted。
            raise
        except Exception as exc:
            if self._ready and not self._ready.done():
                self._ready.set_exception(exc)
            for future in self._turns.values():
                if not future.done():
                    future.set_exception(exc)
            self._turns.clear()
            self._busy = False
            self._suite_running = False
            self._current_turn_id = ""
            self._human_waiting = False
            if self.handle and not self._closing:
                await self._persist({"type": "error", "msg": str(exc)[:500],
                                     "error_type": type(exc).__name__})
                await self._persist({"type": "chat_done"})
                self.handle.finish("failed")
                self.handle = None

    async def _spawn(self, config: dict):
        context = multiprocessing.get_context("spawn")
        self.events = context.Queue()
        self.commands = context.Queue()
        worker_config = {
            **config,
            "kind": "interactive",
            "executor_queued_perf_ns": time.perf_counter_ns(),
            "executor_queued_utc": utc_ts_ms(),
        }
        self.process = context.Process(
            target=_worker_main, args=(worker_config, self.events, self.commands), daemon=False,
        )
        self._ready = asyncio.get_running_loop().create_future()
        self.process.start()
        self._pump_task = asyncio.create_task(self._pump())
        await asyncio.wait_for(asyncio.shield(self._ready), timeout=45.0)

    async def _execute_turn(self, config: dict, command: dict, future: asyncio.Future):
        try:
            if not self.process or not self.process.is_alive():
                await self._spawn(config)
            self.commands.put(command)
            await future
        except asyncio.CancelledError:
            # HTTP/FastAPI 收尾时取消后台 task 不应把正常关闭改写为 failed。
            raise
        except Exception as exc:
            self._busy = False
            self._turns.pop(command["turn_id"], None)
            await self._persist({"type": "error", "msg": str(exc)[:500],
                                 "error_type": type(exc).__name__,
                                 "turn_id": command["turn_id"]})
            await self._persist({"type": "chat_done", "turn_id": command["turn_id"]})
            if self.handle:
                self.handle.finish("failed")
                self.handle = None
            raise

    async def submit(self, config: dict, text: str, file=None, effort: str = "high",
                     client_message_id: str = "", received_perf_ns: int | None = None,
                     received_utc: str = "") -> asyncio.Task:
        if self._busy:
            raise RuntimeError("上一条还在执行，请先停止或等待完成")
        if not self.handle:
            self.handle = self.coordinator.begin({
                "source": "interactive", "model": config.get("model", ""), "effort": effort,
            }, environment=environment_fingerprint(
                config.get("provider_env"), config.get("key_fingerprint", ""),
            ))
        config = {
            **config,
            "attempt_dir": self.handle.attempt_dir,
            "runs_root": self.coordinator.store.root,
        }
        turn_id = str(uuid.uuid4())
        message_id = client_message_id or str(uuid.uuid4())
        await self._persist({
            "type": "user_message", "text": text, "file": file,
            "client_message_id": message_id, "turn_id": turn_id,
        })
        self._busy = True
        self._current_turn_id = turn_id
        future = asyncio.get_running_loop().create_future()
        self._turns[turn_id] = future
        server_received_perf_ns = int(received_perf_ns or time.perf_counter_ns())
        server_received_utc = received_utc or utc_ts_ms()
        command = {"action": "send", "turn_id": turn_id, "text": text,
                   "file": file, "effort": effort,
                   "server_received_perf_ns": server_received_perf_ns,
                   "server_received_utc": server_received_utc,
                   "queued_perf_ns": time.perf_counter_ns(),
                   "queued_utc": utc_ts_ms()}
        task = asyncio.create_task(self._execute_turn(config, command, future))
        return task

    async def instruct(self, text: str, client_message_id: str = "") -> bool:
        text = str(text or "").strip()
        if not text or not self._busy or not self._suite_running or not self.commands:
            return False
        message_id = client_message_id or str(uuid.uuid4())
        await self._persist({
            "type": "operator_instruction", "text": text,
            "client_message_id": message_id, "turn_id": self._current_turn_id,
            "apply_at": "next_safe_case_boundary",
        })
        self.commands.put({"action": "instruction", "text": text})
        return True

    async def control(self, action: str):
        if self.commands and action in {"pause", "resume", "stop"}:
            self.commands.put({"action": action})
            if action == "stop":
                was_waiting = self._human_waiting
                self._human_waiting = False
                if was_waiting:
                    await self._persist({
                        "type": "human_resolved", "reason": "stopped",
                        "turn_id": self._current_turn_id,
                    })

    async def respond(self, answer: str) -> bool:
        if not self.commands or not self._busy or not self._human_waiting:
            return False
        self.commands.put({"action": "respond", "answer": answer})
        self._human_waiting = False
        # 只落“已处理”状态，不记录人工回答内容；刷新回放时据此关闭旧弹窗。
        await self._persist({
            "type": "human_resolved", "reason": "answered",
            "turn_id": self._current_turn_id,
        })
        return True

    async def close(self):
        """受控关闭始终是 completed；failed 只由 executor 启动/运行崩溃路径写入。"""
        self._closing = True
        try:
            if self.commands:
                self.commands.put({"action": "shutdown"})
            if self.process:
                await asyncio.to_thread(self.process.join, 5.0)
                if self.process.is_alive():
                    self.process.terminate()
                    await asyncio.to_thread(self.process.join, 2.0)
            if self._pump_task and not self._pump_task.done():
                try:
                    await asyncio.wait_for(self._pump_task, timeout=2.0)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    self._pump_task.cancel()
            if self.handle:
                self.handle.finish("completed")
        finally:
            self.handle = None
            self.process = None
            self.pid = 0
            self._busy = False
            self._suite_running = False
            self._current_turn_id = ""
            self._human_waiting = False
            if self.events:
                self.events.close()
            if self.commands:
                self.commands.close()
            self.events = None
            self.commands = None
            self._closing = False
