"""Unit tests for SSH tunnel command construction, port conflicts, lifecycle, and cleanup."""

from __future__ import annotations

import io
import socket
import subprocess
import time
from typing import Any

from app.config import LOCAL_BIND_HOST, PanelConfig
from app.tunnel import CREATE_NO_WINDOW, TunnelManager, build_ssh_command


TEST_CONFIG = PanelConfig(ssh_target="test-host")


class _FakeProcess:
    def __init__(self, pid: int = 42424, exit_code: int | None = None, stderr_text: str = "") -> None:
        self.pid = pid
        self._exit_code = exit_code
        self.terminated = False
        self.killed = False
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(stderr_text.encode("utf-8"))

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        self._exit_code = 0

    def kill(self) -> None:
        self.killed = True
        self._exit_code = -9

    def wait(self, timeout: float | None = None) -> int:
        deadline = time.monotonic() + (timeout or 1.0)
        while self._exit_code is None and time.monotonic() < deadline:
            time.sleep(0.02)
        if self._exit_code is None:
            raise subprocess.TimeoutExpired(cmd="ssh", timeout=timeout or 1.0)
        return self._exit_code


def test_build_ssh_command_has_all_required_forwards_and_options() -> None:
    cmd = build_ssh_command(ssh_exe=r"C:\Windows\System32\OpenSSH\ssh.exe", config=TEST_CONFIG)
    assert cmd[0].endswith("ssh.exe")
    assert "-N" in cmd
    assert "-T" in cmd
    assert "BatchMode=yes" in cmd
    assert "ExitOnForwardFailure=yes" in cmd
    assert f"{LOCAL_BIND_HOST}:{TEST_CONFIG.local_api_port}:127.0.0.1:{TEST_CONFIG.remote_api_port}" in cmd
    assert f"{LOCAL_BIND_HOST}:{TEST_CONFIG.local_web_port}:127.0.0.1:{TEST_CONFIG.remote_web_port}" in cmd
    assert f"{LOCAL_BIND_HOST}:{TEST_CONFIG.local_socks_port}" in cmd
    assert cmd[-1] == TEST_CONFIG.ssh_target


def test_tunnel_start_uses_create_no_window_and_clean_stop(monkeypatch: Any) -> None:
    spawned: list[tuple[list[str], dict[str, Any]]] = []
    fake_proc = _FakeProcess(pid=55123)

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        spawned.append((cmd, kwargs))
        return fake_proc

    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: True)

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=_fake_popen)
    try:
        res = mgr.start(ready_timeout=2.0)
        assert res["ok"] is True
        assert mgr.state == "connected"
        assert mgr.pid == 55123
        assert len(spawned) == 1
        assert spawned[0][1].get("creationflags") == CREATE_NO_WINDOW

        stop_res = mgr.stop()
        assert stop_res["ok"] is True
        assert fake_proc.terminated is True
        assert mgr.state == "disconnected"
        assert mgr.pid is None
    finally:
        mgr.dispose()


def test_tunnel_refuses_start_when_port_externally_occupied(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "app.tunnel.inspect_tunnel_ports",
        lambda **kwargs: [
            {
                "key": "socks5",
                "port": 10808,
                "label": "10808 SOCKS5",
                "remote_desc": "动态VPS 出口代理",
                "listening": True,
                "owner_pid": 9999,
                "owner_name": "other_ssh.exe",
                "external_conflict": True,
            }
        ],
    )

    called = False

    def _should_not_spawn(*args: Any, **kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("Should not spawn ssh when port is conflicted")

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=_should_not_spawn)
    try:
        res = mgr.start(ready_timeout=1.0)
        assert res["ok"] is False
        assert called is False
        assert "10808" in res["message"]
        assert "other_ssh.exe" in res["message"]
        assert mgr.state == "error"
    finally:
        mgr.dispose()


def test_tunnel_handles_early_ssh_exit(monkeypatch: Any) -> None:
    fake_proc = _FakeProcess(pid=77123, exit_code=255, stderr_text="Permission denied (publickey).\n")
    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: False)

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=lambda *a, **kw: fake_proc)
    try:
        res = mgr.start(ready_timeout=1.0)
        assert res["ok"] is False
        assert "Permission denied" in res["message"]
        assert mgr.state == "error"
        assert mgr.pid is None
    finally:
        mgr.dispose()


