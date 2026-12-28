"""Read-only three-party isolation health verification (strictly structural, zero secret reads)."""

from __future__ import annotations

import json
import sqlite3
import tomllib
from pathlib import Path
from typing import Any

from app.config import (
    CC_SWITCH_HOME_DIR,
    CC_SWITCH_ROAMING_DIR,
    CODEX_MAGPIE_DIR,
    CODEX_OFFICIAL_DIR,
    DEFAULT_CONFIG,
    PanelConfig,
)

CC_SWITCH_WATCHED_APPS = ("codex", "agy", "gemini")


def _same_path(left: str | Path | None, right: str | Path | None) -> bool:
    if not left or not right:
        return False
    try:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
    except OSError:
        return str(left).strip().lower().rstrip("\\/") == str(right).strip().lower().rstrip("\\/")


def check_codex_official_auth(codex_dir: Path = CODEX_OFFICIAL_DIR) -> dict[str, Any]:
    """Verify ~/.codex/auth.json uses official chatgpt auth_mode without reading any token values."""
    auth_file = codex_dir / "auth.json"
    if not auth_file.is_file():
        return {
            "id": "codex_official",
            "label": "Codex 官方态",
            "ok": False,
            "status": "warn",
            "auth_mode": None,
            "detail": "未找到官方目录的 auth.json（请先在 Codex 桌面端登录官方账号）",
        }

    try:
        raw = json.loads(auth_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "id": "codex_official",
            "label": "Codex 官方态",
            "ok": False,
            "status": "error",
            "auth_mode": None,
            "detail": "官方目录的 auth.json 结构无法解析",
        }

    # Strictly inspect ONLY the non-secret `auth_mode` discriminator string.
    auth_mode_raw = raw.get("auth_mode") if isinstance(raw, dict) else None
    auth_mode = auth_mode_raw if auth_mode_raw in ("chatgpt", "apikey") else None

    if auth_mode == "chatgpt":
        return {
            "id": "codex_official",
            "label": "Codex 官方态",
            "ok": True,
            "status": "ok",
            "auth_mode": "chatgpt",
            "detail": "auth_mode=chatgpt（官方登录态完好）",
        }

    return {
        "id": "codex_official",
        "label": "Codex 官方态",
        "ok": False,
        "status": "warn",
        "auth_mode": auth_mode or "unknown",
        "detail": f"auth_mode={auth_mode or '未声明'}（预期为 chatgpt，请核查是否被覆盖）",
    }


def check_codex_magpie_config(
    magpie_dir: Path = CODEX_MAGPIE_DIR,
    expected_base_url: str = DEFAULT_CONFIG.api_v1_url,
) -> dict[str, Any]:
    """Verify the Magpie provider targets the configured loopback /v1 API."""
    cfg_file = magpie_dir / "config.toml"
    auth_present = (magpie_dir / "auth.json").is_file()
    example_present = (magpie_dir / "auth.json.example").is_file()

    if not cfg_file.is_file():
        return {
            "id": "codex_magpie",
            "label": "Magpie 隔离",
            "ok": False,
            "status": "error",
            "base_url": None,
            "wire_api": None,
            "auth_configured": auth_present,
            "detail": "缺少 Magpie 目录的 config.toml",
        }

    try:
        parsed = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {
            "id": "codex_magpie",
            "label": "Magpie 隔离",
            "ok": False,
            "status": "error",
            "base_url": None,
            "wire_api": None,
            "auth_configured": auth_present,
            "detail": "Magpie 目录的 config.toml TOML 语法异常",
        }

    provider_name = parsed.get("model_provider")
    providers = parsed.get("model_providers")
    selected: dict[str, Any] = {}
    if isinstance(providers, dict):
        if isinstance(provider_name, str) and isinstance(providers.get(provider_name), dict):
            selected = providers[provider_name]
        elif len(providers) == 1:
            first = next(iter(providers.values()))
            if isinstance(first, dict):
                selected = first

    base_url = selected.get("base_url") if isinstance(selected.get("base_url"), str) else None
    wire_api = selected.get("wire_api") if isinstance(selected.get("wire_api"), str) else None

    expected_norm = expected_base_url.rstrip("/")
    actual_norm = (base_url or "").rstrip("/")
    base_ok = actual_norm == expected_norm
    wire_ok = wire_api == "responses"
    config_ok = base_ok and wire_ok

    auth_note = "auth.json 已就绪" if auth_present else ("待填入 auth.json" if example_present else "未配置 auth.json")

    if config_ok:
        return {
            "id": "codex_magpie",
            "label": "Magpie 隔离",
            "ok": True,
            "status": "ok",
            "base_url": expected_base_url if base_ok else None,
            "wire_api": "responses" if wire_ok else None,
            "auth_configured": auth_present,
            "detail": f"{expected_base_url} · responses · {auth_note}",
        }

    issues = []
    if not base_ok:
        issues.append("base_url 缺失或不匹配")
    if not wire_ok:
        issues.append("wire_api 缺失或不匹配")
    return {
        "id": "codex_magpie",
        "label": "Magpie 隔离",
        "ok": False,
        "status": "warn",
        "base_url": expected_base_url if base_ok else None,
        "wire_api": "responses" if wire_ok else None,
        "auth_configured": auth_present,
        "detail": f"配置不匹配（{', '.join(issues)}）",
    }


