"""Local web application for operating Android agents."""
import asyncio
import base64
import glob
import hashlib
import io
import os
import subprocess
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

_HERE = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))

DATA_ROOT = os.environ.get("MOBILE_AGENT_PLATFORM_DATA_DIR", "").strip()
UPLOADS = os.path.join(DATA_ROOT, "uploads") if DATA_ROOT else os.path.join(_HERE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)
OUT_BASE = DATA_ROOT or os.path.join(_PACKAGE_ROOT, "runs")
os.makedirs(OUT_BASE, exist_ok=True)
ALLOWED_EXT = {".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".txt", ".csv"}

from mobile_agent_platform.agent import tools    # noqa: E402
from mobile_agent_platform.agent.web import events   # noqa: E402
from mobile_agent_platform.agent.web.devices import DeviceSupervisor  # noqa: E402
from mobile_agent_platform.agent.auth import (  # noqa: E402
    DEFAULT_PROVIDER, PROVIDER_PRESETS, claude_sdk_env,
)
from mobile_agent_platform.agent.web.run_store import RunCoordinator  # noqa: E402
from mobile_agent_platform.agent.web.executor import ExecutorManager, InteractiveExecutorManager  # noqa: E402
from mobile_agent_platform.agent.telemetry import provider_key_fingerprint, utc_ts_ms  # noqa: E402
from mobile_agent_platform.agent.web.plugin_settings import (  # noqa: E402
    PluginContext, discover_plugins, plugin_descriptors,
)

app = FastAPI()
BUS = events.EventBus()
CONTROL = None
SCREEN_ON = False
TURN_TASK = None   # 当前对话轮的 asyncio.Task；回合制并发护栏用
DEVICE_SUPERVISOR = DeviceSupervisor(preferred_serial=os.environ.get("DEVICE_SERIAL", ""))
ACTIVE_DEVICE = ""
DEVICE_LOOP_ON = False
RUN_COORDINATOR = None
EXECUTOR_MANAGER = None
INTERACTIVE_MANAGER = None
PROVIDER_ID = os.environ.get("MOBILE_AGENT_PLATFORM_PROVIDER", DEFAULT_PROVIDER)
if PROVIDER_ID not in PROVIDER_PRESETS:
    PROVIDER_ID = DEFAULT_PROVIDER
PROVIDER_CONFIGURED = bool(claude_sdk_env(provider_id=PROVIDER_ID).get("ANTHROPIC_API_KEY") or
                           claude_sdk_env(provider_id=PROVIDER_ID).get("ANTHROPIC_AUTH_TOKEN"))
PROVIDER_KEY_FINGERPRINT = "environment" if PROVIDER_CONFIGURED else ""
PROVIDER_ENV = claude_sdk_env(provider_id=PROVIDER_ID) if PROVIDER_CONFIGURED else None
PROVIDER_MODEL = (PROVIDER_ENV or {}).get("ANTHROPIC_MODEL", "")


def _settings_busy() -> bool:
    return bool(
        (TURN_TASK and not TURN_TASK.done()) or
        (INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.busy)
    )


PLUGIN_CONTEXT = PluginContext(
    data_root=DATA_ROOT,
    uploads_dir=UPLOADS,
    is_busy=_settings_busy,
)
SETTINGS_PLUGINS = discover_plugins()
for _plugin in SETTINGS_PLUGINS:
    if _plugin.create_router:
        app.include_router(
            _plugin.create_router(PLUGIN_CONTEXT),
            prefix=f"/api/settings/plugins/{_plugin.plugin_id}",
            tags=["settings-plugin"],
        )


# ---------- 安全工具（纯函数，可单测） ----------
def safe_filename(name):
    base = os.path.basename(name or "")
    if not base or base.startswith("."):
        return None
    ext = os.path.splitext(base)[1].lower()
    return base if ext in ALLOWED_EXT else None


def evidence_path(out_dir, name):
    if not out_dir or not name or name != os.path.basename(name):
        return None   # 只接受裸文件名；含路径分隔/../ 一律拒
    rp = os.path.realpath(os.path.join(out_dir, name))
    root = os.path.realpath(out_dir)
    return rp if rp.startswith(root + os.sep) and os.path.isfile(rp) else None


PREVIEW_W = 540      # 前端 #screen 只显示 257x557 CSS px @dpr2 ≈ 514 物理像素宽，540 已够；
PREVIEW_Q = 75       # 推 1080 宽是 4.4 倍像素纯浪费(缩放时全丢弃)
# ⚠️ 这里降的是**给人看的预览**。AI 看的截图走完全独立的另一条路(tools.py:save_screenshot →
# server.py 自己一次 adb screencap → PIL 缩到长边 1568 → JPEG → MCP tool result，带 scale/coord_hint
# 让 AI 换算设备坐标)。改这里对 AI 判断零影响；反过来 1568 那个数字是实测调出来的(768 太糊会点偏)，别动。


def shrink_preview(raw: bytes):
    """全屏 PNG 字节 → (JPEG 字节, mime)。纯函数，可单测。坏数据退回原字节，绝不炸预览循环。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if im.width > PREVIEW_W:
            im = im.resize((PREVIEW_W, round(im.height * PREVIEW_W / im.width)), Image.BILINEAR)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=PREVIEW_Q)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return raw, "image/png"


def run_dir(run_id):
    if RUN_COORDINATOR:
        current = RUN_COORDINATOR.store.run_dir(run_id)
        if current:
            return current
    rid = os.path.basename(run_id or "")
    if not rid:
        return None
    d = os.path.realpath(os.path.join(OUT_BASE, f"run-web-{rid}"))
    return d if d.startswith(os.path.realpath(OUT_BASE) + os.sep) and os.path.isdir(d) else None


class Control:
    def __init__(self):
        self.stopped = False
        self.paused = asyncio.Event()
        self.paused.set()   # set=运行, clear=暂停
        self.instructions = []


def _grab_preview():
    """采一帧并降载。跑在线程里：adb screencap 实测 370ms、PIL 编码 ~8ms，都不能占事件循环。"""
    snap = DEVICE_SUPERVISOR.snapshot()
    serial = snap.get("selected_serial") if snap.get("status") == "ready" else ""
    if not serial:
        return None
    result = subprocess.run(
        ["adb", "-s", serial, "exec-out", "screencap", "-p"], capture_output=True)
    if result.returncode != 0:
        return None
    raw = result.stdout
    if not raw:
        return None            # 0 字节 = FLAG_SECURE 安全窗口，没图可推
    return shrink_preview(raw)


async def _screen_loop():
    while SCREEN_ON:
        # 没人连着就别采：一次 adb screencap 要 370ms，无客户端时纯空转。
        # 代价只是关掉浏览器再打开时首帧要等 ≤1.6s。
        if BUS.client_count:
            try:
                got = await asyncio.to_thread(_grab_preview)
                if got:
                    data, mime = got
                    await BUS.put(events.screen(base64.b64encode(data).decode(), mime))
            except Exception:
                pass
        await asyncio.sleep(1.6)


def _bind_device(snapshot: dict) -> None:
    """把 supervisor 选择结果同步给 in-process device MCP；断开时必须清旧缓存。"""
    global ACTIVE_DEVICE
    serial = snapshot.get("selected_serial") if snapshot.get("status") == "ready" else ""
    if serial and serial != ACTIVE_DEVICE:
        tools.server.configure_device(serial)
        ACTIVE_DEVICE = serial
    elif not serial and ACTIVE_DEVICE:
        tools.server.clear_device()
        ACTIVE_DEVICE = ""


async def _device_loop():
    """周期探测 USB/ADB 状态；只在状态变化时广播，避免刷屏。"""
    last = None
    while DEVICE_LOOP_ON:
        preserve = bool(INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.active)
        snapshot = await asyncio.to_thread(
            DEVICE_SUPERVISOR.refresh, preserve_missing_selection=preserve,
        )
        _bind_device(snapshot)
        if snapshot != last:
            await BUS.put(events.device_status(snapshot))
            last = snapshot
        await asyncio.sleep(2.0)


@app.on_event("startup")
async def _startup():
    global CONTROL, SCREEN_ON, DEVICE_LOOP_ON, RUN_COORDINATOR, EXECUTOR_MANAGER, INTERACTIVE_MANAGER
    asyncio.create_task(BUS.broadcast_loop())
    CONTROL = Control()
    RUN_COORDINATOR = RunCoordinator(
        os.path.join(OUT_BASE, "runs"), BUS.put, DEVICE_SUPERVISOR.snapshot
    )
    EXECUTOR_MANAGER = ExecutorManager()
    INTERACTIVE_MANAGER = InteractiveExecutorManager(RUN_COORDINATOR)
    tools.CONTROL = CONTROL   # 方案A：让每个设备工具的边界闸门(tools._gate)读到暂停/停止；对话档与套件档共用同一 Control
    initial_provider_env = PROVIDER_ENV
    tools.RUN_CONTEXT = {"uploads_dir": UPLOADS, "out_base": OUT_BASE,
                         "emit": BUS.put, "control": CONTROL,
                         "provider_env": initial_provider_env,
                         "key_fingerprint": provider_key_fingerprint(initial_provider_env),
                         "run_coordinator": RUN_COORDINATOR,
                         "executor_manager": EXECUTOR_MANAGER}
    snapshot = await asyncio.to_thread(DEVICE_SUPERVISOR.refresh)
    _bind_device(snapshot)
    SCREEN_ON = True
    DEVICE_LOOP_ON = True
    asyncio.create_task(_screen_loop())
    asyncio.create_task(_device_loop())


@app.on_event("shutdown")
async def _shutdown():
    global SCREEN_ON, DEVICE_LOOP_ON
    SCREEN_ON = False
    DEVICE_LOOP_ON = False
    if INTERACTIVE_MANAGER:
        await INTERACTIVE_MANAGER.close()


@app.get("/api/status")
async def status():
    return {
        "device": DEVICE_SUPERVISOR.snapshot(),
        "provider": {
            "configured": PROVIDER_CONFIGURED,
            "provider_id": PROVIDER_ID,
            "model": PROVIDER_MODEL,
            "fingerprint": PROVIDER_KEY_FINGERPRINT,
            "storage": "memory" if PROVIDER_KEY_FINGERPRINT != "environment" else "developer_env",
        },
        "interactive": {
            "active": bool(INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.active),
            "busy": bool(INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.busy),
            "run_id": INTERACTIVE_MANAGER.run_id if INTERACTIVE_MANAGER else "",
        },
    }


@app.get("/api/settings/plugins")
async def settings_plugins():
    return {"plugins": plugin_descriptors(SETTINGS_PLUGINS, PLUGIN_CONTEXT)}


@app.post("/api/model-provider")
async def set_model_provider(payload: dict):
    """Replace the in-memory model configuration without persisting credentials."""
    global PROVIDER_ID, PROVIDER_CONFIGURED, PROVIDER_KEY_FINGERPRINT, PROVIDER_ENV, PROVIDER_MODEL
    if TURN_TASK and not TURN_TASK.done():
        return JSONResponse({"error": "当前任务运行中，请停止或等待完成后再更换 Key"}, status_code=409)
    key = str(payload.get("api_key") or "").strip()
    if len(key) < 8 or any(ch.isspace() for ch in key):
        return JSONResponse({"error": "请输入有效的 API Key"}, status_code=400)
    provider_id = str(payload.get("provider_id") or DEFAULT_PROVIDER).strip().lower()
    if provider_id not in PROVIDER_PRESETS:
        return JSONResponse({"error": "不支持的模型服务类型"}, status_code=400)
    base_url = str(payload.get("base_url") or "").strip()
    if base_url:
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or any(ch.isspace() for ch in base_url):
            return JSONResponse({"error": "Base URL 必须是有效的 HTTP/HTTPS 地址"}, status_code=400)
    if provider_id == "custom" and not base_url:
        return JSONResponse({"error": "自定义服务必须提供 Base URL"}, status_code=400)
    model = str(payload.get("model") or "").strip()
    if len(model) > 128 or any(ch.isspace() for ch in model):
        return JSONResponse({"error": "模型名称不能包含空白，且不能超过 128 个字符"}, status_code=400)
    provider_env = claude_sdk_env(
        api_key=key, base_url=base_url, model=model, provider_id=provider_id,
    )
    if INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.active:
        await INTERACTIVE_MANAGER.close()
    PROVIDER_ENV = provider_env
    PROVIDER_ID = provider_id
    PROVIDER_MODEL = provider_env.get("ANTHROPIC_MODEL", "")
    PROVIDER_KEY_FINGERPRINT = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    tools.RUN_CONTEXT["provider_env"] = provider_env
    tools.RUN_CONTEXT["key_fingerprint"] = PROVIDER_KEY_FINGERPRINT
    PROVIDER_CONFIGURED = True
    return {
        "ok": True,
        "provider": {
            "configured": True, "provider_id": PROVIDER_ID, "model": PROVIDER_MODEL,
            "fingerprint": PROVIDER_KEY_FINGERPRINT, "storage": "memory",
        },
    }


@app.post("/api/device/select")
async def select_device(payload: dict):
    if INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.busy:
        return JSONResponse({"error": "当前任务运行中，请停止或等待完成后再切换设备"}, status_code=409)
    if INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.active:
        await INTERACTIVE_MANAGER.close()
    try:
        snapshot = await asyncio.to_thread(DEVICE_SUPERVISOR.select, payload.get("serial", ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    _bind_device(snapshot)
    await BUS.put(events.device_status(snapshot))
    return {"ok": True, "device": snapshot}


@app.post("/upload")
async def upload(file: UploadFile = File(...)):
    fn = safe_filename(file.filename)
    if not fn:
        return JSONResponse({"error": "文件名或类型不允许"}, status_code=400)
    path = os.path.join(UPLOADS, fn)   # 统一写 uploads 根，run_test_suite 按 basename 取
    with open(path, "wb") as f:
        f.write(await file.read())
    sheets = []
    if fn.lower().endswith((".xlsx", ".xls")):
        import openpyxl
        sheets = openpyxl.load_workbook(path, read_only=True).sheetnames
    return {"file_id": fn, "filename": fn, "sheets": sheets}


EFFORTS = ("low", "medium", "high", "max")


async def _pick_effort(raw) -> str:
    """Validate the requested reasoning effort and fall back to ``high``.
    空串/缺字段=旧客户端或非前端直接 POST,静默回退,不刷警告(否则 warn 就成噪音了)。"""
    val = str(raw or "").strip().lower()
    if val in EFFORTS:
        return val
    if val:   # 传了东西但不认识 → 是 bug,别吞
        await BUS.put(events.warn(f"推理深度值非法({val})，已回退 high"))
    return "high"


@app.post("/message")
async def message(payload: dict):
    global TURN_TASK
    received_perf_ns = time.perf_counter_ns()
    received_utc = utc_ts_ms()
    text = (payload.get("text") or "").strip()
    file = payload.get("file")   # {filename, sheets} 或 None（随消息附带的已上传文件）
    if not text and not file:
        return JSONResponse({"error": "空消息"}, status_code=400)
    if not PROVIDER_CONFIGURED or not PROVIDER_ENV:
        return JSONResponse({"error": "请先在设置中配置模型服务 API Key"}, status_code=401)
    busy = ((TURN_TASK and not TURN_TASK.done()) or
            (INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.busy))
    client_message_id = str(payload.get("client_message_id") or "").strip()[:100]
    if busy:
        if text and not file and INTERACTIVE_MANAGER and await INTERACTIVE_MANAGER.instruct(
                text, client_message_id=client_message_id):
            return {"ok": True, "queued_instruction": True,
                    "run_id": INTERACTIVE_MANAGER.run_id}
        return JSONResponse({"error": "当前仍在执行；只有套件运行时可追加指令，否则请等待或停止"}, status_code=409)

    # Key 设置中的模型名已映射到主 agent 和子 agent；Run 同步记录实际选择。
    tools.RUN_CONTEXT["model"] = PROVIDER_MODEL
    # 前端选择的推理深度会传给套件子 agent；仅放行跨服务的通用档位。
    # (EffortLevel 只是 type hint,transport 直接拼成 --effort 交给 CLI),错值不会在 Python 层报错。
    tools.RUN_CONTEXT["effort"] = await _pick_effort(payload.get("effort"))

    snapshot = DEVICE_SUPERVISOR.snapshot()
    effort = tools.RUN_CONTEXT["effort"]
    config = {
        "serial": snapshot.get("selected_serial") or "",
        "device": snapshot,
        "provider_env": PROVIDER_ENV,
        "model": PROVIDER_MODEL,
        "key_fingerprint": provider_key_fingerprint(PROVIDER_ENV),
        "uploads_dir": UPLOADS,
        "effort": effort,
    }
    try:
        TURN_TASK = await INTERACTIVE_MANAGER.submit(
            config, text, file=file, effort=effort, client_message_id=client_message_id,
            received_perf_ns=received_perf_ns, received_utc=received_utc,
        )
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)

    # HTTP 已在 user_message 落盘后返回；后台任务异常已由 manager 写入 durable error。
    TURN_TASK.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
    return {"ok": True, "run_id": INTERACTIVE_MANAGER.run_id}


@app.post("/respond")
async def respond(payload: dict):
    if INTERACTIVE_MANAGER and await INTERACTIVE_MANAGER.respond(payload.get("answer", "")):
        return {"ok": True}
    return JSONResponse({"error": "无等待中的人工请求"}, status_code=400)


@app.post("/control")
async def control(payload: dict):
    act = payload.get("action")
    if act == "stop":
        if INTERACTIVE_MANAGER:
            await INTERACTIVE_MANAGER.control("stop")
    elif act == "pause":
        if INTERACTIVE_MANAGER:
            await INTERACTIVE_MANAGER.control("pause")
    elif act == "resume":
        if INTERACTIVE_MANAGER:
            await INTERACTIVE_MANAGER.control("resume")
    return {"ok": True, "action": act}


@app.get("/api/snapshot")
async def snapshot(after: int = 0):
    history = INTERACTIVE_MANAGER.events_after(after) if INTERACTIVE_MANAGER else []
    return {
        "run_id": INTERACTIVE_MANAGER.run_id if INTERACTIVE_MANAGER else "",
        "busy": bool(INTERACTIVE_MANAGER and INTERACTIVE_MANAGER.busy),
        "events": history,
        "last_event_seq": max([int(e.get("event_seq") or 0) for e in history], default=int(after or 0)),
        "device": DEVICE_SUPERVISOR.snapshot(),
    }


@app.get("/download")
async def download(run_id: str = ""):
    d = run_dir(run_id)
    if d:
        cands = sorted(glob.glob(os.path.join(d, "*.xlsx")))
        cands += sorted(glob.glob(os.path.join(d, "attempts", "*", "*.xlsx")))
        if cands:
            return FileResponse(cands[0], filename=os.path.basename(cands[0]))
    return JSONResponse({"error": "暂无回填结果"}, status_code=404)


@app.get("/evidence")
async def evidence(run_id: str = "", name: str = ""):
    d = run_dir(run_id)
    p = evidence_path(d, name) if d else None
    if p:
        return FileResponse(p)
    return JSONResponse({"error": "禁止"}, status_code=403)


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    try:
        after = max(0, int(websocket.query_params.get("after", "0")))
    except (TypeError, ValueError):
        after = 0
    await BUS.subscribe(
        websocket,
        lambda: INTERACTIVE_MANAGER.events_after(after) if INTERACTIVE_MANAGER else [],
    )
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        await BUS.unsubscribe(websocket)


app.mount("/", StaticFiles(directory=_HERE, html=True), name="static")
