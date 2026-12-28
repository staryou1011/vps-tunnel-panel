"""Network probes, Win32 port ownership lookup, exit IP verification, and parallel diagnostics."""

from __future__ import annotations

import ctypes
import ipaddress
import os
import socket
import subprocess
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from typing import Any

import httpx

from app.config import (
    DEFAULT_CONFIG, EXIT_IP_ENDPOINTS, LOCAL_BIND_HOST, PanelConfig,
    URL_CHATGPT_WEB, URL_GEMINI_WEB, URL_OPENAI_API, find_ssh_executable,
)

from app.isolation import inspect_isolation_health

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def probe_tcp_port(port: int, host: str = LOCAL_BIND_HOST, timeout: float = 0.35) -> bool:
    """Return True if a TCP listener accepts connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def measure_vps_rtt(config: PanelConfig = DEFAULT_CONFIG, timeout: float = 3.0) -> int | None:
    """Measure TCP handshake time to the effective SSH host, without starting SSH."""
    if not config.configured:
        return None
    try:
        # ssh -G is local-only and resolves HostName for ~/.ssh/config aliases.
        proc = subprocess.run(
            [find_ssh_executable(), "-G", "-p", str(config.ssh_port), "--", config.ssh_target],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=timeout, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        options = dict(line.split(" ", 1) for line in proc.stdout.splitlines() if " " in line)
        if any(options.get(key, "none") != "none" for key in ("proxyjump", "proxycommand")):
            return None  # A direct handshake would not represent a routed SSH session.
        host = options.get("hostname")
        if not host:
            return None
        started = time.perf_counter()
        with socket.create_connection((host, config.ssh_port), timeout=timeout):
            return max(1, int(round((time.perf_counter() - started) * 1000)))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def _query_process_name(pid: int) -> str | None:
    """Return executable basename for a Windows PID using QueryFullProcessImageNameW."""
    if os.name != "nt" or pid <= 0:
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf_size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_size)):
            return os.path.basename(buf.value)
        return None
    finally:
        kernel32.CloseHandle(handle)


def get_listening_port_owners(ports: tuple[int, ...] | list[int]) -> dict[int, dict[str, Any]]:
    """Return {port: {'pid': int, 'name': str | None}} for local IPv4 TCP listeners on Windows."""
    target_ports = set(ports)
    result: dict[int, dict[str, Any]] = {}
    if os.name != "nt" or not target_ports:
        return result

    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    ERROR_INSUFFICIENT_BUFFER = 122

    class MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlpapi.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        wintypes.DWORD,
        wintypes.ULONG,
    ]
    iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD

    size = wintypes.DWORD(0)
    ret = iphlpapi.GetExtendedTcpTable(
        None,
        ctypes.byref(size),
        False,
        AF_INET,
        TCP_TABLE_OWNER_PID_LISTENER,
        0,
    )
    if ret != ERROR_INSUFFICIENT_BUFFER or size.value == 0:
        return result

    buf = (ctypes.c_byte * size.value)()
    ret = iphlpapi.GetExtendedTcpTable(
        ctypes.byref(buf),
        ctypes.byref(size),
        False,
        AF_INET,
        TCP_TABLE_OWNER_PID_LISTENER,
        0,
    )
    if ret != 0:
        return result

    num_entries = struct.unpack_from("<I", buf, 0)[0]
    row_size = ctypes.sizeof(MIB_TCPROW_OWNER_PID)
    offset = 4
    for _ in range(num_entries):
        if offset + row_size > size.value:
            break
        row = MIB_TCPROW_OWNER_PID.from_buffer_copy(buf, offset)
        offset += row_size
        local_port = socket.ntohs(row.dwLocalPort & 0xFFFF)
        if local_port not in target_ports:
            continue
        # Local address is network byte order; accept 127.0.0.1 or 0.0.0.0
        local_ip = socket.inet_ntoa(struct.pack("<I", row.dwLocalAddr))
        if local_ip in ("127.0.0.1", "0.0.0.0"):
            pid = int(row.dwOwningPid)
            result[local_port] = {
                "pid": pid,
                "name": _query_process_name(pid),
                "bind": local_ip,
            }
    return result


def inspect_tunnel_ports(
    managed_pid: int | None = None,
    active_probe: bool = False,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> list[dict[str, Any]]:
    """Inspect configured tunnel ports using local TCP table (zero-handshake by default).

    Set `active_probe=True` only for explicit diagnostics to additionally verify
    TCP connectability.
    """
    port_numbers = [spec.port for spec in config.ports]
    owners = get_listening_port_owners(port_numbers)
    items: list[dict[str, Any]] = []
    for spec in config.ports:
        owner = owners.get(spec.port)
        if active_probe:
            listening = probe_tcp_port(spec.port)
        elif os.name == "nt":
            listening = owner is not None
        else:
            listening = probe_tcp_port(spec.port)
        owner_pid = owner["pid"] if owner else None
        owner_name = owner["name"] if owner else None
        external_conflict = False
        if listening:
            if managed_pid is None:
                external_conflict = True
            elif owner_pid is not None and owner_pid != managed_pid:
                external_conflict = True
        items.append(
            {
                "key": spec.key,
                "port": spec.port,
                "label": spec.label,
                "remote_desc": spec.remote_desc,
                "listening": listening,
                "owner_pid": owner_pid,
                "owner_name": owner_name,
                "external_conflict": external_conflict,
            }
        )
    return items


def _normalize_ip(raw_text: str) -> str | None:
    candidate = raw_text.strip().splitlines()[0].strip() if raw_text.strip() else ""
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def evaluate_exit_ip(
    observed_ip: str | None,
    expected_ip: str = "",
    source: str | None = None,
    latency_ms: int | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Compare observed exit IP only when an expected address is configured."""
    if error and not observed_ip:
        return {
            "status": "error",
            "matched": False,
            "ip": None,
            "expected_ip": expected_ip,
            "source": source,
            "latency_ms": latency_ms,
            "badge": "出口探测失败",
            "message": error,
        }

    if not observed_ip:
        return {
            "status": "offline",
            "matched": False,
            "ip": None,
            "expected_ip": expected_ip,
            "source": source,
            "latency_ms": latency_ms,
            "badge": "隧道未连接",
            "message": "尚未检测到 SOCKS5 出口",
        }

    normalized = _normalize_ip(observed_ip)
    if normalized is None:
        return {
            "status": "error",
            "matched": False,
            "ip": observed_ip,
            "expected_ip": expected_ip,
            "source": source,
            "latency_ms": latency_ms,
            "badge": "出口响应异常",
            "message": f"无法解析返回 IP：{observed_ip[:40]}",
        }

    if not expected_ip:
        return {
            "status": "observed", "matched": False, "ip": normalized, "expected_ip": "",
            "source": source, "latency_ms": latency_ms, "badge": "出口已测量",
            "message": f"实测出口 {normalized}（未设置预期地址）",
        }

    if normalized == _normalize_ip(expected_ip):
        return {
            "status": "matched",
            "matched": True,
            "ip": normalized,
            "expected_ip": expected_ip,
            "source": source,
            "latency_ms": latency_ms,
            "badge": "出口一致",
            "message": f"真实出口 {normalized}，与预期地址一致",
        }

    return {
        "status": "mismatch",
        "matched": False,
        "ip": normalized,
        "expected_ip": expected_ip,
        "source": source,
        "latency_ms": latency_ms,
        "badge": "出口不一致",
        "message": f"实测出口 {normalized}，与预期 IP ({expected_ip}) 不符！请检查本地代理或分流。",
    }


