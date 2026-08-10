import os, sys, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import runner  # noqa: E402
import openpyxl


def _make(path):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append(["登录要求", "确认测试账号 example-user 已登录", "登录成功", None, None])
    ws.append(["环境要求", "启用示例功能开关", "成功", None, None])
    ws.append([1, "做事", "看", None, None])
    wb.save(path)


def test_setup_step_failure_blocks_cases(tmp_path, monkeypatch):
    p = str(tmp_path / "v.xlsx"); _make(p)
    calls = []
    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        calls.append(case.seq)
        return runner.CaseResult(seq=case.seq, verdict="blocked", observed_effect="setup失败")
    monkeypatch.setattr(runner, "run_case", fake_run_case)
    summary = asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out")))
    assert summary["verdicts"]["blocked"] == 1     # 唯一编号用例被 blocked
    assert calls == [0]                            # 首个 setup 步骤(seq=0)失败即停,没跑第二个/编号用例


def test_setup_pass_runs_cases(tmp_path, monkeypatch):
    p = str(tmp_path / "v.xlsx"); _make(p)
    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")
    monkeypatch.setattr(runner, "run_case", fake_run_case)
    summary = asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out")))
    assert summary["verdicts"]["pass"] == 1        # setup 全过,1 条编号用例正常跑(setup步骤不计入)


def test_start_seq_skips_setup(tmp_path, monkeypatch):
    p = str(tmp_path / "v.xlsx"); _make(p)
    calls = []
    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        calls.append(case.seq)
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")
    monkeypatch.setattr(runner, "run_case", fake_run_case)
    asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out"), start_seq=1))
    assert 0 not in calls                          # 续跑不跑 setup 步骤(seq=0)


# ---- 登录上下文提取 + 注入用例/其他 setup prompt（不注入登录步骤本身） ----

def test_read_login_requirement_extracts_account_row(tmp_path):
    p = str(tmp_path / "v.xlsx"); _make(p)
    assert runner.read_login_requirement(p, "v") == "确认测试账号 example-user 已登录"


def test_read_login_requirement_none_when_no_login_row(tmp_path):
    import openpyxl
    p = str(tmp_path / "n.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append(["环境要求", "启用示例功能开关", "成功", None, None])
    ws.append([1, "做事", "看", None, None])
    wb.save(p)
    assert runner.read_login_requirement(p, "v") == ""


def test_account_ctx_injected_into_cases_not_login_step(tmp_path, monkeypatch):
    # 编号用例 + 其他 setup 收到 account_ctx；登录步骤本身不收。
    p = str(tmp_path / "v.xlsx"); _make(p)
    seen = []
    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        seen.append((case.operation, account_ctx))
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")
    monkeypatch.setattr(runner, "run_case", fake_run_case)
    asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out")))
    login_acct = {a for op, a in seen if op.startswith("确认测试账号")}
    environment_acct = {a for op, a in seen if op.startswith("启用示例")}
    case_acct = {a for op, a in seen if op == "做事"}
    assert login_acct == {""}                              # 登录步骤:不注入(它自己建立账号)
    assert all(a.startswith("确认测试账号") for a in environment_acct)
    assert all(a.startswith("确认测试账号") for a in case_acct)


def test_model_threads_to_run_case(tmp_path, monkeypatch):
    # 前端选的 model 一路传到 run_case(套件子agent)
    p = str(tmp_path / "v.xlsx"); _make(p)
    seen = []
    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="", account_ctx="", model="", effort=""):
        seen.append(model)
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")
    monkeypatch.setattr(runner, "run_case", fake_run_case)
    asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out"), model="sonnet"))
    assert set(seen) == {"sonnet"}                 # 每个子agent(setup+编号)都收到 sonnet


def test_prompt_includes_account_ctx_text():
    c = runner.Case(seq=1, row=2, scenario="通用流程", operation="打开示例页面", observe="成功")
    prompt = runner._prompt(c, 3, "", "/tmp", account_ctx="确认测试账号 example-user 已登录")
    assert "当前设备登录账号" in prompt and "example-user" in prompt
    # 无账号时不加该段
    p2 = runner._prompt(c, 3, "", "/tmp", account_ctx="")
    assert "当前设备登录账号" not in p2


def test_operator_instruction_is_applied_at_next_case_boundary(tmp_path, monkeypatch):
    p = str(tmp_path / "instruction.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append([1, "执行第一步", "完成", None, None])
    ws.append([2, "执行第二步", "完成", None, None])
    wb.save(p)

    class Control:
        def __init__(self):
            self.stopped = False
            self.paused = asyncio.Event(); self.paused.set()
            self.instructions = ["后续遇到确认弹窗先停止"]

    notes_seen = []
    emitted = []

    async def fake_run_case(case, total, app, shots, emit=None, control=None, notes="",
                            account_ctx="", model="", effort=""):
        notes_seen.append(notes)
        return runner.CaseResult(seq=case.seq, verdict="pass", observed_effect="ok")

    async def emit(event):
        emitted.append(event)

    monkeypatch.setattr(runner, "run_case", fake_run_case)
    control = Control()
    asyncio.run(runner.run_suite(p, "v", "", str(tmp_path / "out"),
                                 control=control, emit=emit))

    assert all("后续遇到确认弹窗先停止" in notes for notes in notes_seen)
    assert control.instructions == []
    applied = [event for event in emitted if event["type"] == "instruction_applied"]
    assert len(applied) == 1
