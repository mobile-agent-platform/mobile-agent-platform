"""In-memory configuration for Claude-compatible model providers."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PACKAGE_ROOT.parent / ".env"
load_dotenv(ENV_FILE, override=False)

_CLAUDE_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_EFFORT_LEVEL",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "AWS_REGION",
    "AWS_PROFILE",
    "CLOUD_ML_REGION",
    "ANTHROPIC_VERTEX_PROJECT_ID",
)

_MODEL_ENV_KEYS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)

PROVIDER_PRESETS = {
    "anthropic": {"base_url": "", "model": ""},
    "kimi": {"base_url": "https://api.kimi.com/coding/", "model": "k3[1m]"},
    "custom": {"base_url": "", "model": ""},
}
DEFAULT_PROVIDER = "anthropic"


@dataclass(frozen=True)
class ModelProviderConfig:
    provider_id: str = DEFAULT_PROVIDER
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    effort: str = "high"


def claude_sdk_env(
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    provider_id: str = DEFAULT_PROVIDER,
) -> dict[str, str]:
    """Build one process-local SDK environment without persisting credentials."""
    if provider_id not in PROVIDER_PRESETS:
        raise ValueError(f"Unsupported provider: {provider_id}")
    preset = PROVIDER_PRESETS[provider_id]
    env = {key: os.environ[key] for key in _CLAUDE_ENV_KEYS if os.environ.get(key)}

    if api_key is not None:
        env["ANTHROPIC_API_KEY"] = api_key
        env.pop("ANTHROPIC_AUTH_TOKEN", None)

    selected_url = str(base_url or "").strip() or preset["base_url"]
    if selected_url:
        env["ANTHROPIC_BASE_URL"] = selected_url
    elif provider_id == "anthropic":
        env.pop("ANTHROPIC_BASE_URL", None)

    selected_model = str(model or "").strip() or preset["model"]
    if selected_model:
        for key in _MODEL_ENV_KEYS:
            env[key] = selected_model
    return env
