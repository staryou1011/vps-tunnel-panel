"""Windows system tray integration using pystray."""

from __future__ import annotations

import threading
from typing import Callable

import pystray
from pystray import Menu, MenuItem

from app.config import APP_NAME
from app.icons import StatusKind, render_app_icon


class TrayController:
    """Manages the persistent Windows notification area icon and menu."""

    def __init__(
        self,
        on_toggle_window: Callable[[], None],
        on_show_window: Callable[[], None],
        on_start_tunnel: Callable[[], None],
        on_restart_tunnel: Callable[[], None],
        on_stop_tunnel: Callable[[], None],
        on_run_diagnostics: Callable[[], None],
        on_quit: Callable[[], None],
        get_tunnel_active: Callable[[], bool],
    ) -> None:
        self._on_toggle_window = on_toggle_window
        self._on_show_window = on_show_window
        self._on_start_tunnel = on_start_tunnel
        self._on_restart_tunnel = on_restart_tunnel
        self._on_stop_tunnel = on_stop_tunnel
        self._on_run_diagnostics = on_run_diagnostics
        self._on_quit = on_quit
        self._get_tunnel_active = get_tunnel_active

        self._status: StatusKind = "disconnected"
        self._icon: pystray.Icon | None = None
        self._lock = threading.Lock()

    def _run_async(self, fn: Callable[[], None]) -> Callable[[pystray.Icon, MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: MenuItem) -> None:
            threading.Thread(target=fn, daemon=True).start()

        return _handler

    def start(self) -> None:
        """Start tray icon on a background daemon thread."""
        menu = Menu(
            MenuItem(
                "打开 / 隐藏控制面板",
                self._run_async(self._on_toggle_window),
                default=True,
                visible=False,
            ),
            MenuItem("打开控制面板", self._run_async(self._on_show_window)),
            Menu.SEPARATOR,
            MenuItem(
                "启动隧道",
                self._run_async(self._on_start_tunnel),
                enabled=lambda _item: not self._get_tunnel_active(),
            ),
            MenuItem(
                "重启隧道",
                self._run_async(self._on_restart_tunnel),
                enabled=lambda _item: self._get_tunnel_active(),
            ),
            MenuItem(
                "断开隧道",
                self._run_async(self._on_stop_tunnel),
                enabled=lambda _item: self._get_tunnel_active(),
            ),
            Menu.SEPARATOR,
            MenuItem("全面自检", self._run_async(self._on_run_diagnostics)),
            Menu.SEPARATOR,
            MenuItem("退出（并关闭隧道）", self._run_async(self._on_quit)),
        )

        self._icon = pystray.Icon(
            "vps-tunnel-panel",
            icon=render_app_icon(64, status=self._status),
            title=f"{APP_NAME} · 未连接",
            menu=menu,
        )
        self._icon.run_detached()

    def update_status(self, status: StatusKind, tooltip_detail: str) -> None:
        """Update tray icon badge color and hover tooltip."""
        with self._lock:
            self._status = status
            icon = self._icon
        if icon is None:
            return
        try:
            icon.icon = render_app_icon(64, status=status)
            icon.title = f"{APP_NAME} · {tooltip_detail}"
            icon.update_menu()
        except Exception:
            pass

    def stop(self) -> None:
        with self._lock:
            icon = self._icon
            self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
