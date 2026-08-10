import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A
from mobile_agent_platform.agent.auth import claude_sdk_env


def test_safe_filename_strips_traversal():
    assert A.safe_filename("../../etc/passwd.xlsx") == "passwd.xlsx"
    assert A.safe_filename("a/b/c.xlsx") == "c.xlsx"
    assert A.safe_filename("ok.xlsx") == "ok.xlsx"


def test_safe_filename_rejects_bad_ext_or_empty():
    assert A.safe_filename("evil.sh") is None
    assert A.safe_filename("") is None
    assert A.safe_filename(".hidden") is None
    assert A.safe_filename("x.xlsx") == "x.xlsx"


def test_evidence_path_confined(tmp_path):
    out = str(tmp_path)
    open(os.path.join(out, "a.png"), "w").close()
    assert A.evidence_path(out, "a.png") == os.path.realpath(os.path.join(out, "a.png"))
    assert A.evidence_path(out, "../a.png") is None
    assert A.evidence_path(out, "/etc/passwd") is None
    assert A.evidence_path(out, "missing.png") is None


def test_per_user_key_override_does_not_mutate_process_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "developer-key")

    env = claude_sdk_env(api_key="colleague-key")

    assert env["ANTHROPIC_API_KEY"] == "colleague-key"
    assert "ANTHROPIC_BASE_URL" not in env
    assert os.environ["ANTHROPIC_API_KEY"] == "developer-key"


def test_kimi_preset_and_custom_base_url_are_in_memory(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)

    default_env = claude_sdk_env(api_key="colleague-key", provider_id="kimi")
    custom_env = claude_sdk_env(
        api_key="colleague-key", base_url="https://gateway.example.com/claude/",
        provider_id="custom",
    )

    assert default_env["ANTHROPIC_BASE_URL"] == "https://api.kimi.com/coding/"
    assert custom_env["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/claude/"
    assert "ANTHROPIC_BASE_URL" not in os.environ


def test_model_override_updates_all_agent_aliases(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "developer-model")

    default_env = claude_sdk_env(api_key="colleague-key", provider_id="kimi")
    custom_env = claude_sdk_env(api_key="colleague-key", model="compatible-model", provider_id="custom")

    assert default_env["ANTHROPIC_MODEL"] == "k3[1m]"
    for key in (
        "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL",
    ):
        assert custom_env[key] == "compatible-model"
    assert os.environ["ANTHROPIC_MODEL"] == "developer-model"


def test_provider_key_endpoint_returns_only_fingerprint(monkeypatch):
    import asyncio

    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", None)
    monkeypatch.setattr(A, "TURN_TASK", None)
    monkeypatch.setattr(A, "PROVIDER_CONFIGURED", False)
    monkeypatch.setattr(A, "PROVIDER_ID", "anthropic")
    monkeypatch.setattr(A, "PROVIDER_KEY_FINGERPRINT", "")
    monkeypatch.setattr(A, "PROVIDER_ENV", None)
    monkeypatch.setattr(A, "PROVIDER_MODEL", "")
    monkeypatch.setattr(A.tools, "RUN_CONTEXT", {})

    result = asyncio.run(A.set_model_provider({
        "provider_id": "custom",
        "api_key": "example-secret-token",
        "base_url": "https://gateway.example.com/coding/",
        "model": "compatible-model",
    }))

    assert result["ok"] is True
    assert result["provider"]["storage"] == "memory"
    assert result["provider"]["fingerprint"] != "example-secret-token"
    assert A.PROVIDER_ENV["ANTHROPIC_API_KEY"] == "example-secret-token"
    assert A.PROVIDER_ENV["ANTHROPIC_BASE_URL"] == "https://gateway.example.com/coding/"
    assert A.PROVIDER_ENV["ANTHROPIC_MODEL"] == "compatible-model"
    assert result["provider"]["model"] == "compatible-model"


def test_provider_key_endpoint_rejects_invalid_base_url(monkeypatch):
    import asyncio

    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", None)
    monkeypatch.setattr(A, "TURN_TASK", None)

    result = asyncio.run(A.set_model_provider({
        "provider_id": "custom", "api_key": "example-secret-token", "base_url": "not-a-url",
    }))

    assert result.status_code == 400


def test_provider_key_endpoint_rejects_invalid_model_name(monkeypatch):
    import asyncio

    monkeypatch.setattr(A, "INTERACTIVE_MANAGER", None)
    monkeypatch.setattr(A, "TURN_TASK", None)

    result = asyncio.run(A.set_model_provider({
        "provider_id": "anthropic", "api_key": "example-secret-token", "model": "model with spaces",
    }))

    assert result.status_code == 400
