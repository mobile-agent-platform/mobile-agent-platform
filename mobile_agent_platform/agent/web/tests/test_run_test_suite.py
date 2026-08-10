import asyncio
import os
import sys

_AGENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # mobile-agent-platform/agent
sys.path.insert(0, _AGENT)
from mobile_agent_platform.agent import tools  # noqa: E402
from mobile_agent_platform.agent import runner  # noqa: E402


def test_run_test_suite_invokes_runner_and_returns_summary(monkeypatch, tmp_path):
    called = {}

    async def fake_run_suite(xlsx, sheet, app, out_dir, stop_on_fail=True, max_cases=0,
                             emit=None, control=None, notes="", start_seq=0, model="", effort="",
                             provider_env=None):
        called.update(dict(xlsx=xlsx, sheet=sheet, app=app, out_dir=out_dir,
                           notes=notes, start_seq=start_seq, model=model,
                           provider_env=provider_env))
        return {"verdicts": {"pass": 2, "needs_review": 0}, "out_xlsx": os.path.join(out_dir, "r.xlsx")}

    monkeypatch.setattr(runner, "run_suite", fake_run_suite)
    tools.RUN_CONTEXT = {"uploads_dir": str(tmp_path), "out_base": str(tmp_path / "runs"),
                         "emit": None, "control": None,
                         "provider_env": {"ANTHROPIC_API_KEY": "memory-key"}}
    open(tmp_path / "c.xlsx", "w").close()

    res = asyncio.run(tools.run_test_suite.handler(
        {"filename": "c.xlsx", "sheet": "S1", "max_cases": 0,
         "notes": "本次运行须知示例", "start_seq": 7}))
    txt = res["content"][0]["text"]
    assert "pass" in txt
    assert called["sheet"] == "S1"
    assert called["app"] == ""                       # 不再把 sheet 当 app 传（修 bug）
    assert called["notes"] == "本次运行须知示例"        # 对话须知透传给 runner
    assert called["start_seq"] == 7                  # 续跑起点透传给 runner
    assert called["provider_env"]["ANTHROPIC_API_KEY"] == "memory-key"
    assert called["out_dir"].startswith(str(tmp_path / "runs"))   # 独立 run 目录


def test_run_test_suite_uses_uuid_run_store_when_coordinator_present(monkeypatch, tmp_path):
    import json
    from mobile_agent_platform.agent.web.run_store import RunCoordinator

    class FakeExecutor:
        def __init__(self):
            self.config = None

        async def run_suite(self, config, emit=None, control=None):
            self.config = config
            await emit({"type": "suite_start", "cases": []})
            result = os.path.join(config["out_dir"], "result.xlsx")
            open(result, "w").close()
            return type("Result", (), {"summary": {
                "verdicts": {"pass": 1}, "out_xlsx": result,
            }})()

    async def downstream(_event):
        return None

    device = lambda: {
        "status": "ready", "selected_serial": "phone-a",
        "detail": {"model": "Xiaomi 14", "width": 1200, "height": 2670},
    }
    root = tmp_path / "durable-runs"
    coordinator = RunCoordinator(str(root), downstream, device)
    executor = FakeExecutor()
    tools.RUN_CONTEXT = {
        "uploads_dir": str(tmp_path), "out_base": str(tmp_path / "legacy"),
        "emit": downstream, "control": None, "run_coordinator": coordinator,
        "executor_manager": executor,
    }
    open(tmp_path / "c.xlsx", "w").close()

    res = asyncio.run(tools.run_test_suite.handler(
        {"filename": "c.xlsx", "sheet": "S1", "max_cases": 0, "notes": "", "start_seq": 0}
    ))

    payload = json.loads(res["content"][0]["text"])
    run_dir = coordinator.store.run_dir(payload["run_id"])
    manifest = json.load(open(os.path.join(run_dir, "manifest.json"), encoding="utf-8"))
    assert manifest["status"] == "completed"
    assert manifest["attempts"][0]["summary"] == {"pass": 1}
    assert executor.config["serial"] == "phone-a"
    events = open(os.path.join(run_dir, "events.jsonl"), encoding="utf-8").read()
    assert "suite_start" in events and "download_ready" in events


