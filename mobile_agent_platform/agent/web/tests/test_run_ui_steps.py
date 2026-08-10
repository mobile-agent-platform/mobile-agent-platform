"""run_ui_steps：固定 UI 流程执行器（按步骤跑 + 逐步校验 + 失败即停）与 uiscripts 读表。
纯逻辑单测——stub 掉点击/输入/读屏/读窗口，不碰真机。
重点守：失败即停不硬闯、不重试；代码零 app 知识（流程全在 xlsx）。"""
import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform import server  # noqa: E402
from mobile_agent_platform.agent import tools  # noqa: E402
from mobile_agent_platform.agent import uiscripts  # noqa: E402

FAST = {"poll_ms": 1, "default_timeout_s": 0.05}


def _stub(monkeypatch, screen, acts):
    """screen = {"focus":…, "texts":[…]}；acts 收集实际做过的动作。"""
    monkeypatch.setattr(server, "get_focused_app", lambda: screen["focus"])
    monkeypatch.setattr(
        server, "_screen_elements",
        lambda filter_useful=True, max_elements=300: (
            1080, 2340,
            [{"text": t, "content_desc": "", "resource_id": ""} for t in screen["texts"]]
            + [{"text": "", "content_desc": "", "resource_id": r} for r in screen.get("rids", [])]))
    monkeypatch.setattr(server, "_adb", lambda *a: acts.append(("adb",) + a))

    def _te(resource_id="", text="", index=0, contains=False):
        acts.append(("tap_element", resource_id or text))
        return {"ok": text in screen["texts"] or bool(resource_id), "matched": 1}
    monkeypatch.setattr(server, "tap_element", _te)
    monkeypatch.setattr(server, "input_text", lambda t: (acts.append(("input", t)), {"ok": True})[1])
    monkeypatch.setattr(server, "clear_input",
                        lambda resource_id="", text="", max_chars=40:
                        (acts.append(("clear", resource_id or text)), {"ok": True, "after_len": 0})[1])
    monkeypatch.setattr(server, "swipe", lambda *a: acts.append(("swipe",) + a))
    monkeypatch.setattr(server, "press_key", lambda k: (acts.append(("key", k)), {"ok": True})[1])


# ---------- 顺利路径 ----------

def test_runs_all_steps_in_order(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["设置", "退出登录"]}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "tap_text", "target": "设置", "expect": "退出登录"},
        {"action": "clear_input", "target": "rid:acct"},
        {"action": "input", "target": "someone"},
        {"action": "press_key", "target": "back"},
    ], **FAST)
    assert out["ok"] is True
    assert out["done_steps"] == 4 and out["total_steps"] == 4
    assert [a[0] for a in acts] == ["tap_element", "clear", "input", "key"]
    assert acts[2] == ("input", "someone")


def test_expect_focus_form(monkeypatch):
    screen = {"focus": "pkg/LoginUI", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([{"action": "wait", "expect": "focus:LoginUI"}], **FAST)
    assert out["ok"] is True


def test_target_prefixes(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["确定"], "rids": ["pkg:id/ok_btn"]}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "tap_text", "target": "xy:540,1746"},
        {"action": "tap_text", "target": "rid:ok_btn"},
        {"action": "tap_xy", "target": "100,200"},
    ], **FAST)
    assert out["ok"] is True
    assert ("adb", "shell", "input", "tap", "540", "1746") in acts
    assert ("adb", "shell", "input", "tap", "100", "200") in acts
    assert ("tap_element", "ok_btn") in acts


# ---------- 失败即停 ----------

def test_stops_at_failed_expect_and_does_not_continue(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["设置"]}          # "退出登录" 永远不出现
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "tap_text", "target": "设置", "expect": "退出登录"},
        {"action": "input", "target": "不该被执行"},
    ], **FAST)
    assert out["ok"] is False
    assert out["done_steps"] == 0 and out["total_steps"] == 2
    assert out["failed_at"]["i"] == 1 and "校验超时" in out["failed_at"]["reason"]
    assert ("input", "不该被执行") not in acts        # 关键：后续步骤一步都没做
    assert "中间态" in out["hint"]


