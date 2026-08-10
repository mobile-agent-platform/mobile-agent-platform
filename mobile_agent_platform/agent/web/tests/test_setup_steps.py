import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import runner  # noqa: E402
import openpyxl


def _make(path):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "v"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append(["登录要求", "确认使用测试账号 example-user", "登录成功", None, None])
    ws.append(["环境要求", "启用测试环境中的示例功能开关", "开关已启用", None, None])
    ws.append([1, "做事", "看", None, None])
    ws.append(["问题点：网络较慢时等待加载完成", None, None, None, None])
    wb.save(path)


def test_read_setup_steps_in_order(tmp_path):
    p = str(tmp_path / "v.xlsx"); _make(p)
    steps = runner.read_setup_steps(p, "v")
    assert len(steps) == 2
    assert "测试账号" in steps[0][0]
    assert "功能开关" in steps[1][0]
    assert steps[0][1] == "登录成功"        # 观测点带上


def test_read_setup_steps_absent(tmp_path):
    p = str(tmp_path / "plain.xlsx")
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "s"
    ws.append(["序号", "操作", "观测点", "观测效果", "截图"])
    ws.append([1, "做事", "看", None, None])
    wb.save(p)
    assert runner.read_setup_steps(p, "s") == []


def test_read_notes_excludes_requirement_rows(tmp_path):
    p = str(tmp_path / "v.xlsx"); _make(p)
    notes = runner.read_notes(p, "v")
    assert "example-user" not in notes
    assert "功能开关" not in notes
    assert "问题点" in notes                # 非"要求"的说明仍作须知