def test_tap_wait_tap_threads_args(monkeypatch):
    """tap_wait_tap 封装把参数原样透传给 server.tap_wait_tap,并回传焦点链。"""
    cap = {}
    monkeypatch.setattr(tools, "CONTROL", None)

    def fake(t1x, t1y, fc, t2x, t2y, timeout_s=10.0, poll_ms=200, settle_ms=500, pre_tap2_ms=0,
             tap1_target="", tap2_target="", tap2_fallback=""):
        cap.update(dict(t1x=t1x, t1y=t1y, fc=fc, t2x=t2x, t2y=t2y, timeout_s=timeout_s,
                        poll_ms=poll_ms, settle_ms=settle_ms, pre_tap2_ms=pre_tap2_ms,
                        tap1_target=tap1_target, tap2_target=tap2_target,
                        tap2_fallback=tap2_fallback))
        return {"matched": True, "dismissed": True, "taps": 2, "focus_after": "HomeActivity"}

    # 中性占位值：只验"参数原样透传",不绑任何具体 app（工具本身 app 无关）
    monkeypatch.setattr(tools.server, "tap_wait_tap", fake)
    res = asyncio.run(tools.tap_wait_tap.handler(
        {"tap1_x": 11, "tap1_y": 22, "focus_contains": "TriggerActivity",
         "tap2_x": 33, "tap2_y": 44, "timeout_s": 8, "poll_ms": 150, "settle_ms": 400, "pre_tap2_ms": 1200}))
    assert cap["fc"] == "TriggerActivity"
    assert (cap["t1x"], cap["t1y"], cap["t2x"], cap["t2y"]) == (11, 22, 33, 44)
    assert cap["timeout_s"] == 8 and cap["poll_ms"] == 150 and cap["settle_ms"] == 400
    assert cap["pre_tap2_ms"] == 1200
    assert "dismissed" in res["content"][0]["text"]


def test_read_cases_start_seq_semantics(tmp_path):
    """start_seq 只是过滤 seq>=N；read_cases 本身读全量，过滤逻辑在 run_suite。这里钉住过滤语义。"""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "S"
    ws.append(["序号", "操作", "观测点", "观测效果"])
    for i in (1, 2, 4, 7, 8):
        ws.append([i, f"op{i}", f"ob{i}", ""])
    xlsx = str(tmp_path / "s.xlsx"); wb.save(xlsx)
    cases = runner.read_cases(xlsx, "S")
    seqs = [c.seq for c in cases]
    assert seqs == [1, 2, 4, 7, 8]
    # 模拟 run_suite 里的 start_seq 过滤
    assert [c.seq for c in cases if c.seq >= 7] == [7, 8]
    # 列映射锁死：op=col2、ob=col3、scenario=sheet名(不再从列取,不再错位读成观测点)
    c1 = cases[0]
    assert c1.operation == "op1" and c1.observe == "ob1" and c1.scenario == "S"


def test_read_notes_collects_from_rows_and_named_sheet(tmp_path):
    """放法A(序号非数字的行) + 放法B(表名含关键词的整张表) 都被收进须知；用例行不被误收。"""
    import openpyxl
    # 中性样例：不绑任何具体 app，只验解析规则（放法A/B、用例行不误收）
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "用例表"
    ws.append(["序号", "操作", "观测点", "观测效果"])        # 表头(第1行)——不当须知
    ws.append([1, "opA", "obA", ""])                         # 合法用例——不当须知
    ws.append([2, "opB", "obB", ""])                         # 合法用例——不当须知
    ws.append(["", "NOTE_ROW_A 环境不稳定失败需重试", "", ""])  # 放法A：序号空的须知行
    notes_ws = wb.create_sheet("执行需知")                    # 放法B：表名"需知"(需,非须)也要认
    notes_ws.append(["NOTE_SHEET_B 整表须知内容"])
    xlsx = str(tmp_path / "n.xlsx")
    wb.save(xlsx)

    notes = runner.read_notes(xlsx, "用例表")
    assert "NOTE_ROW_A" in notes                     # 放法A 命中
    assert "NOTE_SHEET_B" in notes                   # 放法B 命中
    assert "opA" not in notes                        # 合法用例行未被误收
    assert "序号" not in notes                       # 表头未被误收