def test_stops_when_target_not_found(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "tap_text", "target": "并不存在的按钮"},
        {"action": "input", "target": "不该被执行"},
    ], **FAST)
    assert out["ok"] is False and out["failed_at"]["i"] == 1
    assert "等待目标" in out["failed_at"]["reason"]
    assert ("input", "不该被执行") not in acts


def test_missing_target_is_never_clicked_blindly(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    server.run_ui_steps([{"action": "tap_text", "target": "缺失"}], **FAST)
    assert len([a for a in acts if a[0] == "tap_element"]) == 0     # 轮询只看不点


def test_waits_for_delayed_target_then_clicks_once(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    polls = {"n": 0}

    def delayed_screen(filter_useful=True, max_elements=300):
        polls["n"] += 1
        if polls["n"] == 3:
            screen["texts"] = ["目标按钮"]
        return 1080, 2340, [
            {"text": t, "content_desc": "", "resource_id": ""} for t in screen["texts"]]

    monkeypatch.setattr(server, "_screen_elements", delayed_screen)
    out = server.run_ui_steps(
        [{"action": "tap_text", "target": "目标按钮", "timeout_s": 0.1}],
        default_timeout_s=0.1, poll_ms=1, settle_ms=0)

    assert out["ok"] is True
    assert [a for a in acts if a[0] == "tap_element"] == [("tap_element", "目标按钮")]


# ---------- ok_if_text 条件短路：核对→已达成就收工 / 未达成才继续 ----------

def test_short_circuits_when_condition_already_met(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["Profile", "Account: target-user"]}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "tap_text", "target": "Profile", "expect": "Account"},
        {"action": "ok_if_text", "target": "target-user"},
        {"action": "input", "target": "不该被执行"},
    ], **FAST)
    assert out["ok"] is True
    assert out["short_circuit"] is True and out["stopped_at_step"] == 2
    assert ("input", "不该被执行") not in acts        # 关键：已达成 → 后面的修复流程一步不做


def test_continues_when_condition_not_met(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["Account: another-user"]}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([
        {"action": "ok_if_text", "target": "target-user", "timeout_s": 0.02},
        {"action": "input", "target": "该被执行"},
    ], **FAST)
    assert out["ok"] is True and not out.get("short_circuit")
    assert ("input", "该被执行") in acts


def test_expect_supports_variables_for_final_recheck():
    """复核步骤靠 expect={账号}——所以 expect 也必须做变量替换，否则等的是字面量 '{账号}'。"""
    steps = [{"action": "tap_text", "target": "我", "expect": "{账号}"}]
    assert uiscripts.missing_vars(steps, {}) == ["账号"]
    assert uiscripts.resolve(steps, {"账号": "abc"})[0]["expect"] == "abc"


def test_app_lifecycle_actions(monkeypatch):
    screen = {"focus": "pkg/A", "texts": ["通讯录"]}
    acts = []
    _stub(monkeypatch, screen, acts)
    monkeypatch.setattr(server, "stop_app", lambda p: acts.append(("stop", p)))
    monkeypatch.setattr(server, "launch_app", lambda package="", **kwargs: acts.append(("launch", package)) or {"ok": True})
    out = server.run_ui_steps([
        {"action": "stop_app", "target": "com.example"},
        {"action": "launch_app", "target": "com.example", "expect": "通讯录"},
    ], **FAST)
    assert out["ok"] is True
    assert acts == [("stop", "com.example"), ("launch", "com.example")]


