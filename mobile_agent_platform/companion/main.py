"""Windows Companion 入口：诊断、真机资格检查或启动本机 Agent。"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
import threading
import webbrowser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mobile_agent_platform.agent.build_version import APP_VERSION


def default_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Mobile Agent Platform" / "Companion"
    return Path.home() / ".mobile-agent-platform" / "companion"


def configure_runtime(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MOBILE_AGENT_PLATFORM_DATA_DIR"] = str(data_dir)
    # Mobile Agent Platform does not use third-party Pydantic plugins. Disabling discovery also
    # avoids importlib.metadata decoding unrelated packaged entry_points on Windows.
    os.environ.setdefault("PYDANTIC_DISABLE_PLUGINS", "__all__")
    executable_dir = Path(sys.executable).resolve().parent
    platform_tools = executable_dir / "platform-tools"
    if (platform_tools / "adb.exe").is_file():
        os.environ["PATH"] = str(platform_tools) + os.pathsep + os.environ.get("PATH", "")


def _diagnostics_path(data_dir: Path) -> Path:
    return data_dir / "mobile-agent-platform-diagnose.json"


def _refresh_diagnostics(data_dir: Path) -> None:
    """Refresh the report without delaying the local web UI startup."""
    try:
        from mobile_agent_platform.companion.diagnostics import write_report
        _, path = write_report(_diagnostics_path(data_dir))
        print(f"Diagnostics written: {path}")
    except Exception as exc:
        print(f"Failed to write diagnostics: {type(exc).__name__}: {exc}", file=sys.stderr)


def _acquire_or_reopen(lock, url: str, *, no_browser: bool = False) -> bool:
    """Acquire the single-instance lock, or focus the already-running Companion."""
    if lock.acquire():
        return True
    print("Mobile Agent Platform is already running; reopening its web UI.")
    if not no_browser:
        webbrowser.open(url)
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(prog="MobileAgentPlatformCompanion")
    parser.add_argument("--version", action="version", version=f"%(prog)s {APP_VERSION}")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--diagnose", action="store_true", help="输出 Windows、ADB 与模型服务网络诊断")
    parser.add_argument("--qualify", action="store_true", help="对当前唯一手机执行只读资格检查")
    parser.add_argument("--active", action="store_true", help="资格检查增加 uiautomator2 探活")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser().resolve() if args.data_dir else default_data_dir()
    configure_runtime(data_dir)

    if args.diagnose:
        from mobile_agent_platform.companion.diagnostics import write_report
        report, path = write_report(_diagnostics_path(data_dir))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"Diagnostics written: {path}", file=sys.stderr)
        return 0
    if args.qualify:
        from mobile_agent_platform.companion.qualification import qualify
        from mobile_agent_platform.companion.instance_lock import InstanceLock
        with InstanceLock(data_dir):
            report, path = qualify(str(data_dir / "qualifications"), active=args.active)
            print(json.dumps({"report": report, "path": path}, ensure_ascii=False, indent=2))
            return 0 if report["qualification"] == "qualified" else 2

    import uvicorn
    from mobile_agent_platform.companion.instance_lock import InstanceLock
    url = f"http://127.0.0.1:{args.port}/"
    lock = InstanceLock(data_dir)
    if not _acquire_or_reopen(lock, url, no_browser=args.no_browser):
        return 0
    try:
        threading.Thread(target=_refresh_diagnostics, args=(data_dir,), daemon=True).start()
        if not args.no_browser:
            threading.Timer(1.2, lambda: webbrowser.open(url)).start()
        uvicorn.run("mobile_agent_platform.agent.web.app:app", host="127.0.0.1", port=args.port, log_level="info")
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
