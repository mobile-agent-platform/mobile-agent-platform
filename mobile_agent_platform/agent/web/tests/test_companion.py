import os
from pathlib import Path
import subprocess
import sys
import json

PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, PACKAGE_ROOT)

from mobile_agent_platform.companion import diagnostics, main, qualification  # noqa: E402
from mobile_agent_platform.companion.instance_lock import InstanceLock  # noqa: E402


def test_pyinstaller_spec_resolves_package_root_from_spec_directory():
    spec = Path(PACKAGE_ROOT) / "companion" / "companion.spec"
    source = spec.read_text(encoding="utf-8")

    assert "ROOT = Path(SPECPATH).resolve().parent\n" in source
    assert "ROOT = Path(SPECPATH).resolve().parent.parent" not in source
    assert (spec.parent.parent / "companion" / "main.py").is_file()


def test_windows_bundle_includes_websocket_runtime():
    root = Path(PACKAGE_ROOT)
    requirements = (root / "companion" / "requirements-windows.txt").read_text(encoding="utf-8")
    spec = (root / "companion" / "companion.spec").read_text(encoding="utf-8")

    assert "websockets==" in requirements
    assert '"uvicorn.protocols.websockets.websockets_impl"' in spec
    assert '("claude_agent_sdk", "uiautomator2", "websockets")' in spec


def test_windows_bundle_excludes_private_plugin_configs():
    spec = (Path(PACKAGE_ROOT) / "companion" / "companion.spec").read_text(encoding="utf-8")

    assert '"agent/probe"' not in spec
    assert '"agent/gates"' not in spec
    assert '"gates.web_settings"' not in spec
    assert '"mobile_agent_platform.plugins.example"' in spec


def test_windows_10_detection_uses_build_number():
    assert diagnostics._is_windows_10("Windows", "10.0.19045") is True
    assert diagnostics._is_windows_10("Windows", "10.0.22631") is False
    assert diagnostics._is_windows_10("Darwin", "23.0.0") is False


def test_supported_windows_accepts_windows_10_and_11():
    assert diagnostics._is_supported_windows("Windows", "10.0.19045") is True
    assert diagnostics._is_supported_windows("Windows", "10.0.26100") is True
    assert diagnostics._is_supported_windows("Darwin", "23.0.0") is False


def test_configure_runtime_uses_user_writable_data_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("MOBILE_AGENT_PLATFORM_DATA_DIR", raising=False)
    monkeypatch.delenv("PYDANTIC_DISABLE_PLUGINS", raising=False)

    main.configure_runtime(tmp_path / "data")

    assert os.environ["MOBILE_AGENT_PLATFORM_DATA_DIR"] == str(tmp_path / "data")
    assert os.environ["PYDANTIC_DISABLE_PLUGINS"] == "__all__"
    assert (tmp_path / "data").is_dir()


