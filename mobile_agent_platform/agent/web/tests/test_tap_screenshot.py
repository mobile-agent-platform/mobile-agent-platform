import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from mobile_agent_platform.agent import tools  # noqa: E402


def _out(result):
    return json.loads(result["content"][0]["text"])


def test_tap_screenshot_converts_preview_to_device_coordinates(monkeypatch):
    taps = []
    tools.CONTROL = None
    tools.LAST_SCREENSHOT_META = {
        "image_wh": [720, 1560], "device_wh": [1080, 2340],
        "scale": 1.5, "path": "/tmp/s.png",
    }
    monkeypatch.setattr(tools.server, "tap", lambda x, y: taps.append((x, y)) or {"ok": True})
    monkeypatch.setattr(tools, "_trace_action", _fake_trace(taps))

    result = _out(asyncio.run(tools.tap_screenshot.handler({"x": 200, "y": 1000})))

    assert result["image_xy"] == [200, 1000]
    assert result["device_xy"] == [300, 1500]
    assert taps == [(300, 1500)]


def _fake_trace(taps):
    async def run(action, fn, xy=None, meta=None):
        result = fn()
        return {"action": action, "ok": True, "xy": list(xy), "meta": meta, "inner": result}
    return run


def test_tap_screenshot_rejects_system_navigation_bar(monkeypatch):
    taps = []
    tools.CONTROL = None
    tools.LAST_SCREENSHOT_META = {
        "image_wh": [945, 2048], "device_wh": [1080, 2340],
        "scale": 2340 / 2048, "path": "/tmp/s.png",
    }
    monkeypatch.setattr(tools.server, "tap", lambda x, y: taps.append((x, y)))

    result = _out(asyncio.run(tools.tap_screenshot.handler({"x": 896, "y": 2000})))

    assert result["ok"] is False
    assert "系统导航栏" in result["error"]
    assert taps == []


def test_tap_screenshot_requires_screenshot():
    tools.CONTROL = None
    tools.LAST_SCREENSHOT_META = None
    result = _out(asyncio.run(tools.tap_screenshot.handler({"x": 1, "y": 2})))
    assert result["ok"] is False and "先调用 screenshot" in result["error"]


def test_tap_digits_and_tap_screenshot_are_registered():
    names = {getattr(t, "name", "") for t in tools._ALL}
    assert {"tap_digits", "tap_screenshot"} <= names
