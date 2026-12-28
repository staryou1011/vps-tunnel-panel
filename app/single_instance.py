"""Single-instance guard with Windows Named Mutex + localhost wake-up IPC."""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import socket
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from app.config import APP_DATA_DIR, INSTANCE_LOCK_FILE, LOCAL_BIND_HOST, MUTEX_NAME

ERROR_ALREADY_EXISTS = 183


class SingleInstanceGuard:
    """Ensures only one panel instance runs and wakes the existing window on relaunch."""

    def __init__(
        self,
        mutex_name: str = MUTEX_NAME,
        lock_file: Path = INSTANCE_LOCK_FILE,
        on_activate: Callable[[], None] | None = None,
    ) -> None:
        self.mutex_name = mutex_name
        self.lock_file = Path(lock_file)
        self.on_activate = on_activate
        self._mutex_handle: int | None = None
        self._server_socket: socket.socket | None = None
        self._server_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._token = secrets.token_hex(16)
        self._acquired = False

    @property
    def is_primary(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Attempt to acquire the single-instance mutex.

        Returns True if this process is the primary instance, False if another
        instance is already running.
        """
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateMutexW(None, False, self.mutex_name)
            last_error = ctypes.get_last_error()
            if not handle:
                return False
            if last_error == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._mutex_handle = handle
        self._acquired = True
        self._start_wakeup_server()
        return True

    def notify_existing(self, timeout: float = 1.5) -> bool:
        """Signal the existing primary instance to show and focus its window."""
        if not self.lock_file.is_file():
            return False
        try:
            data = json.loads(self.lock_file.read_text(encoding="utf-8"))
            port = int(data["port"])
            token = str(data["token"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return False

        try:
            with socket.create_connection((LOCAL_BIND_HOST, port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                sock.sendall(f"WAKE {token}\n".encode("utf-8"))
                reply = sock.recv(64).decode("utf-8", errors="ignore").strip()
                return reply == "OK"
        except OSError:
            return False

    def _start_wakeup_server(self) -> None:
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((LOCAL_BIND_HOST, 0))
        srv.listen(4)
        srv.settimeout(0.5)
        port = srv.getsockname()[1]
        self._server_socket = srv

        payload = {"port": port, "token": self._token, "pid": os.getpid()}
        try:
            self.lock_file.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass

        self._stop_event.clear()
        self._server_thread = threading.Thread(
            target=self._serve_loop,
            name="single-instance-wakeup",
            daemon=True,
        )
        self._server_thread.start()

    def _serve_loop(self) -> None:
        srv = self._server_socket
        if srv is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(1.0)
                    msg = conn.recv(256).decode("utf-8", errors="ignore").strip()
                    if msg == f"WAKE {self._token}":
                        conn.sendall(b"OK\n")
                        if self.on_activate is not None:
                            threading.Thread(target=self.on_activate, daemon=True).start()
                    else:
                        conn.sendall(b"DENIED\n")
                except OSError:
                    pass

    def release(self) -> None:
        """Stop wake-up server, clean lock file, and release mutex."""
        self._stop_event.set()
        if self._server_socket is not None:
            try:
                self._server_socket.close()
            except OSError:
                pass
            self._server_socket = None
        if self._server_thread is not None:
            self._server_thread.join(timeout=1.5)
            self._server_thread = None

        if self._acquired:
            try:
                if self.lock_file.is_file():
                    data = json.loads(self.lock_file.read_text(encoding="utf-8"))
                    if data.get("pid") == os.getpid():
                        self.lock_file.unlink(missing_ok=True)
            except (OSError, json.JSONDecodeError):
                pass

        if os.name == "nt" and self._mutex_handle:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None
        self._acquired = False
