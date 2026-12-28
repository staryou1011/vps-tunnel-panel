"""Read-only proxy readiness and directory isolation checks."""

import json
import sqlite3
from pathlib import Path

import pytest

from app.isolation import (
    MAX_CONFIG_BYTES,
    check_cc_switch_isolation,
    check_codex_proxy,
    check_gemini_proxy,
    inspect_isolation_health,
)


def _create_cc_switch_db(path, rows):
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE proxy_config (app_type TEXT PRIMARY KEY, proxy_enabled INTEGER, "
            "enabled INTEGER, live_takeover_active INTEGER)"
        )
        db.executemany("INSERT INTO proxy_config VALUES (?, ?, ?, ?)", rows)


@pytest.mark.parametrize(("source", "expected"), [
    ('{"EnableProxyResolver": true}', True),
    ('{"EnableProxyResolver": false}', False),
    ('{"EnableProxyResolver": "true"}', False),
    ('{"EnableProxyResolver": 1}', False),
    ('{"other": {"EnableProxyResolver": true}}', False),
    ('{"EnableProxyResolver": false, "EnableProxyResolver": true}', False),
    ('{"EnableProxyResolver": true,', False),
])
def test_gemini_only_accepts_enabled_top_level_boolean(tmp_path, source, expected):
    preferences = tmp_path / "sys_preferences.json"
    preferences.write_text(source, encoding="utf-8-sig")
    assert check_gemini_proxy(preferences)["ok"] is expected


@pytest.mark.parametrize(("config", "mode", "expected"), [
    ("[features]\nrespect_system_proxy = true # enabled\n", "chatgpt", True),
    ("features.respect_system_proxy = true", "chatgpt", True),
    ("['features']\r\n'respect_system_proxy' = true", "chatgpt", True),
    ("[features]\nrespect_system_proxy = false", "chatgpt", False),
    ('[features]\nrespect_system_proxy = "true"', "chatgpt", False),
    ("[other]\nrespect_system_proxy = true", "chatgpt", False),
    ("[features]\n# respect_system_proxy = true", "chatgpt", False),
    ('document = """\n[features]\nrespect_system_proxy = true\n"""', "chatgpt", False),
    ("[features]\nrespect_system_proxy = true", "apikey", False),
    ("[features]\nrespect_system_proxy = true", None, False),
])
def test_codex_requires_proxy_flag_and_official_auth(tmp_path, config, mode, expected):
    (tmp_path / "config.toml").write_bytes(config.encode())
    (tmp_path / "auth.json").write_text(json.dumps({"auth_mode": mode}), encoding="utf-8")
    assert check_codex_proxy(tmp_path)["ok"] is expected


@pytest.mark.parametrize("size", [0, MAX_CONFIG_BYTES, MAX_CONFIG_BYTES + 1], ids=["empty", "limit", "oversized"])
def test_gemini_readiness_limits_json_size(tmp_path, size):
    preferences = tmp_path / "sys_preferences.json"
    preferences.write_bytes(b'{"EnableProxyResolver": true}'.ljust(size) if size else b"")
    result = check_gemini_proxy(preferences)
    assert result["status"] == ("ok" if size == MAX_CONFIG_BYTES else "warn")


@pytest.mark.parametrize("size", [0, MAX_CONFIG_BYTES, MAX_CONFIG_BYTES + 1], ids=["empty", "limit", "oversized"])
def test_codex_readiness_limits_toml_size(tmp_path, size):
    (tmp_path / "auth.json").write_bytes(b'{"auth_mode": "chatgpt"}')
    contents = b"[features]\nrespect_system_proxy = true\n"
    (tmp_path / "config.toml").write_bytes(contents.ljust(size) if size else b"")
    result = check_codex_proxy(tmp_path)
    assert result["status"] == ("ok" if size == MAX_CONFIG_BYTES else "warn")


