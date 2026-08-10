"""M1 薄竖片：跑一条用例端到端，证明 SDK+mobile-agent-platform+纪律 栈通，并打出真实 token/cost。"""

import anyio
import os

from mobile_agent_platform.agent import tools
from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, TextBlock, ResultMessage

SKILL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "mobile-testing", "SKILL.md")
DISCIPLINE = open(SKILL, encoding="utf-8").read()

# M1 的一条最小用例（不依赖长流程，证明：取状态→截图取证→report_result→拿token）
CASE = """这是一条测试用例，请执行并用 report_result 收尾。
操作：用 get_focused_app 和 get_screen 看当前前台 app 和页面，再用 screenshot 存一张到 /tmp/m1_evidence.png 作证据。
观测点：当前前台是哪个 app / 哪个页面？
判定：把"当前在什么 app/页面"写进 observed_effect；evidence_paths 填 /tmp/m1_evidence.png；这条只是观测、不涉及通过与否，verdict 填 pass。
完成后必须调用 report_result。"""


async def main():
    srv, allowed = tools.device_server()
    tools.reset_result()
    options = ClaudeAgentOptions(
        system_prompt=DISCIPLINE,
        mcp_servers={"device": srv},
        allowed_tools=allowed,
        permission_mode="bypassPermissions",
        max_turns=20,
    )
    result_msg = None
    async for msg in query(prompt=CASE, options=options):
        if isinstance(msg, AssistantMessage):
            for b in msg.content:
                if isinstance(b, TextBlock) and b.text.strip():
                    print("🤖", b.text.strip()[:300])
        elif isinstance(msg, ResultMessage):
            result_msg = msg

    print("\n===== M1 结果 =====")
    print("report_result 判定:", tools.LAST_RESULT)
    if result_msg:
        print("num_turns:", result_msg.num_turns, "| duration_ms:", result_msg.duration_ms)
        print("total_cost_usd:", result_msg.total_cost_usd)
        print("usage:", result_msg.usage)


if __name__ == "__main__":
    anyio.run(main)
