import os, sys, asyncio, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import tools  # noqa: E402


def test_all_tools_instrumented_with_ts_ms_args_sig(tmp_path, monkeypatch):
    """原始流A:统一插桩——所有工具按调用顺序记 ts/ms/args摘要/信号/返回体大小。"""
    tools.CONTROL = None
    tools.set_trace_dir(str(tmp_path))
    monkeypatch.setattr(tools.server, "get_screen",
                        lambda: {"elements": [], "element_count": 3, "focused_app": "x", "width": 1, "height": 1})
    monkeypatch.setattr(tools.server, "wait_for",
                        lambda t, r, ts: {"found": False, "webview_surface": True, "waited_s": 1.2})
    monkeypatch.setattr(tools.server, "save_screenshot", lambda p: {"bytes": 0, "secure": True})
    monkeypatch.setattr(tools.server, "tap", lambda x, y: {"action": "tap", "x": x, "y": y})
    monkeypatch.setattr(tools.server, "get_focused_app", lambda: "x/.MainActivity")
    try:
        asyncio.run(tools.get_screen.handler({}))
        asyncio.run(tools.wait_for.handler({"text": "手机号", "timeout_s": 2}))
        asyncio.run(tools.screenshot.handler({"path": str(tmp_path / "s.png")}))
        asyncio.run(tools.tap.handler({"x": 100, "y": 200}))   # 手类工具也进流(旧版只记眼类)
        recs = [json.loads(l) for l in open(os.path.join(str(tmp_path), "toolcalls.jsonl"))]
    finally:
        tools.set_trace_dir(None)
    assert [r["tool"] for r in recs] == ["get_screen", "wait_for", "screenshot", "tap"]  # 按调用顺序
    for r in recs:
        assert "ts" in r and "ms" in r and "out_chars" in r        # 时间戳/耗时/返回体大小齐
    assert recs[1]["args"]["text"] == "手机号"                     # 参数摘要(供重复簇检测)
    assert recs[1]["sig"]["found"] is False and recs[1]["sig"]["webview_surface"] is True
    assert recs[2]["sig"]["secure"] is True                        # 0字节安全页可辨
    assert recs[3]["args"] == {"x": 100, "y": 200}


def test_no_log_when_trace_dir_unset(monkeypatch):
    tools.CONTROL = None
    tools.set_trace_dir(None)
    monkeypatch.setattr(tools.server, "get_screen",
                        lambda: {"elements": [], "element_count": 0, "focused_app": "x", "width": 1, "height": 1})
    # 对话档(无 TRACE_DIR)不该报错、也不该写盘
    asyncio.run(tools.get_screen.handler({}))   # 不抛异常即可


def test_sensitive_tool_args_are_redacted_but_selectors_remain_analyzable():
    assert tools._digest_args({"text": "手机号"}, "wait_for")["text"] == "手机号"
    assert "204681" not in tools._digest_args({"digits": "204681"}, "tap_digits")["digits"]
    assert "secret" not in tools.safe_arg_summary(
        "run_ui_steps", {"script": "登录", "vars": {"密码": "secret"}},
    )
