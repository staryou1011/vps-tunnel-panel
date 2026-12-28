"""Unit tests for Gemini desktop & isolated VPS browser launch argument construction."""

from __future__ import annotations

from pathlib import Path

from app.config import DEFAULT_CONFIG, HOST_RESOLVER_RULES, NO_PROXY_VALUE
from app.launchers import (
    build_antigravity_launch_args,
    build_browser_launch_args,
    build_codex_desktop_launch_args,
    build_gemini_launch_args,
    build_gemini_proxy_env,
    build_vps_proxy_env,
    detect_antigravity_paths,
    detect_browser,
    detect_codex_desktop_paths,
    detect_gemini_paths,
)


def test_build_gemini_launch_args_and_env() -> None:
    exe = str(Path.home() / "example-app" / "Gemini.exe")
    # Default native launch avoids blocked --proxy-server switch
    safe_args = build_gemini_launch_args(exe)
    assert safe_args == [exe]

    # Optional explicit flag mode still constructs exact Chromium proxy arguments
    flagged_args = build_gemini_launch_args(exe, include_chromium_proxy_flags=True)
    assert flagged_args[0].endswith("Gemini.exe")
    assert f"--proxy-server={DEFAULT_CONFIG.socks_url}" in flagged_args
    assert f"--host-resolver-rules={HOST_RESOLVER_RULES}" in flagged_args

    env = build_gemini_proxy_env(base_env={"PATH": "C:\\Windows"})
    assert env["HTTPS_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["HTTP_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["ALL_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["NO_PROXY"] == "127.0.0.1,localhost"


def test_detect_gemini_paths_prefers_latest_versioned_electron_binary(tmp_path: Path) -> None:
    stub = tmp_path / "Gemini.exe"
    stub.write_bytes(b"stub")
    v1 = tmp_path / "app-1.20.0"
    v2 = tmp_path / "app-1.29.3"
    v1.mkdir()
    v2.mkdir()
    (v1 / "Gemini.exe").write_bytes(b"old")
    (v2 / "Gemini.exe").write_bytes(b"new")
    (v2 / "GeminiConnector.exe").write_bytes(b"conn")

    info = detect_gemini_paths(base_dir=tmp_path)
    assert info["installed"] is True
    assert info["version"] == "1.29.3"
    assert info["launch_target"] == str(v2 / "Gemini.exe")
    assert info["connector_exe"] == str(v2 / "GeminiConnector.exe")


def test_detect_browser_and_build_isolated_args(tmp_path: Path) -> None:
    fake_edge = tmp_path / "msedge.exe"
    fake_edge.write_bytes(b"edge")
    found = detect_browser(
        candidates=[
            ("Google Chrome", tmp_path / "missing_chrome.exe"),
            ("Microsoft Edge", fake_edge),
        ]
    )
    assert found == {"name": "Microsoft Edge", "path": str(fake_edge)}

    profile = tmp_path / "browser-profile"
    args = build_browser_launch_args(fake_edge, profile_dir=profile, url="https://gemini.google.com")
    assert args[0] == str(fake_edge)
    assert f"--user-data-dir={profile}" in args
    assert f"--proxy-server={DEFAULT_CONFIG.socks_url}" in args
    assert f"--host-resolver-rules={HOST_RESOLVER_RULES}" in args
    assert args[-1] == "https://gemini.google.com"

    app_args = build_browser_launch_args(
        fake_edge,
        profile_dir=profile,
        url="https://gemini.google.com/app",
        app_mode=True,
    )
    assert app_args[-1] == "--app=https://gemini.google.com/app"


def test_list_running_pids_by_name_64bit_ctypes_finds_current_python() -> None:
    import os
    from app.launchers import list_running_pids_by_name

    if os.name == "nt":
        pids = list_running_pids_by_name("python.exe")
        assert os.getpid() in pids
        assert list_running_pids_by_name("nonexistent_binary_xyz_999.exe") == []


def test_antigravity_detection_and_launch_args(tmp_path: Path) -> None:
    ag_dir = tmp_path / "antigravity"
    ag_dir.mkdir()
    ag_exe = ag_dir / "Antigravity.exe"
    ag_exe.write_bytes(b"mz")
    (ag_dir / "version").write_text("44.9.1\n", encoding="utf-8")

    info = detect_antigravity_paths(exe_path=ag_exe)
    assert info["installed"] is True
    assert info["version"] == "44.9.1"
    assert info["exe_path"] == str(ag_exe)

    args = build_antigravity_launch_args(ag_exe)
    assert args == [
        str(ag_exe),
        f"--proxy-server={DEFAULT_CONFIG.socks_url}",
        f"--host-resolver-rules={HOST_RESOLVER_RULES}",
    ]


def test_codex_desktop_detection_launch_args_and_codex_home_isolation(tmp_path: Path) -> None:
    alias = tmp_path / "chatgpt-desktop.exe"
    alias.write_bytes(b"alias")

    info = detect_codex_desktop_paths(alias_exe=alias, family_name="OpenAI.Codex_test")
    assert info["installed"] is True
    assert info["launch_mode"] == "msix_alias"

    alias_args = build_codex_desktop_launch_args(alias, family_name="OpenAI.Codex_test")
    assert alias_args == [
        str(alias),
        f"--proxy-server={DEFAULT_CONFIG.socks_url}",
        f"--host-resolver-rules={HOST_RESOLVER_RULES}",
    ]

    fallback_args = build_codex_desktop_launch_args(None, family_name="OpenAI.Codex_test")
    assert fallback_args == ["explorer.exe", r"shell:AppsFolder\OpenAI.Codex_test!App"]

    env = build_vps_proxy_env(
        base_env={"PATH": "C:\\Windows", "CODEX_HOME": str(Path.home() / ".codex-magpie")},
        strip_codex_home=True,
    )
    assert env["HTTPS_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["HTTP_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["ALL_PROXY"] == DEFAULT_CONFIG.socks_remote_dns_url
    assert env["NO_PROXY"] == NO_PROXY_VALUE
    assert "CODEX_HOME" not in env