def test_diagnostics_never_needs_api_key(monkeypatch):
    monkeypatch.setattr(diagnostics.platform, "system", lambda: "Windows")
    monkeypatch.setattr(diagnostics.platform, "release", lambda: "10")
    monkeypatch.setattr(diagnostics.platform, "version", lambda: "10.0.19045")
    monkeypatch.setattr(diagnostics.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(diagnostics.shutil, "which", lambda name: f"C:/tools/{name}.exe")
    monkeypatch.setattr(diagnostics, "_bundled_cli", lambda: "C:/app/claude.exe")
    monkeypatch.setattr(diagnostics, "_run", lambda command, timeout=8: {"ok": True})
    monkeypatch.setattr(diagnostics, "_tls_probe", lambda host: {"ok": True, "host": host})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-appear")

    report = diagnostics.collect()

    assert report["ready"] is True
    assert report["system"]["supported_windows"] is True
    assert "must-not-appear" not in str(report)


def test_diagnostics_report_is_written_as_utf8_json(monkeypatch, tmp_path):
    expected = {"ready": True, "message": "诊断完成"}
    monkeypatch.setattr(diagnostics, "collect", lambda include_network=True: expected)

    report, path = diagnostics.write_report(tmp_path / "mobile-agent-platform-diagnose.json")

    assert report == expected
    assert path == tmp_path / "mobile-agent-platform-diagnose.json"
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    assert not (tmp_path / "mobile-agent-platform-diagnose.json.tmp").exists()


def test_companion_refresh_writes_diagnostics_to_data_dir(monkeypatch, tmp_path):
    captured = {}

    def fake_write(path):
        captured["path"] = path
        return {}, path

    monkeypatch.setattr(diagnostics, "write_report", fake_write)

    main._refresh_diagnostics(tmp_path)

    assert captured["path"] == tmp_path / "mobile-agent-platform-diagnose.json"


def test_diagnostics_subprocess_uses_utf8_with_replacement(monkeypatch):
    captured = {}

    def fake_run(command, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    monkeypatch.setattr(diagnostics.subprocess, "run", fake_run)

    diagnostics._run(["adb", "version"])

    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"


def test_provider_tls_probe_records_dns_tcp_and_tls_timings(monkeypatch):
    class FakeSocket:
        def settimeout(self, timeout):
            self.timeout = timeout

        def connect(self, address):
            self.address = address

        def close(self):
            pass

    class FakeSecured:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def getpeercert(self):
            return {"issuer": [[("organizationName", "Company CA")]]}

        def version(self):
            return "TLSv1.3"

        def cipher(self):
            return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

    class FakeContext:
        def wrap_socket(self, raw, server_hostname):
            assert server_hostname == "provider.example.com"
            return FakeSecured()

    ticks = iter([1.0, 1.01, 2.0, 2.02, 3.0, 3.04])
    monkeypatch.setattr(diagnostics.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(diagnostics.socket, "getaddrinfo", lambda *a, **k: [
        (diagnostics.socket.AF_INET, diagnostics.socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443)),
    ])
    monkeypatch.setattr(diagnostics.socket, "socket", lambda *a: FakeSocket())
    monkeypatch.setattr(diagnostics.ssl, "create_default_context", lambda: FakeContext())

    report = diagnostics._tls_probe("provider.example.com")

    assert report["ok"] is True
    assert report["probe_mode"] == "direct_tls_no_api_key"
    assert report["timings_ms"] == {
        "dns_ms": 10.0, "tcp_connect_ms": 20.0, "tls_handshake_ms": 40.0,
    }


def test_qualification_keeps_screenshot_binary_but_decodes_text_as_utf8(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(qualification.subprocess, "run", fake_run)

    qualification._adb("device-a", "shell", "wm", "density")
    qualification._adb("device-a", "exec-out", "screencap", "-p", binary=True)

    assert calls[0]["encoding"] == "utf-8"
    assert calls[0]["errors"] == "replace"
    assert "encoding" not in calls[1]
    assert "text" not in calls[1]


def test_read_only_qualification_writes_no_screenshot(monkeypatch, tmp_path):
    class FakeSupervisor:
        def refresh(self):
            return {
                "status": "ready", "selected_serial": "phone-a",
                "detail": {"model": "Example Phone", "width": 1080, "height": 2400},
            }

    def fake_adb(serial, *args, binary=False, timeout=15):
        if "screencap" in args:
            return subprocess.CompletedProcess(args, 0, stdout=b"png-bytes", stderr=b"")
        output = "mobile-agent-platform-ready" if "echo" in args else "Physical density: 440"
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    monkeypatch.setattr(qualification, "DeviceSupervisor", FakeSupervisor)
    monkeypatch.setattr(qualification, "_adb", fake_adb)

    report, path = qualification.qualify(str(tmp_path), active=False)

    assert report["qualification"] == "qualified"
    assert report["device"]["serial_hash"]
    assert "phone-a" not in str(report)
    assert report["checks"]["screenshot"]["bytes"] == len(b"png-bytes")
    assert os.path.isfile(path)
    assert list(tmp_path.glob("*.png")) == []


def test_companion_instance_lock_rejects_second_process_boundary(tmp_path):
    first = InstanceLock(tmp_path)
    second = InstanceLock(tmp_path)
    assert first.acquire() is True
    try:
        assert second.acquire() is False
    finally:
        first.release()
    assert second.acquire() is True
    second.release()


def test_second_companion_reopens_existing_web_ui(monkeypatch):
    class BusyLock:
        def acquire(self):
            return False

    opened = []
    monkeypatch.setattr(main.webbrowser, "open", opened.append)

    acquired = main._acquire_or_reopen(BusyLock(), "http://127.0.0.1:8000/")

    assert acquired is False
    assert opened == ["http://127.0.0.1:8000/"]


def test_first_companion_acquires_lock_without_opening_early(monkeypatch):
    class FreeLock:
        def acquire(self):
            return True

    opened = []
    monkeypatch.setattr(main.webbrowser, "open", opened.append)

    acquired = main._acquire_or_reopen(FreeLock(), "http://127.0.0.1:8000/")

    assert acquired is True
    assert opened == []
