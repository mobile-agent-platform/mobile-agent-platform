import os, sys, asyncio, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import runner  # noqa: E402
import openpyxl


def _make(path):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append([1, "做事1", "看", None, None])
    ws.append([2, "做事2", "看", None, None])
    ws.append([3, "做事3", "看", None, None])
    wb.save(path)


def test_midrun_crash_persists_prior_and_records_crash(tmp_path, monkeypatch):
    p = str(tmp_path / "v.xlsx"); _make(p)
    out = str(tmp_path / "out")
    calls = []

    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        calls.append(case.seq)
        if case.seq == 2:
            # 崩溃前:第1条应已增量落盘(证明"每条落盘",不是只在最后落)
            assert os.path.exists(os.path.join(out, "summary.json")), "case1 未在 case2 前落盘"
            raise RuntimeError("JSON message exceeded maximum buffer size of 1048576 bytes")
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")

    monkeypatch.setattr(runner, "run_case", fake_run_case)
    summary = asyncio.run(runner.run_suite(p, "v", "", out, stop_on_fail=True))

    assert calls == [1, 2]                              # 崩溃后停后续:seq3 没跑
    assert summary["verdicts"]["pass"] == 1             # 第1条 pass 保住了
    assert summary["verdicts"]["needs_review"] == 1     # 崩溃的第2条如实记 needs_review(非测试失败)

    # 落盘可信:disk 上的 summary 与返回一致,回填 xlsx 也在
    disk = json.load(open(os.path.join(out, "summary.json")))
    assert disk["verdicts"]["pass"] == 1 and disk["verdicts"]["needs_review"] == 1
    assert os.path.exists(os.path.join(out, "v.xlsx"))
