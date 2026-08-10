import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agent"))

from mobile_agent_platform import server  # noqa: E402
from mobile_agent_platform.agent import tools  # noqa: E402


def _cp(args, stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


def test_launch_app_rejects_package_without_launcher_activity(monkeypatch):
    calls = []

    def fake_adb(*args, **kwargs):
        calls.append(args)
        if args[:3] == ("shell", "pm", "path"):
            return _cp(args, stdout="")
        raise AssertionError(f"unexpected adb call: {args}")

    monkeypatch.setattr(server, "_adb", fake_adb)
    result = server.launch_app(package="com.missing")

    assert result["ok"] is False
    assert result["reason"] == "not_installed"
    assert not any("start" in call for call in calls)


def test_launch_app_verifies_target_reached_foreground(monkeypatch):
    calls = []

    def fake_adb(*args, **kwargs):
        calls.append(args)
        if args[:3] == ("shell", "pm", "path"):
            return _cp(args, stdout="package:/data/app/com.example/base.apk\n")
        if args[:4] == ("shell", "cmd", "package", "resolve-activity"):
            return _cp(args, stdout="com.example/.MainActivity\n")
        if args[:3] == ("shell", "am", "start"):
            return _cp(args, stdout="Status: ok\n")
        raise AssertionError(f"unexpected adb call: {args}")

    monkeypatch.setattr(server, "_adb", fake_adb)
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.example/.MainActivity")

    result = server.launch_app(package="com.example", timeout_s=0)

    assert result["ok"] is True
    assert result["package"] == "com.example"
    assert result["focused_app"] == "com.example/.MainActivity"
    assert ("shell", "am", "start", "-W", "-n", "com.example/.MainActivity") in calls


def test_launch_app_reports_failure_when_foreground_does_not_change(monkeypatch):
    def fake_adb(*args, **kwargs):
        if args[:3] == ("shell", "pm", "path"):
            return _cp(args, stdout="package:/data/app/com.example/base.apk\n")
        if args[:4] == ("shell", "cmd", "package", "resolve-activity"):
            return _cp(args, stdout="com.example/.MainActivity\n")
        if args[:3] == ("shell", "am", "start"):
            return _cp(args, stdout="Status: ok\n")
        raise AssertionError(f"unexpected adb call: {args}")

    monkeypatch.setattr(server, "_adb", fake_adb)
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.android.launcher/.Launcher")

    result = server.launch_app(package="com.example", timeout_s=0)

    assert result["ok"] is False
    assert result["reason"] == "foreground_mismatch"


def test_launch_app_by_visible_name_uses_exact_a11y_not_visual_coordinates(monkeypatch):
    taps = []
    focuses = iter([
        "com.android.launcher/.Launcher",
        "com.example/.MainActivity",
    ])
    monkeypatch.setattr(server, "press_key", lambda key: {"ok": True, "key": key})
    monkeypatch.setattr(
        server,
        "tap_element",
        lambda **kwargs: taps.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(server, "get_focused_app", lambda: next(focuses))

    result = server.launch_app(app_name="Example App", timeout_s=0)

    assert result["ok"] is True
    assert result["package"] == "com.example"
    assert taps == [{"text": "Example App", "contains": False}]


def test_launch_app_tool_schema_accepts_package_or_visible_app_name():
    assert set(tools.launch_app.input_schema) == {"package", "app_name", "timeout_s"}


def test_launch_app_prefers_unambiguous_package_when_model_sends_both(monkeypatch):
    calls = []

    def fake_adb(*args, **kwargs):
        calls.append(args)
        if args[:3] == ("shell", "pm", "path"):
            return _cp(args, stdout="package:/data/app/com.example/base.apk\n")
        if args[:4] == ("shell", "cmd", "package", "resolve-activity"):
            return _cp(args, stdout="com.example/.MainActivity\n")
        if args[:3] == ("shell", "am", "start"):
            return _cp(args, stdout="Status: ok\n")
        raise AssertionError(f"unexpected adb call: {args}")

    monkeypatch.setattr(server, "_adb", fake_adb)
    monkeypatch.setattr(server, "get_focused_app", lambda: "com.example/.MainActivity")
    monkeypatch.setattr(server, "press_key", lambda key: (_ for _ in ()).throw(
        AssertionError("不应退到桌面走 app_name 分支")))

    result = server.launch_app(package="com.example", app_name="Example App", timeout_s=0)

    assert result["ok"] is True and result["package"] == "com.example"


def test_mobile_skill_never_guesses_package_or_visually_taps_app_icons():
    skill_path = os.path.join(ROOT, "skills", "mobile-testing", "SKILL.md")
    skill = open(skill_path, encoding="utf-8").read()

    assert "只知道桌面显示名" in skill
    assert "禁止把显示名猜成包名" in skill
    assert "禁止用截图坐标盲点应用图标" in skill