def test_launch_app_step_stops_when_launch_fails(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    monkeypatch.setattr(
        server,
        "launch_app",
        lambda package="", **kwargs: {"ok": False, "reason": "not_installed", "package": package},
    )

    out = server.run_ui_steps([
        {"action": "launch_app", "target": "com.missing"},
        {"action": "input", "target": "不应执行"},
    ], **FAST)

    assert out["ok"] is False
    assert out["failed_at"]["action"] == "launch_app"
    assert "not_installed" in out["failed_at"]["reason"]
    assert ("input", "不应执行") not in acts


def test_rejects_unknown_action(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    out = server.run_ui_steps([{"action": "自爆", "target": ""}], **FAST)
    assert out["ok"] is False and "未知动作" in out["failed_at"]["reason"]
    assert acts == []


# ---------- uiscripts 读表 / 变量 ----------

def _write_xlsx(path, rows, sheet="步骤脚本"):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(["脚本名", "序", "动作", "目标", "期望出现", "超时"])
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


def test_reads_and_sorts_steps(tmp_path):
    p = _write_xlsx(tmp_path / "t.xlsx", [
        ["切号", 2, "input", "{账号}", "", 3],
        ["切号", 1, "tap_text", "设置", "退出登录", 5],
        ["别的", 1, "press_key", "back", "", ""],
    ])
    s = uiscripts.read_scripts(str(p))
    assert set(s) == {"切号", "别的"}
    assert [x["action"] for x in s["切号"]] == ["tap_text", "input"]      # 按"序"排好
    assert s["切号"][0]["timeout_s"] == 5.0
    assert "timeout_s" not in s["别的"][0]                               # 超时留空 → 用默认值


def test_missing_sheet_returns_empty(tmp_path):
    p = _write_xlsx(tmp_path / "t2.xlsx", [["切号", 1, "press_key", "back", "", ""]], sheet="用例表")
    assert uiscripts.read_scripts(str(p)) == {}                          # 没有脚本表 → 引擎照常跑


def test_variable_substitution_and_missing_detection():
    steps = [{"action": "input", "target": "{账号}", "expect": ""},
             {"action": "input", "target": "{密码}", "expect": ""}]
    assert uiscripts.missing_vars(steps, {"账号": "a"}) == ["密码"]
    got = uiscripts.resolve(steps, {"账号": "a", "密码": "b"})
    assert [g["target"] for g in got] == ["a", "b"]
    assert steps[0]["target"] == "{账号}"                                # 不改原列表


# ---------- 接线 ----------

def test_registered_in_all():
    names = [getattr(t, "name", "") for t in tools._ALL]
    assert "run_ui_steps" in names and "clear_input" in names


def test_tool_lists_available_scripts_when_name_unknown():
    tools.set_ui_scripts({"切号": [{"action": "press_key", "target": "back"}]})
    tools.CONTROL = None
    out = json.loads(asyncio.run(tools.run_ui_steps.handler({"script": "不存在"}))["content"][0]["text"])
    assert out["ok"] is False and out["available"] == ["切号"]
    tools.set_ui_scripts({})


def test_tool_refuses_when_vars_missing():
    tools.set_ui_scripts({"切号": [{"action": "input", "target": "{账号}", "expect": ""}]})
    tools.CONTROL = None
    out = json.loads(asyncio.run(tools.run_ui_steps.handler({"script": "切号"}))["content"][0]["text"])
    assert out["ok"] is False and out["needed"] == ["账号"]              # 缺账号就不跑，别拿 "{账号}" 当字面量输进去
    tools.set_ui_scripts({})


def test_tool_resolves_vars_and_calls_executor(monkeypatch):
    seen = {}
    monkeypatch.setattr(tools.server, "run_ui_steps",
                        lambda steps, dto=5.0, poll=400, settle=500:
                        (seen.update(steps=steps, dto=dto, settle=settle), {"ok": True})[1])
    tools.set_ui_scripts({"切号": [{"action": "input", "target": "{账号}", "expect": ""}]})
    tools.CONTROL = None
    out = json.loads(asyncio.run(tools.run_ui_steps.handler(
        {"script": "切号", "vars": {"账号": "wzyyqp"}}))["content"][0]["text"])
    assert out["ok"] is True
    assert seen["steps"][0]["target"] == "wzyyqp"
    assert seen["settle"] == 500                      # 动作前沉降默认值要透传到执行器
    tools.set_ui_scripts({})


def test_settles_before_device_actions_but_not_before_waits(monkeypatch):
    """碰设备的动作前要沉降(治'元素刚出现还不可交互就点→落空')；纯等待/判断步不该白等。"""
    screen = {"focus": "pkg/A", "texts": ["按钮"]}
    acts, naps = [], []
    _stub(monkeypatch, screen, acts)
    monkeypatch.setattr(server.time, "sleep", lambda s: naps.append(round(s, 3)))
    server.run_ui_steps([
        {"action": "tap_text", "target": "按钮"},
        {"action": "wait"},
        {"action": "ok_if_text", "target": "不存在", "timeout_s": 0},
    ], default_timeout_s=0, poll_ms=1, settle_ms=500)
    assert naps.count(0.5) == 1                       # 只有 tap 那一步沉降过


def test_stopped_short_circuits(monkeypatch):
    called = []
    monkeypatch.setattr(tools.server, "run_ui_steps", lambda *a, **k: called.append(1))
    tools.set_ui_scripts({"切号": [{"action": "press_key", "target": "back"}]})

    class C:
        stopped = True
        paused = None
    tools.CONTROL = C()
    out = json.loads(asyncio.run(tools.run_ui_steps.handler({"script": "切号"}))["content"][0]["text"])
    tools.CONTROL = None
    tools.set_ui_scripts({})
    assert out.get("stopped") is True and called == []


# ---------- 可插拔红线 ----------

FORBIDDEN = ["com.private.example", "fixed-production-code", "real-user-id"]


def _block(path: str, marker: str) -> str:
    src = open(path, encoding="utf-8").read()
    i = src.index(marker)
    m = re.search(r"\n@(mcp\.tool|tool)\(", src[i + len(marker):])
    return src[i:i + len(marker) + (m.start() if m else len(src))]


def test_executor_and_script_reader_have_no_app_knowledge():
    """Application-specific flow knowledge must stay in the supplied suite."""
    blocks = {
        "server.run_ui_steps": _block(server.__file__, "def run_ui_steps("),
        "server.clear_input": _block(server.__file__, "def clear_input("),
        "tools.run_ui_steps": _block(tools.__file__, '"run_ui_steps",'),
        "uiscripts(整个模块)": open(uiscripts.__file__, encoding="utf-8").read(),
    }
    for name, block in blocks.items():
        hits = [w for w in FORBIDDEN if w.lower() in block.lower()]
        assert not hits, f"{name} 里出现 app 专属词: {hits}（流程知识应只在 xlsx『步骤脚本』表）"


# ---------- tap_wait_tap 的 tap1 选择器（纯增量，不传则行为不变） ----------

def test_tap_wait_tap_tap1_selector_used_and_reported(monkeypatch):
    """给了 tap1_target 就按 a11y 定位第一下，并回报 tap1_via 供离线区分走的哪条路。"""
    calls = []
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/TriggerActivity")
    monkeypatch.setattr(server, "_adb", lambda *a: calls.append(("adb",) + a))
    monkeypatch.setattr(server, "tap_element",
                        lambda resource_id="", text="", index=0, contains=False:
                        (calls.append(("sel", resource_id or text)), {"ok": True})[1])
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 54, 134,
                              timeout_s=0.05, poll_ms=1, settle_ms=1, tap1_target="下一步")
    assert ("sel", "下一步") in calls          # 用了选择器
    assert out["tap1_via"] == "text"


def test_tap_wait_tap_without_target_still_uses_xy(monkeypatch):
    """不传 tap1_target → 老行为：按坐标点，且如实标 tap1_via=xy。"""
    calls = []
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/TriggerActivity")
    monkeypatch.setattr(server, "_adb", lambda *a: calls.append(a))
    monkeypatch.setattr(server, "tap_element", lambda **k: (_ for _ in ()).throw(AssertionError("不该走选择器")))
    out = server.tap_wait_tap(539, 1881, "TriggerActivity", 54, 134,
                              timeout_s=0.05, poll_ms=1, settle_ms=1)
    assert ("shell", "input", "tap", "539", "1881") in calls
    assert out["tap1_via"] == "xy"


def test_tap_wait_tap_selector_miss_stops_without_tapping(monkeypatch):
    """选择器没定位到 → 不点、不进等待阶段，如实回 tap1_ok=false 交回大脑（别硬改坐标点）。"""
    calls = []
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/SomePage")
    monkeypatch.setattr(server, "_adb", lambda *a: calls.append(a))
    monkeypatch.setattr(server, "tap_element",
                        lambda resource_id="", text="", index=0, contains=False: {"ok": False, "error": "未找到匹配元素"})
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 54, 134, tap1_target="下一步")
    assert out["matched"] is False and out["tap1_ok"] is False
    assert not any("tap" in c for c in calls)     # 一次点击都没发


