import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage, UserMessage, TextBlock, ThinkingBlock,
    ToolUseBlock, ToolResultBlock, ResultMessage,
)
from mobile_agent_platform.agent import runner  # noqa: E402


def test_suite_runner_emits_text_thinking_and_redacted_tool_lifecycle(tmp_path, monkeypatch):
    async def fake_query(prompt, options):
        yield AssistantMessage(
            content=[
                ThinkingBlock("正在定位登录按钮", "sig"),
                TextBlock("准备点击登录"),
                ToolUseBlock("tool-1", "mcp__device__input_text", {"text": "secret-value"}),
            ],
            model="k3", usage={"input_tokens": 1},
        )
        yield UserMessage(content=[
            ToolResultBlock("tool-1", content="secret-result", is_error=False),
        ])
        yield ResultMessage(
            subtype="success", duration_ms=100, duration_api_ms=80,
            is_error=False, num_turns=1, session_id="s1", total_cost_usd=0.0,
            usage={"input_tokens": 1, "output_tokens": 1},
        )

    monkeypatch.setattr(runner, "query", fake_query)
    monkeypatch.setattr(runner.tools, "device_server", lambda: (object(), []))
    monkeypatch.setattr(runner.tools, "reset_result", lambda: None)
    monkeypatch.setattr(runner.tools, "LAST_RESULT", {
        "verdict": "pass", "observed_effect": "ok", "evidence_paths": [],
    })
    emitted = []

    async def emit(event):
        emitted.append(event)

    case = runner.Case(1, 2, "s", "登录", "成功")
    result = asyncio.run(runner.run_case(
        case, 1, "", str(tmp_path / "shots"), emit=emit,
    ))

    assert result.verdict == "pass"
    assert [event["type"] for event in emitted] == [
        "thinking", "agent_text", "tool_event", "tool_event",
    ]
    running, completed = emitted[2:]
    assert running == {
        "type": "tool_event", "id": "tool-1", "seq": 1,
        "name": "input_text", "status": "running", "args": "text=[REDACTED:12]",
    }
    assert completed["status"] == "ok"
    serialized = json.dumps(emitted, ensure_ascii=False)
    assert "secret-value" not in serialized
    assert "secret-result" not in serialized
    runner.tools.set_trace_dir(None)
