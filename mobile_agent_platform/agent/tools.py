"""
把 mobile-agent-platform/server.py 的手眼工具 in-process 包成 Claude Agent SDK 的 @tool。
server.py = 唯一工具库；这里只是薄封装 + report_result 防谎报护栏。
"""

import asyncio
import base64
import io
import json
import os
import time as _time

from mobile_agent_platform.agent import execution_context
from mobile_agent_platform.agent.telemetry import environment_fingerprint

# Device primitives are part of the public package.
from mobile_agent_platform import server  # noqa: E402
from mobile_agent_platform.agent.web.plugin_settings import discover_plugins  # noqa: E402
from claude_agent_sdk import tool, create_sdk_mcp_server  # noqa: E402

# ---- report_result 的共享回传：runner 每条用例前 reset，跑完读取 ----
LAST_RESULT: dict | None = None
# 最近一次 screenshot 实际发给模型的缩略图坐标系。单设备/单会话顺序执行，
# tap_screenshot 用它把模型看到的坐标自动换回设备坐标，禁止再让模型心算 scale。
LAST_SCREENSHOT_META: dict | None = None


def reset_result() -> None:
    global LAST_RESULT, LAST_SCREENSHOT_META
    LAST_RESULT = None
    LAST_SCREENSHOT_META = None


def _txt(obj) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}]}


def _compact_el(e: dict) -> dict:
    """紧凑元素：只留大脑决策必要字段，砍 bounds/class/空字段，省累积 token。"""
    o = {"c": e["center"]}
    if e.get("text"):
        o["t"] = e["text"]
    if e.get("resource_id"):
        o["rid"] = e["resource_id"].split("/")[-1]
    if e.get("content_desc") and not e.get("text"):
        o["desc"] = e["content_desc"]
    if e.get("clickable"):
        o["clk"] = 1
    if e.get("scrollable"):
        o["scr"] = 1
    if e.get("bounds_unreliable"):
        o["unrel"] = 1
    return o


def _compact_screen(d: dict, cap: int = 60) -> dict:
    if "elements" not in d:
        return d
    els = d["elements"]
    return {
        "focused_app": d.get("focused_app"),
        "wh": [d.get("width"), d.get("height")],
        "n": d.get("element_count"),
        "elements": [_compact_el(e) for e in els[:cap]],
        "_fmt": "c=center[x,y] t=text rid=resource_id desc=content_desc clk=clickable scr=scrollable unrel=bounds不可信(用选择器/截图)",
    }


async def _run(fn, *a, **k):
    """server 函数是同步阻塞(adb/u2)，丢线程跑，别堵事件循环。"""
    return await asyncio.to_thread(fn, *a, **k)


# ---- 暂停/停止闸门（方案A：把控制点下沉到每个设备动作的工具边界） ----
# app 启动时注入 tools.CONTROL = 同一个 Control(有 .stopped:bool 与 .paused:asyncio.Event)。
# 对话档(session)与套件档(runner.run_case)都用 tools.device_server() 建工具，共用本模块级 CONTROL，
# 故一处接线两档通吃。CLI / 纯 MCP 场景 CONTROL 为 None → _gate 直接放行，完全向后兼容。
CONTROL = None


async def _gate() -> bool:
    """工具边界闸门：pause→阻塞至 resume；返回 True 表示已 stop，调用方应短路、不执行本动作。
    只在工具入口调用一次(不进 tap_wait_tap 等原子工具内部)，保证单个设备动作不被从中截断。"""
    c = CONTROL
    if c is None:
        return False
    p = getattr(c, "paused", None)
    if p is not None and not p.is_set():
        await p.wait()   # 暂停：阻塞到 resume；stop 时 app 会 paused.set() 放行，随后下面按 stopped 短路
    return bool(getattr(c, "stopped", False))


def _stopped_result() -> dict:
    return _txt({"stopped": True, "note": "用户已停止，未执行本动作"})


# 截图返回的图要跨 stdio 送进 SDK；claude-agent-sdk 消息读取器单条 JSON 硬上限 1MB。
# 一张图 base64 会 ×1.33、还要塞进带其它字段的 JSON——所以原始字节必须留足余量地压在 1MB 下，
# 否则读取器 fatal（"JSON message exceeded maximum buffer size"），整条用例的流断掉。
# 策略：从高质量 JPEG 起（q92 边缘清晰、治 q65 把按钮边缘压糊导致目测落点偏），
# 过阈值就逐级降质直到进得去——尽量清晰又绝不撑破缓冲。PNG 无损但文本页常 >700KB 会爆，不用。
def _encode_image_under(im, max_bytes: int = 600_000):
    rgb = im.convert("RGB")
    data, q = b"", 50
    for q in (92, 85, 78, 70, 60, 50):
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=q)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data, q
    return data, q   # 已到最低质量,尽力而为（极端复杂页）


# ======================================================================
# 动作留痕（可靠监控）：每个点击/滑动前后各截全分辨率图、在实际落点画红十字、
# 比对前后屏幕像素差 + 前台窗口变化，落盘到 TRACE_DIR。用于事后判定"点在哪、
# 屏幕到底变没变"——区分"点偏了" vs "点在按钮上但没生效"。不喂给 agent(不吃 token)。
# ======================================================================
TRACE_DIR: str | None = None   # runner 每条用例前设成 out_dir/trace/caseN
_trace_n = 0


def set_trace_dir(d: str | None) -> None:
    global TRACE_DIR, _trace_n
    TRACE_DIR = d
    _trace_n = 0
    execution_context.set_trace_dir(d)
    if d:
        os.makedirs(d, exist_ok=True)


