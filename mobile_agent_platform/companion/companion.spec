# PyInstaller one-dir spec；必须在 Windows 10/11 x64 上构建，不能跨平台生成 Windows exe。
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules


# PyInstaller exposes SPECPATH as the directory containing this spec file.
ROOT = Path(SPECPATH).resolve().parent
WEB = ROOT / "agent" / "web"

datas = [
    (str(WEB / "index.html"), "mobile_agent_platform/agent/web"),
    (str(WEB / "style.css"), "mobile_agent_platform/agent/web"),
    (str(WEB / "ws.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "chat.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "drawer.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "device.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "settings.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "scroll.js"), "mobile_agent_platform/agent/web"),
    (str(WEB / "turns.js"), "mobile_agent_platform/agent/web"),
    (str(ROOT / "skills" / "mobile-testing" / "SKILL.md"), "mobile_agent_platform/skills/mobile-testing"),
]
binaries = []
hiddenimports = collect_submodules("claude_agent_sdk") + [
    "mobile_agent_platform.agent.web.app", "mobile_agent_platform.agent.web.session",
    "mobile_agent_platform.agent.web.events", "mobile_agent_platform.agent.web.devices",
    "mobile_agent_platform.agent.web.run_store", "mobile_agent_platform.agent.web.executor",
    "mobile_agent_platform.agent.web.plugin_settings", "mobile_agent_platform.agent.tools",
    "mobile_agent_platform.agent.runner", "mobile_agent_platform.agent.auth",
    "mobile_agent_platform.agent.telemetry", "mobile_agent_platform.agent.build_version",
    "mobile_agent_platform.plugins.example", "mobile_agent_platform.server",
    "mobile_agent_platform.companion.diagnostics", "mobile_agent_platform.companion.qualification",
    "mobile_agent_platform.companion.instance_lock",
    "openpyxl", "multipart", "websockets", "websockets.legacy.server",
    "uvicorn.protocols.websockets.auto", "uvicorn.protocols.websockets.websockets_impl",
]

for package in ("claude_agent_sdk", "uiautomator2", "websockets"):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

a = Analysis(
    [str(ROOT / "companion" / "main.py")],
    pathex=[str(ROOT.parent)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MobileAgentPlatformCompanion",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="MobileAgentPlatformCompanion",
)