# ---------- 坐标按屏幕百分比表达（换分辨率不废） ----------

def test_pct_point_scales_with_screen(monkeypatch):
    monkeypatch.setattr(server, "_wm_size", lambda: (1080, 2340))
    assert server._point("pct:5,5.73") == (54, 134)      # 本机换算回原坐标
    assert server._point("540,1746") == (540, 1746)      # 绝对像素照旧
    monkeypatch.setattr(server, "_wm_size", lambda: (1440, 3120))
    assert server._point("pct:5,5.73") == (72, 179)      # 换分辨率自动跟随


def test_run_ui_steps_accepts_pct_target(monkeypatch):
    screen = {"focus": "pkg/A", "texts": []}
    acts = []
    _stub(monkeypatch, screen, acts)
    monkeypatch.setattr(server, "_wm_size", lambda: (1080, 2340))
    out = server.run_ui_steps([{"action": "tap_xy", "target": "pct:50,50"}], **FAST)
    assert out["ok"] is True
    assert ("adb", "shell", "input", "tap", "540", "1170") in acts


def test_tap_wait_tap_tap2_pct_resolved_once(monkeypatch):
    """tap2 支持 pct（只读 wm size、不读屏 → 相机页上安全），并回报实际落点。"""
    calls = []
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/TriggerActivity")
    monkeypatch.setattr(server, "_adb", lambda *a: calls.append(a))
    monkeypatch.setattr(server, "_wm_size", lambda: (1080, 2340))
    monkeypatch.setattr(server, "_screen_elements",
                        lambda **k: (_ for _ in ()).throw(AssertionError("tap2 阶段不许读屏")))
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 0, 0,
                              timeout_s=0.05, poll_ms=1, settle_ms=1, tap2_target="pct:5,5.73")
    assert out["tap2_xy"] == [54, 134]
    assert ("shell", "input", "tap", "54", "134") in calls


