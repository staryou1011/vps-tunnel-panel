"""SSH tunnel subprocess lifecycle manager with zero-window launch, auto-reconnect, and clean teardown."""

from __future__ import annotations

import atexit
import os
import subprocess
import threading
import time
from typing import Any, Callable

from app.config import DEFAULT_CONFIG, LOCAL_BIND_HOST, PanelConfig, find_ssh_executable
from app.network import inspect_tunnel_ports, probe_tcp_port

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def build_ssh_command(
    ssh_exe: str | None = None,
    config: PanelConfig = DEFAULT_CONFIG,
) -> list[str]:
    """Construct the keyless SSH port-forwarding + dynamic SOCKS5 command."""
    exe = ssh_exe or find_ssh_executable()
    return [
        exe,
        "-p",
        str(config.ssh_port),
        "-N",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "TCPKeepAlive=yes",
        "-L",
        f"{LOCAL_BIND_HOST}:{config.local_api_port}:127.0.0.1:{config.remote_api_port}",
        "-L",
        f"{LOCAL_BIND_HOST}:{config.local_web_port}:127.0.0.1:{config.remote_web_port}",
        "-D",
        f"{LOCAL_BIND_HOST}:{config.local_socks_port}",
        "--",
        config.ssh_target,
    ]


class TunnelManager:
    """Manages the single panel-owned SSH tunnel process safely."""

    ACTIVE_STATES = ("connecting", "connected", "reconnecting")

    def __init__(
        self,
        ssh_exe: str | None = None,
        config: PanelConfig = DEFAULT_CONFIG,
        on_state_change: Callable[[dict[str, Any]], None] | None = None,
        on_log: Callable[[str, str], None] | None = None,
        popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
    ) -> None:
        self._ssh_exe = ssh_exe
        self._config = config
        self._on_state_change = on_state_change
        self._on_log = on_log
        self._popen_factory = popen_factory

        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._generation: int = 0
        self._process: subprocess.Popen | None = None
        self._state: str = "disconnected"  # disconnected | connecting | connected | reconnecting | error
        self._last_error: str | None = None
        self._auto_reconnect: bool = True
        self._manual_stop: bool = True
        self._connected_at: float | None = None
        self._reconnect_attempt: int = 0
        self._stop_event = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._disposed = False

        atexit.register(self._atexit_cleanup)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def pid(self) -> int | None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._process.pid
            return None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @property
    def is_active(self) -> bool:
        """True whenever tunnel is connected, connecting, or in reconnect backoff."""
        with self._lock:
            return self._state in self.ACTIVE_STATES or (
                self._process is not None and self._process.poll() is None
            )

    @property
    def auto_reconnect(self) -> bool:
        with self._lock:
            return self._auto_reconnect

    def set_auto_reconnect(self, enabled: bool) -> bool:
        with self._lock:
            self._auto_reconnect = bool(enabled)
        self._log("INFO", f"断线自动重连已{'开启' if enabled else '关闭'}")
        self._emit_state()
        return self._auto_reconnect

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            alive = self._process is not None and self._process.poll() is None
            uptime = int(time.time() - self._connected_at) if (alive and self._connected_at) else 0
            return {
                "state": self._state,
                "running": alive,
                "active": self._state in self.ACTIVE_STATES or alive,
                "pid": self._process.pid if alive and self._process else None,
                "auto_reconnect": self._auto_reconnect,
                "last_error": self._last_error,
                "uptime_sec": uptime,
                "reconnect_attempt": self._reconnect_attempt,
            }

    @property
    def config(self) -> PanelConfig:
        with self._lock:
            return self._config

    def set_config(self, config: PanelConfig) -> None:
        with self._lock:
            if self.is_active and self._config.tunnel_options != config.tunnel_options:
                raise RuntimeError("Stop the tunnel before changing its forwarding options")
            self._config = config

    def check_port_conflicts(self) -> list[dict[str, Any]]:
        """Return ports currently occupied by an external process (zero-handshake local check)."""
        managed_pid = self.pid
        ports = inspect_tunnel_ports(managed_pid=managed_pid, config=self._config)
        return [p for p in ports if p["external_conflict"]]

    def start(self, ready_timeout: float = 12.0) -> dict[str, Any]:
        """Start the SSH tunnel and wait until all 3 forwarded ports listen.

        Serialized via generation + active-state guard so concurrent start/reconnect
        calls can never spawn duplicate orphan ssh.exe processes.
        """
        with self._lock:
            if self._state in self.ACTIVE_STATES or (
                self._process is not None and self._process.poll() is None
            ):
                return {"ok": True, "message": "SSH 隧道已在运行或连接中", "state": self.snapshot()}

            if self._disposed:
                return {"ok": False, "message": "面板正在退出"}
            if not self._config.configured:
                return {"ok": False, "message": "请先在设置中填写自己的 SSH 目标。"}
            conflicts = self.check_port_conflicts()
            if conflicts:
                desc_parts = []
                for item in conflicts:
                    owner = ""
                    if item["owner_pid"]:
                        name = item["owner_name"] or "未知进程"
                        owner = f" ({name}, PID {item['owner_pid']})"
                    desc_parts.append(f"{item['port']}{owner}")
                msg = f"本地端口被外部进程占用：{', '.join(desc_parts)}。请先释放端口或关闭旧隧道脚本。"
                self._state = "error"
                self._last_error = msg
                conflict_snap = self.snapshot()
            else:
                self._generation += 1
                gen = self._generation
                self._manual_stop = False
                self._stop_event.clear()
                self._last_error = None
                self._state = "connecting"
                self._reconnect_attempt = 0
                conflict_snap = None

        if conflict_snap is not None:
            self._log("WARN", conflict_snap["last_error"])
            self._emit_state()
            return {"ok": False, "message": conflict_snap["last_error"], "conflicts": conflicts, "state": conflict_snap}

        self._emit_state()
        return self._spawn_and_wait(expected_gen=gen, ready_timeout=ready_timeout)

    def _is_stale_generation(self, expected_gen: int) -> bool:
        with self._lock:
            return (
                self._generation != expected_gen
                or self._manual_stop
                or self._stop_event.is_set()
                or self._disposed
            )

    def _spawn_and_wait(self, expected_gen: int, ready_timeout: float = 12.0) -> dict[str, Any]:
        with self._lifecycle_lock:
            if self._is_stale_generation(expected_gen):
                return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

            cmd = build_ssh_command(ssh_exe=self._ssh_exe, config=self._config)
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
            }
            if os.name == "nt":
                kwargs["creationflags"] = CREATE_NO_WINDOW

            self._log("INFO", f"正在建立 {self._config.server_label} ({self._config.ssh_target}) SSH 直连隧道...")
            try:
                proc = self._popen_factory(cmd, **kwargs)
            except OSError as exc:
                msg = f"无法启动 ssh 进程：{exc}"
                should_emit = False
                with self._lock:
                    if not self._is_stale_generation(expected_gen):
                        self._state = "error"
                        self._last_error = msg
                        should_emit = True
                if should_emit:
                    self._log("ERR", msg)
                    self._emit_state()
                return {"ok": False, "message": msg, "state": self.snapshot()}

            stderr_lines: list[str] = []

            def _drain_pipe(stream: Any, collect: bool) -> None:
                if stream is None:
                    return
                try:
                    for raw in iter(stream.readline, b""):
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        if collect:
                            stderr_lines.append(line)
                            if len(stderr_lines) > 20:
                                stderr_lines.pop(0)
                        self._log("WARN", f"[ssh] {line}")
                except OSError:
                    pass
                finally:
                    try:
                        stream.close()
                    except OSError:
                        pass

            stderr_thread = threading.Thread(
                target=_drain_pipe, args=(proc.stderr, True), name="ssh-stderr", daemon=True
            )
            stdout_thread = threading.Thread(
                target=_drain_pipe, args=(proc.stdout, False), name="ssh-stdout", daemon=True
            )
            stderr_thread.start()
            stdout_thread.start()

            cancelled_before_attach = False
            with self._lock:
                if self._is_stale_generation(expected_gen):
                    cancelled_before_attach = True
                else:
                    self._process = proc

            if cancelled_before_attach:
                self._terminate_process(proc)
                return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

        deadline = time.monotonic() + ready_timeout
        expected_ports = [p.port for p in self._config.ports]
        ports_ready = False

        while time.monotonic() < deadline:
            if self._is_stale_generation(expected_gen):
                self._terminate_process(proc)
                with self._lock:
                    if self._process is proc:
                        self._process = None
                    if self._generation == expected_gen:
                        self._state = "disconnected"
                        self._last_error = None
                self._emit_state()
                return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

            if proc.poll() is not None:
                break

            if all(probe_tcp_port(port, timeout=0.25) for port in expected_ports):
                ports_ready = True
                break

            time.sleep(0.2)

        if self._is_stale_generation(expected_gen):
            self._terminate_process(proc)
            with self._lock:
                if self._process is proc:
                    self._process = None
                if self._generation == expected_gen:
                    self._state = "disconnected"
                    self._last_error = None
            self._emit_state()
            return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

        if ports_ready and proc.poll() is None:
            connected_ok = False
            with self._lock:
                if not self._is_stale_generation(expected_gen) and self._process is proc:
                    self._state = "connected"
                    self._connected_at = time.time()
                    self._last_error = None
                    self._reconnect_attempt = 0
                    connected_ok = True
            if not connected_ok:
                self._terminate_process(proc)
                return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

            self._log("OK", f"SSH 隧道已就绪（PID {proc.pid}），3 路本地端口全部在线")
            self._emit_state()
            self._start_monitor(proc, expected_gen)
            return {"ok": True, "message": "SSH 隧道连接成功", "state": self.snapshot()}

        # Failed to establish — capture final stderr line on fast exit
        rc = proc.poll()
        if rc is None:
            self._terminate_process(proc)
            detail = "等待本地转发端口就绪超时"
        else:
            stderr_thread.join(timeout=0.2)
            detail = stderr_lines[-1] if stderr_lines else f"ssh 提前退出（退出码 {rc}）"

        should_report_error = False
        with self._lock:
            if self._process is proc:
                self._process = None
            self._connected_at = None
            if not self._is_stale_generation(expected_gen):
                self._state = "error"
                self._last_error = detail
                should_report_error = True

        if should_report_error:
            self._log("ERR", f"SSH 隧道启动失败：{detail}")
            self._emit_state()
            return {"ok": False, "message": detail, "state": self.snapshot()}
        return {"ok": False, "message": "隧道启动已取消", "state": self.snapshot()}

    def _start_monitor(self, proc: subprocess.Popen, expected_gen: int) -> None:
        thread = threading.Thread(
            target=self._monitor_loop,
            args=(proc, expected_gen),
            name="ssh-tunnel-monitor",
            daemon=True,
        )
        with self._lock:
            self._monitor_thread = thread
        thread.start()

    def _monitor_loop(self, proc: subprocess.Popen, expected_gen: int) -> None:
        try:
            rc = proc.wait()
        except Exception:
            rc = -1

        with self._lock:
            if self._generation != expected_gen or self._process is not proc:
                return
            self._process = None
            self._connected_at = None
            manual = self._manual_stop
            should_reconnect = self._auto_reconnect and not manual and not self._disposed
            if manual or self._disposed:
                self._state = "disconnected"
            elif not should_reconnect:
                self._state = "error"
                self._last_error = f"SSH 隧道已断开（退出码 {rc}）"

        if manual or self._disposed:
            self._emit_state()
            return

        self._log("WARN", f"SSH 隧道意外断开（退出码 {rc}）")
        if not should_reconnect:
            self._emit_state()
            return

        # Exponential backoff reconnect loop bound to this generation
        delays = (2, 4, 8, 15)
        attempt = 0
        while not self._is_stale_generation(expected_gen):
            with self._lock:
                if self._generation != expected_gen or self._manual_stop or not self._auto_reconnect:
                    if self._generation == expected_gen:
                        self._state = "disconnected"
                    abort = True
                else:
                    attempt += 1
                    self._reconnect_attempt = attempt
                    self._state = "reconnecting"
                    self._last_error = f"正在进行第 {attempt} 次断线重连..."
                    abort = False

            if abort:
                self._emit_state()
                return

            delay = delays[min(attempt - 1, len(delays) - 1)]
            self._log("INFO", f"{delay} 秒后尝试第 {attempt} 次自动重连...")
            self._emit_state()

            if self._stop_event.wait(delay):
                with self._lock:
                    if self._generation == expected_gen:
                        self._state = "disconnected"
                        self._last_error = None
                self._emit_state()
                return

            with self._lock:
                if self._generation != expected_gen or self._manual_stop or not self._auto_reconnect:
                    if self._generation == expected_gen:
                        self._state = "disconnected"
                    abort_after_wait = True
                else:
                    abort_after_wait = False

            if abort_after_wait:
                self._emit_state()
                return

            res = self._spawn_and_wait(expected_gen=expected_gen, ready_timeout=12.0)
            if res.get("ok"):
                return

    def stop(self) -> dict[str, Any]:
        """Gracefully terminate ONLY the panel-managed SSH subprocess and cancel any reconnect."""
        with self._lock:
            self._generation += 1
            self._manual_stop = True
            self._stop_event.set()
            proc = self._process
            self._process = None
            self._connected_at = None
            self._reconnect_attempt = 0
            self._state = "disconnected"
            self._last_error = None

        if proc is not None:
            pid = proc.pid
            self._terminate_process(proc)
            self._log("INFO", f"已关闭本面板托管的 SSH 隧道进程（PID {pid}）")

        self._emit_state()
        return {"ok": True, "message": "SSH 隧道已断开", "state": self.snapshot()}

    def restart(self, ready_timeout: float = 12.0) -> dict[str, Any]:
        """Restart the SSH tunnel cleanly."""
        self._log("INFO", "正在重启 SSH 隧道...")
        self.stop()
        time.sleep(0.25)
        return self.start(ready_timeout=ready_timeout)

    def dispose(self) -> None:
        self._disposed = True
        self.stop()

    def _atexit_cleanup(self) -> None:
        if self.is_active:
            self.dispose()

    @staticmethod
    def _terminate_process(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except OSError:
                pass
        except OSError:
            pass

    def _emit_state(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change(self.snapshot())
            except Exception:
                pass

    def _log(self, level: str, message: str) -> None:
        if self._on_log is not None:
            try:
                self._on_log(level, message)
            except Exception:
                pass