def _shot(fname: str):
    """截全分辨率图(不缩放,给人看)。返回 (path 或 None, secure)。"""
    p = os.path.join(TRACE_DIR, fname)
    try:
        r = server.save_screenshot(p)
        return (p if r.get("bytes", 0) > 0 else None), bool(r.get("secure", False))
    except Exception:
        return None, False


def _imgdiff(p1: str, p2: str):
    """前后两图的平均像素差(缩到小图算)。0=完全一致；>3 视为屏幕有变化。"""
    try:
        from PIL import Image, ImageChops
        a = Image.open(p1).convert("L").resize((90, 195))
        b = Image.open(p2).convert("L").resize((90, 195))
        px = list(ImageChops.difference(a, b).getdata())
        return round(sum(px) / len(px), 2)
    except Exception:
        return None


def _mark(path: str, x: int, y: int) -> None:
    """在截图上画红十字+坐标,标出实际点击点。"""
    try:
        from PIL import Image, ImageDraw
        im = Image.open(path).convert("RGB")
        dr = ImageDraw.Draw(im)
        R = 44
        dr.line([(x - R, y), (x + R, y)], fill=(255, 0, 0), width=6)
        dr.line([(x, y - R), (x, y + R)], fill=(255, 0, 0), width=6)
        dr.ellipse([x - 16, y - 16, x + 16, y + 16], outline=(255, 0, 0), width=6)
        dr.text((x + 24, y + 10), f"({x},{y})", fill=(255, 0, 0))
        im.save(path)
    except Exception:
        pass