# ---------- 返回体瘦身：成功只回摘要，失败才带流水 ----------

def test_success_returns_summary_without_step_flow(monkeypatch):
    monkeypatch.setattr(tools.server, "run_ui_steps",
                        lambda *a, **k: {"ok": True, "done_steps": 22, "total_steps": 22,
                                         "log": [{"i": i} for i in range(22)]})
    tools.set_ui_scripts({"s": [{"action": "press_key", "target": "back"}]})
    tools.CONTROL = None
    txt = asyncio.run(tools.run_ui_steps.handler({"script": "s"}))["content"][0]["text"]
    out = json.loads(txt)
    assert out["ok"] is True and out["done_steps"] == 22
    assert "log" not in out                     # 成功时不把 22 步流水喂给模型
    assert len(txt) < 200                       # 返回体小(此前实测 ≈4070 字符)
    tools.set_ui_scripts({})


def test_failure_still_returns_step_flow(monkeypatch):
    monkeypatch.setattr(tools.server, "run_ui_steps",
                        lambda *a, **k: {"ok": False, "done_steps": 3, "total_steps": 22,
                                         "failed_at": {"i": 4}, "log": [{"i": i} for i in range(4)]})
    tools.set_ui_scripts({"s": [{"action": "press_key", "target": "back"}]})
    tools.CONTROL = None
    out = json.loads(asyncio.run(tools.run_ui_steps.handler({"script": "s"}))["content"][0]["text"])
    assert out["ok"] is False and len(out["log"]) == 4   # 失败要带流水,大脑靠它判断卡在哪
    tools.set_ui_scripts({})


