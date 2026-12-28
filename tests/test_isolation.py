"""Unit tests for read-only three-party isolation health verification (strictly zero-secret)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.isolation import (
    check_cc_switch_isolation,
    check_codex_magpie_config,
    check_codex_official_auth,
    inspect_isolation_health,
)


def _create_cc_switch_db(db_path: Path, rows: list[tuple[str, int, int, int]]) -> None:
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE proxy_config ("
            "app_type TEXT PRIMARY KEY, "
            "proxy_enabled INTEGER, "
            "enabled INTEGER, "
            "live_takeover_active INTEGER)"
        )
        con.executemany(
            "INSERT INTO proxy_config (app_type, proxy_enabled, enabled, live_takeover_active) VALUES (?, ?, ?, ?)",
            rows,
        )
        con.commit()
    finally:
        con.close()


def test_isolation_health_all_healthy_and_never_leaks_secrets(tmp_path: Path) -> None:
    codex_dir = tmp_path / ".codex"
    magpie_dir = tmp_path / ".codex-magpie"
    cc_home = tmp_path / ".cc-switch"
    cc_roaming = tmp_path / "com.ccswitch.desktop"
    codex_ccswitch = tmp_path / ".codex-ccswitch"
    for d in (codex_dir, magpie_dir, cc_home, cc_roaming, codex_ccswitch):
        d.mkdir(parents=True)

    # Place sentinel fake secrets to verify the checker NEVER exposes them
    sentinel_oauth = "SUPER_SECRET_OAUTH_TOKEN_DO_NOT_LEAK_999"
    sentinel_key = "synthetic-value-never-display"

    (codex_dir / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "OPENAI_API_KEY": None,
                "tokens": {"access_token": sentinel_oauth, "refresh_token": sentinel_oauth},
            }
        ),
        encoding="utf-8",
    )
    (magpie_dir / "config.toml").write_text(
        'model_provider = "magpie"\n'
        '[model_providers.magpie]\n'
        'name = "Magpie VPS"\n'
        'base_url = "http://127.0.0.1:13425/v1"\n'
        'wire_api = "responses"\n'
        'requires_openai_auth = true\n',
        encoding="utf-8",
    )
    (magpie_dir / "auth.json").write_text(
        json.dumps({"OPENAI_API_KEY": sentinel_key}),
        encoding="utf-8",
    )
    _create_cc_switch_db(
        cc_home / "cc-switch.db",
        [
            ("codex", 0, 0, 0),
            ("agy", 0, 0, 0),
            ("gemini", 0, 0, 0),
        ],
    )
    (cc_home / "settings.json").write_text(
        json.dumps({"codexConfigDir": str(codex_ccswitch)}),
        encoding="utf-8",
    )

    report = inspect_isolation_health(
        codex_dir=codex_dir,
        magpie_dir=magpie_dir,
        cc_home=cc_home,
        cc_roaming=cc_roaming,
    )
    assert report["ok"] is True
    assert report["passed"] == 3
    assert report["total"] == 3
    assert report["codex_official"]["ok"] is True
    assert report["codex_official"]["auth_mode"] == "chatgpt"
    assert report["codex_magpie"]["ok"] is True
    assert report["codex_magpie"]["auth_configured"] is True
    assert report["cc_switch"]["ok"] is True
    assert report["cc_switch"]["active_takeovers"] == []
    assert report["diag_item"]["id"] == "isolation_health"
    assert report["diag_item"]["ok"] is True

    serialized = json.dumps(report, ensure_ascii=False)
    assert sentinel_oauth not in serialized
    assert sentinel_key not in serialized


def test_codex_official_detects_non_chatgpt_mode(tmp_path: Path) -> None:
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "auth.json").write_text(
        json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "synthetic-auth-fixture"}),
        encoding="utf-8",
    )
    res = check_codex_official_auth(codex_dir=codex_dir)
    assert res["ok"] is False
    assert res["auth_mode"] == "apikey"
    assert "synthetic-auth-fixture" not in json.dumps(res, ensure_ascii=False)


def test_codex_magpie_flags_wrong_endpoint_or_wire_api(tmp_path: Path) -> None:
    magpie_dir = tmp_path / ".codex-magpie"
    magpie_dir.mkdir()
    (magpie_dir / "config.toml").write_text(
        'model_provider = "magpie"\n'
        '[model_providers.magpie]\n'
        'base_url = "https://api.openai.com/v1"\n'
        'wire_api = "chat"\n',
        encoding="utf-8",
    )
    res = check_codex_magpie_config(magpie_dir=magpie_dir)
    assert res["ok"] is False
    assert "base_url" in res["detail"]
    assert "wire_api" in res["detail"]


def test_cc_switch_flags_takeover_or_default_codex_overlap(tmp_path: Path) -> None:
    official_dir = tmp_path / ".codex"
    cc_home = tmp_path / ".cc-switch"
    cc_roaming = tmp_path / "com.ccswitch.desktop"
    for d in (official_dir, cc_home, cc_roaming):
        d.mkdir()

    _create_cc_switch_db(
        cc_home / "cc-switch.db",
        [
            ("codex", 1, 1, 1),
            ("agy", 0, 0, 0),
            ("gemini", 1, 0, 0),
        ],
    )
    (cc_home / "settings.json").write_text(
        json.dumps({"codexConfigDir": str(official_dir)}),
        encoding="utf-8",
    )

    res = check_cc_switch_isolation(
        cc_home=cc_home,
        cc_roaming=cc_roaming,
        official_codex_dir=official_dir,
    )
    assert res["ok"] is False
    assert set(res["active_takeovers"]) == {"codex", "gemini"}
    assert "codexConfigDir 指向官方目录" in res["detail"]


def test_cc_switch_not_installed_is_healthy(tmp_path: Path) -> None:
    res = check_cc_switch_isolation(
        cc_home=tmp_path / "missing-home",
        cc_roaming=tmp_path / "missing-roaming",
        official_codex_dir=tmp_path / ".codex",
    )
    assert res["ok"] is True


def test_cc_switch_database_uri_escapes_fragment_and_percent(tmp_path: Path) -> None:
    cc_home = tmp_path / "isolated #profile%"
    cc_home.mkdir()
    _create_cc_switch_db(cc_home / "cc-switch.db", [("codex", 1, 0, 0)])
    (cc_home / "settings.json").write_text(
        json.dumps({"codexConfigDir": str(tmp_path / "other-profile")}), encoding="utf-8"
    )
    res = check_cc_switch_isolation(cc_home=cc_home, cc_roaming=tmp_path / "not-installed")
    assert res["active_takeovers"] == ["codex"]
    assert "只读查询失败" not in res["detail"]
