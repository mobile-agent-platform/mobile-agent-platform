"""Companion, Windows, ADB, and provider network diagnostics without API keys."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

from mobile_agent_platform.agent.telemetry import environment_fingerprint


def _run(command: list[str], timeout: int = 8) -> dict:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        return {
            "ok": result.returncode == 0,
            "returncode": result.returncode,
            "stdout": (result.stdout or "").strip()[:2000],
            "stderr": (result.stderr or "").strip()[:1000],
        }
    except FileNotFoundError:
        return {"ok": False, "error": "not_found"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}


def _tls_probe(host: str, port: int = 443, timeout: int = 8) -> dict:
    timings = {}
    raw = None
    try:
        started = time.perf_counter()
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        timings["dns_ms"] = round((time.perf_counter() - started) * 1000, 3)
        if not addresses:
            raise OSError("DNS 未返回地址")
        family, socktype, proto, _, sockaddr = addresses[0]
        raw = socket.socket(family, socktype, proto)
        raw.settimeout(timeout)
        started = time.perf_counter()
        raw.connect(sockaddr)
        timings["tcp_connect_ms"] = round((time.perf_counter() - started) * 1000, 3)
        context = ssl.create_default_context()
        started = time.perf_counter()
        with context.wrap_socket(raw, server_hostname=host) as secured:
            raw = None  # secured context owns and closes it
            timings["tls_handshake_ms"] = round((time.perf_counter() - started) * 1000, 3)
            cert = secured.getpeercert()
            return {
                "ok": True,
                "probe_mode": "direct_tls_no_api_key",
                "host": host,
                "dns_addresses": sorted({item[4][0] for item in addresses}),
                "timings_ms": timings,
                "tls_version": secured.version(),
                "cipher": (secured.cipher() or [""])[0],
                "issuer": cert.get("issuer", []),
            }
    except Exception as exc:
        return {
            "ok": False, "probe_mode": "direct_tls_no_api_key", "host": host,
            "timings_ms": timings,
            "error_type": type(exc).__name__, "error": str(exc)[:500],
        }
    finally:
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass


def _bundled_cli() -> str:
    spec = importlib.util.find_spec("claude_agent_sdk")
    if not spec or not spec.origin:
        return ""
    root = Path(spec.origin).resolve().parent
    name = "claude.exe" if platform.system() == "Windows" else "claude"
    candidate = root / "_bundled" / name
    return str(candidate) if candidate.is_file() else ""


def _is_windows_10(system: str, version: str) -> bool:
    if system != "Windows":
        return False
    try:
        build = int(version.split(".")[2])
        return build < 22000
    except (ValueError, IndexError):
        return platform.release() == "10"


def _is_supported_windows(system: str, version: str) -> bool:
    """Windows 10/11 兼容线：Windows 10 初始 build 10240，Windows 11 为 22000+。"""
    if system != "Windows":
        return False
    try:
        return int(version.split(".")[2]) >= 10240
    except (ValueError, IndexError):
        return platform.release() in {"10", "11"}


def collect(include_network: bool = True) -> dict:
    adb = shutil.which("adb") or ""
    claude = _bundled_cli() or shutil.which("claude") or ""
    environment = environment_fingerprint()
    report = {
        "schema_version": 1,
        "system": {
            "name": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "windows_10": _is_windows_10(platform.system(), platform.version()),
            "supported_windows": _is_supported_windows(platform.system(), platform.version()),
        },
        "runtime": {
            "frozen": bool(getattr(sys, "frozen", False)),
            "build_version": environment["build_version"],
            "python_version": environment["python_version"],
            "claude_agent_sdk_version": environment["claude_agent_sdk_version"],
            "data_dir": os.environ.get("MOBILE_AGENT_PLATFORM_DATA_DIR", ""),
            "adb_path": adb,
            "claude_cli_path": claude,
            "claude_cli_version": _run([claude, "--version"]) if claude else {
                "ok": False, "error": "not_found",
            },
            "api_hostname": environment["api_hostname"] or "api.anthropic.com",
            "proxy_present": environment["proxy_present"],
        },
        "adb": {
            "version": _run([adb, "version"]) if adb else {"ok": False, "error": "not_found"},
            "devices": _run([adb, "devices", "-l"]) if adb else {"ok": False, "error": "not_found"},
        },
    }
    report["network"] = _tls_probe(report["runtime"]["api_hostname"]) if include_network else {"skipped": True}
    report["ready"] = bool(
        report["system"]["supported_windows"]
        and report["adb"]["version"].get("ok")
        and claude
        and (report["network"].get("ok") or not include_network)
    )
    return report


def write_report(path: str | Path, *, include_network: bool = True) -> tuple[dict, Path]:
    """Collect diagnostics and atomically save a UTF-8 JSON report."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    report = collect(include_network=include_network)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(destination)
    return report, destination