# ---------- 文字子串匹配（治"wait_for 等到了、tap_element 却点不中"） ----------

def test_tap_element_exact_vs_contains(monkeypatch):
    """tap_element 默认精确匹配(u2 语义)；contains=True 走 textContains。
    真机实证：刷脸协议勾选项只有一整段"您知悉并同意…"，精确匹配"同意"必然落空。"""
    seen = {}

    class _Sel:
        def __init__(self, n): self.count = n
        def __getitem__(self, i): return self
        def click(self): seen["clicked"] = True

    class _Dev:
        def __call__(self, **kw):
            seen["kw"] = kw
            return _Sel(0 if "text" in kw else 1)     # 精确=0 命中，子串=1 命中

    monkeypatch.setattr(server, "_dev", lambda: _Dev())
    assert server.tap_element(text="同意")["ok"] is False           # 精确 → 找不到
    assert "text" in seen["kw"]
    assert server.tap_element(text="同意", contains=True)["ok"] is True
    assert "textContains" in seen["kw"]                             # 走了子串


def test_contains_prefix_in_step_target(monkeypatch):
    """步骤表里写 '~:片段' 即子串匹配，与 rid:/xy:/pct: 一套写法。"""
    assert server._resolve_target("~:同意") == ("contains", "同意")
    got = {}
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/A")
    monkeypatch.setattr(server, "_screen_elements", lambda **k: (
        1080, 2340, [{"text": "您知悉并同意条款", "content_desc": "", "resource_id": ""}]))
    monkeypatch.setattr(server, "tap_element",
                        lambda resource_id="", text="", index=0, contains=False:
                        (got.update(text=text, contains=contains), {"ok": True})[1])
    out = server.run_ui_steps([{"action": "tap_text", "target": "~:同意"}],
                              default_timeout_s=0, poll_ms=1, settle_ms=0)
    assert out["ok"] is True
    assert got == {"text": "同意", "contains": True}


# ---------- tap2 选择器 + 声明式坐标兜底 ----------

def _tw_stub(monkeypatch, calls, els):
    monkeypatch.setattr(server, "get_focused_app", lambda: "pkg/TriggerActivity")
    monkeypatch.setattr(server, "_adb", lambda *a: calls.append(a))
    monkeypatch.setattr(server, "_wm_size", lambda: (1080, 2340))
    monkeypatch.setattr(server, "_screen_elements", lambda **k: (1080, 2340, els))


def test_tap2_selector_resolves_center(monkeypatch):
    calls = []
    _tw_stub(monkeypatch, calls,
             [{"text": "", "content_desc": "取消", "resource_id": "x/g7w", "center": [141, 134]}])
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 0, 0, timeout_s=0.05, poll_ms=1,
                              settle_ms=1, tap2_target="取消", tap2_fallback="pct:5,5.73")
    assert out["tap2_via"] == "text" and out["tap2_xy"] == [141, 134]
    assert ("shell", "input", "tap", "141", "134") in calls


