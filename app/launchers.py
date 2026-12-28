"""Direct application launchers (Gemini, Antigravity, Codex Skydive, Isolated VPS Browser, Magpie) & Win32 clipboard."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Any

from app.config import (
    ANTIGRAVITY_EXE,
    BROWSER_PROFILE_DIR,
    CODEX_MSIX_ALIAS_EXE,
    CODEX_MSIX_FAMILY,
    GEMINI_DEFAULT_DIR,
    GEMINI_STUB_EXE,
    HOST_RESOLVER_RULES,
    DEFAULT_CONFIG,
    CODEX_OFFICIAL_DIR,
    PanelConfig,
    NO_PROXY_VALUE,
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


def _version_sort_key(path: Path) -> tuple[int, ...]:
    nums = re.findall(r"\d+", path.name)
    return tuple(int(n) for n in nums) if nums else (0,)


def detect_gemini_paths(base_dir: Path = GEMINI_DEFAULT_DIR, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Detect Gemini stub launcher, latest versioned Electron Gemini.exe, and GeminiConnector.exe."""
    override = config.path("gemini_path")
    if override is not None:
        target = str(override) if override.is_file() else None
        return {"installed": target is not None, "stub_exe": None, "direct_exe": target,
                "connector_exe": None, "launch_target": target, "version": None}
    stub_exe = base_dir / "Gemini.exe"
    versioned_dirs = sorted(
        [p for p in base_dir.glob("app-*") if p.is_dir()],
        key=_version_sort_key,
        reverse=True,
    ) if base_dir.is_dir() else []

    direct_exe: Path | None = None
    connector_exe: Path | None = None
    app_version: str | None = None

    for vdir in versioned_dirs:
        candidate = vdir / "Gemini.exe"
        if candidate.is_file():
            direct_exe = candidate
            app_version = vdir.name.removeprefix("app-")
            conn = vdir / "GeminiConnector.exe"
            if conn.is_file():
                connector_exe = conn
            break

    stub_exists = stub_exe.is_file()
    installed = direct_exe is not None or stub_exists
    # Prefer direct Electron binary so Chromium flags (--proxy-server, --host-resolver-rules)
    # are never stripped by the 400KB stub launcher.
    launch_target = direct_exe or (stub_exe if stub_exists else None)

    return {
        "installed": installed,
        "stub_exe": str(stub_exe) if stub_exists else None,
        "direct_exe": str(direct_exe) if direct_exe else None,
        "connector_exe": str(connector_exe) if connector_exe else None,
        "launch_target": str(launch_target) if launch_target else None,
        "version": app_version,
    }


def build_gemini_proxy_env(base_env: dict[str, str] | None = None, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, str]:
    """Build subprocess environment variables routing Gemini & helper processes via SOCKS5H."""
    env = dict(os.environ if base_env is None else base_env)
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        env[key] = config.socks_remote_dns_url
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return env


def build_vps_proxy_env(
    base_env: dict[str, str] | None = None,
    strip_codex_home: bool = False,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, str]:
    """Build subprocess env vars routing traffic via VPS SOCKS5H."""
    env = dict(os.environ if base_env is None else base_env)
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        env[key] = config.socks_remote_dns_url
    env["NO_PROXY"] = NO_PROXY_VALUE
    env["no_proxy"] = NO_PROXY_VALUE
    if strip_codex_home:
        env.pop("CODEX_HOME", None)
    return env


