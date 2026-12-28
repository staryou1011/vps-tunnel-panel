"""Entry point for the Windows CLI wrappers; shares settings with the panel."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import CODEX_MAGPIE_DIR, CODEX_OFFICIAL_DIR, NO_PROXY_VALUE, load_config
from app.isolation import check_codex_magpie_config
from app.launchers import build_vps_proxy_env
from app.network import check_exit_ip_via_socks5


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
        isolated = config.path("codex_magpie_dir", CODEX_MAGPIE_DIR)
        # Never start against the default official directory, even if the configured
        # official directory points somewhere else (desktop fallback may still use it).
        if isolated.resolve() == CODEX_OFFICIAL_DIR.resolve() or not check_codex_magpie_config(isolated, config.api_v1_url)["ok"]:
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
