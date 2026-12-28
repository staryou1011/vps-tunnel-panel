"""Browser launchers and Win32 clipboard support."""

from __future__ import annotations

import ctypes
import os
import subprocess
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Any

from app.config import BROWSER_PROFILE_DIR, DEFAULT_CONFIG, HOST_RESOLVER_RULES, PanelConfig

DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


def detect_browser(candidates: list[tuple[str, Path]] | None = None, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, str] | None:
    """Detect installed Chrome or Edge executable on Windows."""
    override = config.browser_executable
    if override is not None:
        return {"name": override.stem, "path": str(override)} if override.is_file() else None
    if candidates is None:
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        candidates = [
            ("Google Chrome", pf / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", pf86 / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Google Chrome", local_app / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ("Microsoft Edge", pf / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            ("Microsoft Edge", pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
        ]

    for name, path in candidates:
        if path.is_file():
            return {"name": name, "path": str(path)}
    return None


def build_browser_launch_args(
    browser_path: str | Path,
    profile_dir: Path = BROWSER_PROFILE_DIR,
    url: str | None = None,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> list[str]:
    """Build Chromium arguments for the isolated VPS-exit browser."""
    args = [
        str(browser_path),
        f"--user-data-dir={profile_dir}",
        f"--proxy-server={config.socks_url}",
        f"--host-resolver-rules={HOST_RESOLVER_RULES}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        args.append(url)
    return args


def launch_isolated_browser(
    url: str | None = None,
    profile_dir: Path = BROWSER_PROFILE_DIR,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Launch isolated Chrome/Edge window routed strictly through VPS SOCKS5."""
    browser = detect_browser(config=config)
    if browser is None:
        return {"ok": False, "message": "未检测到本机 Chrome 或 Edge 浏览器"}

    argv = build_browser_launch_args(
        browser["path"],
        profile_dir=profile_dir,
        url=url,
        config=config,
    )

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"ok": False, "message": f"启动独立浏览器失败：{exc}"}

    return {
        "ok": True,
        "pid": proc.pid,
        "browser": browser["name"],
        "url": url or "",
        "argv": argv,
        "message": f"已启动独立 VPS 出口浏览器（{browser['name']} · 经本地 SOCKS5）",
    }


def open_magpie_web(config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Open Magpie Web admin in the system default browser."""
    try:
        if not webbrowser.open(config.web_url):
            return {"ok": False, "message": "无法打开系统默认浏览器"}
        return {"ok": True, "url": config.web_url, "message": f"已打开 {config.web_url}"}
    except Exception as exc:
        return {"ok": False, "message": f"打开浏览器失败：{exc}"}


def copy_to_clipboard(text: str) -> bool:
    """Copy Unicode text to Windows clipboard using native Win32 API (zero console flash)."""
    if os.name != "nt":
        return False

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        ctypes.memmove(ptr, encoded, len(encoded))
        kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()