def check_exit_ip_via_socks5(
    config: PanelConfig = DEFAULT_CONFIG,
    endpoints: tuple[str, ...] = EXIT_IP_ENDPOINTS,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Query public IP echo services strictly through the local SOCKS5H proxy."""
    expected_ip = config.expected_exit_ip
    if not probe_tcp_port(config.local_socks_port):
        return evaluate_exit_ip(None, expected_ip=expected_ip, error=f"{config.local_socks_port} SOCKS5 端口未监听")

    last_error = "所有出口 IP 检测节点均无响应"
    with httpx.Client(
        proxy=config.socks_remote_dns_url,
        trust_env=False,
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        headers={"User-Agent": BROWSER_USER_AGENT},
    ) as client:
        for url in endpoints:
            started = time.perf_counter()
            try:
                resp = client.get(url)
                elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
                if resp.status_code == 200:
                    ip_str = _normalize_ip(resp.text)
                    if ip_str:
                        return evaluate_exit_ip(
                            ip_str,
                            expected_ip=expected_ip,
                            source=url,
                            latency_ms=elapsed_ms,
                        )
                    last_error = f"{url} 返回非 IP 内容"
                else:
                    last_error = f"{url} 返回 HTTP {resp.status_code}"
            except Exception as exc:
                last_error = f"{url} 探测失败：{exc.__class__.__name__}"

    return evaluate_exit_ip(None, expected_ip=expected_ip, error=last_error)


def _probe_http_via_socks5(
    name: str,
    url: str,
    proxy_url: str = DEFAULT_CONFIG.socks_remote_dns_url,
    timeout: float = 10.0,
    accept_statuses: tuple[int, ...] = (200,),
    allow_unauthorized_api: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with httpx.Client(
            proxy=proxy_url,
            trust_env=False,
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={
                "User-Agent": BROWSER_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        ) as client:
            resp = client.get(url)
            elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
            code = resp.status_code
            ok = code in accept_statuses
            detail = f"HTTP {code} ({elapsed_ms} ms)"
            if allow_unauthorized_api and code == 401:
                ok = True
                detail = f"HTTP 401 鉴权可达 · 无地区封锁 ({elapsed_ms} ms)"
            elif code == 403 and "unsupported_country" in resp.text.lower():
                ok = False
                detail = f"HTTP 403 地区受限 ({elapsed_ms} ms)"
            elif not ok and code == 403:
                detail = f"HTTP 403 站点拦截/质询 ({elapsed_ms} ms)"
            return {
                "id": name,
                "url": url,
                "ok": ok,
                "status": "ok" if ok else "warn",
                "http_status": code,
                "latency_ms": elapsed_ms,
                "detail": detail,
            }
    except Exception as exc:
        elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        return {
            "id": name,
            "url": url,
            "ok": False,
            "status": "error",
            "http_status": None,
            "latency_ms": elapsed_ms,
            "detail": f"连接失败：{exc.__class__.__name__}",
        }


def _probe_local_http(check_id: str, label: str, port: int, url: str, timeout: float = 4.0) -> dict[str, Any]:
    started = time.perf_counter()
    if not probe_tcp_port(port):
        return {
            "id": check_id,
            "label": label,
            "url": url,
            "ok": False,
            "status": "error",
            "http_status": None,
            "latency_ms": None,
            "detail": f"本地端口 {port} 未监听",
        }
    try:
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout), follow_redirects=True) as client:
            resp = client.get(url)
            elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
            # Magpie API root or Web may return 200/401/404 when healthy and serving HTTP
            ok = resp.status_code < 500
            return {
                "id": check_id,
                "label": label,
                "url": url,
                "ok": ok,
                "status": "ok" if ok else "warn",
                "http_status": resp.status_code,
                "latency_ms": elapsed_ms,
                "detail": f"端口存活 · HTTP {resp.status_code} ({elapsed_ms} ms)",
            }
    except Exception as exc:
        elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        return {
            "id": check_id,
            "label": label,
            "url": url,
            "ok": False,
            "status": "warn",
            "http_status": None,
            "latency_ms": elapsed_ms,
            "detail": f"端口监听但 HTTP 无响应：{exc.__class__.__name__}",
        }


def run_full_diagnostics(
    tunnel_running: bool,
    managed_pid: int | None = None,
    *, config: PanelConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Run all tunnel, exit IP, target service, and Magpie checks in parallel."""
    started = time.perf_counter()
    ports = inspect_tunnel_ports(managed_pid=managed_pid, active_probe=True, config=config)
    all_ports_up = all(p["listening"] for p in ports)
    socks_up = tunnel_running and any(
        p["key"] == "socks5" and p["listening"] and not p["external_conflict"] for p in ports
    )

    def _tunnel_item() -> dict[str, Any]:
        up_list = [str(p["port"]) for p in ports if p["listening"]]
        down_list = [str(p["port"]) for p in ports if not p["listening"]]
        rtt = measure_vps_rtt(config=config)
        rtt_text = f" · RTT {rtt} ms" if rtt is not None else ""
        if all_ports_up and tunnel_running:
            return {
                "id": "tunnel",
                "label": "SSH 隧道与端口",
                "ok": True,
                "status": "ok",
                "latency_ms": rtt,
                "detail": f"3/3 端口在线 ({', '.join(up_list)}){rtt_text}",
            }
        if all_ports_up and not tunnel_running:
            return {
                "id": "tunnel",
                "label": "SSH 隧道与端口",
                "ok": True,
                "status": "warn",
                "latency_ms": rtt,
                "detail": f"端口已监听（外部进程占用）{rtt_text}",
            }
        return {
            "id": "tunnel",
            "label": "SSH 隧道与端口",
            "ok": False,
            "status": "error",
            "latency_ms": rtt,
            "detail": f"缺失端口：{', '.join(down_list) if down_list else '隧道未启动'}{rtt_text}",
        }

    with ThreadPoolExecutor(max_workers=7, thread_name_prefix="diag") as pool:
        fut_tunnel = pool.submit(_tunnel_item)
        fut_exit = pool.submit(check_exit_ip_via_socks5, config=config) if socks_up else None
        fut_gemini = (
            pool.submit(_probe_http_via_socks5, "gemini_web", URL_GEMINI_WEB, proxy_url=config.socks_remote_dns_url)
            if socks_up
            else None
        )
        fut_chatgpt = (
            pool.submit(_probe_http_via_socks5, "chatgpt_web", URL_CHATGPT_WEB, proxy_url=config.socks_remote_dns_url)
            if socks_up
            else None
        )
        fut_openai = (
            pool.submit(
                _probe_http_via_socks5,
                "openai_api",
                URL_OPENAI_API,
                proxy_url=config.socks_remote_dns_url,
                accept_statuses=(200, 401),
                allow_unauthorized_api=True,
            )
            if socks_up
            else None
        )
        fut_magpie_web = pool.submit(_probe_local_http, "magpie_web", f"Magpie Web ({config.local_web_port})", config.local_web_port, config.web_url)
        fut_magpie_api = pool.submit(_probe_local_http, "magpie_api", f"Magpie API ({config.local_api_port})", config.local_api_port, config.api_url)

        tunnel_res = fut_tunnel.result()
        exit_res = fut_exit.result() if fut_exit else evaluate_exit_ip(
            None, expected_ip=config.expected_exit_ip, error="本面板的 SOCKS5 未监听",
        )
        gemini_res = (
            fut_gemini.result()
            if fut_gemini
            else {"id": "gemini_web", "ok": False, "status": "error", "http_status": None, "latency_ms": None, "detail": "SOCKS5 未监听"}
        )
        chatgpt_res = (
            fut_chatgpt.result()
            if fut_chatgpt
            else {"id": "chatgpt_web", "ok": False, "status": "error", "http_status": None, "latency_ms": None, "detail": "SOCKS5 未监听"}
        )
        openai_res = (
            fut_openai.result()
            if fut_openai
            else {"id": "openai_api", "ok": False, "status": "error", "http_status": None, "latency_ms": None, "detail": "SOCKS5 未监听"}
        )
        magpie_web_res = fut_magpie_web.result()
        magpie_api_res = fut_magpie_api.result()

    isolation_report = inspect_isolation_health()

    items = [
        tunnel_res,
        {
            "id": "exit_ip",
            "label": "VPS 真实出口核验",
            "ok": (exit_res["status"] in ("matched", "observed")),
            "status": "ok" if (exit_res["status"] in ("matched", "observed")) else "error",
            "latency_ms": exit_res["latency_ms"],
            "detail": exit_res["message"],
        },
        {
            "id": "gemini_web",
            "label": "Gemini 网页 (gemini.google.com)",
            "ok": gemini_res["ok"],
            "status": gemini_res["status"],
            "http_status": gemini_res["http_status"],
            "latency_ms": gemini_res["latency_ms"],
            "detail": gemini_res["detail"],
        },
        {
            "id": "chatgpt_web",
            "label": "ChatGPT 网页 (chatgpt.com)",
            "ok": chatgpt_res["ok"],
            "status": chatgpt_res["status"],
            "http_status": chatgpt_res["http_status"],
            "latency_ms": chatgpt_res["latency_ms"],
            "detail": chatgpt_res["detail"],
        },
        {
            "id": "openai_api",
            "label": "OpenAI API (api.openai.com)",
            "ok": openai_res["ok"],
            "status": openai_res["status"],
            "http_status": openai_res["http_status"],
            "latency_ms": openai_res["latency_ms"],
            "detail": openai_res["detail"],
        },
        magpie_web_res,
        magpie_api_res,
        *isolation_report["items"],
    ]

    required = [item for item in items if not item.get("optional")]
    passed = sum(item["ok"] for item in required)
    total = len(required)
    total_ms = max(1, int(round((time.perf_counter() - started) * 1000)))

    return {
        "ok": passed == total,
        "passed": passed,
        "total": total,
        "duration_ms": total_ms,
        "timestamp": time.strftime("%H:%M:%S"),
        "exit_ip": exit_res,
        "isolation": isolation_report,
        "items": items,
    }
