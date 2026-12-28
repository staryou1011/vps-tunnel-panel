"""Read-only readiness checks for native proxy support and profile isolation."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from mmap import ACCESS_READ, mmap
from pathlib import Path
from typing import Any

MAX_CONFIG_BYTES = 1024 * 1024

_JSON_STRING = rb'"(?:[^"\\\x00-\x1f]++|\\(?:["\\/bfnrt]|u[\da-fA-F]{4}))*+"'
_JSON_TOKENS = re.compile(
    rb"(?P<key>" + _JSON_STRING + rb")(?=[ \r\n\t]*:)"
    rb"|(?P<value>" + _JSON_STRING + rb"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)"
    rb"|(?P<punct>[{}\[\],:])|(?P<invalid>[^ \r\n\t])"
)

# Match comments and strings before brackets or newlines so they cannot imitate settings.
_TOML_STRUCTURE = re.compile(
    rb"""\#[^\r\n]*|"{3}(?:\\[\s\S]|[^"\\]|"(?!"{2}))*"{3,5}|'{3}(?:[^']|'(?!'{2}))*'{3,5}"""
    rb"""|"(?:[^"\\\r\n]|\\[^\r\n])*"|'[^'\r\n]*'|(?P<open>[\[{])|(?P<close>[\]}])|(?P<newline>\r?\n)"""
)
_FEATURES = rb"""(?:features|"features"|'features')"""
_RESPECT_PROXY = rb"""(?:respect_system_proxy|"respect_system_proxy"|'respect_system_proxy')"""
_FEATURE_TABLE = re.compile(rb"[ \t]*\[[ \t]*" + _FEATURES + rb"[ \t]*\][ \t]*(?:#.*)?")
_TABLE_START = re.compile(rb"[ \t]*\[")
_PROXY_ASSIGNMENT = _RESPECT_PROXY + rb"[ \t]*=[ \t]*(true|false)[ \t]*(?:#.*)?"
_FEATURE_FLAG = re.compile(rb"[ \t]*" + _PROXY_ASSIGNMENT)
_DOTTED_FEATURE_FLAG = re.compile(rb"[ \t]*" + _FEATURES + rb"[ \t]*\.[ \t]*" + _PROXY_ASSIGNMENT)


@contextmanager
def _map_config(path: Path) -> Iterator[mmap]:
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if not 0 < size <= MAX_CONFIG_BYTES:
            raise ValueError("Configuration file is empty or too large")
        # Map only the checked length, even if the file grows after fstat.
        with mmap(stream.fileno(), size, access=ACCESS_READ) as source:
            yield source


def _document_start(source: mmap) -> int:
    return 3 if source[:3] == b"\xef\xbb\xbf" else 0


def _read_json_scalar(path: Path, field: str) -> Any:
    """Decode only the named top-level scalar; skip all other value contents."""
    with _map_config(path) as source:
        projection = []
        depth = 0
        selected = False
        seen = False
        field_key = json.dumps(field).encode("ascii")
        for token in _JSON_TOKENS.finditer(source, _document_start(source)):
            kind = token.lastgroup
            if kind == "key":
                selected = depth == 1 and (
                    token.end() - token.start() <= 6 * len(field) + 2
                    and json.loads(token.group()) == field
                )
                if selected and seen:
                    raise ValueError("Duplicate readiness field")
                seen |= selected
                projection.append(field_key if selected else b'""')
            elif kind == "value":
                projection.append(token.group() if selected else b"null")
                selected = False
            elif kind == "punct":
                mark = token.group()
                projection.append(mark)
                if mark in (b"{", b"["):
                    depth += 1
                elif mark in (b"}", b"]"):
                    depth -= 1
                if mark != b":":
                    selected = False
            else:
                raise ValueError("Invalid JSON")
    # Whitespace prevents adjacent invalid literals from becoming valid after projection.
    projected = json.loads(b" ".join(projection))
    if not isinstance(projected, dict):
        raise ValueError("Expected a JSON object")
    return projected.get(field)


def _respect_system_proxy(path: Path) -> bool:
    """Inspect the boolean assignment in the features table or its dotted form."""
    with _map_config(path) as source:
        start = _document_start(source)
        depth = 0
        in_features = False
        at_root = True
        flags = []

        def inspect_line(end: int) -> None:
            nonlocal at_root, in_features
            if _TABLE_START.match(source, start, end):
                at_root = False
                in_features = bool(_FEATURE_TABLE.fullmatch(source, start, end))
            flag = _FEATURE_FLAG if in_features else _DOTTED_FEATURE_FLAG if at_root else None
            match = flag.fullmatch(source, start, end) if flag else None
            if match:
                flags.append(match[1])

        for token in _TOML_STRUCTURE.finditer(source, start):
            if token.lastgroup == "open":
                depth += 1
            elif token.lastgroup == "close":
                depth -= 1
            elif token.lastgroup == "newline" and depth == 0:
                inspect_line(token.start())
                start = token.end()
        if depth == 0:
            inspect_line(len(source))
    return flags == [b"true"]


def _check(check_id: str, label: str, status: str, detail: str) -> dict[str, Any]:
    return {
        "id": check_id, "label": label, "ok": status == "ok",
        "status": status, "detail": detail, "latency_ms": None,
    }


def check_gemini_proxy(preferences: Path) -> dict[str, Any]:
    try:
        enabled = _read_json_scalar(preferences, "EnableProxyResolver") is True
    except FileNotFoundError:
        detail = "未找到 Gemini 的 sys_preferences.json"
    except (OSError, ValueError, RecursionError):
        detail = "无法解析 Gemini 的 sys_preferences.json"
    else:
        if enabled:
            return _check("gemini_proxy", "Gemini 免 TUN", "ok", "EnableProxyResolver = true")
        detail = "请在 sys_preferences.json 中设置 EnableProxyResolver 为 true"
    return _check("gemini_proxy", "Gemini 免 TUN", "warn", detail)


