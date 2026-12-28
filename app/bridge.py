"""pywebview JS <-> Python API bridge, state aggregator, and ring-buffer logger."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from app import __version__
from app.config import (
    BROWSER_PROFILE_DIR, CODEX_MAGPIE_DIR, CODEX_OFFICIAL_DIR, DEFAULT_CONFIG,
    PROJECT_ROOT, PanelConfig, URL_CHATGPT_WEB, URL_GEMINI_WEB,
    config_path, load_config, save_config, validate_config,
)
from app.icons import StatusKind
from app.isolation import inspect_isolation_health
from app.launchers import (
    copy_to_clipboard,
    detect_antigravity_paths,
    detect_browser,
    detect_codex_desktop_paths,
    detect_gemini_paths,
    launch_antigravity_desktop,
    launch_codex_desktop,
    launch_gemini_desktop,
    launch_isolated_browser,
    list_running_pids_by_name,
    open_magpie_web,
)
from app.network import (
    check_exit_ip_via_socks5,
    evaluate_exit_ip,
    inspect_tunnel_ports,
    measure_vps_rtt,
    run_full_diagnostics,
)
from app.tunnel import TunnelManager


class PanelBridge:
    """Backend controller exposed to WebView JS as `window.pywebview.api`."""

    def __init__(
        self,
        tunnel: TunnelManager | None = None,
        on_status_visual: Callable[[StatusKind, str], None] | None = None,
        on_minimize_to_tray: Callable[[], None] | None = None,
        is_window_visible: Callable[[], bool] | None = None,
        enable_background_poller: bool = True,
        rtt_poll_interval_sec: float = 60.0,
        settings_path: Path | None = None,
        config: PanelConfig | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._settings_lock = threading.Lock()
        self._settings_path = settings_path if settings_path is not None else config_path()
        self._settings_error = ""
        try:
            self._config = config or (tunnel.config if tunnel else load_config(self._settings_path))
        except ValueError as exc:
            self._config = DEFAULT_CONFIG
            self._settings_error = str(exc)
        self._isolation_lock = threading.Lock()
        self._isolation_cache: tuple[PanelConfig, float, dict[str, Any]] | None = None
        self._logs: deque[dict[str, str]] = deque(maxlen=250)
        self._on_status_visual = on_status_visual
        self._on_minimize_to_tray = on_minimize_to_tray
        self._is_window_visible = is_window_visible or (lambda: True)
        self._rtt_poll_interval_sec = float(rtt_poll_interval_sec)
        self._js_notify: Callable[[str], None] | None = None

        self._rtt_ms: int | None = None
        self._last_rtt_check_ts: float = 0.0
        self._ports: list[dict[str, Any]] = []
        self._exit_ip: dict[str, Any] = evaluate_exit_ip(None, expected_ip=self._config.expected_exit_ip)
        self._exit_checking: bool = False
        self._exit_check_lock = threading.Lock()
        self._explicit_tunnel_ops: int = 0
        self._diag_running: bool = False
        self._last_diag: dict[str, Any] | None = None
        self._last_exit_check_ts: float = 0.0
        self._stop_poller = threading.Event()
        self._poller_thread: threading.Thread | None = None

        self.tunnel = tunnel or TunnelManager(
            config=self._config,
            on_state_change=self._handle_tunnel_state_change,
            on_log=self.append_log,
        )

        self.append_log("INFO", "VPS Tunnel Panel 已就绪")
        if self._settings_error:
            self.append_log("WARN", self._settings_error)
        self._refresh_probes(check_rtt=self._is_window_visible(), active_probe=False)

        if enable_background_poller:
            self._poller_thread = threading.Thread(
                target=self._poll_loop,
                name="panel-status-poller",
                daemon=True,
            )
            self._poller_thread.start()

    def attach_js_notifier(self, fn: Callable[[str], None]) -> None:
        """Attach a callback that executes a JS snippet in the WebView."""
        self._js_notify = fn

    def append_log(self, level: str, message: str) -> None:
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "level": level.upper(),
            "message": message,
        }
        with self._lock:
            self._logs.append(entry)
        self._notify_frontend("log")

    def _notify_frontend(self, event_name: str, payload: dict[str, Any] | None = None) -> None:
        notifier = self._js_notify
        if notifier is None:
            return
        data = json.dumps({"event": event_name, "payload": payload or {}}, ensure_ascii=False)
        try:
            notifier(f"window.__onPanelEvent && window.__onPanelEvent({data});")
        except Exception:
            pass

    def _handle_tunnel_state_change(self, snap: dict[str, Any]) -> None:
        state = snap.get("state", "disconnected")
        with self._lock:
            if state == "disconnected":
                self._exit_ip = evaluate_exit_ip(None, expected_ip=self._config.expected_exit_ip)
                self._exit_checking = False
            in_explicit_op = self._explicit_tunnel_ops > 0
        self._refresh_probes(check_rtt=False, active_probe=False)
        self._update_tray_visual()
        self._notify_frontend("state")
        # Only spawn background exit-IP verification for automatic reconnects;
        # explicit start_tunnel()/restart_tunnel() performs a single verification itself.
        if state == "connected" and not in_explicit_op:
            threading.Thread(target=self.refresh_exit_ip, daemon=True).start()

    def _update_tray_visual(self) -> None:
        cb = self._on_status_visual
        if cb is None:
            return
        snap = self.tunnel.snapshot()
        state = snap["state"]
        with self._lock:
            exit_ip = dict(self._exit_ip)

        if state == "connected":
            if exit_ip.get("status") == "mismatch":
                cb("warning", f"出口异常 ({exit_ip.get('ip')})")
            elif exit_ip.get("matched"):
                cb("connected", f"已连接 · {exit_ip.get('ip')}")
            else:
                cb("connected", "隧道在线")
        elif state in ("connecting", "reconnecting"):
            cb("connecting", "正在连接...")
        elif state == "error":
            cb("error", "连接异常")
        else:
            cb("disconnected", "未连接")

    def _refresh_probes(self, check_rtt: bool = False, active_probe: bool = False) -> None:
        config = self._config
        ports = inspect_tunnel_ports(managed_pid=self.tunnel.pid, active_probe=active_probe, config=config)
        rtt = measure_vps_rtt(config=config) if check_rtt and config.configured else None
        with self._lock:
            if config is not self._config:
                return
            self._ports = ports
            if check_rtt:
                self._rtt_ms = rtt
                self._last_rtt_check_ts = time.monotonic()

    def _poll_once(self) -> None:
        """Single background poll step: zero-handshake local port scan + visibility-gated RTT."""
        visible = bool(self._is_window_visible())
        now = time.monotonic()
        with self._lock:
            rtt_due = visible and (
                self._last_rtt_check_ts == 0 or (now - self._last_rtt_check_ts >= self._rtt_poll_interval_sec)
            )
            exit_due = (
                visible
                and self.tunnel.state == "connected"
                and (now - self._last_exit_check_ts >= 60.0)
            )

        self._refresh_probes(check_rtt=rtt_due, active_probe=False)
        if exit_due:
            self.refresh_exit_ip()
        self._update_tray_visual()

    def _poll_loop(self) -> None:
        while not self._stop_poller.wait(2.5):
            self._poll_once()

    def shutdown(self) -> None:
        self._stop_poller.set()
        self.tunnel.dispose()

    # ----- Exposed API methods for WebView JS -----

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return {"config": asdict(self._config), "error": self._settings_error}

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        if not self._settings_lock.acquire(blocking=False):
            return {"ok": False, "message": "连接操作正在进行，请稍后保存。"}
        try:
            try:
                new_config = validate_config(values)
                save_config(new_config, self._settings_path)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            except OSError:
                return {"ok": False, "message": "无法保存 config.json，请检查目录写权限。"}
            reconnect = new_config.tunnel_options != self._config.tunnel_options and self.tunnel.is_active
            if reconnect:
                self.tunnel.stop()
            self.tunnel.set_config(new_config)
            with self._lock:
                old = self._config
                self._config = new_config
                self._settings_error = ""
                if old.tunnel_options != new_config.tunnel_options:
                    self._exit_ip = evaluate_exit_ip(None, expected_ip=new_config.expected_exit_ip)
                    self._rtt_ms = None
                    self._last_rtt_check_ts = 0
                elif old.expected_exit_ip != new_config.expected_exit_ip:
                    self._exit_ip = evaluate_exit_ip(
                        self._exit_ip.get("ip"), expected_ip=new_config.expected_exit_ip,
                        source=self._exit_ip.get("source"), latency_ms=self._exit_ip.get("latency_ms"),
                    )
                self._last_diag = None
            self._refresh_probes()
            self._update_tray_visual()
            message = "设置已保存。旧隧道已停止，请重新连接并重新打开代理应用。" if reconnect else "设置已保存。"
            self.append_log("INFO", message)
            self._notify_frontend("state")
            return {"ok": True, "message": message, "needs_reconnect": reconnect}
        finally:
            self._settings_lock.release()

    def _isolation(self, config: PanelConfig, *, force: bool = False) -> dict[str, Any]:
        with self._isolation_lock:
            cached = self._isolation_cache
            if not force and cached and cached[0] is config and time.monotonic() < cached[1]:
                return cached[2]
            report = inspect_isolation_health(config=config)
            self._isolation_cache = (config, time.monotonic() + 5.0, report)
            return report

    def get_state(self) -> dict[str, Any]:
        """Return full reactive snapshot for the frontend UI."""
        snap = self.tunnel.snapshot()
        config = self._config
        gemini = detect_gemini_paths(config=config)
        gemini["running"] = bool(list_running_pids_by_name("Gemini.exe"))
        antigravity = detect_antigravity_paths(config=config)
        antigravity["running"] = bool(list_running_pids_by_name("Antigravity.exe"))
        codex_desktop = detect_codex_desktop_paths(config=config)
        codex_desktop["running"] = bool(list_running_pids_by_name("ChatGPT.exe"))
        browser = detect_browser(config=config)
        isolation = self._isolation(config)

        with self._lock:
            return {
                "version": __version__,
                "vps": {
                    "alias": config.ssh_target,
                    "server_label": config.server_label,
                    "configured": config.configured,
                    "settings_error": self._settings_error,
                    "expected_exit_ip": config.expected_exit_ip,
                    "location": config.region_label,
                    "rtt_ms": self._rtt_ms,
                },
                "tunnel": snap,
                "ports": list(self._ports),
                "exit_ip": dict(self._exit_ip),
                "exit_checking": self._exit_checking,
                "isolation": isolation,
                "paths": {
                    "codex_official": str(config.path("codex_official_dir", CODEX_OFFICIAL_DIR)),
                    "codex_magpie": str(config.path("codex_magpie_dir", CODEX_MAGPIE_DIR)),
                    "gemini_home": str(Path.home() / ".gemini"),
                    "agy_cmd": str(PROJECT_ROOT / "scripts" / "agy-proxy.cmd"),
                    "codex_cmd": str(PROJECT_ROOT / "scripts" / "codex-magpie.cmd"),
                },
                "apps": {
                    "gemini": gemini,
                    "antigravity": antigravity,
                    "codex_desktop": codex_desktop,
                    "browser": browser,
                    "browser_profile_dir": str(BROWSER_PROFILE_DIR),
                    "socks_url": config.socks_remote_dns_url,
                    "socks_port": config.local_socks_port,
                    "magpie": {
                        "web_url": config.web_url,
                        "api_url": config.api_url,
                        "api_v1_url": config.api_v1_url,
                    },
                },
                "diagnostics": {
                    "running": self._diag_running,
                    "last": self._last_diag,
                },
                "logs": list(self._logs),
            }

    def start_tunnel(self) -> dict[str, Any]:
        with self._lock:
            self._explicit_tunnel_ops += 1
        try:
            with self._settings_lock:
                res = self.tunnel.start()
            self._refresh_probes(check_rtt=bool(res.get("ok")), active_probe=False)
            if res.get("ok"):
                self.refresh_exit_ip()
            self._update_tray_visual()
            self._notify_frontend("state")
            return res
        finally:
            with self._lock:
                self._explicit_tunnel_ops = max(0, self._explicit_tunnel_ops - 1)

    def stop_tunnel(self) -> dict[str, Any]:
        res = self.tunnel.stop()
        with self._lock:
            self._exit_ip = evaluate_exit_ip(None, expected_ip=self._config.expected_exit_ip)
            self._exit_checking = False
        self._refresh_probes(check_rtt=False, active_probe=False)
        self._update_tray_visual()
        self._notify_frontend("state")
        return res

    def restart_tunnel(self) -> dict[str, Any]:
        with self._lock:
            self._explicit_tunnel_ops += 1
        try:
            with self._settings_lock:
                res = self.tunnel.restart()
            self._refresh_probes(check_rtt=bool(res.get("ok")), active_probe=False)
            if res.get("ok"):
                self.refresh_exit_ip()
            self._update_tray_visual()
            self._notify_frontend("state")
            return res
        finally:
            with self._lock:
                self._explicit_tunnel_ops = max(0, self._explicit_tunnel_ops - 1)

    def set_auto_reconnect(self, enabled: bool) -> dict[str, Any]:
        val = self.tunnel.set_auto_reconnect(bool(enabled))
        return {"ok": True, "auto_reconnect": val}

    def refresh_exit_ip(self, include_rtt: bool = False) -> dict[str, Any]:
        with self._exit_check_lock:
            config = self._config
            before = self.tunnel.pid
            with self._lock:
                self._exit_checking = True
            self._notify_frontend("state")

            try:
                if include_rtt:
                    self._refresh_probes(check_rtt=True, active_probe=False)
                result = (
                    check_exit_ip_via_socks5(config=config) if before is not None
                    else evaluate_exit_ip(None, expected_ip=config.expected_exit_ip)
                )
                with self._lock:
                    if config is not self._config or before != self.tunnel.pid:
                        return {"ok": False, "message": "连接状态已变化，请重新检测。"}
                    self._exit_ip = result
                    self._last_exit_check_ts = time.monotonic()
                if result["matched"]:
                    self.append_log("OK", f"出口核验通过：{result['ip']} ({result['latency_ms']} ms)")
                elif result["status"] == "observed":
                    self.append_log("INFO", result["message"])
                elif result["status"] == "mismatch":
                    self.append_log("ERR", result["message"])
                elif result["status"] != "offline":
                    self.append_log("WARN", f"出口核验未通过：{result['message']}")
                return {"ok": result["status"] in ("observed", "matched"), "exit_ip": result}
            finally:
                with self._lock:
                    self._exit_checking = False
                self._update_tray_visual()
                self._notify_frontend("state")

    def run_diagnostics(self) -> dict[str, Any]:
        with self._lock:
            if self._diag_running:
                return {"ok": False, "message": "自检正在进行中"}
            self._diag_running = True
        self.append_log("INFO", "开始执行全面自检...")
        self._notify_frontend("diag_start")

        try:
            self._refresh_probes(check_rtt=True, active_probe=True)
            config = self._config
            report = run_full_diagnostics(
                tunnel_running=self.tunnel.is_running,
                managed_pid=self.tunnel.pid, config=config,
            )
            with self._lock:
                if config is not self._config:
                    return {"ok": False, "message": "配置已变化，请重新自检。"}
                self._last_diag = report
                if report.get("exit_ip"):
                    self._exit_ip = report["exit_ip"]
                    self._last_exit_check_ts = time.monotonic()
            level = "OK" if report["ok"] else "WARN"
            self.append_log(
                level,
                f"全面自检完成：{report['passed']}/{report['total']} 项通过（耗时 {report['duration_ms']} ms）",
            )
            return {"ok": True, "report": report}
        finally:
            with self._lock:
                self._diag_running = False
            self._update_tray_visual()
            self._notify_frontend("diag_done")

    def _socks_ready(self) -> bool:
        self._refresh_probes(check_rtt=False, active_probe=False)
        with self._lock:
            for p in self._ports:
                if p["key"] == "socks5" and p["listening"] and not p["external_conflict"]:
                    return True
        return False

    def launch_gemini(self, auto_start_tunnel: bool = False, mode: str = "app_window") -> dict[str, Any]:
        """Launch Gemini via VPS SOCKS5.

        mode="app_window": Recommended zero-TUN standalone Gemini App window via isolated Chrome/Edge.
        mode="native": Launch native Gemini.exe with SOCKS5H env vars (noting v1.29.3 CLI guard).
        """
        if not self._socks_ready():
            if not auto_start_tunnel:
                return {
                    "ok": False,
                    "needs_tunnel": True,
                    "message": "VPS 直连隧道尚未开启，请先启动隧道或选择「启动隧道并打开」。",
                }
            start_res = self.start_tunnel()
            if not start_res.get("ok"):
                return {
                    "ok": False,
                    "message": f"自动启动隧道失败：{start_res.get('message', '未知错误')}",
                }

        if mode == "app_window":
            res = launch_isolated_browser(url=f"{URL_GEMINI_WEB}/app", app_mode=True, config=self._config)
            if res.get("ok"):
                self.append_log("OK", f"已以 VPS 出口独立 App 窗口打开 Gemini（PID {res.get('pid')}，SOCKS5）")
            else:
                self.append_log("ERR", res.get("message", "Gemini App 窗口启动失败"))
            return res

        res = launch_gemini_desktop(config=self._config)
        if res.get("ok"):
            self.append_log("OK", f"已启动原生 Gemini 桌面端（PID {res.get('pid')}）")
            if res.get("warning"):
                self.append_log("WARN", res["warning"])
        else:
            self.append_log("ERR", res.get("message", "Gemini 启动失败"))
        return res

    def launch_antigravity(self, auto_start_tunnel: bool = False) -> dict[str, Any]:
        """Launch Antigravity Desktop routed through VPS SOCKS5."""
        if not self._socks_ready():
            if not auto_start_tunnel:
                return {
                    "ok": False,
                    "needs_tunnel": True,
                    "message": "VPS 直连隧道尚未开启，请先启动隧道或选择「启动隧道并打开」。",
                }
            start_res = self.start_tunnel()
            if not start_res.get("ok"):
                return {
                    "ok": False,
                    "message": f"自动启动隧道失败：{start_res.get('message', '未知错误')}",
                }

        res = launch_antigravity_desktop(config=self._config)
        if res.get("ok"):
            self.append_log("OK", f"已启动 Antigravity VPS 直连（PID {res.get('pid')}，SOCKS5）")
            if res.get("warning"):
                self.append_log("WARN", res["warning"])
        else:
            self.append_log("ERR", res.get("message", "Antigravity 启动失败"))
        return res

    def launch_codex_desktop(self, auto_start_tunnel: bool = False) -> dict[str, Any]:
        """Launch Codex Desktop (Skydive MSIX) preserving official ~/.codex login."""
        if not self._socks_ready():
            if not auto_start_tunnel:
                return {
                    "ok": False,
                    "needs_tunnel": True,
                    "message": "VPS 直连隧道尚未开启，请先启动隧道或选择「启动隧道并打开」。",
                }
            start_res = self.start_tunnel()
            if not start_res.get("ok"):
                return {
                    "ok": False,
                    "message": f"自动启动隧道失败：{start_res.get('message', '未知错误')}",
                }

        res = launch_codex_desktop(config=self._config)
        if res.get("ok"):
            self.append_log("OK", f"已启动 Codex 桌面端（Skydive · PID {res.get('pid')}，官方登录目录）")
            if res.get("warning"):
                self.append_log("WARN", res["warning"])
        else:
            self.append_log("ERR", res.get("message", "Codex 桌面端启动失败"))
        return res

    def refresh_isolation(self) -> dict[str, Any]:
        """Re-run read-only three-party isolation health verification."""
        report = self._isolation(self._config, force=True)
        level = "OK" if report["ok"] else "WARN"
        self.append_log(level, f"三方隔离核验：{report['summary']}")
        self._notify_frontend("state")
        return {"ok": report["ok"], "isolation": report}

    def launch_browser(self, target: str = "blank", auto_start_tunnel: bool = False) -> dict[str, Any]:
        if not self._socks_ready():
            if not auto_start_tunnel:
                return {
                    "ok": False,
                    "needs_tunnel": True,
                    "message": "VPS 直连隧道尚未开启，请先启动隧道或选择「启动隧道并打开」。",
                }
            start_res = self.start_tunnel()
            if not start_res.get("ok"):
                return {
                    "ok": False,
                    "message": f"自动启动隧道失败：{start_res.get('message', '未知错误')}",
                }

        url_map = {
            "gemini": URL_GEMINI_WEB,
            "chatgpt": URL_CHATGPT_WEB,
            "blank": None,
        }
        url = url_map.get(target)
        res = launch_isolated_browser(url=url, config=self._config)
        if res.get("ok"):
            suffix = f" -> {url}" if url else ""
            self.append_log("OK", f"已启动独立 VPS 出口 {res.get('browser')}{suffix}")
        else:
            self.append_log("ERR", res.get("message", "独立浏览器启动失败"))
        return res

    def open_magpie_web(self) -> dict[str, Any]:
        res = open_magpie_web(config=self._config)
        if res.get("ok"):
            self.append_log("INFO", f"已打开 Magpie Web 后台：{res.get('url')}")
        else:
            self.append_log("ERR", res.get("message", "打开 Magpie Web 失败"))
        return res

    def copy_text(self, text: str, label: str = "") -> dict[str, Any]:
        ok = copy_to_clipboard(str(text))
        desc = label or str(text)
        if ok:
            self.append_log("INFO", f"已复制到剪贴板：{desc}")
            return {"ok": True, "message": f"已复制 {desc}"}
        return {"ok": False, "message": "剪贴板写入失败"}

    def clear_logs(self) -> dict[str, Any]:
        with self._lock:
            self._logs.clear()
        return {"ok": True}

    def minimize_to_tray(self) -> dict[str, Any]:
        if self._on_minimize_to_tray is not None:
            self._on_minimize_to_tray()
        return {"ok": True}
