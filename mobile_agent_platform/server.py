"""
mobile-agent-platform: 手眼工具层（adb + uiautomator2）给 Claude 大脑用。

设计原则（针对 mobile-use 三崩点）：
- 用未压缩 a11y 树（compressed=False），修复 webview 元素 bounds 塌缩成整屏的问题。
- 工具只做"手眼"，不替大脑判定成功/失败——避免静默谎报。tap 后由大脑自行 get_screen 核验。
- 截图走 adb screencap 落盘，0 字节即 FLAG_SECURE 安全窗口（大脑改用 a11y 取证）。

device serial 由环境变量 DEVICE_SERIAL 或 Companion 显式指定；未指定时只允许恰好一台 ready 设备。
"""

import os
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET

import uiautomator2 as u2
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mobile-agent-platform")

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_KEYPAD_CALIBRATIONS = os.path.join(os.path.dirname(__file__), "keypad-calibrations.json")


def _serial(retries: int = 4) -> str:
    s = os.environ.get("DEVICE_SERIAL")
    if s:
        return s
    # 对 adb 瞬时抖动（devices 一时为空）重试，避免首次工具调用偶发失败。
    for i in range(retries):
        result = subprocess.run(
            ["adb", "devices", "-l"], capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        ready = []
        for line in (result.stdout or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                ready.append(parts[0])
        if len(ready) == 1:
            return ready[0]
        if len(ready) > 1:
            raise RuntimeError("检测到多台 adb 设备，请先在 Companion 中明确选择")
        time.sleep(0.5 * (i + 1))
    raise RuntimeError("没有已连接的 adb 设备")


_SERIAL: str | None = None       # 懒解析:import 期不连设备(让纯逻辑单测能脱离设备跑)
_DEV: u2.Device | None = None


def configure_device(serial: str) -> None:
    """显式切换 executor 绑定设备，并清理旧 uiautomator2 连接缓存。"""
    value = (serial or "").strip()
    if not value or any(ch.isspace() for ch in value):
        raise ValueError("设备 serial 无效")
    global _SERIAL, _DEV
    os.environ["DEVICE_SERIAL"] = value
    _SERIAL = value
    _DEV = None


def clear_device() -> None:
    """设备断开或取消选择时清理绑定，防止后续动作落到旧缓存。"""
    global _SERIAL, _DEV
    os.environ.pop("DEVICE_SERIAL", None)
    _SERIAL = None
    _DEV = None


def _serial_cached() -> str:
    """懒解析并缓存 device serial——首次用到设备时才跑 adb devices,而非 import 时。"""
    global _SERIAL
    if _SERIAL is None:
        _SERIAL = _serial()
    return _SERIAL


def _dev() -> u2.Device:
    global _DEV
    if _DEV is None:
        _DEV = u2.connect(_serial_cached())
    return _DEV


def _adb(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["adb", "-s", _serial_cached(), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def _parse_wm_size(output: str) -> tuple[int, int]:
    """优先取 Override size；没有 override 才用 Physical size。"""
    physical = override = fallback = None
    for line in (output or "").splitlines():
        m = re.search(r"(\d+)x(\d+)", line)
        if not m:
            continue
        size = (int(m.group(1)), int(m.group(2)))
        fallback = size
        label = line.split(":", 1)[0].lower()
        if "override" in label:
            override = size
        elif "physical" in label:
            physical = size
    return override or physical or fallback or (0, 0)


def _wm_size() -> tuple[int, int]:
    return _parse_wm_size(_adb("shell", "wm", "size").stdout)


def _short_class(c: str) -> str:
    return c.rsplit(".", 1)[-1] if c else ""


def _dump_hierarchy(retries: int = 4) -> str:
    """拉未压缩 hierarchy，对 atx-agent 偶发断连(RemoteDisconnected/连接错)重试+重连。"""
    global _DEV
    last: Exception | None = None
    for i in range(retries):
        try:
            return _dev().dump_hierarchy(compressed=False)
        except Exception as e:  # RemoteDisconnected / ConnectionError / http 等
            last = e
            _DEV = None  # 强制下次重连
            time.sleep(0.5 * (i + 1))
    raise last if last else RuntimeError("dump_hierarchy 失败")


def _webview_surface(elements: list[dict]) -> bool:
    """webview/canvas 面判据（app 无关）：a11y 里出现 web 页节点——content_desc 含
    网页路径/URL（.html / http），或 WebView 类节点——说明当前是 webview 渲染面，
    a11y 很可能是背景层/滞后层，点击与核验应以截图像素为准。
    （不用 bounds==整屏 判据：真机 webview 容器多为 [0,0,w,h-导航栏]，塌不到整屏、会漏判。）"""
    for e in elements:
        desc = (e.get("content_desc") or "").lower()
        if ".html" in desc or "http://" in desc or "https://" in desc:
            return True
        if "webview" in (e.get("class") or "").lower():
            return True
    return False


def _screen_elements(filter_useful: bool = True, max_elements: int = 120) -> tuple[int, int, list[dict]]:
    """内部：拉【未压缩】hierarchy，解析成扁平元素列表。返回 (w, h, elements)。"""
    w, h = _wm_size()
    xml = _dump_hierarchy()
    elements: list[dict] = []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return w, h, elements

    for node in root.iter("node"):
        a = node.attrib
        text = a.get("text", "")
        rid = a.get("resource-id", "")
        desc = a.get("content-desc", "")
        clickable = a.get("clickable") == "true"
        scrollable = a.get("scrollable") == "true"
        if filter_useful and not (text or rid or desc or clickable or scrollable):
            continue
        m = _BOUNDS_RE.search(a.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        unreliable = (x1, y1, x2, y2) == (0, 0, w, h) and w and h
        elements.append(
            {
                "text": text,
                "resource_id": rid,
                "content_desc": desc,
                "class": _short_class(a.get("class", "")),
                "clickable": clickable,
                "scrollable": scrollable,
                "bounds": [x1, y1, x2, y2],
                "center": [(x1 + x2) // 2, (y1 + y2) // 2],
                "bounds_unreliable": bool(unreliable),
            }
        )
        if len(elements) >= max_elements:
            break
    return w, h, elements


def _calibrated_digit_keymap(focused_app: str, width: int, height: int) -> tuple[dict[str, list[int]], str]:
    """读取由真机成功样本标定的数字键坐标；必须精确匹配窗口和分辨率。"""
    key = f"{focused_app}|{width}x{height}"
    try:
        with open(_KEYPAD_CALIBRATIONS, encoding="utf-8") as f:
            raw = json.load(f)
        candidate = raw.get(key, {}).get("keys", {})
        if set(candidate) != set("0123456789"):
            return {}, key
        keymap = {digit: [int(xy[0]), int(xy[1])] for digit, xy in candidate.items()}
        if any(x < 0 or y < 0 or x >= width or y >= height for x, y in keymap.values()):
            return {}, key
        return keymap, key
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}, key


@mcp.tool()
def get_screen(filter_useful: bool = True, max_elements: int = 120) -> dict:
    """
    取当前屏幕的无障碍(a11y)元素树 + 当前前台应用。

    用【未压缩】hierarchy，bounds 准确（修复 webview 元素 bounds 塌缩成整屏的问题）。
    每个元素含: text, resource_id, content_desc, class, clickable, scrollable,
    bounds [x1,y1,x2,y2], center [x,y], 以及 bounds_unreliable（bounds 等于整屏时为 true，
    提示该元素坐标不可信、应改用 resource_id/text 选择器或视觉定位）。

    filter_useful=True 时只返回有 text/resource_id/content_desc 或可点/可滚的元素（省 token）。
    不返回截图；需要看图用 save_screenshot。
    """
    w, h, elements = _screen_elements(filter_useful, max_elements)
    return {
        "focused_app": get_focused_app(),
        "width": w,
        "height": h,
        "element_count": len(elements),
        "elements": elements,
    }


@mcp.tool()
def find(text: str = "", resource_id: str = "", clickable_only: bool = False) -> dict:
    """
    定向查找元素（token 轻量：只回匹配项，不回整棵树）。
    text 为子串匹配，resource_id 为后缀匹配。返回每个匹配的 center/bounds/clickable/bounds_unreliable。
    用于"点之前先确认元素在不在、坐标可不可信"，替代拉整屏再人肉筛。
    """
    _, _, elements = _screen_elements(filter_useful=True, max_elements=300)
    matches = []
    for e in elements:
        if text and text not in e["text"] and text not in e["content_desc"]:
            continue
        if resource_id and not e["resource_id"].endswith(resource_id):
            continue
        if clickable_only and not e["clickable"]:
            continue
        matches.append(
            {
                "text": e["text"],
                "resource_id": e["resource_id"],
                "center": e["center"],
                "bounds": e["bounds"],
                "clickable": e["clickable"],
                "bounds_unreliable": e["bounds_unreliable"],
            }
        )
    return {"query": {"text": text, "resource_id": resource_id}, "count": len(matches), "matches": matches}


@mcp.tool()
def wait_for(text: str = "", resource_id: str = "", timeout_s: float = 10.0,
             poll_s: float = 0.6, webview_timeout_s: float = 3.0) -> dict:
    """
    轮询等待某文本/元素出现（页面稳定后再判断），替代固定 sleep + 反复重拉。
    text 子串匹配，resource_id 后缀匹配。出现即返回 {found:true, waited_s, center, focused_app}；
    超时返回 {found:false, waited_s}。专治 webview 渲染滞后导致的"读太早→读到旧页/空"。

    【webview 自动短超时】当前若是 webview/canvas 面（预期文本本就永不进 a11y），最多等
    min(timeout_s, webview_timeout_s)≈3s 就带 webview_surface 提示返回，不白等满 timeout_s。
    原生页仍按完整 timeout_s。超时非致命（返回 found:false，调用方 fallback 截图即可），
    故此上限对原生页零风险、只掐 webview 空转。
    """
    import time as _t

    start = _t.monotonic()
    while True:
        _, _, elements = _screen_elements(filter_useful=True, max_elements=300)
        for e in elements:
            if text and (text in e["text"] or text in e["content_desc"]):
                return {"found": True, "waited_s": round(_t.monotonic() - start, 2),
                        "center": e["center"], "bounds_unreliable": e["bounds_unreliable"],
                        "focused_app": get_focused_app()}
            if resource_id and e["resource_id"].endswith(resource_id):
                return {"found": True, "waited_s": round(_t.monotonic() - start, 2),
                        "center": e["center"], "bounds_unreliable": e["bounds_unreliable"],
                        "focused_app": get_focused_app()}
        elapsed = _t.monotonic() - start
        is_webview = _webview_surface(elements)
        cap = min(timeout_s, webview_timeout_s) if is_webview else timeout_s
        if elapsed >= cap:
            r = {"found": False, "waited_s": round(elapsed, 2),
                 "focused_app": get_focused_app()}
            if is_webview:
                r["webview_surface"] = True
                r["hint"] = ("当前是 webview/canvas 面，a11y 可能是背景层/滞后层——预期文本没出现≠没到页。"
                             "请 screenshot 以像素为准，别重试点击、别据此判失败。")
            return r
        _t.sleep(poll_s)


@mcp.tool()
def get_focused_app() -> str:
    """返回当前前台窗口(mCurrentFocus)，形如 包名/Activity。"""
    out = _adb("shell", "dumpsys", "window").stdout or ""
    for line in out.splitlines():
        if "mCurrentFocus" in line:
            m = re.search(r"mCurrentFocus=\S+ \S+ (\S+)}", line)
            return m.group(1) if m else line.strip()
    return ""


@mcp.tool()
def save_screenshot(path: str) -> dict:
    """
    截图存到 path(PNG)。返回 {path, bytes, secure}。
    bytes==0 即 FLAG_SECURE 安全窗口截不到图，此时应靠 get_screen 的 a11y 取证。
    """
    # 二进制取 PNG（text 模式会损坏二进制）
    result = subprocess.run(
        ["adb", "-s", _serial_cached(), "exec-out", "screencap", "-p"], capture_output=True
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"设备截图失败: {detail or 'ADB 连接异常'}")
    raw = result.stdout
    with open(path, "wb") as f:
        f.write(raw)
    return {"path": path, "bytes": len(raw), "secure": len(raw) == 0}


@mcp.tool()
def tap(x: int, y: int) -> dict:
    """在坐标 (x,y) 点击。不判定是否成功——请随后 get_screen 自行核验界面变化。"""
    _adb("shell", "input", "tap", str(x), str(y))
    return {"action": "tap", "x": x, "y": y}


@mcp.tool()
def tap_wait_tap(tap1_x: int, tap1_y: int, focus_contains: str,
                 tap2_x: int, tap2_y: int, timeout_s: float = 10.0,
                 poll_ms: int = 200, settle_ms: int = 500, pre_tap2_ms: int = 0,
                 tap1_target: str = "", tap2_target: str = "",
                 tap2_fallback: str = "") -> dict:
    """
    时序关键动作原子化：点(tap1) → 紧轮询前台窗口(focused_app)直到含 focus_contains 子串（触发页出现）
    → 【等 pre_tap2_ms 让目标按钮渲染好】→ 反复点(tap2)【直到前台离开触发页】才停。
    全程在本调用内、中间【不回大脑(LLM)】，消除"感知→决策→动作"往返延迟。
    专治转瞬即逝、会超时的浮层/原生控件（如刷脸相机页 FaceFlashUI：点"下一步"调起它、必须点左上×取消）。

    为何反复点 tap2：焦点切到触发页 ≠ 目标按钮已可交互（相机页焦点 0.8s 就到、但×要等渲染）。
    单点一次常踩在"×还没活"的空档而落空。故点完回读焦点，没离开触发页就每隔 settle_ms 再点，直到离开或超时。
    pre_tap2_ms：触发页出现后、首次点 tap2 前先等这么多毫秒（默认 0）。嫌"太快、×还没活"就调大它，
    让第一下就落在可交互的按钮上（比靠 settle_ms 反复补点更省、更稳）。

    tap1 传 (-1,-1) 可跳过第一次点击（目标页已被上一步调起、只需"等+点"）。
    返回 {matched, dismissed, taps, waited_s, focus_before, focus_at_trigger, focus_after}：
      matched=false → timeout_s 内触发页始终没出现（tap2 未点，focus_last 给最后所见）；
      matched=true 且 dismissed=false → 触发页出现了但点了 taps 次仍没离开（×坐标可能不对/该页需别的退出方式）。
    app 无关：触发子串、坐标、各等待值都是参数，不含任何具体 app 逻辑。
    """
    import time as _t
    focus_before = get_focused_app()
    # tap1 优先用选择器（tap1_target，写法同 run_ui_steps：默认文字 / rid:xxx / xy:x,y）。
    # 只读【触发页出现之前】的这一屏——被禁止的是在触发页(如相机页)上读屏，这里读是安全的。
    # 不传 tap1_target 就完全走老路（坐标），行为逐字节不变。
    tap1_via = "none"
    if tap1_target:
        kind, val = _resolve_target(tap1_target)
        if kind == "xy":
            _x, _y = _point(val)
            _adb("shell", "input", "tap", str(_x), str(_y))
            tap1_via = "xy"
        else:
            r1 = tap_element(resource_id=val if kind == "rid" else "",
                             text=val if kind in ("text", "contains") else "",
                             contains=(kind == "contains"))
            if not r1.get("ok"):
                return {"matched": False, "tap1_via": kind, "tap1_ok": False,
                        "error": f"tap1 选择器定位不到 {tap1_target!r}: {r1.get('error')}",
                        "focus_before": focus_before, "focus_last": get_focused_app()}
            tap1_via = kind
    elif tap1_x >= 0 and tap1_y >= 0:
        _adb("shell", "input", "tap", str(tap1_x), str(tap1_y))
        tap1_via = "xy"
    start = _t.monotonic()
    poll_s = max(poll_ms, 1) / 1000.0
    settle_s = max(settle_ms, 1) / 1000.0

    # 阶段1：等触发页出现
    trigger_fa = None
    while _t.monotonic() - start < timeout_s:
        fa = get_focused_app()
        if focus_contains and focus_contains in fa:
            trigger_fa = fa
            break
        _t.sleep(poll_s)
    if trigger_fa is None:
        return {"matched": False, "tap1_via": tap1_via, "waited_s": round(_t.monotonic() - start, 2),
                "focus_before": focus_before, "focus_last": get_focused_app()}

    # 触发页出现后、点 tap2 前先等一会（让目标按钮渲染成可交互，治"太快点空"）
    if pre_tap2_ms > 0:
        _t.sleep(pre_tap2_ms / 1000.0)

    # 阶段2：点 tap2 直到前台离开触发页（治"×还没可交互"→单点落空）
    # tap2 定位在此解析【一次】。三种写法：
    #   选择器("取消" / "~:片段" / "rid:xxx")→ 在触发页读【一次】屏取 center（实测相机页 dump 仅 ~281ms）；
    #   "pct:5,5.73" → 按屏幕百分比换算（只读 wm size，换分辨率不废）；"54,134" → 绝对像素。
    # 【为何读一次屏是安全的】烧掉相机页窗口的是"AI 每摸一次都走一个 LLM 往返(≈5s)"，不是这一次 dump。
    # 选择器没命中且给了 tap2_fallback 时退回坐标，并把实际走的路径回报出来（tap2_via），不静默兜底。
    kind2, val2 = _resolve_target(tap2_target) if tap2_target else ("xy", f"{tap2_x},{tap2_y}")
    tap2_via = kind2
    if kind2 == "xy":
        t2x, t2y = _point(val2)
    else:
        _, _, _els2 = _screen_elements(filter_useful=True, max_elements=300)
        hit = None
        for e in _els2:
            if kind2 == "rid" and e["resource_id"].endswith(val2):
                hit = e; break
            if kind2 == "text" and val2 in (e["text"], e["content_desc"]):
                hit = e; break
            if kind2 == "contains" and (val2 in e["text"] or val2 in e["content_desc"]):
                hit = e; break
        if hit is not None:
            t2x, t2y = hit["center"]
        elif tap2_fallback:
            t2x, t2y = _point(_resolve_target(tap2_fallback)[1])
            tap2_via = "fallback"
        else:
            return {"matched": True, "tap1_via": tap1_via, "tap2_via": kind2, "tap2_ok": False,
                    "dismissed": False, "taps": 0,
                    "error": f"触发页上定位不到 tap2 目标 {tap2_target!r}，且未给 tap2_fallback",
                    "waited_s": round(_t.monotonic() - start, 2),
                    "focus_before": focus_before, "focus_at_trigger": trigger_fa,
                    "focus_after": get_focused_app()}
    taps = 0
    fa = trigger_fa
    while _t.monotonic() - start < timeout_s:
        _adb("shell", "input", "tap", str(t2x), str(t2y))
        taps += 1
        _t.sleep(settle_s)
        fa = get_focused_app()
        if focus_contains not in fa:                       # 已离开触发页=取消生效
            return {"matched": True, "tap1_via": tap1_via, "tap2_via": tap2_via, "tap2_xy": [t2x, t2y], "dismissed": True, "taps": taps,
                    "waited_s": round(_t.monotonic() - start, 2),
                    "focus_before": focus_before, "focus_at_trigger": trigger_fa, "focus_after": fa}
    return {"matched": True, "tap1_via": tap1_via, "tap2_via": tap2_via, "tap2_xy": [t2x, t2y], "dismissed": False, "taps": taps,
            "waited_s": round(_t.monotonic() - start, 2),
            "focus_before": focus_before, "focus_at_trigger": trigger_fa, "focus_after": fa}


@mcp.tool()
def wait_digits_leave(digits: str, page_text: str = "", page_focus_contains: str = "",
                      timeout_s: float = 10.0, leave_timeout_s: float = 8.0,
                      poll_ms: int = 400, tap_confirm: bool = False,
                      confirm_text: str = "确定", after_screenshot_path: str = "") -> dict:
    """
    「数字输入页」原子化：等目标页就绪 → 在【app 自绘的屏上数字键盘】逐位输入 → 等前台离开该页 → 报落到哪。
    全程在本调用内、中间【不回大脑(LLM)】，把"看页→输入→等结果"三个往返压成一次。

    适用：任何"出现一个需要输入 N 位数字的页、输完就跳走"的场景。到页判据用参数给：
      page_text            —— 该页上应出现的文本（a11y 子串匹配）
      page_focus_contains  —— 该页的前台窗口名子串
    两者至少给一个；都给则【都满足】才算到页（更稳）。离开判据是它的反面（不再同时满足）——
    比"等下一页的预期文本"可靠得多：下一页常是 webview 自绘面，预期文本根本进不了 a11y。

    三条硬纪律（防谎报、防闯祸）：
      1. 没确认到页 → 一位数字都不点，返回 page_matched=false，交回大脑。
      2. 键盘不在 a11y 且也没有精确真机标定 → 不点，返回 typed=false + available_keys，交回大脑判断。
      3. 输完没走掉 → 如实返回 left=false，【绝不重输】。密码类重复输入有锁定风险，交回大脑决定。

    返回 {page_matched, typed, digits_n, left, focus_before, focus_at_page, focus_after,
          waited_s, leave_waited_s}；typed=false 时附 tap_digits 的错误信息。
    app 无关：到页判据、数字、各超时都是参数，不含任何具体 app 的逻辑、文案或坐标。
    """
    import time as _t

    if not digits or not digits.isdigit():
        return {"ok": False, "error": "digits 必须是只含 0-9 的字符串"}
    if not page_text and not page_focus_contains:
        return {"ok": False, "error": "须给 page_text 或 page_focus_contains 之一（用于确认已到目标输入页）"}

    poll_s = max(poll_ms, 1) / 1000.0
    focus_before = get_focused_app()

    def _on_page() -> tuple[bool, str]:
        """当前是否在目标输入页（两个判据都给则都要满足）。返回 (是否在页, 当前窗口名)。"""
        fa = get_focused_app()
        if page_focus_contains and page_focus_contains not in fa:
            return False, fa
        if page_text:
            _, _, els = _screen_elements(filter_useful=True, max_elements=300)
            if not any(page_text in e["text"] or page_text in e["content_desc"] for e in els):
                return False, fa
        return True, fa

    # 阶段1：等目标输入页就绪（没到页就一位都不点）
    start = _t.monotonic()
    on, fa = _on_page()
    while not on and _t.monotonic() - start < timeout_s:
        _t.sleep(poll_s)
        on, fa = _on_page()
    waited_s = round(_t.monotonic() - start, 2)
    if not on:
        return {"page_matched": False, "typed": False, "left": False, "waited_s": waited_s,
                "focus_before": focus_before, "focus_last": fa,
                "hint": "未确认到目标输入页，未输入任何数字。请自行观察当前页面后再决定。"}

    # 阶段2：逐位输入（键盘读不到就不点，如实回报）
    focus_at_page = fa
    res = tap_digits(digits, tap_confirm=tap_confirm, confirm_text=confirm_text)
    if not res.get("ok"):
        out = {"page_matched": True, "typed": False, "left": False, "waited_s": waited_s,
               "focus_before": focus_before, "focus_at_page": focus_at_page,
               "hint": "已到页但 a11y 与精确真机标定都定位不到数字键，未输入。截图可见才做视觉兜底；FLAG_SECURE 截不到时禁止盲点。"}
        for k in ("error", "available_keys"):
            if k in res:
                out[k] = res[k]
        return out

    # 阶段3：等前台离开该页（离开=不再满足到页判据）。没走掉如实报，绝不重输
    lstart = _t.monotonic()
    on, fa = _on_page()
    while on and _t.monotonic() - lstart < leave_timeout_s:
        _t.sleep(poll_s)
        on, fa = _on_page()
    out = {"page_matched": True, "typed": True, "digits_n": len(digits), "left": not on,
           "waited_s": waited_s, "leave_waited_s": round(_t.monotonic() - lstart, 2),
           "focus_before": focus_before, "focus_at_page": focus_at_page, "focus_after": fa}
    if on:
        out["hint"] = ("已输完但页面没走掉——可能输入有误、或该键盘还需点确认键。"
                       "请 screenshot 看页面提示后再决定，【不要重复输入】。")
    else:
        # 结果 toast/半屏浮层可能只活一两秒；必须在检测到离页的同一原子调用内抢首帧，
        # 不能等 LLM 下一轮再截图。路径由 runner 按当前 case 注入，普通 MCP 调用可留空。
        if after_screenshot_path:
            out["after_screenshot"] = save_screenshot(after_screenshot_path)
        try:
            _, _, after_elements = _screen_elements(filter_useful=True, max_elements=160)
            texts = []
            for e in after_elements:
                for value in (e.get("text", ""), e.get("content_desc", "")):
                    if value and value not in texts:
                        texts.append(value)
            out["after_texts"] = texts[:40]
        except Exception as e:
            out["after_capture_warn"] = str(e)
    return out


_STEP_ACTIONS = ("tap_text", "tap_xy", "input", "clear_input", "swipe_up", "swipe_down",
                 "press_key", "wait", "ok_if_text", "launch_app", "stop_app")


def _resolve_target(t: str) -> tuple[str, str]:
    """目标写法：默认按文字；rid:xxx 按 resource_id 后缀；xy:540,1746 绝对像素；pct:5,5.73 按屏幕百分比。
    返回 (kind, 值)。pct 保留前缀，交给 _point 换算。"""
    s = (t or "").strip()
    if s.startswith("rid:"):
        return "rid", s[4:].strip()
    if s.startswith("xy:"):
        return "xy", s[3:].strip()
    if s.startswith("pct:"):
        return "xy", s                      # 前缀留着，_point 认它
    if s.startswith("~:"):
        return "contains", s[2:].strip()    # 子串匹配（目标只是某长节点的一部分时用）
    return "text", s


def _point(spec: str) -> tuple[int, int]:
    """把坐标写法换成设备像素。
      '540,1746'    → 绝对像素（绑定当前分辨率，换手机就废）
      'pct:5,5.73'  → 屏幕宽/高的百分比 → 换算成像素（换分辨率仍可用，推荐用于必须写坐标的场合）
    只读 wm size，不碰无障碍树——所以在"禁止读屏"的页（相机页等）上也安全。"""
    t = spec.strip()
    if t.startswith("pct:"):
        a, _, b = t[4:].partition(",")
        w, h = _wm_size()
        return int(round(w * float(a) / 100)), int(round(h * float(b) / 100))
    a, _, b = t.partition(",")
    return int(float(a)), int(float(b))


def _await_expect(expect: str, timeout_s: float, poll_s: float) -> tuple[bool, str]:
    """期望写法：空=不校验；focus:xxx=等前台窗口含该串；否则等该文字出现在 a11y。返回 (是否满足, 当前窗口)。"""
    import time as _t
    if not expect:
        return True, get_focused_app()
    want_focus = expect.startswith("focus:")
    needle = expect[6:].strip() if want_focus else expect
    start = _t.monotonic()
    while True:
        fa = get_focused_app()
        if want_focus:
            if needle in fa:
                return True, fa
        else:
            _, _, els = _screen_elements(filter_useful=True, max_elements=300)
            if any(needle in e["text"] or needle in e["content_desc"] for e in els):
                return True, fa
        if _t.monotonic() - start >= timeout_s:
            return False, fa
        _t.sleep(poll_s)


def _await_step_target(kind: str, value: str, timeout_s: float, poll_s: float) -> tuple[bool, str]:
    """动作前等待声明式目标进入 a11y；只等待，不点击，避免把轮询变成重复动作。"""
    import time as _t
    start = _t.monotonic()
    while True:
        fa = get_focused_app()
        _, _, els = _screen_elements(filter_useful=True, max_elements=300)
        if kind == "rid":
            found = any(e.get("resource_id", "").endswith(value) for e in els)
        elif kind == "contains":
            found = any(value in e.get("text", "") or value in e.get("content_desc", "") for e in els)
        else:
            found = any(value in (e.get("text", ""), e.get("content_desc", "")) for e in els)
        if found:
            return True, fa
        if _t.monotonic() - start >= timeout_s:
            return False, fa
        _t.sleep(poll_s)


@mcp.tool()
def run_ui_steps(steps: list[dict], default_timeout_s: float = 5.0, poll_ms: int = 400,
                 settle_ms: int = 500) -> dict:
    """
    「固定 UI 流程」执行器：按给定步骤序列逐步执行 + 逐步校验，全程在本调用内、【不回大脑(LLM)】。
    把一条十几步的固定路径（原本十几个 LLM 往返）压成一次调用。

    steps: 步骤列表，每步 {action, target, expect, timeout_s}（后三个可省）：
      action ∈ tap_text | tap_xy | input | clear_input | swipe_up | swipe_down | press_key | wait
               | ok_if_text | launch_app | stop_app
      target 默认按文字【精确】定位；"~:某片段" 按文字子串（目标只是长节点的一部分时用）；
             "rid:xxx" 按 resource_id 后缀；"xy:540,1746" 绝对像素；"pct:5,5.73" 屏幕百分比。
             input 的 target 是要输入的文本；press_key 的 target 是 back/home/enter/delete；
             launch_app/stop_app 的 target 是包名。
      expect 本步做完后应出现的东西：留空=不校验；"focus:xxx"=等前台窗口含该串；否则=等该文字出现。
      timeout_s 本步校验的等待上限，省略则用 default_timeout_s。

    【settle_ms = 动作前沉降】每个碰设备的动作执行前先等这么久（默认 500ms，纯等待/判断步不等）。
    治"上一步的 expect 刚满足（元素刚进 a11y）就立刻点 → 界面还在动画、点击落空"。
    2026-07-31 实测：某助手页 launch 后立刻点必落空，等 0.5s 则稳过。嫌某条路径慢可调小，落空多就调大。

    【ok_if_text = 条件短路】target 的文字在 timeout_s 内出现 → 判定目标已达成，
    整条脚本【立即以 ok=true 结束】、后续步骤一步不做（返回 short_circuit=true 与命中步号）；
    没出现就继续往下走。用它表达"先检查现状，已经满足就收工、不满足才执行修复流程"这类脚本，
    无需在执行器里引入变量与跳转。注意它按【子串】匹配：若两个可能值互为子串会误判，取值须互不为子串。

    【失败即停，绝不硬闯】任一步动作做不了或 expect 超时未满足，立即停止并返回：
      {ok:false, failed_at:{i,action,target,expect,reason}, done_steps, total_steps, focused_app, log, hint}
      —— 走到第几步、卡在哪一步的什么校验、当前在哪个窗口，全给大脑，由它看屏自行处置。
      执行器本身【不重试、不跳过、不继续】：中途停下时设备多半停在流程中间态，盲目重跑整串会二次伤害。

    app 无关：动作类型是通用 UI 原语，具体点什么/等什么全在 steps 里，代码不含任何流程知识。
    """
    import time as _t
    poll_s = max(poll_ms, 1) / 1000.0
    log: list[dict] = []

    def _fail(i, st, reason):
        return {"ok": False, "done_steps": i, "total_steps": len(steps),
                "failed_at": {"i": i + 1, "action": st.get("action"), "target": st.get("target", ""),
                              "expect": st.get("expect", ""), "reason": reason},
                "focused_app": get_focused_app(), "log": log,
                "hint": ("脚本已中断，设备多半停在流程中间态。请先观察当前页面确认真实状态，"
                         "再决定下一步；不要盲目从头重跑整串步骤。")}

    for i, st in enumerate(steps):
        step_t0 = _t.monotonic()
        act = (st.get("action") or "").strip()
        tgt = st.get("target", "") or ""
        expect = (st.get("expect") or "").strip()
        tmo = float(st.get("timeout_s") or default_timeout_s)
        if act not in _STEP_ACTIONS:
            return _fail(i, st, f"未知动作 {act!r}；可用: {', '.join(_STEP_ACTIONS)}")
        if act not in ("wait", "ok_if_text") and settle_ms > 0:
            _t.sleep(settle_ms / 1000.0)      # 碰设备前先沉降：治"元素刚出现但还不可交互"
        try:
            if act == "tap_text":
                kind, val = _resolve_target(tgt)
                if kind == "xy":
                    x, y = _point(val)
                    _adb("shell", "input", "tap", str(x), str(y))
                else:
                    ready, _ = _await_step_target(kind, val, tmo, poll_s)
                    if not ready:
                        return _fail(i, st, f"等待目标 {tgt!r} 超时 {tmo}s，未执行点击")
                    r = tap_element(resource_id=val if kind == "rid" else "",
                                    text=val if kind in ("text", "contains") else "",
                                    contains=(kind == "contains"))
                    if not r.get("ok"):
                        return _fail(i, st, f"定位不到目标: {r.get('error')}")
            elif act == "tap_xy":
                x, y = _point(_resolve_target(tgt)[1])
                _adb("shell", "input", "tap", str(x), str(y))
            elif act == "input":
                r = input_text(tgt)
                if not r.get("ok"):
                    return _fail(i, st, f"输入失败: {r}")
            elif act == "clear_input":
                kind, val = _resolve_target(tgt)
                r = clear_input(resource_id=val if kind == "rid" else "",
                                text=val if kind in ("text", "contains") else "")
                if not r.get("ok"):
                    return _fail(i, st, f"清空失败(残留 {r.get('after_len')} 字符)")
            elif act == "swipe_up":
                width, height = _wm_size()
                if not width or not height:
                    return _fail(i, st, "无法读取当前设备 viewport，未执行滑动")
                swipe(round(width * 0.5), round(height * 0.77),
                      round(width * 0.5), round(height * 0.26), 400)
            elif act == "swipe_down":
                width, height = _wm_size()
                if not width or not height:
                    return _fail(i, st, "无法读取当前设备 viewport，未执行滑动")
                swipe(round(width * 0.5), round(height * 0.26),
                      round(width * 0.5), round(height * 0.77), 400)
            elif act == "press_key":
                r = press_key(tgt or "back")
                if not r.get("ok"):
                    return _fail(i, st, f"按键失败: {r}")
            elif act == "launch_app":
                r = launch_app(package=tgt)
                if not r.get("ok"):
                    return _fail(i, st, f"启动失败: {r.get('reason', 'unknown')} | {r}")
            elif act == "stop_app":
                stop_app(tgt)
            elif act == "ok_if_text":
                # 条件短路：命中即判定目标已达成，整条脚本成功结束；没命中就继续下一步
                hit, fa = _await_expect(_resolve_target(tgt)[1], tmo, poll_s)
                log.append({"i": i + 1, "action": act, "target": str(tgt)[:40],
                            "expect": "", "ok": hit, "ms": int((_t.monotonic() - step_t0) * 1000),
                            "focused_app": fa})
                if hit:
                    return {"ok": True, "short_circuit": True, "stopped_at_step": i + 1,
                            "done_steps": i + 1, "total_steps": len(steps), "focused_app": fa,
                            "reason": f"第{i + 1}步命中 {tgt!r} → 目标已达成，后续步骤无需执行",
                            "log": log}
                continue
            # act == "wait" 不做动作，只走下面的 expect 等待
        except Exception as e:
            return _fail(i, st, f"执行异常: {e}")

        ok, fa = _await_expect(expect, tmo, poll_s)
        log.append({"i": i + 1, "action": act, "target": str(tgt)[:40],
                    "expect": expect, "ok": ok, "ms": int((_t.monotonic() - step_t0) * 1000),
                    "focused_app": fa})
        if not ok:
            return _fail(i, st, f"校验超时 {tmo}s：期望 {expect!r} 未出现")

    return {"ok": True, "done_steps": len(steps), "total_steps": len(steps),
            "focused_app": get_focused_app(), "log": log}


@mcp.tool()
def tap_element(resource_id: str = "", text: str = "", index: int = 0,
                contains: bool = False) -> dict:
    """
    用 resource_id 或 text 选择器点击元素（原生控件比坐标可靠，webview bounds 不可信时首选）。
    index 选第几个匹配(默认0)。返回是否找到并点击。

    ⚠️ text 默认是【精确】匹配（u2 语义），而 wait_for/find 是【子串】匹配——两者标准不同！
    所以会出现"wait_for 等到了、tap_element 却点不中"：目标文字只是某个长节点的一部分时就是这种情况
    （实测：刷脸协议勾选项在 a11y 里是一整段"您知悉并同意…"，没有独立的"同意"节点）。
    这种情况传 contains=True 改用子串匹配（u2 textContains）。默认 False，老行为不变。
    """
    d = _dev()
    try:
        if resource_id:
            sel = d(resourceId=resource_id)
        elif text:
            sel = d(textContains=text) if contains else d(text=text)
        else:
            return {"ok": False, "error": "需要 resource_id 或 text"}
        if sel.count == 0:
            return {"ok": False, "error": "未找到匹配元素"}
        sel[index].click()
        return {"ok": True, "matched": sel.count, "clicked_index": index}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
def swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> dict:
    """从 (x1,y1) 滑到 (x2,y2)，duration_ms 毫秒。用于滚动/翻页。滑后请 get_screen 核验。"""
    _adb("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms))
    return {"action": "swipe", "from": [x1, y1], "to": [x2, y2], "duration_ms": duration_ms}


@mcp.tool()
def drag(x1: int, y1: int, x2: int, y2: int, hold_ms: int = 500,
         duration_ms: int = 1200, steps: int = 12) -> dict:
    """真实长拖拽：按住 hold_ms，再分段慢拖 duration_ms，最后释放。

    用于普通 adb swipe 不生效、需要持续触屏手势的界面（如下拉面板、拖拽控件）。
    起点不要贴屏幕顶边，否则 Android 可能截获为系统通知栏手势。
    """
    hold_ms = max(0, min(int(hold_ms), 5000))
    duration_ms = max(100, min(int(duration_ms), 10000))
    steps = max(2, min(int(steps), 60))
    d = _dev()
    d.touch.down(int(x1), int(y1))
    try:
        if hold_ms:
            time.sleep(hold_ms / 1000)
        delay = duration_ms / steps / 1000
        for i in range(1, steps + 1):
            x = round(x1 + (x2 - x1) * i / steps)
            y = round(y1 + (y2 - y1) * i / steps)
            d.touch.move(x, y)
            time.sleep(delay)
    finally:
        d.touch.up(int(x2), int(y2))
    return {"action": "drag", "from": [x1, y1], "to": [x2, y2],
            "hold_ms": hold_ms, "duration_ms": duration_ms, "steps": steps}


@mcp.tool()
def clear_input(resource_id: str = "", text: str = "", max_chars: int = 40) -> dict:
    """
    一次清空输入框（原生 EditText）。给了 resource_id/text 就先按选择器定位，否则清当前聚焦框。
    先走 uiautomator2 的 clear_text；失败则回退"光标移到末尾 + 连发 max_chars 次退格"（一条 adb 命令发完，不逐个回大脑）。
    治"输入框有残留字符 → 逐次 press_key(delete) 每次都过一趟大脑"的空转。
    返回 {ok, via, before_len, after_len}；after_len>0 说明没清干净（可能不是标准输入框），交回大脑处理。
    app 无关：选择器与上限都是参数。
    """
    def _len_of() -> int | None:
        try:
            _, _, els = _screen_elements(filter_useful=True, max_elements=300)
            for e in els:
                if resource_id and e["resource_id"].endswith(resource_id):
                    return len(e["text"] or "")
                if text and text in e["text"]:
                    return len(e["text"] or "")
            return None
        except Exception:
            return None

    before = _len_of()
    try:
        d = _dev()
        if resource_id:
            sel = d(resourceId=resource_id)
        elif text:
            sel = d(text=text)
        else:
            sel = d(focused=True)
        if sel.count > 0:
            sel.clear_text()
            return {"ok": True, "via": "clear_text", "before_len": before, "after_len": _len_of()}
    except Exception:
        pass
    # 回退：MOVE_END(123) 后连发 DEL(67)。input keyevent 支持一次多个键码 → 只一条 adb 命令
    n = max(1, min(max_chars, (before or max_chars) + 5))
    _adb("shell", "input", "keyevent", "123", *(["67"] * n))
    after = _len_of()
    return {"ok": (after in (0, None)), "via": f"keyevent×{n}", "before_len": before, "after_len": after}


@mcp.tool()
def input_text(text: str) -> dict:
    """向当前聚焦的输入框输入文本（需先点中输入框）。"""
    try:
        _dev().send_keys(text, clear=False)
        return {"ok": True, "text": text}
    except Exception as e:
        # 回退到 adb（仅 ASCII）
        _adb("shell", "input", "text", text.replace(" ", "%s"))
        return {"ok": True, "text": text, "via": "adb_fallback", "warn": str(e)}


@mcp.tool()
def tap_digits(digits: str, tap_confirm: bool = False, confirm_text: str = "确定") -> dict:
    """
    在【app 自绘的屏上数字键盘】上逐位点击输入数字（input_text 灌不进这种键盘时用）。
    通用：任意有数字键(0-9)标签的屏上键盘都适用，不限某个 app。
    先确保键盘已弹出（通常需先 tap 输入框聚焦）。读当前屏幕的数字键坐标再逐位点，布局无关。
    digits: 只含 0-9 的字符串。tap_confirm=True 时输完点确认键(confirm_text)收键盘。
    返回每位是否点到；某位找不到对应键则报错（多半键盘没弹出/被遮挡）。
    """
    if not digits or not digits.isdigit():
        return {"ok": False, "error": "digits 必须是只含 0-9 的字符串"}
    w, h, elements = _screen_elements(filter_useful=True, max_elements=300)
    keymap: dict[str, list[int]] = {}
    for e in elements:
        if e["text"] in list("0123456789") and e["clickable"] and not e["bounds_unreliable"]:
            keymap.setdefault(e["text"], e["center"])
    via = "a11y"
    calibration_key = ""
    missing = [c for c in digits if c not in keymap]
    # FLAG_SECURE 页面有时会把整个 app 内容从 a11y 隐掉。此时截图同样为黑/0 字节，
    # 视觉兜底事实上不可用；仅在【一个数字键都没暴露】且窗口+分辨率精确命中真机标定时使用坐标。
    # 不做比例猜测，不拿其它 Activity/分辨率的标定冒险，也不覆盖部分可见的异常键盘。
    if missing and not keymap:
        focused = get_focused_app()
        calibrated, calibration_key = _calibrated_digit_keymap(focused, w, h)
        if calibrated:
            keymap = calibrated
            missing = [c for c in digits if c not in keymap]
            via = "calibrated"
    if missing:
        return {"ok": False, "error": f"数字键盘未就绪/找不到键: {set(missing)}",
                "available_keys": sorted(keymap), "calibration_key": calibration_key}
    tapped = []
    for c in digits:
        x, y = keymap[c]
        _adb("shell", "input", "tap", str(x), str(y))
        tapped.append({"digit": c, "at": [x, y]})
        time.sleep(0.35)
    result = {"ok": True, "digits": digits, "tapped": tapped, "via": via}
    if via == "calibrated":
        result["calibration_key"] = calibration_key
    if tap_confirm:
        conf = [e for e in elements if e["text"] == confirm_text and e["clickable"]]
        if conf:
            x, y = conf[0]["center"]
            _adb("shell", "input", "tap", str(x), str(y))
            result["confirmed"] = [x, y]
        else:
            result["confirm_warn"] = f"未找到确认键 {confirm_text}"
    return result


@mcp.tool()
def press_key(key: str) -> dict:
    """按系统键: back / home / enter / delete。"""
    code = {"back": 4, "home": 3, "enter": 66, "delete": 67}.get(key.lower())
    if code is None:
        return {"ok": False, "error": f"不支持的键: {key}"}
    _adb("shell", "input", "keyevent", str(code))
    return {"ok": True, "key": key}


@mcp.tool()
def long_press(x: int, y: int, duration_ms: int = 800) -> dict:
    """长按 (x,y)。"""
    _adb("shell", "input", "swipe", str(x), str(y), str(x), str(y), str(duration_ms))
    return {"action": "long_press", "x": x, "y": y, "duration_ms": duration_ms}


@mcp.tool()
def launch_app(package: str = "", app_name: str = "", timeout_s: float = 5.0) -> dict:
    """按包名可靠启动，或按桌面当前可见的应用名精确点击；启动后必须核验前台。"""
    package = (package or "").strip()
    app_name = (app_name or "").strip()
    if not package and not app_name:
        return {"ok": False, "reason": "invalid_args",
                "error": "package 与 app_name 至少提供一个"}
    # 部分模型会把 schema 中两个可选字段一起填上。package 是不可歧义的系统标识，
    # 两者同时出现时安全地优先 package，避免模型围绕同一参数错误空转多轮。
    if package and app_name:
        app_name = ""

    def _focus_package(focused: str) -> str:
        # 兼容 "pkg/Activity" 与 dumpsys 的整行格式；只取最后一个包/Activity 结构。
        hits = re.findall(r"([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/[A-Za-z0-9_.$]+", focused or "")
        return hits[-1] if hits else ""

    def _wait_target(expected_package: str = "", previous_package: str = "") -> tuple[str, str]:
        deadline = time.monotonic() + max(float(timeout_s), 0.0)
        while True:
            focused = get_focused_app()
            current = _focus_package(focused)
            reached = current == expected_package if expected_package else bool(current and current != previous_package)
            if reached:
                return focused, current
            if time.monotonic() >= deadline:
                return focused, current
            time.sleep(0.2)

    if app_name:
        # 系统 Launcher 的 a11y 标签就是显示名解析器：只做精确选择器点击，绝不猜包名或视觉坐标。
        home = press_key("home")
        if not home.get("ok"):
            return {"ok": False, "reason": "home_failed", "app_name": app_name, "detail": home}
        before_focus = get_focused_app()
        before_package = _focus_package(before_focus)
        tapped = tap_element(text=app_name, contains=False)
        if not tapped.get("ok"):
            return {"ok": False, "reason": "app_name_not_visible", "app_name": app_name,
                    "error": "当前桌面 a11y 中找不到该应用名；不要猜包名或改用截图盲点"}
        focused, resolved = _wait_target(previous_package=before_package)
        if not resolved or resolved == before_package:
            return {"ok": False, "reason": "foreground_unchanged", "app_name": app_name,
                    "focused_app": focused}
        return {"ok": True, "app_name": app_name, "package": resolved,
                "focused_app": focused, "via": "launcher_a11y"}

    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", package):
        return {"ok": False, "reason": "invalid_package", "package": package}
    installed = _adb("shell", "pm", "path", package)
    if installed.returncode != 0 or "package:" not in (installed.stdout or ""):
        return {"ok": False, "reason": "not_installed", "package": package}

    resolved = _adb("shell", "cmd", "package", "resolve-activity", "--brief", package)
    components = re.findall(
        r"([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+/[A-Za-z0-9_.$]+)",
        (resolved.stdout or "") + "\n" + (resolved.stderr or ""),
    )
    activity = components[-1] if components else ""
    if resolved.returncode != 0 or not activity:
        return {"ok": False, "reason": "no_launcher_activity", "package": package}

    started = _adb("shell", "am", "start", "-W", "-n", activity)
    start_text = (started.stdout or "") + "\n" + (started.stderr or "")
    if started.returncode != 0 or re.search(r"\b(?:Error|Exception)\b", start_text, re.I):
        return {"ok": False, "reason": "start_failed", "package": package,
                "activity": activity, "error": start_text.strip()[:300]}
    focused, current = _wait_target(expected_package=package)
    if current != package:
        return {"ok": False, "reason": "foreground_mismatch", "package": package,
                "activity": activity, "focused_app": focused}
    return {"ok": True, "package": package, "activity": activity,
            "focused_app": focused, "via": "package_manager"}


@mcp.tool()
def stop_app(package: str) -> dict:
    """强停应用(包名)。"""
    _adb("shell", "am", "force-stop", package)
    return {"ok": True, "package": package}


if __name__ == "__main__":
    mcp.run()