def check_codex_proxy(codex_dir: Path) -> dict[str, Any]:
    details = []
    try:
        if not _respect_system_proxy(codex_dir / "config.toml"):
            details.append("请在 [features] 中设置 respect_system_proxy = true")
    except FileNotFoundError:
        details.append("未找到 ~/.codex/config.toml")
    except (OSError, ValueError):
        details.append("无法读取 ~/.codex/config.toml")

    try:
        auth_mode = _read_json_scalar(codex_dir / "auth.json", "auth_mode")
        if auth_mode != "chatgpt":
            details.append("auth_mode 应为 chatgpt")
    except FileNotFoundError:
        details.append("未找到 ~/.codex/auth.json")
    except (OSError, ValueError, RecursionError):
        details.append("无法解析 ~/.codex/auth.json")

    if details:
        return _check("codex_proxy", "Codex 免 TUN", "warn", "；".join(details))
    return _check("codex_proxy", "Codex 免 TUN", "ok", "respect_system_proxy = true · auth_mode = chatgpt")


def codex_directories_overlap(first: Path, second: Path) -> bool:
    """Compare resolved paths, including aliases created by symlinks or junctions."""
    left, right = first.resolve(), second.resolve()
    return left.is_relative_to(right) or right.is_relative_to(left)


def check_codex_magpie_isolation(magpie_dir: Path, codex_dir: Path) -> dict[str, Any]:
    label = "Magpie 隔离（可选）"
    try:
        if codex_directories_overlap(magpie_dir, codex_dir):
            return _check("codex_magpie", label, "warn", "Magpie 与 Codex 官方目录重叠")
        if not magpie_dir.is_dir():
            return _check("codex_magpie", label, "skip", "未设置 ~/.codex-magpie")
        if not (magpie_dir / "config.toml").is_file():
            return _check("codex_magpie", label, "warn", "隔离目录缺少 config.toml")
        auth_present = (magpie_dir / "auth.json").is_file()
    except (OSError, RuntimeError):
        return _check("codex_magpie", label, "warn", "无法核验 Magpie 隔离目录")

    auth_note = "存在 auth.json" if auth_present else "未发现 auth.json"
    return _check("codex_magpie", label, "ok", f"目录独立 · 存在 config.toml · {auth_note}")


def check_cc_switch_isolation(
    cc_home: Path, cc_roaming: Path, codex_dir: Path, magpie_dir: Path,
) -> dict[str, Any]:
    label = "CC Switch 防覆盖"
    db_file = cc_home / "cc-switch.db"
    settings_file = cc_home / "settings.json"
    if not cc_home.exists() and not cc_roaming.exists():
        return _check("cc_switch", label, "ok", "未发现 CC Switch 配置")

    problems = []
    try:
        with closing(sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=0.4)) as db:
            rows = db.execute(
                "SELECT app_type, proxy_enabled, enabled, live_takeover_active FROM proxy_config "
                "WHERE app_type IN ('codex', 'agy', 'gemini')"
            ).fetchall()
        if {row[0] for row in rows} != {"codex", "agy", "gemini"}:
            problems.append("未在 CC Switch 数据库中查到全部受监控应用的代理配置，无法确认接管状态")
        active = set()
        unverified = set()
        for app_type, *flags in rows:
            if any(not isinstance(flag, int) for flag in flags):
                unverified.add(app_type)
            if any(isinstance(flag, int) and flag != 0 for flag in flags):
                active.add(app_type)
        if unverified:
            problems.append("无法确认代理接管状态：代理标志无效（" + "、".join(sorted(unverified)) + "）")
        if active:
            problems.append("代理接管已开启（" + "、".join(sorted(active)) + "）")
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        problems.append("无法只读确认 CC Switch 的代理接管状态")

    try:
        value = _read_json_scalar(settings_file, "codexConfigDir")
        directory = Path(os.path.expandvars(value)).expanduser() if isinstance(value, str) and value.strip() else None
        if directory is None or not directory.is_absolute():
            problems.append("请设置独立的 Codex 配置目录")
        elif codex_directories_overlap(directory, codex_dir):
            problems.append("codexConfigDir 与 Codex 官方目录重叠")
        elif codex_directories_overlap(directory, magpie_dir):
            problems.append("codexConfigDir 与 Magpie 隔离目录重叠")
    except FileNotFoundError:
        problems.append("未找到 CC Switch 的目录设置")
    except (OSError, ValueError, RuntimeError):
        problems.append("无法核验 CC Switch 的 Codex 配置目录")

    if problems:
        return _check("cc_switch", label, "warn", "；".join(problems))
    return _check("cc_switch", label, "ok", "Codex、Gemini、Antigravity 的代理接管关闭 · Codex 目录独立")


def inspect_isolation_health() -> dict[str, Any]:
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    codex_dir = home / ".codex"
    magpie_dir = home / ".codex-magpie"
    required = [
        check_gemini_proxy(local / "Google" / "Gemini" / "Config" / "sys_preferences.json"),
        check_codex_proxy(codex_dir),
        check_cc_switch_isolation(home / ".cc-switch", roaming / "com.ccswitch.desktop", codex_dir, magpie_dir),
    ]
    magpie = check_codex_magpie_isolation(magpie_dir, codex_dir)
    magpie["optional"] = True
    passed = sum(item["ok"] for item in required)
    total = len(required)
    return {
        "ok": passed == total,
        "summary": f"免 TUN 与隔离核验 {passed}/{total} 通过",
        "items": [*required, magpie],
    }
