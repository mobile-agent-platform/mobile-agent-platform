"""停顿看门狗：治 fallback_model 覆盖不到的失效模式——API 静默挂起（无错误码、无信号）。
只观测不干预：落 stall/stall_end 事件 + 前端心跳，绝不中断/重跑（重跑会重做已做过的设备操作）。"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import runner  # noqa: E402


def _read(trace_dir, kind):
    p = os.path.join(trace_dir, "turns.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    for line in open(p, encoding="utf-8"):
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("type") == kind:
            out.append(r)
    return out


def test_reports_stall_after_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "STALL_WARN_S", 0.05)
    monkeypatch.setattr(runner, "_STALL_TICK_S", 0.01)
    evs = []

    async def emit(e):
        evs.append(e)

    async def main():
        hb = {"ts": time.time(), "stalled": False}
        t = asyncio.create_task(runner._stall_watchdog(hb, 6, str(tmp_path), emit))
        await asyncio.sleep(0.25)
        t.cancel()
        return hb

    hb = asyncio.run(main())
    stalls = _read(str(tmp_path), "stall")
    assert stalls and stalls[0]["seq"] == 6 and stalls[0]["silent_s"] > 0
    assert hb["stalled"] is True
    assert evs and evs[0]["type"] == "tool_event" and evs[0]["id"] == "stall-6"
    assert evs[0]["status"] == "running" and "静默" in evs[0]["detail"]


def test_no_report_when_active(tmp_path, monkeypatch):
    """阈值内不该报——别把正常的慢轮次当停顿刷屏。"""
    monkeypatch.setattr(runner, "STALL_WARN_S", 10.0)
    monkeypatch.setattr(runner, "_STALL_TICK_S", 0.01)
    evs = []

    async def emit(e):
        evs.append(e)

    async def main():
        hb = {"ts": time.time(), "stalled": False}
        t = asyncio.create_task(runner._stall_watchdog(hb, 3, str(tmp_path), emit))
        await asyncio.sleep(0.1)
        t.cancel()

    asyncio.run(main())
    assert _read(str(tmp_path), "stall") == [] and evs == []


def test_clear_emits_recovery_and_resets(tmp_path):
    """恢复时落 stall_end + 把前端那行心跳收成 ok，并复位状态。"""
    evs = []

    async def emit(e):
        evs.append(e)

    hb = {"ts": time.time() - 5, "stalled": True}
    asyncio.run(runner._stall_clear(hb, 6, str(tmp_path), emit))
    ends = _read(str(tmp_path), "stall_end")
    assert ends and ends[0]["seq"] == 6 and ends[0]["silent_s"] >= 5
    assert hb["stalled"] is False
    assert evs[0]["status"] == "ok" and evs[0]["id"] == "stall-6"


def test_clear_is_silent_when_never_stalled(tmp_path):
    """没报过停顿时，恢复不该发任何事件（否则每条消息都刷一行）。"""
    evs = []

    async def emit(e):
        evs.append(e)

    hb = {"ts": time.time(), "stalled": False}
    asyncio.run(runner._stall_clear(hb, 1, str(tmp_path), emit))
    assert evs == [] and _read(str(tmp_path), "stall_end") == []


def test_watchdog_never_aborts_the_case():
    """红线：看门狗只观测。它不该有任何中断/重试能力——自动重跑会重做已做过的设备操作。"""
    import inspect
    src = inspect.getsource(runner._stall_watchdog) + inspect.getsource(runner._stall_clear)
    # 只禁"能改变执行流"的构造；纯日志里出现 run_case 字样不算（那是打印前缀）
    for banned in ("control.stopped", "raise ", "query(", "run_case(", ".stop(", "sys.exit"):
        assert banned not in src, f"看门狗里不该出现 {banned!r}（只观测不干预）"