def build_gemini_launch_args(
    exe_path: str | Path,
    include_chromium_proxy_flags: bool = False,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> list[str]:
    """Build launch arguments for Gemini Desktop.

    Note: Empirically verified on Gemini Desktop v1.29.3 that passing
    `--proxy-server` triggers an Electron security abort:
      `[security] Gemini: refusing to start ... (switch: --proxy-server)`
    Therefore `include_chromium_proxy_flags` defaults to False for native
    launch, while remaining available for explicit inspection/testing.
    """
    args = [str(exe_path)]
    if include_chromium_proxy_flags:
        args.extend(
            [
                f"--proxy-server={config.socks_url}",
                f"--host-resolver-rules={HOST_RESOLVER_RULES}",
            ]
        )
    return args


def list_running_pids_by_name(exe_name: str) -> list[int]:
    """Return PIDs matching `exe_name` (case-insensitive) via Win32 Toolhelp snapshot."""
    if os.name != "nt":
        return []

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    MAX_PATH = 260

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []

    target = exe_name.lower()
    pids: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if entry.szExeFile.lower() == target:
                    pids.append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return pids


def launch_gemini_desktop(base_dir: Path = GEMINI_DEFAULT_DIR, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Launch native Gemini Desktop with SOCKS5H environment variables (avoiding blocked CLI switches)."""
    info = detect_gemini_paths(base_dir=base_dir, config=config)
    if not info["installed"] or not info["launch_target"]:
        return {
            "ok": False,
            "message": f"未找到 Gemini 桌面端（预期位置：{config.path('gemini_path', GEMINI_STUB_EXE)}）",
            "info": info,
        }

    already_running = list_running_pids_by_name("Gemini.exe")
    # Use stub or direct exe WITHOUT --proxy-server (which v1.29.3 security guard refuses).
    target = info["stub_exe"] or info["launch_target"]
    argv = build_gemini_launch_args(target, include_chromium_proxy_flags=False)
    env = build_gemini_proxy_env(config=config)

    kwargs: dict[str, Any] = {
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(Path(target).parent),
    }
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"ok": False, "message": f"启动 Gemini 桌面端失败：{exc}", "info": info}

    warning = (
        "注意：Gemini 桌面端 v1.29.3 内置安全策略会拦截 --proxy-server，"
        "其 Chromium 网络层仍跟随 Windows 系统代理。若需纯免虚拟网卡强制走本地 SOCKS5，"
        "请点击「VPS 出口 App 窗口」打开 Gemini。"
    )
    if already_running:
        warning = "检测到已有 Gemini 进程运行中。" + warning
    return {
        "ok": True,
        "pid": proc.pid,
        "argv": argv,
        "already_running": bool(already_running),
        "warning": warning,
        "message": "已附带 SOCKS5H 环境变量启动原生 Gemini 桌面端",
        "info": info,
    }


def detect_antigravity_paths(exe_path: Path = ANTIGRAVITY_EXE, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Detect installed Antigravity desktop executable and version."""
    exe_path = config.path("antigravity_path", exe_path)
    installed = exe_path.is_file()
    version: str | None = None
    if installed:
        ver_file = exe_path.parent / "version"
        if ver_file.is_file():
            try:
                text = ver_file.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    version = text.splitlines()[0].strip()
            except OSError:
                pass
    return {
        "installed": installed,
        "exe_path": str(exe_path) if installed else None,
        "version": version,
    }


def build_antigravity_launch_args(exe_path: str | Path, *, config: PanelConfig = DEFAULT_CONFIG) -> list[str]:
    """Build Chromium/Electron proxy flags empirically verified on Antigravity.exe."""
    return [
        str(exe_path),
        f"--proxy-server={config.socks_url}",
        f"--host-resolver-rules={HOST_RESOLVER_RULES}",
    ]


def launch_antigravity_desktop(exe_path: Path = ANTIGRAVITY_EXE, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Launch Antigravity.exe directly routed through VPS SOCKS5."""
    info = detect_antigravity_paths(exe_path=exe_path, config=config)
    if not info["installed"] or not info["exe_path"]:
        return {
            "ok": False,
            "message": f"未找到 Antigravity 桌面端（预期位置：{config.path('antigravity_path', exe_path)}）",
            "info": info,
        }

    already_running = list_running_pids_by_name("Antigravity.exe")
    argv = build_antigravity_launch_args(info["exe_path"], config=config)
    env = build_vps_proxy_env(config=config)

    kwargs: dict[str, Any] = {
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(Path(info["exe_path"]).parent),
    }
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"ok": False, "message": f"启动 Antigravity 失败：{exc}", "info": info}

    warning = None
    if already_running:
        warning = (
            "检测到 Antigravity 已在运行，Electron 单实例机制会复用旧进程网络层；"
            "如需强制走本地 SOCKS5，请先完全退出 Antigravity 再重新从此面板启动。"
        )
    return {
        "ok": True,
        "pid": proc.pid,
        "argv": argv,
        "already_running": bool(already_running),
        "warning": warning,
        "message": "已附带本地 SOCKS5 代理参数启动 Antigravity 桌面端",
        "info": info,
    }


def detect_codex_desktop_paths(
    alias_exe: Path = CODEX_MSIX_ALIAS_EXE,
    family_name: str = CODEX_MSIX_FAMILY,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Detect OpenAI.Codex (Skydive) MSIX AppExecutionAlias."""
    alias_exe = config.path("codex_path", alias_exe)
    alias_exists = alias_exe.is_file()
    return {
        "installed": alias_exists,
        "alias_exe": str(alias_exe) if alias_exists else None,
        "family_name": family_name,
        "launch_mode": "msix_alias" if alias_exists else "shell_appsfolder",
        "app_user_model_id": f"{family_name}!App",
    }


def build_codex_desktop_launch_args(
    alias_exe: str | Path | None,
    family_name: str = CODEX_MSIX_FAMILY,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> list[str]:
    """Build launch args for OpenAI.Codex MSIX desktop app.

    Empirically verified:
    - `%LOCALAPPDATA%\\Microsoft\\WindowsApps\\OpenAI.Codex_2p2nqsd0c76g0\\chatgpt-desktop.exe`
      launches with full MSIX identity without UAC and passes `--proxy-server` +
      `--host-resolver-rules` to its Chromium UI NetworkService.
    - Its child `codex.exe app-server` still follows Windows system proxy when enabled.
    """
    if alias_exe:
        return [
            str(alias_exe),
            f"--proxy-server={config.socks_url}",
            f"--host-resolver-rules={HOST_RESOLVER_RULES}",
        ]
    return ["explorer.exe", f"shell:AppsFolder\\{family_name}!App"]


def launch_codex_desktop(
    alias_exe: Path = CODEX_MSIX_ALIAS_EXE,
    family_name: str = CODEX_MSIX_FAMILY,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Launch OpenAI.Codex Desktop (Skydive) while preserving official ~/.codex login."""
    info = detect_codex_desktop_paths(alias_exe=alias_exe, family_name=family_name, config=config)
    if config.codex_path and not info["installed"]:
        return {"ok": False, "message": "未找到设置中的 Codex 可执行文件"}
    already_running = list_running_pids_by_name("ChatGPT.exe")
    use_alias = bool(info["installed"] and info["alias_exe"])
    argv = build_codex_desktop_launch_args(
        info["alias_exe"] if use_alias else None,
        family_name=family_name, config=config,
    )
    env = build_vps_proxy_env(strip_codex_home=True, config=config)
    if use_alias and config.codex_official_dir:
        env["CODEX_HOME"] = str(config.path("codex_official_dir", CODEX_OFFICIAL_DIR))

    kwargs: dict[str, Any] = {
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"ok": False, "message": f"启动 Codex 桌面端失败：{exc}", "info": info}

    if use_alias:
        warning = (
            "实测说明：Codex 桌面端 Chromium UI 层已走本地 SOCKS5，"
            "但 MSIX 沙箱子进程 codex.exe app-server 仍会跟随 Windows 系统代理（非 100% 单进程隔离）。"
        )
        msg = "已通过 MSIX 别名启动 Codex 桌面端（使用官方登录目录）"
    else:
        warning = (
            "未找到 MSIX 别名，已回退至 explorer.exe shell:AppsFolder 启动；"
            "该方式无法注入单进程代理参数，网络流量将跟随 Windows 系统代理。"
        )
        msg = "已通过 AppsFolder 启动 Codex 桌面端（使用默认官方目录）"

    if already_running:
        warning = "检测到 Codex 桌面端进程已运行。" + warning

    return {
        "ok": True,
        "pid": proc.pid,
        "argv": argv,
        "launch_mode": info["launch_mode"],
        "already_running": bool(already_running),
        "warning": warning,
        "message": msg,
        "info": info,
    }


def detect_browser(candidates: list[tuple[str, Path]] | None = None, *, config: PanelConfig = DEFAULT_CONFIG) -> dict[str, str] | None:
    """Detect installed Chrome or Edge executable on Windows."""
    override = config.path("browser_path")
    if override is not None:
        return {"name": override.stem, "path": str(override)} if override.is_file() else None
    if candidates is None:
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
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
    app_mode: bool = False,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> list[str]:
    """Build Chromium args for an isolated VPS-exit browser or standalone App window."""
    args = [
        str(browser_path),
        f"--user-data-dir={profile_dir}",
        f"--proxy-server={config.socks_url}",
        f"--host-resolver-rules={HOST_RESOLVER_RULES}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        if app_mode:
            args.append(f"--app={url}")
        else:
            args.append(url)
    return args


def launch_isolated_browser(
    url: str | None = None,
    profile_dir: Path = BROWSER_PROFILE_DIR,
    app_mode: bool = False,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Launch isolated Chrome/Edge window routed strictly through VPS SOCKS5."""
    browser = detect_browser(config=config)
    if browser is None:
        return {"ok": False, "message": "未检测到本机 Chrome 或 Edge 浏览器"}

    profile_dir.mkdir(parents=True, exist_ok=True)
    argv = build_browser_launch_args(
        browser["path"],
        profile_dir=profile_dir,
        url=url,
        app_mode=app_mode, config=config,
    )

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {"ok": False, "message": f"启动独立浏览器失败：{exc}"}

    mode_label = "独立 App 窗口" if app_mode else "独立 VPS 出口浏览器"
    return {
        "ok": True,
        "pid": proc.pid,
        "browser": browser["name"],
        "url": url or "",
        "app_mode": app_mode,
        "argv": argv,
        "message": f"已启动 {mode_label}（{browser['name']} · 经本地 SOCKS5）",
    }


def open_magpie_web(config: PanelConfig = DEFAULT_CONFIG) -> dict[str, Any]:
    """Open Magpie Web admin in the system default browser."""
    try:
        webbrowser.open(config.web_url)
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