def test_real_tcp_probe_against_ephemeral_socket() -> None:
    from app.network import probe_tcp_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        assert probe_tcp_port(port) is True
    assert probe_tcp_port(port) is False


def test_tunnel_concurrent_start_does_not_spawn_duplicate_process(monkeypatch: Any) -> None:
    import threading

    spawn_count = 0
    spawn_gate = threading.Event()
    ready_flag = threading.Event()
    fake_proc = _FakeProcess(pid=66100)

    def _slow_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        nonlocal spawn_count
        spawn_count += 1
        spawn_gate.set()
        return fake_proc

    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: ready_flag.is_set())

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=_slow_popen)
    results: list[dict[str, Any]] = []

    def _call_start() -> None:
        results.append(mgr.start(ready_timeout=3.0))

    try:
        t1 = threading.Thread(target=_call_start)
        t1.start()
        assert spawn_gate.wait(timeout=2.0)
        assert mgr.is_active is True

        # Second concurrent start while first is in connecting readiness loop
        t2 = threading.Thread(target=_call_start)
        t2.start()
        t2.join(timeout=1.0)
        assert not t2.is_alive()

        ready_flag.set()
        t1.join(timeout=3.0)
        assert spawn_count == 1
        assert len(results) == 2
        assert all(r["ok"] for r in results)
    finally:
        mgr.dispose()


def test_tunnel_stop_during_connecting_cancels_without_error_state(monkeypatch: Any) -> None:
    import threading

    started_evt = threading.Event()
    fake_proc = _FakeProcess(pid=66200)

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        started_evt.set()
        return fake_proc

    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: False)

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=_fake_popen)
    start_res: dict[str, Any] = {}

    def _run_start() -> None:
        start_res.update(mgr.start(ready_timeout=5.0))

    try:
        t = threading.Thread(target=_run_start)
        t.start()
        assert started_evt.wait(timeout=2.0)
        assert mgr.is_active is True

        stop_res = mgr.stop()
        t.join(timeout=3.0)
        assert stop_res["ok"] is True
        assert fake_proc.terminated is True
        assert mgr.state == "disconnected"
        assert mgr.is_active is False
        assert mgr.snapshot()["last_error"] is None
    finally:
        mgr.dispose()


def test_tunnel_is_active_true_in_reconnecting_and_emit_outside_lock(monkeypatch: Any) -> None:
    import threading

    mgr_ref: list[TunnelManager] = []
    cross_thread_ok = threading.Event()

    def _on_state(snap: dict[str, Any]) -> None:
        # Verify calling snapshot() from another thread inside callback never deadlocks
        if mgr_ref:
            t = threading.Thread(target=lambda: (mgr_ref[0].snapshot(), cross_thread_ok.set()))
            t.start()
            t.join(timeout=1.0)

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", on_state_change=_on_state)
    mgr_ref.append(mgr)
    try:
        with mgr._lock:
            mgr._state = "reconnecting"
        assert mgr.is_active is True
        assert mgr.snapshot()["active"] is True
        mgr.stop()
        assert cross_thread_ok.is_set()
        assert mgr.is_active is False
    finally:
        mgr.dispose()


def test_tunnel_fast_exit_joins_stderr_thread_to_capture_error(monkeypatch: Any) -> None:
    class _DelayedStderr:
        def __init__(self) -> None:
            self._emitted = False

        def readline(self) -> bytes:
            if not self._emitted:
                self._emitted = True
                time.sleep(0.05)
                return b"Host key verification failed.\n"
            return b""

        def close(self) -> None:
            pass

    proc = _FakeProcess(pid=66300, exit_code=255)
    proc.stderr = _DelayedStderr()  # type: ignore[assignment]

    monkeypatch.setattr("app.tunnel.inspect_tunnel_ports", lambda **kwargs: [])
    monkeypatch.setattr("app.tunnel.probe_tcp_port", lambda port, timeout=0.25: False)

    mgr = TunnelManager(config=TEST_CONFIG, ssh_exe="ssh.exe", popen_factory=lambda *a, **kw: proc)
    try:
        res = mgr.start(ready_timeout=1.0)
        assert res["ok"] is False
        assert "Host key verification failed" in res["message"]
    finally:
        mgr.dispose()