def test_tap2_falls_back_to_coords_and_says_so(monkeypatch):
    """选择器没命中 → 用声明的兜底坐标，但必须回报 tap2_via=fallback（不静默兜底）。"""
    calls = []
    _tw_stub(monkeypatch, calls, [])                       # 屏上什么都没有
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 0, 0, timeout_s=0.05, poll_ms=1,
                              settle_ms=1, tap2_target="取消", tap2_fallback="pct:5,5.73")
    assert out["tap2_via"] == "fallback" and out["tap2_xy"] == [54, 134]


def test_tap2_selector_miss_without_fallback_reports_and_stops(monkeypatch):
    """没给兜底又定位不到 → 如实回 tap2_ok=false，一次都不点（别乱点相机页）。"""
    calls = []
    _tw_stub(monkeypatch, calls, [])
    out = server.tap_wait_tap(-1, -1, "TriggerActivity", 0, 0, timeout_s=0.05, poll_ms=1,
                              settle_ms=1, tap2_target="取消")
    assert out["tap2_ok"] is False and out["dismissed"] is False and out["taps"] == 0
    assert not any("input" in c for c in calls)


# ---------- 封装层必须把参数真的透传下去 ----------

def test_tap_element_wrapper_threads_contains(monkeypatch):
    """2026-07-31 真机事故:server.tap_element 加了 contains,但 @tool 封装层没暴露也没透传,
    须知让 AI 传 contains=True → 被 SDK 丢掉 → 精确匹配失败 → AI 退回坐标 → 反复勾选。
    加了函数参数就必须同时接三处:server 签名 / 工具 schema / handler 透传。"""
    got = {}
    monkeypatch.setattr(tools.server, "tap_element",
                        lambda rid="", txt="", idx=0, ctn=False:
                        (got.update(rid=rid, txt=txt, idx=idx, ctn=ctn), {"ok": True})[1])
    monkeypatch.setattr(tools, "TRACE_DIR", None)
    tools.CONTROL = None
    asyncio.run(tools.tap_element.handler({"text": "同意", "contains": True}))
    assert got["ctn"] is True, "contains 没透传到 server 层"
    w = [x for x in tools._ALL if getattr(x, "name", "") == "tap_element"][0]
    assert "contains" in w.input_schema, "工具 schema 没暴露 contains，AI 根本传不进来"


# ---------- 通用红线：须知里教 AI 传的参数，工具必须认得 ----------

def test_notes_only_use_params_the_tools_actually_expose():
    """扫 xlsx『执行须知』里所有 工具名(参数=…) 写法，逐个参数核对该工具 schema 是否真有。
    这条能拦住整类事故:须知写了个工具不认识的参数 → SDK 静默丢弃 → 行为退化，而测试全绿。"""
    import re
    root = os.path.abspath(__file__)
    for _ in range(5):                       # tests→web→agent→mobile-agent-platform→mobile-agent-platform
        root = os.path.dirname(root)
    xlsx = os.path.join(root, "autoTest", "测试用例v1.0.xlsx")
    if not os.path.exists(xlsx):
        import pytest
        pytest.skip("用例表不在（CI 环境）")
    import openpyxl
    schemas = {getattr(t, "name", ""): set(getattr(t, "input_schema", {})) for t in tools._ALL}
    ws = openpyxl.load_workbook(xlsx)["执行须知"]
    text = "\n".join(str(r[1]) for r in ws.iter_rows(min_row=2, values_only=True) if r[1])
    bad = []
    for name, argstr in re.findall(r"\b(\w+)\(([^()]*)\)", text):
        if name not in schemas:
            continue                                     # 非工具的括号（如 check_env(场景)）跳过
        for kw in re.findall(r"(\w+)\s*=", argstr):
            if kw not in schemas[name]:
                bad.append(f"{name}(...{kw}=...) —— 该工具 schema 里没有 {kw}")
    assert not bad, "须知教 AI 传了工具不认识的参数（会被静默丢弃）:\n  " + "\n  ".join(bad)
