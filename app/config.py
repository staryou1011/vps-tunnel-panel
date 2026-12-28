"""Validated, immutable runtime settings; no credentials belong in this file or JSON."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = WINDOW_TITLE = "VPS Tunnel Panel"
APP_SHORT_NAME = "vps-tunnel-panel"
WINDOW_WIDTH, WINDOW_HEIGHT = 780, 540
WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT = 700, 460
PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
ASSETS_DIR = PROJECT_ROOT / "assets"
ICON_PATH = ASSETS_DIR / f"{APP_SHORT_NAME}.ico"
APP_DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_SHORT_NAME
BROWSER_PROFILE_DIR = APP_DATA_DIR / "browser-profile"
INSTANCE_LOCK_FILE = APP_DATA_DIR / "instance.json"
MUTEX_NAME = r"Local\VpsTunnelPanel_SingleInstance_v1"
LOCAL_BIND_HOST = "127.0.0.1"
NO_PROXY_VALUE = "localhost,127.0.0.1,::1"
HOST_RESOLVER_RULES = "MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
URL_GEMINI_WEB = "https://gemini.google.com"
URL_CHATGPT_WEB = "https://chatgpt.com"
URL_OPENAI_API = "https://api.openai.com/v1/models"
EXIT_IP_ENDPOINTS = ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com", "https://checkip.amazonaws.com")
PORT_FIELDS = ("ssh_port", "remote_api_port", "remote_web_port", "local_api_port", "local_web_port", "local_socks_port")
_LEGACY_FIELDS = {
    "gemini_path", "antigravity_path", "codex_path", "codex_desktop_path",
    "codex_official_dir", "codex_magpie_dir",
}
PLACEHOLDER_TARGETS = {"my-vps", "your-vps-ip", "203.0.113.10"}


@dataclass(frozen=True)
class PortSpec:
    port: int
    key: str
    label: str
    remote_desc: str


@dataclass(frozen=True)
class PanelConfig:
    server_label: str = "VPS 节点"
    region_label: str = "自定义地区"
    ssh_target: str = ""
    ssh_port: int = 22
    expected_exit_ip: str = ""
    remote_api_port: int = 3425
    remote_web_port: int = 3430
    local_api_port: int = 13425
    local_web_port: int = 13430
    local_socks_port: int = 10808
    browser_path: str = ""

    @property
    def host(self) -> str:
        return self.ssh_target.rsplit("@", 1)[-1]

    @property
    def configured(self) -> bool:
        return bool(self.host and self.host.lower() not in PLACEHOLDER_TARGETS)

    @property
    def socks_url(self) -> str:
        return f"socks5://{LOCAL_BIND_HOST}:{self.local_socks_port}"

    @property
    def socks_remote_dns_url(self) -> str:
        return f"socks5h://{LOCAL_BIND_HOST}:{self.local_socks_port}"

    @property
    def api_url(self) -> str:
        return f"http://{LOCAL_BIND_HOST}:{self.local_api_port}"

    @property
    def api_v1_url(self) -> str:
        return f"{self.api_url}/v1"

    @property
    def web_url(self) -> str:
        return f"http://{LOCAL_BIND_HOST}:{self.local_web_port}"

    @property
    def ports(self) -> tuple[PortSpec, ...]:
        return (
            PortSpec(self.local_api_port, "api", f"{self.local_api_port} API", f"VPS 127.0.0.1:{self.remote_api_port}"),
            PortSpec(self.local_web_port, "web", f"{self.local_web_port} Web", f"VPS 127.0.0.1:{self.remote_web_port}"),
            PortSpec(self.local_socks_port, "socks5", f"{self.local_socks_port} SOCKS5", "动态 SOCKS5 代理"),
        )

    @property
    def tunnel_options(self) -> tuple:
        return (self.ssh_target, *(getattr(self, key) for key in PORT_FIELDS))

    @property
    def browser_executable(self) -> Path | None:
        return Path(os.path.expandvars(self.browser_path)).expanduser() if self.browser_path else None


DEFAULT_CONFIG = PanelConfig()


def validate_config(data: object) -> PanelConfig:
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象。")
    allowed = {field.name for field in fields(PanelConfig)}
    if data.keys() - allowed:
        raise ValueError("配置包含未知字段。")
    clean = asdict(DEFAULT_CONFIG)
    for key, value in data.items():
        if key in PORT_FIELDS:
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError(f"{key} 必须是 1–65535 之间的整数。")
        else:
            if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
                raise ValueError(f"{key} 必须是有效文本。")
            value = value.strip()
        clean[key] = value
    config = PanelConfig(**clean)
    if not config.server_label or not config.region_label:
        raise ValueError("节点名称和地区不能为空。")
    if config.ssh_target:
        user, sep, host = config.ssh_target.rpartition("@")
        if sep and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
            raise ValueError("SSH 用户名格式不正确。")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host) and not _is_ipv6(host):
            raise ValueError("SSH 目标必须是别名、主机地址或 user@host，端口请另填。")
    if config.expected_exit_ip:
        try:
            clean["expected_exit_ip"] = str(ipaddress.ip_address(config.expected_exit_ip))
        except ValueError:
            raise ValueError("预期出口必须是 IPv4 或 IPv6 地址，或留空。") from None
    if len({config.local_api_port, config.local_web_port, config.local_socks_port}) != 3:
        raise ValueError("三个本地映射端口必须互不相同。")
    try:
        browser = config.browser_executable
    except (OSError, RuntimeError):
        raise ValueError("无法解析浏览器路径。") from None
    if browser is not None and not browser.is_absolute():
        raise ValueError("browser_path 必须是绝对路径，或留空。")
    return PanelConfig(**clean)


def _is_ipv6(host: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address) and "%" not in host
    except ValueError:
        return False


def config_path(project_root: Path = PROJECT_ROOT, user_dir: Path = APP_DATA_DIR) -> Path:
    user_file = user_dir / "config.json"
    project_file = project_root / "config.json"
    return project_file if not user_file.exists() and project_file.exists() else user_file


def load_config(path: Path | None = None) -> PanelConfig:
    path = config_path() if path is None else path
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return DEFAULT_CONFIG
    except (OSError, UnicodeError):
        raise ValueError("无法读取 config.json。") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError("config.json 不是有效的 JSON。") from None
    # Honor saved connection settings from versions with desktop launchers.
    if isinstance(data, dict):
        data = {key: value for key, value in data.items() if key not in _LEGACY_FIELDS}
    return validate_config(data)


def save_config(config: PanelConfig, path: Path | None = None) -> None:
    data = asdict(validate_config(asdict(config)))
    path = config_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def find_ssh_executable() -> str:
    system_ssh = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    return str(system_ssh) if system_ssh.is_file() else shutil.which("ssh") or "ssh"
