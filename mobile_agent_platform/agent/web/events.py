"""事件层：事件构造 helper（type=函数名）+ WS 广播总线。前后端协议单一真源。"""
import asyncio


def chat_delta(text, role="assistant"):
    return {"type": "chat_delta", "role": role, "text": text}


def chat_done():
    return {"type": "chat_done"}


def user_message(text="", file=None, client_message_id="", turn_id=""):
    return {
        "type": "user_message", "text": text, "file": file,
        "client_message_id": client_message_id, "turn_id": turn_id,
    }


def thinking(text):
    return {"type": "thinking", "text": text}


def tool_call(name, summary="", status="ok"):
    return {"type": "tool_call", "name": name, "summary": summary, "status": status}


def tool_event(id, name, status="running", args="", cmd="", detail="", seq=None):
    """统一工具事件（Claude Code 式）：前端按 id 原地更新同一行——running→ok/fail。
    status: running(执行中/心跳) | ok | fail。args=参数摘要；cmd=等价底层命令(可折叠);
    detail=结果摘要；seq=套件用例号(可选)。心跳=对同一 id 重发 running(带最新 detail 倒计时)。"""
    return {"type": "tool_event", "id": str(id), "name": name, "status": status,
            "args": args, "cmd": cmd, "detail": detail, "seq": seq}


def screen(b64, mime="image/png"):
    return {"type": "screen", "data": b64, "mime": mime}


def device_status(snapshot: dict):
    """Companion/ADB 设备状态；不包含 API Key 等敏感信息。"""
    return {"type": "device_status", "device": snapshot}


def suite_start(run_id, cases):
    return {"type": "suite_start", "run_id": run_id, "cases": cases}


def case_start(seq):
    return {"type": "case_start", "seq": seq}


def case_result(**kw):
    return {"type": "case_result", **kw}


def suite_done(run_id, summary):
    return {"type": "suite_done", "run_id": run_id, "summary": summary}


def download_ready(run_id, filename):
    return {"type": "download_ready", "run_id": run_id, "filename": filename}


def need_human(question):
    return {"type": "need_human", "question": question}


def error(msg):
    return {"type": "error", "msg": msg}


def warn(msg):
    """非致命提醒：本轮继续跑，只是告诉用户"有东西不对，已按兜底处理"。
    刻意不复用 error——前端 error 分支会 unlock() 解锁发送键(语义=本轮结束)，
    一条提醒触发它会让用户在套件仍在跑时误以为能再发，撞上 /message 的 409 并发护栏。"""
    return {"type": "warn", "msg": msg}


class EventBus:
    """JSON 事件广播；快照回放期间阻止可靠事件越过 cursor。"""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.clients: list = []
        self._client_locks: dict = {}
        self._registry_lock = asyncio.Lock()

    @property
    def client_count(self) -> int:
        return len(self.clients)

    async def put(self, ev: dict):
        async with self._registry_lock:
            await self.q.put(ev)

    async def subscribe(self, websocket, replay_loader=None):
        """注册客户端并在同一可靠事件临界区完成 cursor 回放。"""
        async with self._registry_lock:
            if websocket not in self.clients:
                self.clients.append(websocket)
                self._client_locks[websocket] = asyncio.Lock()
            replay = replay_loader() if replay_loader else []
            lock = self._client_locks[websocket]
            async with lock:
                for event in replay:
                    await websocket.send_json(event)

    async def unsubscribe(self, websocket):
        async with self._registry_lock:
            if websocket in self.clients:
                self.clients.remove(websocket)
            self._client_locks.pop(websocket, None)

    async def _send_json(self, websocket, event):
        lock = self._client_locks.get(websocket)
        if lock is None:
            return
        async with lock:
            await websocket.send_json(event)

    async def broadcast_loop(self):
        while True:
            ev = await self.q.get()
            for ws in list(self.clients):
                try:
                    await self._send_json(ws, ev)
                except Exception:
                    await self.unsubscribe(ws)
