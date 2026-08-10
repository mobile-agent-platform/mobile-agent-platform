import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock  # noqa: E402
from mobile_agent_platform.agent.web.session import ChatSession  # noqa: E402
from mobile_agent_platform.agent.telemetry import PhaseTimer, environment_fingerprint  # noqa: E402


def _jsonl(path):
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def test_phase_timer_records_monotonic_elapsed_without_business_payload(tmp_path):
    path = tmp_path / "phase_timing.jsonl"
    timer = PhaseTimer(
        str(path), {"scope": "interactive_turn", "turn_id": "turn-1"},
        origin_ns=1_000_000, origin_utc="2026-08-05T00:00:00.000Z",
    )

    timer.mark_at("executor_received", 3_500_000, "2026-08-05T00:00:00.003Z")

    record = _jsonl(path)[0]
    assert record["elapsed_ms"] == 2.5
    assert record["turn_id"] == "turn-1"
    assert "prompt" not in record


def test_environment_fingerprint_never_persists_key_or_proxy_value(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "https://user:secret@proxy.internal:8443")
    provider = {
        "ANTHROPIC_API_KEY": "kimi-super-secret",
        "ANTHROPIC_BASE_URL": "https://api.kimi.com/coding/",
    }

    fingerprint = environment_fingerprint(provider)
    serialized = json.dumps(fingerprint)

    assert fingerprint["api_hostname"] == "api.kimi.com"
    assert fingerprint["proxy_present"] is True
    assert len(fingerprint["key_fingerprint"]) == 8
    assert "kimi-super-secret" not in serialized
    assert "proxy.internal" not in serialized


def test_interactive_result_and_phase_timing_are_durable_and_redacted(tmp_path):
    class FakeClient:
        async def query(self, text):
            self.text = text

        async def receive_response(self):
            yield AssistantMessage(
                content=[TextBlock("已读取")], model="k3",
                usage={"input_tokens": 3, "service_tier": "standard"},
            )
            yield ResultMessage(
                subtype="success", duration_ms=1200, duration_api_ms=1100,
                is_error=False, num_turns=1, session_id="s1", total_cost_usd=0.01,
                usage={"input_tokens": 3, "output_tokens": 2,
                       "service_tier": "standard"},
            )

    async def scenario():
        emitted = []
        async def emit(event):
            emitted.append(event)
        session = ChatSession.__new__(ChatSession)
        session.emit = emit
        session.client = FakeClient()
        session.log_path = str(tmp_path / "dialog.log")
        session.trace_dir = str(tmp_path / "trace" / "interactive")
        timer = PhaseTimer(
            str(tmp_path / "trace" / "interactive" / "phase_timing.jsonl"),
            {"scope": "interactive_turn", "turn_id": "turn-1"},
        )

        await session.send("business-secret-prompt", phase_timer=timer)

        phases = _jsonl(tmp_path / "trace" / "interactive" / "phase_timing.jsonl")
        results = _jsonl(tmp_path / "trace" / "interactive" / "results.jsonl")
        assert {record["phase"] for record in phases} >= {
            "sdk_query_started", "first_sdk_message", "first_assistant_content", "result_received",
        }
        assert results[0]["turn_id"] == "turn-1"
        assert results[0]["duration_ms"] == 1200
        assert results[0]["service_tier"] == "standard"
        assert "business-secret-prompt" not in json.dumps(phases + results)
        assert emitted[-1]["type"] == "chat_done"

    asyncio.run(scenario())
