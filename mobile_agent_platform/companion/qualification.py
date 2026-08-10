"""单台真机资格检查；默认只读，active=True 时增加 uiautomator2 探活。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid

from mobile_agent_platform.agent.web.devices import DeviceSupervisor


def _adb(serial: str, *args: str, binary: bool = False, timeout: int = 15):
    text_options = {} if binary else {
        "text": True, "encoding": "utf-8", "errors": "replace",
    }
    return subprocess.run(
        ["adb", "-s", serial, *args], capture_output=True,
        timeout=timeout, **text_options,
    )


def _atomic_json(path: str, payload: dict):
    tmp = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def qualify(output_dir: str, active: bool = False) -> tuple[dict, str]:
    supervisor = DeviceSupervisor()
    snapshot = supervisor.refresh()
    serial = snapshot.get("selected_serial") if snapshot.get("status") == "ready" else ""
    serial_hash = hashlib.sha256((serial or "no-device").encode("utf-8")).hexdigest()
    safe_snapshot = {
        **snapshot,
        "selected_serial": None,
        "serial_hash": serial_hash,
        "devices": [{**device, "serial": "[REDACTED]"} for device in snapshot.get("devices", [])],
    }
    report = {
        "schema_version": 1,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "active" if active else "read_only",
        "device": safe_snapshot,
        "checks": {},
        "qualification": "blocked",
    }
    if serial:
        shell = _adb(serial, "shell", "echo", "mobile-agent-platform-ready")
        density = _adb(serial, "shell", "wm", "density")
        screenshot = _adb(serial, "exec-out", "screencap", "-p", binary=True)
        report["checks"].update({
            "shell": {"ok": shell.returncode == 0 and "mobile-agent-platform-ready" in (shell.stdout or "")},
            "density": {"ok": density.returncode == 0, "output": (density.stdout or "").strip()[:200]},
            "screenshot": {
                "ok": screenshot.returncode == 0 and bool(screenshot.stdout),
                "bytes": len(screenshot.stdout or b""),
                "secure_or_empty": screenshot.returncode == 0 and not bool(screenshot.stdout),
            },
        })
        if active:
            try:
                import uiautomator2 as u2
                xml = u2.connect(serial).dump_hierarchy(compressed=False)
                report["checks"]["uiautomator2"] = {"ok": bool(xml), "xml_chars": len(xml or "")}
            except Exception as exc:
                report["checks"]["uiautomator2"] = {
                    "ok": False, "error_type": type(exc).__name__, "error": str(exc)[:500],
                }
        required = [
            report["checks"]["shell"]["ok"],
            report["checks"]["density"]["ok"],
            report["checks"]["screenshot"]["ok"],
        ]
        if active:
            required.append(report["checks"].get("uiautomator2", {}).get("ok", False))
        report["qualification"] = "qualified" if all(required) else "limited"

    os.makedirs(output_dir, exist_ok=True)
    filename = f"qualification-{time.strftime('%Y%m%d-%H%M%S')}-{serial_hash[:12]}.json"
    path = os.path.join(output_dir, filename)
    _atomic_json(path, report)
    return report, path
