"""脱敏性能观测：阶段时间线、Result 汇总与 Run 环境指纹。"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from urllib.parse import urlparse

try:
    from .build_version import APP_VERSION
except ImportError:  # The legacy web entry point imports agent modules as top-level modules.
    from build_version import APP_VERSION


BUILD_VERSION = APP_VERSION
_KEY_FIELDS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_PROXY_FIELDS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")


def utc_ts_ms() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unknown"


def provider_key_fingerprint(provider_env: dict | None) -> str:
    env = provider_env or {}
    value = next((str(env.get(name) or "") for name in _KEY_FIELDS if env.get(name)), "")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8] if value else ""


def environment_fingerprint(provider_env: dict | None = None,
                            key_fingerprint: str = "") -> dict:
    """只返回可安全落盘的运行环境事实；不返回 Key、代理地址或完整 URL。"""
    env = provider_env or {}
    base_url = str(env.get("ANTHROPIC_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL") or "")
    hostname = (urlparse(base_url).hostname or "").lower()
    return {
        "build_version": BUILD_VERSION,
        "python_version": platform.python_version(),
        "claude_agent_sdk_version": _package_version("claude-agent-sdk"),
        "os": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "machine": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "api_hostname": hostname,
        "proxy_present": any(bool(os.environ.get(name)) for name in _PROXY_FIELDS),
        "key_fingerprint": key_fingerprint or provider_key_fingerprint(provider_env),
    }


def append_jsonl(path: str, record: dict) -> None:
    """一次追加一条小记录；调用方只传脱敏字段。写失败不得影响真实执行。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


class PhaseTimer:
    """按同一 monotonic 原点记录阶段；可跨 Windows spawn 传递 perf_counter_ns 原点。"""

    def __init__(self, path: str, identifiers: dict | None = None,
                 origin_ns: int | None = None, origin_utc: str = ""):
        self.path = path
        self.identifiers = dict(identifiers or {})
        self.origin_ns = int(origin_ns or time.perf_counter_ns())
        self.origin_utc = origin_utc or utc_ts_ms()

    def mark(self, phase: str, **fields) -> dict:
        return self.mark_at(phase, time.perf_counter_ns(), utc_ts_ms(), **fields)

    def mark_at(self, phase: str, at_ns: int, at_utc: str = "", **fields) -> dict:
        record = {
            "type": "phase_timing",
            **self.identifiers,
            "phase": str(phase),
            "ts": at_utc or utc_ts_ms(),
            "origin_ts": self.origin_utc,
            "elapsed_ms": round((int(at_ns) - self.origin_ns) / 1_000_000, 3),
            **fields,
        }
        append_jsonl(self.path, record)
        return record