def test_readiness_uses_dynamic_paths_and_skips_credential_fields(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    local = tmp_path / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    preferences = local / "Google" / "Gemini" / "Config" / "sys_preferences.json"
    codex = home / ".codex"
    magpie = home / ".codex-magpie"
    cc_home = home / ".cc-switch"
    for directory in (preferences.parent, codex, magpie, cc_home):
        directory.mkdir(parents=True)

    sentinel = "synthetic-sentinel-never-decode"
    preferences.write_text('{"EnableProxyResolver":true}', encoding="utf-8")
    (codex / "config.toml").write_text(
        f'other_option = "{sentinel}"\n[features]\nrespect_system_proxy = true\n', encoding="utf-8"
    )
    (codex / "auth.json").write_text(json.dumps({
        "OPENAI_API_KEY": sentinel,
        "tokens": {"auth_mode": "apikey", "access_token": sentinel},
        "auth_mode": "chatgpt",
    }), encoding="utf-8")
    (magpie / "config.toml").touch()
    magpie_auth = magpie / "auth.json"
    magpie_auth.write_text(sentinel, encoding="utf-8")
    (cc_home / "settings.json").write_text(
        json.dumps({"codexConfigDir": str(home / ".codex-ccswitch"), "other": sentinel}), encoding="utf-8"
    )
    _create_cc_switch_db(cc_home / "cc-switch.db", [(app, 0, 0, 0) for app in ("codex", "gemini", "agy")])

    loads = json.loads
    open_file = Path.open

    def without_credential_values(source):
        assert sentinel.encode() not in source
        return loads(source)

    def readonly_open(path, mode="r", *args, **kwargs):
        assert mode == "rb"
        assert path != magpie_auth
        return open_file(path, mode, *args, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(json, "loads", without_credential_values)
        checks.setattr(Path, "open", readonly_open)
        report = inspect_isolation_health()

    assert report["ok"]
    assert [item["id"] for item in report["items"]] == ["gemini_proxy", "codex_proxy", "cc_switch", "codex_magpie"]
    assert report["items"][-1]["ok"] and report["items"][-1]["optional"]
    assert str(home) not in json.dumps(report, ensure_ascii=False)


def test_missing_optional_magpie_and_cc_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    report = inspect_isolation_health()
    statuses = {item["id"]: item["status"] for item in report["items"]}
    assert statuses == {"gemini_proxy": "warn", "codex_proxy": "warn", "cc_switch": "ok", "codex_magpie": "skip"}


@pytest.mark.parametrize("overlapping_dir", [".codex/child", ".codex-magpie"])
def test_cc_switch_flags_takeover_and_overlapping_directories(tmp_path, overlapping_dir):
    cc_home = tmp_path / "isolated #profile%"
    cc_home.mkdir()
    _create_cc_switch_db(cc_home / "cc-switch.db", [("codex", 1, 0, 0), ("gemini", 0, 0, 1), ("agy", 0, 1, 0)])
    (cc_home / "settings.json").write_text(
        json.dumps({"codexConfigDir": str(tmp_path / overlapping_dir)}), encoding="utf-8"
    )
    result = check_cc_switch_isolation(cc_home, tmp_path / "roaming", tmp_path / ".codex", tmp_path / ".codex-magpie")
    assert not result["ok"]
    assert "agy、codex、gemini" in result["detail"]
    assert "重叠" in result["detail"]
    assert overlapping_dir not in result["detail"]


@pytest.mark.parametrize("apps", [(), ("codex", "gemini")], ids=["empty", "missing-app"])
def test_cc_switch_requires_rows_for_all_monitored_apps(tmp_path, apps):
    _create_cc_switch_db(tmp_path / "cc-switch.db", [(app, 0, 0, 0) for app in apps])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"codexConfigDir": str(tmp_path / "profile")}), encoding="utf-8")
    result = check_cc_switch_isolation(tmp_path, tmp_path / "roaming", tmp_path / ".codex", tmp_path / ".codex-magpie")
    assert result["status"] == "warn"
    assert not result["ok"]
    assert "未在 CC Switch 数据库中查到全部受监控应用的代理配置，无法确认接管状态" in result["detail"]


@pytest.mark.parametrize("column", range(3), ids=["proxy-enabled", "enabled", "live-takeover-active"])
@pytest.mark.parametrize("invalid_flag", [None, "off", 0.5], ids=["null", "text", "real"])
def test_cc_switch_rejects_invalid_proxy_flags(tmp_path, column, invalid_flag):
    flags = [0, 0, 0]
    flags[column] = invalid_flag
    _create_cc_switch_db(tmp_path / "cc-switch.db", [("codex", *flags), ("gemini", 0, 0, 0), ("agy", 0, 0, 0)])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"codexConfigDir": str(tmp_path / "profile")}), encoding="utf-8")
    result = check_cc_switch_isolation(tmp_path, tmp_path / "roaming", tmp_path / ".codex", tmp_path / ".codex-magpie")
    assert result["status"] == "warn"
    assert not result["ok"]
    assert "代理标志无效（codex）" in result["detail"]
    assert "代理接管已开启" not in result["detail"]


def test_cc_switch_with_settings_but_missing_database_is_unverified(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"codexConfigDir": str(tmp_path / "profile")}), encoding="utf-8")
    result = check_cc_switch_isolation(tmp_path, tmp_path / "roaming", tmp_path / ".codex", tmp_path / ".codex-magpie")
    assert not result["ok"]
    assert "无法只读确认" in result["detail"]
    assert not (tmp_path / "cc-switch.db").exists()
