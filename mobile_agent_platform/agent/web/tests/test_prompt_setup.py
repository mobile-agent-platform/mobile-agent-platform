import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import runner  # noqa: E402
from mobile_agent_platform.agent.runner import _prompt, Case  # noqa: E402


def test_setup_prompt_omits_prior_cases_claim():
    p = _prompt(Case(seq=0, row=0, scenario="setup", operation="登录", observe="ok"), 5, "", "/tmp")
    assert "前面的用例已执行" not in p
    assert "前置" in p


def test_numbered_case_prompt_keeps_prior_cases_claim():
    p = _prompt(Case(seq=2, row=3, scenario="通用流程", operation="点按钮", observe="ok"), 5, "", "/tmp")
    assert "前面的用例已执行" in p


def test_setup_prompt_injects_sheet_name_as_scenario_signal():
    # run_suite 用 scenario=f"setup·{sheet}" 注入表名,AI 据此判断场景
    p = _prompt(Case(seq=0, row=0, scenario="setup·示例流程-权限检查", operation="启用测试开关", observe="ok"),
                5, "", "/tmp")
    assert "前面的用例已执行" not in p          # 仍是 setup 待遇
    assert "示例流程-权限检查" in p


def test_numbered_case_prompt_honors_atomic_tool_handoff_and_case_boundary():
    p = _prompt(
        Case(seq=3, row=7, scenario="通用流程", operation="执行动作B", observe="进入结果页C"),
        7, "", "/tmp")
    assert "原子工具" in p
    assert "已经有硬证据满足本条“观测点”" in p
    assert "不要重复操作" in p
    assert "观测点”得到硬证据，当前用例立即结束" in p
    assert "禁止继续执行下一条用例" in p
