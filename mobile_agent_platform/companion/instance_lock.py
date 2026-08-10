"""Companion 单实例锁，防止两个本机进程同时控制同一台 USB 设备。"""

from __future__ import annotations

import sys
from pathlib import Path


class InstanceLock:
    def __init__(self, data_dir: Path, name: str = "Mobile Agent PlatformCompanion"):
        self.data_dir = data_dir
        self.name = name
        self._handle = None
        self._file = None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, f"Local\\{self.name}")
            if not handle:
                return False
            if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            return True

        import fcntl
        self.data_dir.mkdir(parents=True, exist_ok=True)
        handle = open(self.data_dir / ".instance.lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._file = handle
        return True

    def release(self):
        if self._handle is not None:
            import ctypes
            ctypes.windll.kernel32.ReleaseMutex(self._handle)
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None
        if self._file is not None:
            import fcntl
            fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            self._file.close()
            self._file = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("Companion 已在运行")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