def check_cc_switch_isolation(
    cc_home: Path = CC_SWITCH_HOME_DIR,
    cc_roaming: Path = CC_SWITCH_ROAMING_DIR,
    official_codex_dir: Path = CODEX_OFFICIAL_DIR,
    magpie_codex_dir: Path = CODEX_MAGPIE_DIR,
) -> dict[str, Any]:
    """Read-only check that CC Switch has not taken over codex/agy/gemini or default ~/.codex."""
    db_file = cc_home / "cc-switch.db"
    settings_file = cc_home / "settings.json"

    if not db_file.is_file() and not settings_file.is_file() and not cc_roaming.is_dir():
        return {
            "id": "cc_switch",
            "label": "CC Switch 防覆盖",
            "ok": True,
            "status": "ok",
            "active_takeovers": [],
            "codex_config_dir": None,
            "detail": "未安装 CC Switch，无接管风险",
        }

    active_takeovers: list[str] = []
    db_checked = False
    if db_file.is_file():
        try:
            con = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
            try:
                cur = con.cursor()
                rows = cur.execute(
                    "SELECT app_type, proxy_enabled, enabled, live_takeover_active "
                    "FROM proxy_config WHERE app_type IN ('codex', 'agy', 'gemini')"
                ).fetchall()
                db_checked = True
                for app_type, proxy_enabled, enabled, live_takeover in rows:
                    if int(proxy_enabled or 0) or int(enabled or 0) or int(live_takeover or 0):
                        active_takeovers.append(str(app_type))
            finally:
                con.close()
        except (OSError, ValueError, sqlite3.Error):
            db_checked = False

    codex_config_dir: str | None = None
    if settings_file.is_file():
        try:
            settings_data = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(settings_data, dict):
                val = settings_data.get("codexConfigDir")
                if isinstance(val, str) and val.strip():
                    codex_config_dir = val.strip()
        except (OSError, ValueError):
            codex_config_dir = None

    points_to_official = _same_path(codex_config_dir, official_codex_dir) or _same_path(codex_config_dir, CODEX_OFFICIAL_DIR)
    points_to_magpie = _same_path(codex_config_dir, magpie_codex_dir)

    problems: list[str] = []
    if active_takeovers:
        problems.append(f"代理接管已开启: {', '.join(sorted(active_takeovers))}")
    if points_to_official:
        problems.append("codexConfigDir 指向官方目录")
    elif points_to_magpie:
        problems.append("codexConfigDir 指向 Magpie 隔离目录")
    elif not codex_config_dir:
        problems.append("codexConfigDir 未设置独立目录")
    if db_file.is_file() and not db_checked:
        problems.append("cc-switch.db 只读查询失败")

    if not problems:
        dir_name = Path(codex_config_dir).name if codex_config_dir else ""
        return {
            "id": "cc_switch",
            "label": "CC Switch 防覆盖",
            "ok": True,
            "status": "ok",
            "active_takeovers": [],
            "codex_config_dir": codex_config_dir,
            "detail": f"codex/agy/gemini 未接管 · 目录隔离 ({dir_name})",
        }

    return {
        "id": "cc_switch",
        "label": "CC Switch 防覆盖",
        "ok": False,
        "status": "warn",
        "active_takeovers": sorted(active_takeovers),
        "codex_config_dir": codex_config_dir,
        "detail": "；".join(problems),
    }


def inspect_isolation_health(
    codex_dir: Path = CODEX_OFFICIAL_DIR,
    magpie_dir: Path = CODEX_MAGPIE_DIR,
    cc_home: Path = CC_SWITCH_HOME_DIR,
    cc_roaming: Path = CC_SWITCH_ROAMING_DIR,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Run all three read-only isolation health checks and build summary + diagnostic item."""
    codex_dir = config.path("codex_official_dir", codex_dir)
    magpie_dir = config.path("codex_magpie_dir", magpie_dir)
    official = check_codex_official_auth(codex_dir=codex_dir)
    magpie = check_codex_magpie_config(magpie_dir=magpie_dir, expected_base_url=config.api_v1_url)
    cc_switch = check_cc_switch_isolation(
        cc_home=cc_home,
        cc_roaming=cc_roaming,
        official_codex_dir=codex_dir,
        magpie_codex_dir=magpie_dir,
    )
    items = [official, magpie, cc_switch]
    passed = sum(1 for item in items if item["ok"])
    total = len(items)
    all_ok = passed == total

    if all_ok:
        summary = "3/3 隔离健康（Codex 官方 · Magpie 反代 · CC Switch 无接管）"
    else:
        failed_labels = [item["label"].split(" ")[0] for item in items if not item["ok"]]
        summary = f"{passed}/{total} 通过（需关注：{', '.join(failed_labels)}）"

    diag_item = {
        "id": "isolation_health",
        "label": "三方隔离健康核验",
        "ok": all_ok,
        "status": "ok" if all_ok else "warn",
        "latency_ms": None,
        "detail": summary,
    }

    return {
        "ok": all_ok,
        "passed": passed,
        "total": total,
        "summary": summary,
        "codex_official": official,
        "codex_magpie": magpie,
        "cc_switch": cc_switch,
        "items": items,
        "diag_item": diag_item,
    }