async def _trace_action(tag: str, fn, xy=None, meta=None):
    """留痕包装:前截→执行→等稳→后截→算屏幕差→写 trace.jsonl。返回原始工具结果(不变)。"""
    if not TRACE_DIR:
        return await _run(fn)
    global _trace_n
    n = _trace_n
    _trace_n += 1
    base = f"{n:02d}_{tag}"
    before, sec0 = await _run(_shot, f"{base}_before.png")
    foc0 = await _run(server.get_focused_app)
    res = await _run(fn)
    await asyncio.sleep(0.8)                       # 等页面反应再拍后图
    after, sec1 = await _run(_shot, f"{base}_after.png")
    foc1 = await _run(server.get_focused_app)
    diff = _imgdiff(before, after) if (before and after) else None
    if before and xy:                              # 先算完差再画十字(别污染 diff)
        _mark(before, xy[0], xy[1])
    rec = {
        "i": n, "action": tag, "xy": list(xy) if xy else None, "meta": meta,
        "focused_before": foc0, "focused_after": foc1, "focused_changed": foc0 != foc1,
        "screen_diff": diff, "screen_changed": (diff is not None and diff > 3.0),
        "secure": bool(sec0 or sec1),
        "before_img": before, "after_img": after,
    }
    try:
        with open(os.path.join(TRACE_DIR, "trace.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return res if isinstance(res, dict) else {"result": res}


# ======================================================================
# 原始流A·工具流：统一插桩。所有工具的 handler 包一层(见文件底部 _instrument 应用)，
# 按调用顺序记 per-case toolcalls.jsonl：ts/耗时ms/参数摘要/结果信号/返回体字符数/图token估算/异常。
# 纯观测、不改行为、只在套件跑测（TRACE_DIR 有值）时写。指标一律离线派生。
# ======================================================================
_SIG_KEYS = ("found", "webview_surface", "waited_s", "changed", "hit_xy", "tries", "diff",
             "count", "n", "bytes", "secure", "matched", "dismissed", "taps", "verdict",
             "stopped", "img_quality", "ok", "recorded", "reason", "package", "activity",
             "focused_app", "via",
             # 原子流程工具的判决字段。缺了它们，离线就分不清 wait_digits_leave 是"没到页/键盘读不到/
             # 输完没走掉"，也分不清 run_ui_steps 是"短路收工/跑满全程/卡在第几步"——而这正是要看的。
             "page_matched", "typed", "left", "digits_n", "leave_waited_s",
             "short_circuit", "done_steps", "total_steps", "stopped_at_step",
             "before_len", "after_len", "via", "tap1_via", "tap1_ok")


_SENSITIVE_ARG_FIELDS = {
    "api_key", "authorization", "token", "password", "passwd", "pwd", "secret",
    "user_id", "account_id", "identity_number",
    "账号", "帐号", "密码", "身份证", "手机号", "卡号",
}
_SENSITIVE_TOOL_FIELDS = {
    "run_ui_steps": {"vars"},
    "input_text": {"text"},
    "tap_digits": {"digits"},
    "wait_digits_leave": {"digits"},
    "run_test_suite": {"notes"},
    "ask_human": {"question"},
    "report_result": {"observed_effect", "evidence_paths"},
}


def _digest_args(args, tool_name: str = "") -> dict:
    """参数摘要:数值原样、长文本截断(供离线做重复调用簇/循环检测,别把大payload写进日志)。"""
    out = {}
    for k, v in (args or {}).items():
        key = str(k)
        lower = key.lower()
        sensitive = (
            lower in _SENSITIVE_ARG_FIELDS
            or key in _SENSITIVE_ARG_FIELDS
            or key in _SENSITIVE_TOOL_FIELDS.get(tool_name, set())
        )
        if sensitive:
            out[key] = f"[REDACTED:{len(str(v or ''))}]"
        else:
            out[key] = v if isinstance(v, (int, float, bool)) else str(v)[:60]
    return out


def safe_arg_summary(tool_name: str, args) -> str:
    return ", ".join(f"{k}={v}" for k, v in list(_digest_args(args, tool_name).items())[:3])


def _log_steps(rec: dict) -> None:
    """原始流D·UI步骤流:per-case uisteps.jsonl。逐步明细(动作/目标/成败/每步耗时/当时窗口)。
    【为什么单独存】成功时大脑不需要这份流水,喂给它就是白烧 token(实测一次切号 ≈1160 tok);
    但离线要靠它答"哪一步最慢/最容易失败"。所以:不进返回体,只进这条流。纯 append,写失败不影响执行。"""
    if not TRACE_DIR:
        return
    try:
        with open(os.path.join(TRACE_DIR, "uisteps.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _log_event(rec: dict) -> None:
    if not TRACE_DIR:
        return
    try:
        with open(os.path.join(TRACE_DIR, "toolcalls.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def _instrument(t):
    """把一个 @tool 的 handler 包上观测层:计时+参数摘要+从返回体提取信号。逐工具零侵入。"""
    orig = t.handler

    async def wrapped(args, _orig=orig, _name=t.name):
        t0 = _time.time()
        try:
            res = await _orig(args)
        except Exception as e:
            _log_event({"ts": round(t0, 3), "tool": _name, "ms": int((_time.time() - t0) * 1000),
                        "args": _digest_args(args, _name), "err": str(e)[:200]})
            raise
        rec = {"ts": round(t0, 3), "tool": _name, "ms": int((_time.time() - t0) * 1000),
               "args": _digest_args(args, _name)}
        try:
            out_chars, sig, img_tok = 0, {}, 0
            for c in res.get("content", []):
                if c.get("type") == "text":
                    txt = c.get("text", "")
                    out_chars += len(txt)
                    if not sig:
                        try:
                            d = json.loads(txt)
                            sig = {k: d[k] for k in _SIG_KEYS if k in d}
                            fa = d.get("failed_at")
                            if isinstance(fa, dict):       # 卡在哪一步:离线要能直接聚合"最常失败的步"
                                sig["fail_i"] = fa.get("i")
                                sig["fail_action"] = fa.get("action")
                                sig["fail_reason"] = str(fa.get("reason", ""))[:80]
                            wh = d.get("image_wh")
                            if wh:  # 视觉 token 估算 ≈ w*h/750(Anthropic 视觉计费公式)
                                img_tok = int(wh[0] * wh[1] / 750)
                        except Exception:
                            pass
                elif c.get("type") == "image":
                    rec["has_img"] = True
            rec["out_chars"] = out_chars
            if sig:
                rec["sig"] = sig
            if img_tok:
                rec["img_tok_est"] = img_tok
        except Exception:
            pass
        _log_event(rec)
        return res

    t.handler = wrapped
    return t


# ---------- 眼 ----------
@tool("get_screen", "取当前屏幕a11y元素(紧凑:c=center,t=text,rid,desc,clk=可点,unrel=bounds不可信)+前台app。结构化元素首选用它。", {})
async def get_screen(args):
    if await _gate():
        return _stopped_result()
    return _txt(_compact_screen(await _run(server.get_screen)))


@tool("find", "定向找元素(只回匹配项,token轻)。text子串/resource_id后缀匹配。点之前先确认元素在不在、坐标可不可信。", {"text": str, "resource_id": str})
async def find(args):
    if await _gate():
        return _stopped_result()
    d = await _run(server.find, args.get("text", ""), args.get("resource_id", ""), args.get("clickable_only", False))
    d["matches"] = [_compact_el({**m, "center": m["center"]}) for m in d.get("matches", [])]
    return _txt(d)


@tool("wait_for", "轮询等某文本/元素出现再返回(替代固定sleep,治webview渲染滞后)。命中返回带center坐标。"
      "webview页预期新页文本用短超时(timeout_s=2~3),别用默认10s空转;miss若回 webview_surface=true 表示当前是webview面、a11y可能是背景/滞后层→直接screenshot视觉核验,别重试点击、别判失败。",
      {"text": str, "timeout_s": float})
async def wait_for(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.wait_for, args.get("text", ""), args.get("resource_id", ""), float(args.get("timeout_s", 10.0))))


@tool("get_focused_app", "返回当前前台窗口 包名/Activity。", {})
async def get_focused_app(args):
    if await _gate():
        return _stopped_result()
    return _txt({"focused_app": await _run(server.get_focused_app)})


@tool("screenshot", "截图存到path并把图返回给你看(视觉兜底,a11y读不到/错层时用,图吃token)。"
      "图上选点后必须调用tap_screenshot(x,y)，它会自动换算缩放；绝不要把图上坐标传给tap。"
      "0字节=FLAG_SECURE安全窗口(用get_screen的a11y取证)。", {"path": str})
async def screenshot(args):
    global LAST_SCREENSHOT_META
    if await _gate():
        return _stopped_result()
    res = await _run(server.save_screenshot, args["path"])
    meta = dict(res)
    LAST_SCREENSHOT_META = None
    if res.get("bytes", 0) > 0:
        try:
            from PIL import Image
            im = Image.open(args["path"])
            ow, oh = im.size                       # 设备真实分辨率
            # 缩到长边≤1568(API 自身上限,再大它也会帮你缩)。别缩太狠:768 太糊会导致
            # 目标按钮只剩~44px高、读不准中心而点偏(实测偏一两百px)。1568 下按钮~90px,能对准。
            LONG = 1568
            if max(im.size) > LONG:
                f = LONG / max(im.size)
                im = im.resize((int(im.width * f), int(im.height * f)))
            iw, ih = im.size                       # 实际发给你看的图分辨率
            scale = round(oh / ih, 4)              # 图上坐标 × scale = 设备坐标(等比缩放,x/y同尺)
            meta.update({
                "device_wh": [ow, oh],
                "image_wh": [iw, ih],
                "scale": scale,
                "coord_hint": f"你看到的图是{iw}x{ih},设备是{ow}x{oh};图上选点直接调用tap_screenshot(x,y)，工具自动×{scale}。禁止把图上坐标传给tap。",
            })
            LAST_SCREENSHOT_META = {"device_wh": [ow, oh], "image_wh": [iw, ih],
                                    "scale": scale, "path": args["path"]}
            # 高质量 JPEG + 尺寸兜底：清晰(治按钮边缘压糊致落点偏)又绝不撑破 SDK 1MB 缓冲。
            data, used_q = _encode_image_under(im)
            meta["img_quality"] = used_q          # 记录本张实际质量,降质了能在诊断时看到
            return {"content": [
                {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
                {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": "image/jpeg"},
            ]}
        except Exception as e:
            meta["img_error"] = f"图返回失败,仅存盘: {e}"
    return {"content": [{"type": "text", "text": json.dumps(meta, ensure_ascii=False)}]}


# ---------- 手 ----------
@tool("tap", "点击坐标(x,y)。不判定成功——随后用get_screen/wait_for核验界面变化。", {"x": int, "y": int})
async def tap(args):
    if await _gate():
        return _stopped_result()
    x, y = int(args["x"]), int(args["y"])
    return _txt(await _trace_action("tap", lambda: server.tap(x, y), xy=(x, y)))


@tool(
    "tap_screenshot",
    "点击最近一次screenshot返回的缩略图上的坐标(x,y)：工具自动换算成设备坐标。"
    "凡坐标来自截图必须用本工具，禁止手算scale后调用tap；会拒绝越界和Android底部系统导航栏。点击后仍须核验。",
    {"x": int, "y": int},
)
async def tap_screenshot(args):
    if await _gate():
        return _stopped_result()
    if not LAST_SCREENSHOT_META:
        return _txt({"ok": False, "error": "没有可用的最近截图；先调用 screenshot"})
    ix, iy = int(args["x"]), int(args["y"])
    iw, ih = LAST_SCREENSHOT_META["image_wh"]
    ow, oh = LAST_SCREENSHOT_META["device_wh"]
    if not (0 <= ix < iw and 0 <= iy < ih):
        return _txt({"ok": False, "error": "截图坐标越界", "image_wh": [iw, ih]})
    scale = float(LAST_SCREENSHOT_META["scale"])
    x, y = round(ix * scale), round(iy * scale)
    # 导航栏不是 app 内容；视觉误认删除键时尤其危险。系统返回必须显式 press_key(back)。
    nav_top = round(oh * 0.955)
    if y >= nav_top:
        return _txt({"ok": False, "error": "拒绝点击Android底部系统导航栏；返回请用press_key(back)",
                     "image_xy": [ix, iy], "device_xy": [x, y], "nav_top": nav_top})
    result = await _trace_action(
        "tap_screenshot", lambda: server.tap(x, y), xy=(x, y),
        meta={"image_xy": [ix, iy], "scale": scale, "source": LAST_SCREENSHOT_META["path"]})
    return _txt({**result, "image_xy": [ix, iy], "device_xy": [x, y], "scale": scale})


@tool("tap_element",
      "用resource_id或text选择器点击(原生控件最稳,bounds不可信时首选)。"
      "⚠️text 默认【精确】匹配,而 wait_for/find 是【子串】匹配——所以会出现'wait_for等到了、这里却点不中':"
      "目标文字只是某长节点的一部分时(如协议勾选项在a11y里是一整段'您知悉并同意…',没有独立的'同意'节点),"
      "必须传 contains=True 改用子串匹配。",
      {"resource_id": str, "text": str, "index": int, "contains": bool})
async def tap_element(args):
    if await _gate():
        return _stopped_result()
    rid, txt, idx = args.get("resource_id", ""), args.get("text", ""), int(args.get("index", 0))
    ctn = bool(args.get("contains", False))
    return _txt(await _trace_action("tap_element", lambda: server.tap_element(rid, txt, idx, ctn),
                                    meta={"rid": rid, "text": txt, "index": idx, "contains": ctn}))


@tool(
    "tap_wait_tap",
    "时序关键动作原子化:点(tap1_x,tap1_y)→server端紧轮询前台窗口直到含 focus_contains→反复点(tap2_x,tap2_y)【直到前台离开触发页】才停,全程不回大脑(消除LLM往返延迟)。"
    "专治会超时的转瞬浮层/原生控件(如刷脸相机页:点'下一步'调起 FaceFlashUI、必须点左上×取消)。"
    "反复点是因为'焦点切到触发页≠目标按钮已可点'(相机页焦点0.8s就到、×要等渲染),单点常落空;点完回读焦点、没走就每隔 settle_ms 再点。"
    "tap1 传 -1,-1 可跳过(目标页已被上一步调起、只需等+点)。相机/安全页别再 get_screen/tap_element 瞎试——那才是超时元凶,交给本工具一次做完。"
    "pre_tap2_ms=触发页出现后、首次点 tap2 前先等的毫秒数(默认0);嫌太快、×还没活就调大它。settle_ms=没点掉时每隔多久重试。"
    "【定位写法】tap1_target/tap2_target 都可用选择器(默认文字精确;~:片段=子串;rid:xxx;xy:x,y;pct:5,5.73按屏幕百分比),比写死像素抗改版、抗键盘位移、抗换分辨率。tap1 只读【触发页出现前】那一屏;tap2 在触发页读【一次】屏取坐标——实测相机页 dump 仅281ms,真正烧掉窗口的是 AI 分多次调工具的 LLM 往返(每次≈5s),不是这一次 dump。tap2 建议配 tap2_fallback=\"pct:5,5.73\":选择器没命中就退回该坐标并回报 tap2_via=fallback,绝不静默兜底。不传 target 则仍用 tap1_x/tap1_y、tap2_x/tap2_y 坐标,行为与以前完全一致。"
    "返回 {matched,dismissed,taps,waited_s,focus_before,focus_at_trigger,focus_after};dismissed=false 表示触发页出现但点了 taps 次仍没退出(坐标可能不对)。",
    {"tap1_x": int, "tap1_y": int, "focus_contains": str, "tap2_x": int, "tap2_y": int, "timeout_s": float, "poll_ms": int, "settle_ms": int, "pre_tap2_ms": int, "tap1_target": str, "tap2_target": str, "tap2_fallback": str},
)
async def tap_wait_tap(args):
    if await _gate():   # 只在进入前闸一次；一旦开跑就让其原子完成(紧轮询时序不可被 pause 从中打断)
        return _stopped_result()
    return _txt(await _run(
        server.tap_wait_tap,
        int(args["tap1_x"]), int(args["tap1_y"]), args.get("focus_contains", ""),
        int(args["tap2_x"]), int(args["tap2_y"]),
        float(args.get("timeout_s", 10.0)), int(args.get("poll_ms", 200)),
        int(args.get("settle_ms", 500)), int(args.get("pre_tap2_ms", 0)),
        args.get("tap1_target", ""), args.get("tap2_target", ""),
        args.get("tap2_fallback", "")))


@tool(
    "wait_digits_leave",
    "数字输入页原子化:等目标页就绪→在app自绘数字键盘上逐位输入→等前台离开该页→回报落到哪一页,全程不回大脑(把'看页→输入→等结果'三个往返压成一次)。"
    "适用任何'出现一个要输N位数字的页、输完就跳走'的场景。到页判据用参数给:page_text(该页应出现的文本)/page_focus_contains(该页窗口名子串),"
    "至少给一个、都给则都满足才算到页;离开判据是它的反面——比'等下一页的预期文本'可靠得多(下一页常是webview自绘面,预期文本进不了a11y)。"
    "三条纪律:①没确认到页→一位都不点(page_matched=false);②a11y和精确真机标定都定位不到键盘→不点(typed=false+available_keys),自行判断;"
    "③输完没走掉→如实回 left=false,【绝不重输】(重复输入有锁定风险),自行截图看提示再决定。"
    "页面离开后会在同一次调用内抢拍首帧并返回after_texts/after_screenshot，优先用它核验短暂toast或半屏浮层。"
    "别再走 get_screen+tap_digits+wait_for 三步——那要多烧两个往返。",
    {"digits": str, "page_text": str, "page_focus_contains": str, "timeout_s": float,
     "leave_timeout_s": float, "poll_ms": int, "tap_confirm": bool, "confirm_text": str},
)
async def wait_digits_leave(args):
    if await _gate():   # 只在进入前闸一次；一旦开跑就让其原子完成(输入中途被打断会留半截数字)
        return _stopped_result()
    after_path = os.path.join(TRACE_DIR, "wait_digits_after.png") if TRACE_DIR else ""
    return _txt(await _run(
        server.wait_digits_leave,
        args["digits"], args.get("page_text", ""), args.get("page_focus_contains", ""),
        float(args.get("timeout_s", 10.0)), float(args.get("leave_timeout_s", 8.0)),
        int(args.get("poll_ms", 400)), bool(args.get("tap_confirm", False)),
        args.get("confirm_text", "确定"), after_path))


# 本次跑测可用的 UI 步骤脚本：{脚本名: [步骤,…]}，由 runner 在套件开始时从 xlsx『步骤脚本』表读入。
# 与 CONTROL/TRACE_DIR 同属"引擎注入的模块级状态"。为空时 run_ui_steps 如实报"没有脚本"。
# 引擎只认"步骤表"这个通用概念，不认任何具体流程——流程知识全在人维护的 xlsx 里。
UI_SCRIPTS: dict = {}


def set_ui_scripts(scripts: dict | None) -> None:
    global UI_SCRIPTS
    UI_SCRIPTS = scripts or {}


@tool(
    "run_ui_steps",
    "按【预先维护好的步骤脚本】一口气走完一条固定 UI 流程(点/输入/清空/滑动/按键+逐步校验),全程不回大脑——"
    "把十几步的固定路径从十几个往返压成一次调用。script=脚本名(见本次须知),vars=脚本里 {变量} 的取值(如账号/密码,从用例文本取)。"
    "任一步动作做不了或校验超时即【停止并返回】走到第几步、卡在哪一步的什么校验、当前窗口;执行器不重试不跳过不硬闯。"
    "中断后设备多半停在流程中间态:请先看屏确认真实状态再处置,别盲目从头重跑整串。"
    "不知道有哪些脚本就先不传 script 调一次,会列出可用脚本名。",
    {"script": str, "vars": dict, "default_timeout_s": float, "poll_ms": int, "settle_ms": int},
)
async def run_ui_steps(args):
    if await _gate():   # 只在进入前闸一次；一旦开跑就让整条脚本原子完成
        return _stopped_result()
    from mobile_agent_platform.agent import uiscripts
    name = (args.get("script") or "").strip()
    if not name or name not in UI_SCRIPTS:
        return _txt({"ok": False, "error": f"没有名为 {name!r} 的步骤脚本" if name else "未指定 script",
                     "available": sorted(UI_SCRIPTS)})
    steps = UI_SCRIPTS[name]
    variables = args.get("vars") or {}
    miss = uiscripts.missing_vars(steps, variables)
    if miss:
        return _txt({"ok": False, "error": f"脚本 {name!r} 缺变量取值: {miss}", "needed": miss})
    res = await _run(server.run_ui_steps, uiscripts.resolve(steps, variables),
                     float(args.get("default_timeout_s", 5.0)),
                     int(args.get("poll_ms", 400)), int(args.get("settle_ms", 500)))
    flow = res.pop("log", None)                    # 逐步流水从返回体摘出
    if flow:
        _log_steps({"ts": round(_time.time(), 3), "script": name, "ok": res.get("ok"),
                    "short_circuit": res.get("short_circuit"), "steps": flow})
        if not res.get("ok"):
            res["log"] = flow                      # 只有失败才回给大脑——它要据此判断卡在哪
    return _txt(res)


@tool(
    "clear_input",
    "一次清空输入框(原生EditText)。给 resource_id/text 则先按选择器定位,否则清当前聚焦框。"
    "治'框里有残留字符→逐次 press_key(delete) 每次都过一趟大脑'的空转。返回 after_len>0 表示没清干净,自行处置。",
    {"resource_id": str, "text": str, "max_chars": int},
)
async def clear_input(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.clear_input, args.get("resource_id", ""),
                           args.get("text", ""), int(args.get("max_chars", 40))))


@tool(
    "tap_until_change",
    "反馈式点击:点(x,y)→截图比像素差→屏幕没变就在纵向上下微调再点,一变就停并回报命中点(不靠一次点准)。"
    "专治 webview/小程序自绘大按钮:视觉目测其像素中心常系统性偏低约百px、单次 tap 落到按钮下沿外死区不触发;get_screen 又读不到该按钮无法 tap_element。"
    "适合自绘按钮在视觉中心附近存在小幅落点偏差的情况。"
    "何时用:大按钮点了没反应、且 find/get_screen 读不到它(webview 自绘)——别原地重试同一坐标,把你目测的按钮中心 x,y 传进来让它带反馈找。"
    "x,y=你目测的按钮中心;step=每级微调像素(默认50);max_tries=最多点几次(默认6);settle_ms=每次点后等多久再判变化(默认800);diff_threshold=判定屏幕变化的像素差阈值(默认3)。"
    "候选点=先原点→逐级上移(偏低是主因)→末尾插下移兜底。返回{changed,hit_xy,tries,diff}:changed=true即在hit_xy命中;changed=false=全程没变(可能坐标区域完全不对/真无响应,再排查别硬试)。",
    {"x": int, "y": int, "step": int, "max_tries": int, "settle_ms": int, "diff_threshold": float},
)
async def tap_until_change(args):
    if await _gate():
        return _stopped_result()
    import tempfile
    x, y = int(args["x"]), int(args["y"])
    step = int(args.get("step", 50))
    max_tries = int(args.get("max_tries", 6))
    settle_ms = int(args.get("settle_ms", 800))
    thr = float(args.get("diff_threshold", 3.0))
    # 候选纵坐标阶梯:先原点→逐级上移(webview 底部按钮视觉常被读低→真按钮在上方,实证有效)→末位插下移兜底
    ladder = [0, -1, -2, -3, -4, +1, -5, +2]
    offs = [ladder[i] * step for i in range(min(max_tries, len(ladder)))]
    d = os.path.join(tempfile.gettempdir(), "tuc")
    os.makedirs(d, exist_ok=True)
    tried = []
    for i, off in enumerate(offs):
        ty = y + off
        b = os.path.join(d, f"{i}_b.png")
        a = os.path.join(d, f"{i}_a.png")
        await _run(server.save_screenshot, b)
        await _run(server.tap, x, ty)
        await asyncio.sleep(settle_ms / 1000)
        await _run(server.save_screenshot, a)
        diff = _imgdiff(b, a)                       # 复用留痕的像素差:0=没变,>阈值=屏幕动了
        tried.append({"xy": [x, ty], "diff": diff})
        if diff is not None and diff > thr:
            return _txt({"changed": True, "hit_xy": [x, ty], "tries": i + 1, "diff": diff})
    return _txt({"changed": False, "tries": len(tried), "tried": tried})


@tool("swipe", "从(x1,y1)滑到(x2,y2),duration_ms毫秒。滚动/翻页。滑后核验。", {"x1": int, "y1": int, "x2": int, "y2": int, "duration_ms": int})
async def swipe(args):
    if await _gate():
        return _stopped_result()
    x1, y1, x2, y2, ms = int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"]), int(args.get("duration_ms", 300))
    return _txt(await _trace_action("swipe", lambda: server.swipe(x1, y1, x2, y2, ms), xy=(x1, y1), meta={"to": [x2, y2], "ms": ms}))


@tool(
    "drag",
    "真实长拖拽：先在(x1,y1)按住hold_ms，再持续duration_ms分段拖到(x2,y2)后释放。"
    "用于普通swipe无效、必须持续接触屏幕的下拉面板/拖拽控件；起点不要贴屏幕顶边，避免拉出系统通知栏。拖后核验。",
    {"x1": int, "y1": int, "x2": int, "y2": int, "hold_ms": int, "duration_ms": int, "steps": int},
)
async def drag(args):
    if await _gate():
        return _stopped_result()
    x1, y1 = int(args["x1"]), int(args["y1"])
    x2, y2 = int(args["x2"]), int(args["y2"])
    hold_ms = int(args.get("hold_ms", 500))
    duration_ms = int(args.get("duration_ms", 1200))
    steps = int(args.get("steps", 12))
    return _txt(await _trace_action(
        "drag", lambda: server.drag(x1, y1, x2, y2, hold_ms, duration_ms, steps),
        xy=(x1, y1), meta={"to": [x2, y2], "hold_ms": hold_ms,
                           "duration_ms": duration_ms, "steps": steps}))


@tool("input_text", "向当前聚焦的系统输入框输入文本(须先tap聚焦,否则静默无效→输入后必核验)。app自绘键盘灌不进,数字用tap_digits。", {"text": str})
async def input_text(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.input_text, args["text"]))


@tool("tap_digits", "【所有屏上数字键盘的首选，不限验密】一次输入整串数字：验证码/OTP、支付密码、金额、手机号、PIN等，只要页面显示0-9可点键且input_text不适用就先调用本工具。"
      "工具优先读取设备真实数字键坐标；安全窗口完全隐藏键盘时，仅在窗口名+分辨率精确命中已验证标定后自动输入，不做比例猜测。"
      "禁止先截图逐个tap；只有返回ok=false/找不到数字键后才按现场决定兜底。"
      "tap_confirm=True可在输完后点确认键。", {"digits": str, "tap_confirm": bool})
async def tap_digits(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.tap_digits, args["digits"], bool(args.get("tap_confirm", False))))


@tool("press_key", "按系统键: back/home/enter/delete。", {"key": str})
async def press_key(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.press_key, args["key"]))


@tool("long_press", "长按(x,y)。", {"x": int, "y": int, "duration_ms": int})
async def long_press(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.long_press, int(args["x"]), int(args["y"]), int(args.get("duration_ms", 800))))


@tool(
    "launch_app",
    "可靠启动应用并核验前台。已知包名传 package；只知道桌面显示名时传 app_name，工具会回桌面后用精确 a11y 标签点击。"
    "优先只传一个；若模型同时传入两者，工具会优先使用不可歧义的package。禁止把显示名猜成包名，禁止用截图坐标盲点应用图标。"
    "返回 ok=false 表示未安装、无启动 Activity、显示名当前不可见或前台未切换，不能当作已启动。",
    {"package": str, "app_name": str, "timeout_s": float},
)
async def launch_app(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(
        server.launch_app,
        args.get("package", ""),
        args.get("app_name", ""),
        float(args.get("timeout_s", 5.0)),
    ))


@tool("stop_app", "强停应用(包名)。", {"package": str})
async def stop_app(args):
    if await _gate():
        return _stopped_result()
    return _txt(await _run(server.stop_app, args["package"]))


# ---------- 判定护栏（防谎报） ----------
@tool(
    "report_result",
    "用例跑完必须调它收尾。verdict∈{pass,fail,blocked,needs_review}。"
    "硬规则:verdict=pass 必须给 evidence_paths(截图或a11y证据路径,逗号分隔),否则自动降级 needs_review。"
    "拿不准/无硬证据→needs_review,不要谎报pass。",
    {"verdict": str, "observed_effect": str, "evidence_paths": str},
)
async def report_result(args):
    global LAST_RESULT
    verdict = (args.get("verdict") or "").strip()
    evidence = [p.strip() for p in (args.get("evidence_paths") or "").split(",") if p.strip()]
    note = ""
    if verdict == "pass" and not evidence:
        verdict = "needs_review"
        note = "（无证据,pass自动降级needs_review）"
    LAST_RESULT = {
        "verdict": verdict,
        "observed_effect": args.get("observed_effect", ""),
        "evidence_paths": evidence,
        "note": note,
    }
    return _txt({"recorded": True, "verdict": verdict, "note": note})


# ---------- 人在环上：卡住才升级问人 ----------
# 前端模式下由 app 设置成"推问题给前端、await 人类回复"的协程；CLI 下为 None。
ASK_HUMAN_HOOK = None  # async def hook(question: str) -> str


@tool(
    "ask_human",
    "【仅在真正卡住、自己无法解决时调】遇到环境/配置类阻碍——设备没连/没插USB、权限没授予、缺一个你没有的值或决策——停下来问人类，人类会给指示/配置(如'已插USB,继续''权限已开''用值X')，你据此继续。"
    "绝不猜测凭据；只有用户或测试用例明确提供的测试值才可输入。",
    {"question": str},
)
async def ask_human(args):
    q = args.get("question", "")
    if ASK_HUMAN_HOOK is None:
        return _txt({"human": "（当前无人工通道/CLI模式）：无法获取人类指示，请按 blocked 处理并在 report_result 说明卡点。"})
    try:
        answer = await ASK_HUMAN_HOOK(q)
        return _txt({"human": answer})
    except Exception as e:
        return _txt({"human": f"（获取人类指示失败:{e}）按 blocked 处理。"})


# ---- 通用会话工具：跑测试套件（把 xlsx 测试作为对话 agent 的一种能力） ----
RUN_CONTEXT: dict = {}   # app.py 每次运行前注入：uploads_dir/out_dir/run_id/emit/control


@tool(
    "run_test_suite",
    "跑一份 Excel 测试用例套件(逐条自主执行+防谎报+回填)。用户上传测试用例xlsx并要求执行时调用。"
    "参数: filename(已上传的xlsx名), sheet(工作表名), max_cases(0=全部), "
    "start_seq(可选,从第几条用例开始跑,0=从头;用于'续跑剩余用例'——注意套件按顺序依赖,续跑前设备须已在对应中间态,否则前置状态缺失), "
    "notes(可选：把用户本次在对话里给出的执行须知/特殊规则原样填进来——如'遇系统繁忙就重进小程序重试三次仍失败则停'、'本轮用测试账号X'、'超时放宽'。"
    "这些须知只本次生效、逐条注入子agent，不写死进永久大脑。xlsx 里放法A/B 的须知会自动读，无需重复填)。返回 verdict 汇总; 回填文件供下载。",
    {"filename": str, "sheet": str, "max_cases": int, "start_seq": int, "notes": str},
)
async def run_test_suite(args):
    from mobile_agent_platform.agent import runner  # 延迟导入：避免 runner→tools 的模块加载期循环
    import time as _t
    ctx = RUN_CONTEXT
    xlsx = os.path.join(ctx["uploads_dir"], os.path.basename(args["filename"]))
    if not os.path.exists(xlsx):
        return _txt({"error": f"文件不存在: {args['filename']}"})
    # Portal/Companion 模式：UUID Run + attempt 目录 + manifest/events；CLI/旧测试保留 legacy 路径。
    coordinator = ctx.get("run_coordinator")
    handle = None
    if coordinator is not None:
        try:
            handle = coordinator.begin({
                "source": "web",
                "filename": os.path.basename(args["filename"]),
                "sheet": args["sheet"],
                "model": ctx.get("model", ""),
                "effort": ctx.get("effort", "high"),
            }, environment=environment_fingerprint(
                ctx.get("provider_env"), ctx.get("key_fingerprint", ""),
            ))
        except RuntimeError as exc:
            return _txt({"error": str(exc)})
        run_id = handle.run_id
        out_dir = handle.attempt_dir
        run_emit = handle.emit
    else:
        run_id = _t.strftime("%Y%m%d-%H%M%S")
        out_dir = os.path.join(ctx["out_base"], f"run-web-{run_id}")
        os.makedirs(out_dir, exist_ok=True)
        run_emit = ctx.get("emit")
    # 复位 control：上一轮的 stop 不许泄漏到本轮（否则本轮进循环即 break→空跑全0）
    control = ctx.get("control")
    if control is not None:
        control.stopped = False
        if hasattr(control, "paused"):
            control.paused.set()
    provider_kw = ({"provider_env": ctx["provider_env"]}
                   if ctx.get("provider_env") is not None else {})
    try:
        executor = ctx.get("executor_manager")
        if executor is not None and handle is not None:
            executed = await executor.run_suite({
                "serial": handle.lease.serial,
                "xlsx": xlsx,
                "sheet": args["sheet"],
                "app": "",
                "out_dir": out_dir,
                "stop_on_fail": True,
                "max_cases": int(args.get("max_cases", 0)),
                "notes": args.get("notes", ""),
                "start_seq": int(args.get("start_seq", 0)),
                "model": ctx.get("model", ""),
                "effort": ctx.get("effort", ""),
                "provider_env": ctx.get("provider_env"),
            }, emit=run_emit, control=control)
            summary = executed.summary
        else:
            summary = await runner.run_suite(
                xlsx, args["sheet"], "", out_dir,
                True, int(args.get("max_cases", 0)), emit=run_emit, control=control,
                notes=args.get("notes", ""), start_seq=int(args.get("start_seq", 0)),
                model=ctx.get("model", ""),      # 范围A:前端选的套件主模型
                effort=ctx.get("effort", ""),   # 同范围A:前端选的推理深度(空=用 run_case 的默认 medium)
                **provider_kw)
        if run_emit:
            await run_emit({"type": "download_ready", "run_id": run_id,
                            "filename": os.path.basename(summary.get("out_xlsx", ""))})
        if handle:
            final_status = "stopped" if control is not None and control.stopped else "completed"
            handle.finish(final_status, summary.get("verdicts"))
        return _txt({"suite_summary": summary.get("verdicts"), "run_id": run_id, "downloadable": True})
    except BaseException:
        if handle:
            handle.finish("failed")
        raise


_ALL = [
    get_screen, find, wait_for, get_focused_app, screenshot,
    tap, tap_screenshot, tap_element, tap_wait_tap, tap_until_change, wait_digits_leave, run_ui_steps, swipe, drag, input_text, clear_input, tap_digits, press_key, long_press, launch_app, stop_app,
    report_result, ask_human, run_test_suite,
]

# Optional public plugins contribute tools without becoming core dependencies.
for _plugin in discover_plugins():
    _ALL.extend(_plugin.tools)

# 原始流A：全部工具统一插桩(含插件工具)。零侵入,TRACE_DIR 未设(对话档/CLI)不写盘。
for _t in _ALL:
    _instrument(_t)


def device_server():
    """返回 (mcp_server_config, allowed_tools 列表)。"""
    srv = create_sdk_mcp_server(name="device", version="0.1.0", tools=_ALL)
    allowed = [f"mcp__device__{t.name}" for t in _ALL]
    return srv, allowed
