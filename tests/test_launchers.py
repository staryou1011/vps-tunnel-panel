"""Tests for the two panel shortcuts and the optional CLI environment."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import HOST_RESOLVER_RULES, NO_PROXY_VALUE, PanelConfig
from app.launchers import detect_browser, launch_isolated_browser, open_magpie_web
from scripts.run_cli import build_vps_proxy_env, has_magpie_provider


def test_detect_browser_prefers_available_candidate(tmp_path):
    edge = tmp_path / "msedge.exe"
    edge.touch()
    assert detect_browser(
        candidates=[("Google Chrome", tmp_path / "missing.exe"), ("Microsoft Edge", edge)],
    ) == {"name": "Microsoft Edge", "path": str(edge)}


def test_browser_shortcut_uses_configured_browser_socks_port_and_isolated_profile(tmp_path, monkeypatch):
    edge = tmp_path / "msedge.exe"
    edge.touch()
    profile = tmp_path / "browser-profile"
    calls = []

    def spawn(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(pid=123)

    monkeypatch.setattr("app.launchers.subprocess.Popen", spawn)
    config = PanelConfig(browser_path=str(edge), local_socks_port=11808)
    for target in ("https://gemini.google.com", "https://chatgpt.com"):
        assert launch_isolated_browser(url=target, profile_dir=profile, config=config)["ok"]
        args = calls[-1]
        assert args[0] == str(edge)
        assert f"--user-data-dir={profile}" in args
        assert f"--host-resolver-rules={HOST_RESOLVER_RULES}" in args
        assert "--proxy-server=socks5://127.0.0.1:11808" in args
        assert args[-1] == target
    assert profile.is_dir()


def test_magpie_opens_configured_web_port_and_surfaces_browser_failure(monkeypatch):
    opened = []
    config = PanelConfig(local_web_port=15430)
    monkeypatch.setattr("app.launchers.webbrowser.open", lambda url: opened.append(url) or True)
    assert open_magpie_web(config)["ok"]
    assert opened == ["http://127.0.0.1:15430"]
    monkeypatch.setattr("app.launchers.webbrowser.open", lambda url: False)
    assert not open_magpie_web(config)["ok"]


def test_optional_cli_keeps_configurable_proxy_and_validates_magpie_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = PanelConfig(local_socks_port=11808, local_api_port=15425)
    env = build_vps_proxy_env(base_env={"PATH": "C:\\Windows"}, config=config)
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == env["ALL_PROXY"] == config.socks_remote_dns_url
    assert env["NO_PROXY"] == NO_PROXY_VALUE

    magpie = tmp_path / ".codex-magpie"
    magpie.mkdir()
    (magpie / "config.toml").write_text(
        '[model_providers.magpie]\nbase_url = "http://127.0.0.1:15425/v1"\nwire_api = "responses"\n',
        encoding="utf-8",
    )
    assert has_magpie_provider(magpie, config.api_v1_url)
    assert not has_magpie_provider(magpie, "http://127.0.0.1:13425/v1")
    assert not has_magpie_provider(tmp_path / ".codex", config.api_v1_url)


@pytest.mark.parametrize(
    ("selection", "expected"),
    [('"magpie"', True), ('"other"', False), ('""', False), ("true", False), ('["magpie"]', False)],
    ids=["matching", "unknown", "empty", "boolean", "array"],
)
def test_magpie_provider_respects_explicit_selection(tmp_path, monkeypatch, selection, expected):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    magpie = tmp_path / ".codex-magpie"
    magpie.mkdir()
    api_url = "http://127.0.0.1:15425/v1"
    (magpie / "config.toml").write_text(
        f'model_provider = {selection}\n[model_providers.magpie]\nbase_url = "{api_url}"\nwire_api = "responses"\n',
        encoding="utf-8",
    )
    assert has_magpie_provider(magpie, api_url) is expected
