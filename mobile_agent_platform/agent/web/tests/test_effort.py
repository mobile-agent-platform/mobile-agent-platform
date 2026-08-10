"""推理深度(effort)选择器：白名单 + 透传链 + 默认值等价性。

钉死三件事：
① app.py 只放行通用 low/medium/high/max，非法值回退 high 且推 warn（不静默吞前端 bug）
② effort 一路从 RUN_CONTEXT 传到 run_case（run_suite 有两处 run_case 调用，都得带上）
③ 空 effort 时 run_case 使用通用默认 high
"""
import asyncio
import os
import sys

_WEB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))          # mobile-agent-platform/agent/web
_AGENT = os.path.dirname(_WEB)                                              # mobile-agent-platform/agent
for _p in (_AGENT, _WEB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app as webapp  # noqa: E402
from mobile_agent_platform.agent import runner         # noqa: E402
from mobile_agent_platform.agent import tools          # noqa: E402


# ---- ① 白名单：合法放行、非法回退 high 并 warn、空值静默 ----
def _drain(bus):
    """把 BUS 队列里已有事件取空，返回列表（不阻塞）。"""
    out = []
    while not bus.q.empty():
        out.append(bus.q.get_nowait())
    return out


def test_pick_effort_accepts_whitelist():
    for v in ("low", "medium", "high", "max"):
        assert asyncio.run(webapp._pick_effort(v)) == v
    # 大小写/空格宽容（前端不会送，但直接 POST 会）
    assert asyncio.run(webapp._pick_effort("  HIGH ")) == "high"


def test_pick_effort_rejects_unknown_levels():
    """Unknown provider-specific levels fall back to the portable default."""
    for v in ("xhigh", "ultra"):
        assert asyncio.run(webapp._pick_effort(v)) == "high"


def test_pick_effort_garbage_falls_back_and_warns():
    _drain(webapp.BUS)
    assert asyncio.run(webapp._pick_effort("mediun")) == "high"   # 拼错
    evs = _drain(webapp.BUS)
    assert len(evs) == 1
    assert evs[0]["type"] == "warn"          # 是 warn 不是 error——error 会让前端 unlock 撞 409
    assert "mediun" in evs[0]["msg"]


def test_pick_effort_empty_is_silent():
    """空串/缺字段=旧客户端或非前端直接 POST，静默回退，不刷警告（否则 warn 成噪音）。"""
    _drain(webapp.BUS)
    for v in ("", None, "   "):
        assert asyncio.run(webapp._pick_effort(v)) == "high"
    assert _drain(webapp.BUS) == []


# ---- ② 透传链：RUN_CONTEXT → run_test_suite → run_suite ----
def test_effort_threads_from_run_context_to_run_suite(monkeypatch, tmp_path):
    called = {}

    async def fake_run_suite(xlsx, sheet, app, out_dir, stop_on_fail=True, max_cases=0,
                             emit=None, control=None, notes="", start_seq=0, model="", effort=""):
        called["effort"] = effort
        return {"verdicts": {"pass": 1}, "out_xlsx": os.path.join(out_dir, "r.xlsx")}

    monkeypatch.setattr(runner, "run_suite", fake_run_suite)
    tools.RUN_CONTEXT = {"uploads_dir": str(tmp_path), "out_base": str(tmp_path / "runs"),
                         "emit": None, "control": None, "effort": "high"}
    open(tmp_path / "c.xlsx", "w").close()

    asyncio.run(tools.run_test_suite.handler({"filename": "c.xlsx", "sheet": "S1"}))
    assert called["effort"] == "high"


def test_effort_threads_to_run_case(tmp_path, monkeypatch):
    """run_suite → run_case。跟 model 同款，锁死别漏传。"""
    import openpyxl
    seen = []

    async def fake_run_case(case, total, app, shots, emit=None, control=None,
                            notes="", account_ctx="", model="", effort=""):
        seen.append(effort)
        return runner.CaseResult(seq=case.seq, verdict="pass")

    monkeypatch.setattr(runner, "run_case", fake_run_case)
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果"])
    ws.append([1, "op1", "ob1", ""])
    ws.append([2, "op2", "ob2", ""])
    p = str(tmp_path / "e.xlsx"); wb.save(p)

    asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out"), effort="low"))
    assert seen == ["low", "low"]      # 每条用例都带上，不是只有第一条


# ---- ③ 通用默认值：空 effort → high ----
def test_run_case_defaults_to_high(monkeypatch, tmp_path):
    """不传 effort 时子 Agent 使用通用默认 high。"""
    captured = {}

    class _StopHere(Exception):
        pass

    def fake_options(**kw):
        captured.update(kw)
        raise _StopHere   # 构造完 options 就打断，不真去起 SDK 子进程

    monkeypatch.setattr(runner, "ClaudeAgentOptions", fake_options)
    monkeypatch.setattr(runner.tools, "device_server", lambda: (object(), []))
    monkeypatch.setattr(runner.tools, "reset_result", lambda: None)
    monkeypatch.setattr(runner.tools, "set_trace_dir", lambda d: None)

    case = runner.Case(1, 2, "s", "op", "ob")
    for passed, expect in (("", "high"), ("max", "max")):
        captured.clear()
        try:
            asyncio.run(runner.run_case(case, 1, "", str(tmp_path / "shots"), effort=passed))
        except _StopHere:
            pass
        assert captured["effort"] == expect


# ---- ④ 留证：effort 落进 turns.jsonl 的 case_start，供离线按档位分组 A/B ----
def test_case_start_logs_effort(monkeypatch, tmp_path):
    """记的是 options 里的实际值：入参为空时落通用 'high'，不落空串。"""
    import json
    from types import SimpleNamespace

    async def fake_query(prompt, options):   # 不起 SDK 子进程，直接空流
        return
        yield   # noqa: 让它是 async generator

    monkeypatch.setattr(runner, "ClaudeAgentOptions", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(runner, "query", fake_query)
    monkeypatch.setattr(runner.tools, "device_server", lambda: (object(), []))
    monkeypatch.setattr(runner.tools, "LAST_RESULT", None)

    case = runner.Case(3, 4, "s", "op", "ob")
    shots = str(tmp_path / "shots")
    for passed, expect in (("", "high"), ("low", "low")):
        asyncio.run(runner.run_case(case, 1, "", shots, effort=passed))
        lines = open(os.path.join(tmp_path, "trace", "case3", "turns.jsonl"), encoding="utf-8").read().splitlines()
        starts = [json.loads(x) for x in lines if json.loads(x).get("type") == "case_start"]
        assert starts[-1]["effort"] == expect
    runner.tools.set_trace_dir(None)   # 别把全局 TRACE_DIR 泄漏给其它测试
