"""Entry point for the Windows CLI wrappers; shares settings with the panel."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import DEFAULT_CONFIG, NO_PROXY_VALUE, PanelConfig, load_config
from app.isolation import codex_directories_overlap
from app.network import check_exit_ip_via_socks5


def build_vps_proxy_env(
    base_env: dict[str, str] | None = None,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, str]:
    """Build subprocess env vars routing traffic via VPS SOCKS5H."""
    env = dict(os.environ if base_env is None else base_env)
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        env[key] = config.socks_remote_dns_url
    env["NO_PROXY"] = NO_PROXY_VALUE
    env["no_proxy"] = NO_PROXY_VALUE
    return env


def has_magpie_provider(directory: Path, api_url: str) -> bool:
    try:
        if codex_directories_overlap(directory, Path.home() / ".codex"):
            return False
        with (directory / "config.toml").open("rb") as stream:
            config = tomllib.load(stream)
    except (OSError, ValueError, RuntimeError):
        return False

    providers = config.get("model_providers")
    if not isinstance(providers, dict):
        return False
    if "model_provider" in config:
        name = config["model_provider"]
        if not isinstance(name, str) or not name.strip() or name not in providers:
            return False
        provider = providers[name]
    elif len(providers) == 1:
        provider = next(iter(providers.values()))
    else:
        return False
    if not isinstance(provider, dict):
        return False
    base_url = provider.get("base_url")
    return (isinstance(base_url, str) and base_url.rstrip("/") == api_url.rstrip("/")
            and provider.get("wire_api") == "responses")


def find_cli(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    roaming = Path(os.environ.get("APPDATA") or Path.home())
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    fallback = local / "agy" / "bin" / "agy.exe" if name == "agy" else roaming / "npm" / f"{name}.cmd"
    return str(fallback) if fallback.is_file() else None


def main(args: list[str]) -> int:
    if not args or args[0] not in ("gemini", "agy", "codex", "proxy-info", "verify"):
        return 2
    name, *rest = args
    try:
        config = load_config()
    except ValueError as exc:
        print(f"Invalid panel configuration: {exc}", file=sys.stderr)
        return 2
    if name == "proxy-info":
        print(json.dumps({"proxy": config.socks_remote_dns_url, "port": config.local_socks_port,
                          "no_proxy": NO_PROXY_VALUE, "expected_exit_ip": config.expected_exit_ip}))
        return 0
    if name == "verify":
        print(json.dumps(check_exit_ip_via_socks5(config=config)))
        return 0
    cli = find_cli(name)
    if not cli:
        print(f"{name} CLI was not found. Install it and make it available on PATH.", file=sys.stderr)
        return 127
    if name == "codex":
        isolated = Path.home() / ".codex-magpie"
        if not has_magpie_provider(isolated, config.api_v1_url):
            print(f"Set up a separate Codex Magpie config.toml using {config.api_v1_url} and wire_api=responses.", file=sys.stderr)
            return 2
        env = dict(os.environ, CODEX_HOME=str(isolated), NO_PROXY=NO_PROXY_VALUE)
        env["no_proxy"] = NO_PROXY_VALUE
    else:
        env = build_vps_proxy_env(config=config)
    try:
        return subprocess.call([cli, *rest], env=env)
    except OSError:
        print(f"Could not start {name} CLI.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