def test_run_test_suite_missing_file_returns_error(tmp_path):
    tools.RUN_CONTEXT = {"uploads_dir": str(tmp_path), "out_base": str(tmp_path / "runs"), "emit": None}
    res = asyncio.run(tools.run_test_suite.handler({"filename": "nope.xlsx", "sheet": "S1"}))
    assert "不存在" in res["content"][0]["text"]


# ---- ④ wait_for：webview 面自动短超时，原生页保持完整超时 ----
def _el(text="", desc="", rid="", cls="View", center=(0, 0)):
    return {"text": text, "content_desc": desc, "resource_id": rid, "class": cls,
            "center": list(center), "bounds_unreliable": False}


def test_wait_for_webview_short_circuits(monkeypatch):
    from mobile_agent_platform import server
    webview = [_el(desc="pages/x/index.html", cls="WebView")]        # _webview_surface → True
    monkeypatch.setattr(server, "_screen_elements", lambda *a, **k: (1080, 2340, webview))
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.x/Y")
    r = server.wait_for(text="永不进a11y的webview文本", timeout_s=10, poll_s=0.02, webview_timeout_s=0.1)
    assert r["found"] is False
    assert r.get("webview_surface") is True
    assert r["waited_s"] < 2                     # 没等满 10s，被 webview 短超时掐掉


def test_wait_for_native_keeps_full_timeout(monkeypatch):
    from mobile_agent_platform import server
    native = [_el(text="下一步", rid="btn", cls="Button")]           # 非 webview 面
    monkeypatch.setattr(server, "_screen_elements", lambda *a, **k: (1080, 2340, native))
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.x/Native")
    r = server.wait_for(text="不会命中", timeout_s=0.3, poll_s=0.02, webview_timeout_s=0.1)
    assert r["found"] is False
    assert "webview_surface" not in r            # 原生页不打 webview 标
    assert r["waited_s"] >= 0.3                  # 原生页没被 webview 短超时提前砍


def test_wait_for_found_returns_center(monkeypatch):
    from mobile_agent_platform import server
    monkeypatch.setattr(server, "_screen_elements",
                        lambda *a, **k: (1080, 2340, [_el(text="目标", center=(10, 20))]))
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.x/Y")
    r = server.wait_for(text="目标", timeout_s=1)
    assert r["found"] is True and r["center"] == [10, 20]


# ---- ⑤ writeback：被取消的在跑用例标"cancelled/🚫"，不混成 needs_review ----
def test_writeback_marks_cancelled(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "S"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append([1, "op1", "ob1", "", ""])
    ws.append([2, "op2", "ob2", "", ""])
    xlsx = str(tmp_path / "w.xlsx"); wb.save(xlsx)
    cases = [runner.Case(1, 2, "s", "op1", "ob1"), runner.Case(2, 3, "s", "op2", "ob2")]
    results = [runner.CaseResult(seq=1, verdict="pass", observed_effect="ok"),
               runner.CaseResult(seq=2, verdict="cancelled", observed_effect="(执行被取消，未完成)")]
    runner.writeback(xlsx, "S", results, cases)
    ws2 = openpyxl.load_workbook(xlsx)["S"]
    cell = str(ws2.cell(3, 5).value)             # 用例2 → 行3 → E 列
    assert "cancelled" in cell and "🚫" in cell
    assert "needs_review" not in cell            # 不再是"要复核"的假象
