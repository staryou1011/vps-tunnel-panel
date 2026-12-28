"""Main entry point for VPS Tunnel Panel."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

import webview

from app.bridge import PanelBridge
from app.config import (
    ICON_PATH,
    WEB_DIR,
    WINDOW_HEIGHT,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
    WINDOW_TITLE,
    WINDOW_WIDTH,
)
from app.icons import StatusKind, save_ico
from app.single_instance import SingleInstanceGuard
from app.tray import TrayController


def _bring_window_to_front(title: str) -> None:
    """Bring the native window to foreground on Windows."""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        hwnd = user32.FindWindowW(None, title)
        if hwnd:
            SW_RESTORE = 9
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


class PanelApplication:
    """Coordinates single-instance guard, WebView2 window, system tray, and tunnel lifecycle."""

    def __init__(
        self,
        start_minimized: bool = False,
        guard: SingleInstanceGuard | None = None,
        bridge_factory: type[PanelBridge] = PanelBridge,
    ) -> None:
        self._start_minimized = start_minimized
        self._exiting = False
        self._window_visible = not start_minimized
        self._window: webview.Window | None = None
        self._tray: TrayController | None = None
        self._bridge_factory = bridge_factory
        self._bridge: PanelBridge | None = None

        # Only initialize the single-instance guard here; defer PanelBridge
        # creation until acquire() succeeds so duplicate launches do zero probing.
        self._guard = guard or SingleInstanceGuard(on_activate=self.show_window)

    def _handle_status_visual(self, status: StatusKind, detail: str) -> None:
        if self._tray is not None:
            self._tray.update_status(status, detail)

    def show_window(self) -> None:
        win = self._window
        if win is None:
            return
        try:
            win.show()
            win.restore()
            self._window_visible = True
            _bring_window_to_front(WINDOW_TITLE)
        except Exception:
            pass

    def hide_window(self) -> None:
        win = self._window
        if win is None:
            return
        try:
            win.hide()
            self._window_visible = False
        except Exception:
            pass

    def toggle_window(self) -> None:
        if self._window_visible:
            self.hide_window()
        else:
            self.show_window()

    def _tray_run_diagnostics(self) -> None:
        self.show_window()
        win = self._window
        if win is not None:
            try:
                win.evaluate_js("window.__openDiagnosticsDrawer && window.__openDiagnosticsDrawer();")
            except Exception:
                pass
        if self._bridge is not None:
            self._bridge.run_diagnostics()

    def quit_app(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        try:
            if self._bridge is not None:
                self._bridge.shutdown()
        finally:
            if self._tray is not None:
                self._tray.stop()
            win = self._window
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
            self._guard.release()

    def _on_window_closing(self) -> bool:
        """Intercept the X button to minimize into tray while keeping the tunnel alive."""
        if self._exiting:
            return True
        self.hide_window()
        return False

    def _on_window_shown(self) -> None:
        self._window_visible = True

    def _on_window_loaded(self) -> None:
        win = self._window
        if win is not None and self._bridge is not None:
            self._bridge.attach_js_notifier(lambda js: win.evaluate_js(js))
            if self._start_minimized:
                self.hide_window()

    def run(self) -> int:
        # Acquire single-instance mutex BEFORE instantiating PanelBridge or pollers.
        if not self._guard.acquire():
            self._guard.notify_existing()
            return 0

        self._bridge = self._bridge_factory(
            on_status_visual=self._handle_status_visual,
            on_minimize_to_tray=self.hide_window,
            is_window_visible=lambda: self._window_visible,
            enable_background_poller=True,
        )

        # Ensure app icon exists
        if not ICON_PATH.is_file():
            try:
                save_ico(ICON_PATH)
            except Exception:
                pass

        self._tray = TrayController(
            on_toggle_window=self.toggle_window,
            on_show_window=self.show_window,
            on_start_tunnel=self._bridge.start_tunnel,
            on_restart_tunnel=self._bridge.restart_tunnel,
            on_stop_tunnel=self._bridge.stop_tunnel,
            on_run_diagnostics=self._tray_run_diagnostics,
            on_quit=self.quit_app,
            get_tunnel_active=lambda: self._bridge.tunnel.is_active if self._bridge else False,
        )
        self._tray.start()

        index_html = (WEB_DIR / "index.html").resolve()
        self._window = webview.create_window(
            title=WINDOW_TITLE,
            url=index_html.as_uri(),
            js_api=self._bridge,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT),
            resizable=True,
            background_color="#0B0D12",
            text_select=False,
        )
        self._window.events.closing += self._on_window_closing
        self._window.events.shown += self._on_window_shown
        self._window.events.loaded += self._on_window_loaded

        try:
            webview.start(
                gui="edgechromium",
                debug=False,
                icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
            )
        finally:
            self.quit_app()
        return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    start_minimized = "--minimized" in args
    app = PanelApplication(start_minimized=start_minimized)
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
