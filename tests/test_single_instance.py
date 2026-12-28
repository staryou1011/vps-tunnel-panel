"""Tests for Windows Named Mutex + localhost IPC single-instance guard."""

from __future__ import annotations

import threading
import uuid
from pathlib import Path

from app.single_instance import SingleInstanceGuard


def test_single_instance_mutex_blocks_duplicate_and_wakes_primary(tmp_path: Path) -> None:
    mutex = f"Local\\VpsTunnelPanel_Test_{uuid.uuid4().hex}"
    lock_file = tmp_path / "instance.json"
    activated = threading.Event()

    primary = SingleInstanceGuard(mutex_name=mutex, lock_file=lock_file, on_activate=activated.set)
    secondary = SingleInstanceGuard(mutex_name=mutex, lock_file=lock_file)

    try:
        assert primary.acquire() is True
        assert lock_file.is_file()

        assert secondary.acquire() is False
        assert secondary.notify_existing(timeout=2.0) is True
        assert activated.wait(timeout=2.0) is True
    finally:
        secondary.release()
        primary.release()

    assert not lock_file.exists()

    # After release, a new instance can acquire cleanly
    third = SingleInstanceGuard(mutex_name=mutex, lock_file=lock_file)
    try:
        assert third.acquire() is True
    finally:
        third.release()


def test_panel_application_checks_single_instance_before_creating_bridge() -> None:
    from app.main import PanelApplication

    class _BusyGuard:
        def __init__(self) -> None:
            self.notified = False

        def acquire(self) -> bool:
            return False

        def notify_existing(self) -> bool:
            self.notified = True
            return True

        def release(self) -> None:
            pass

    bridge_created = False

    def _forbidden_bridge(*args: object, **kwargs: object) -> object:
        nonlocal bridge_created
        bridge_created = True
        raise AssertionError("PanelBridge must not be created for secondary instance")

    guard = _BusyGuard()
    app = PanelApplication(guard=guard, bridge_factory=_forbidden_bridge)  # type: ignore[arg-type]
    assert app.run() == 0
    assert guard.notified is True
    assert bridge_created is False
