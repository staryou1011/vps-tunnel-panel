"""Unit tests for PanelBridge API methods, state structure, and health/diagnostics routing."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from app.bridge import PanelBridge
from app.config import PanelConfig
from app.network import evaluate_exit_ip


TEST_CONFIG = PanelConfig(ssh_target="test-host", expected_exit_ip="203.0.113.10")


class _DummyTunnel:
    def __init__(self) -> None:
        self.running = False
        self.config = TEST_CONFIG
        self.auto_reconnect = True
        self._state = "disconnected"

    @property
    def state(self) -> str:
        return self._state

    @property
    def pid(self) -> int | None:
        return 12345 if self.running else None

    @property
    def is_running(self) -> bool:
        return self.running

    @property
    def is_active(self) -> bool:
        return self.running

    def set_config(self, config: PanelConfig) -> None:
        self.config = config

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self._state,
            "running": self.running,
            "pid": self.pid,
            "auto_reconnect": self.auto_reconnect,
            "last_error": None,
            "uptime_sec": 42 if self.running else 0,
            "reconnect_attempt": 0,
        }

    def start(self) -> dict[str, Any]:
        self.running = True
        self._state = "connected"
        return {"ok": True, "message": "SSH 隧道连接成功", "state": self.snapshot()}

    def stop(self) -> dict[str, Any]:
        self.running = False
        self._state = "disconnected"
        return {"ok": True, "message": "SSH 隧道已断开", "state": self.snapshot()}

    def restart(self) -> dict[str, Any]:
        self.stop()
        return self.start()

    def set_auto_reconnect(self, enabled: bool) -> bool:
        self.auto_reconnect = bool(enabled)
        return self.auto_reconnect

    def dispose(self) -> None:
        self.stop()


def test_bridge_state_diagnostics_and_launch_guards(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.bridge.inspect_tunnel_ports", lambda **kwargs: [
        {"key": "api", "port": 13425, "label": "13425 API", "remote_desc": "", "listening": False, "owner_pid": None, "owner_name": None, "external_conflict": False},
        {"key": "web", "port": 13430, "label": "13430 Web", "remote_desc": "", "listening": False, "owner_pid": None, "owner_name": None, "external_conflict": False},
        {"key": "socks5", "port": 10808, "label": "10808 SOCKS5", "remote_desc": "", "listening": False, "owner_pid": None, "owner_name": None, "external_conflict": False},
    ])
    monkeypatch.setattr("app.bridge.measure_vps_rtt", lambda **kwargs: 65)
    monkeypatch.setattr(
        "app.bridge.check_exit_ip_via_socks5",
        lambda **kwargs: evaluate_exit_ip("203.0.113.10", expected_ip=TEST_CONFIG.expected_exit_ip, latency_ms=110),
    )
    monkeypatch.setattr(
        "app.bridge.run_full_diagnostics",
        lambda **kwargs: {
            "ok": True,
            "passed": 8,
            "total": 8,
            "duration_ms": 380,
            "timestamp": "10:00:00",
            "exit_ip": evaluate_exit_ip("203.0.113.10", expected_ip=TEST_CONFIG.expected_exit_ip, latency_ms=110),
            "items": [],
        },
    )
    monkeypatch.setattr(
        "app.bridge.inspect_isolation_health",
        lambda **kwargs: {
            "ok": True,
            "passed": 3,
            "total": 3,
            "summary": "3/3 隔离健康",
            "codex_official": {"ok": True, "status": "ok", "auth_mode": "chatgpt", "detail": "ok"},
            "codex_magpie": {"ok": True, "status": "ok", "auth_configured": False, "detail": "ok"},
            "cc_switch": {"ok": True, "status": "ok", "active_takeovers": [], "detail": "ok"},
            "items": [],
            "diag_item": {"id": "isolation_health", "ok": True, "status": "ok", "detail": "3/3 隔离健康"},
        },
    )

    bridge = PanelBridge(tunnel=_DummyTunnel(), enable_background_poller=False)
    try:
        state = bridge.get_state()
        assert state["vps"]["expected_exit_ip"] == "203.0.113.10"
        assert state["vps"]["rtt_ms"] == 65
        assert state["tunnel"]["state"] == "disconnected"
        assert state["isolation"]["ok"] is True
        assert "antigravity" in state["apps"]
        assert "codex_desktop" in state["apps"]

        # Launching apps while tunnel is offline prompts to start tunnel
        g_res = bridge.launch_gemini(auto_start_tunnel=False)
        assert g_res["ok"] is False
        assert g_res["needs_tunnel"] is True

        ag_res = bridge.launch_antigravity(auto_start_tunnel=False)
        assert ag_res["ok"] is False
        assert ag_res["needs_tunnel"] is True

        cx_res = bridge.launch_codex_desktop(auto_start_tunnel=False)
        assert cx_res["ok"] is False
        assert cx_res["needs_tunnel"] is True

        b_res = bridge.launch_browser("gemini", auto_start_tunnel=False)
        assert b_res["ok"] is False
        assert b_res["needs_tunnel"] is True

        # Refresh isolation directly
        iso_res = bridge.refresh_isolation()
        assert iso_res["ok"] is True

        # Start tunnel + run diagnostics
        s_res = bridge.start_tunnel()
        assert s_res["ok"] is True
        d_res = bridge.run_diagnostics()
        assert d_res["ok"] is True
        assert d_res["report"]["passed"] == 8

        # Toggle auto-reconnect & clear logs
        r_res = bridge.set_auto_reconnect(False)
        assert r_res["auto_reconnect"] is False
        bridge.clear_logs()
        assert bridge.get_state()["logs"] == []
    finally:
        bridge.shutdown()


def test_bridge_poll_skips_rtt_when_hidden_in_tray_and_rate_limits_when_visible(monkeypatch: Any) -> None:
    rtt_calls = 0
    active_probe_flags: list[bool] = []
    visible = [False]

    def _fake_inspect(managed_pid: int | None = None, active_probe: bool = False, **kwargs: Any) -> list[dict[str, Any]]:
        active_probe_flags.append(active_probe)
        return []

    def _fake_rtt(**kwargs: Any) -> int:
        nonlocal rtt_calls
        rtt_calls += 1
        return 48

    monkeypatch.setattr("app.bridge.inspect_tunnel_ports", _fake_inspect)
    monkeypatch.setattr("app.bridge.measure_vps_rtt", _fake_rtt)

    bridge = PanelBridge(
        tunnel=_DummyTunnel(),
        is_window_visible=lambda: visible[0],
        enable_background_poller=False,
        rtt_poll_interval_sec=60.0,
    )
    try:
        # Hidden on startup + multiple tray polls -> zero RTT handshakes & zero active TCP probes
        assert rtt_calls == 0
        bridge._poll_once()
        bridge._poll_once()
        assert rtt_calls == 0
        assert all(flag is False for flag in active_probe_flags)

        # Window becomes visible -> triggers RTT once, then rate-limited within 60s
        visible[0] = True
        bridge._poll_once()
        assert rtt_calls == 1
        bridge._poll_once()
        assert rtt_calls == 1
    finally:
        bridge.shutdown()


def test_bridge_start_and_restart_trigger_single_exit_ip_check(monkeypatch: Any) -> None:
    import io
    import time
    from app.tunnel import TunnelManager

    class _MockProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self._rc: int | None = None
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def poll(self) -> int | None:
            return self._rc

        def terminate(self) -> None:
            self._rc = 0

        def wait(self, timeout: float | None = None) -> int:
            while self._rc is None:
                time.sleep(0.02)
            return self._rc

    exit_calls = 0
    next_pid = [90000]

    def _fake_exit_check(**kwargs: Any) -> dict[str, Any]:
        nonlocal exit_calls
        exit_calls += 1
        return evaluate_exit_ip("203.0.113.10", expected_ip=TEST_CONFIG.expected_exit_ip, latency_ms=95)

    def _fake_popen(*args: Any, **kwargs: Any) -> _MockProc:
        next_pid[0] += 1
        return _MockProc(next_pid[0])

    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: True)
    monkeypatch.setattr("app.bridge.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.bridge.measure_vps_rtt", lambda **kwargs: 55)
    monkeypatch.setattr("app.bridge.check_exit_ip_via_socks5", _fake_exit_check)

    bridge = PanelBridge(
        tunnel=None,
        config=TEST_CONFIG,
        is_window_visible=lambda: False,
        enable_background_poller=False,
    )
    bridge.tunnel._popen_factory = _fake_popen  # type: ignore[assignment]
    try:
        res1 = bridge.start_tunnel()
        assert res1["ok"] is True
        time.sleep(0.1)
        assert exit_calls == 1

        res2 = bridge.restart_tunnel()
        assert res2["ok"] is True
        time.sleep(0.1)
        assert exit_calls == 2
    finally:
        bridge.shutdown()


def test_bridge_save_updates_runtime_ports_and_cache(tmp_path, monkeypatch):
    checks = []
    monkeypatch.setattr("app.bridge.inspect_tunnel_ports", lambda **kw: [
        {"port": spec.port} for spec in kw["config"].ports
    ])
    monkeypatch.setattr("app.bridge.inspect_isolation_health", lambda **kw: (
        checks.append(kw["config"].api_v1_url) or {"ok": True, "summary": "fixture"}
    ))
    monkeypatch.setattr("app.bridge.measure_vps_rtt", lambda **kw: None)
    bridge = PanelBridge(tunnel=_DummyTunnel(), enable_background_poller=False,
                         settings_path=tmp_path / "config.json")
    try:
        bridge.get_state()
        bridge.get_state()
        assert len(checks) == 1
        bridge.refresh_isolation()
        assert len(checks) == 2
        bridge.tunnel.start()
        settings = asdict(TEST_CONFIG) | {"local_api_port": 15425, "remote_web_port": 3434}
        result = bridge.save_settings(settings)
        assert result["ok"] and result["needs_reconnect"]
        assert not bridge.tunnel.is_active
        state = bridge.get_state()
        assert state["ports"][0]["port"] == 15425
        assert state["apps"]["magpie"]["api_url"].endswith(":15425")
        assert bridge.tunnel.config.remote_web_port == 3434
        assert checks[-1].endswith(":15425/v1") and len(checks) == 3
        assert (tmp_path / "config.json").is_file()
    finally:
        bridge.shutdown()
