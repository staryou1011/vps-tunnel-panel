"""Unit tests for exit IP consistency evaluation, port inspection, and diagnostics."""

from __future__ import annotations

from typing import Any

from app.network import evaluate_exit_ip, inspect_tunnel_ports, run_full_diagnostics

EXPECTED_EXIT_IP = "203.0.113.10"


def test_evaluate_exit_ip_matched() -> None:
    res = evaluate_exit_ip("203.0.113.10\n", expected_ip=EXPECTED_EXIT_IP, source="https://api.ipify.org", latency_ms=112)
    assert res["status"] == "matched"
    assert res["matched"] is True
    assert res["ip"] == "203.0.113.10"
    assert "一致" in res["badge"]


def test_evaluate_exit_ip_mismatch_triggers_risk_alert() -> None:
    res = evaluate_exit_ip("198.51.100.20", expected_ip=EXPECTED_EXIT_IP, source="https://api.ipify.org", latency_ms=98)
    assert res["status"] == "mismatch"
    assert res["matched"] is False
    assert res["ip"] == "198.51.100.20"
    assert "不一致" in res["badge"]


def test_evaluate_exit_ip_without_expectation_is_informational() -> None:
    res = evaluate_exit_ip("2001:db8::1")
    assert res["status"] == "observed"
    assert res["ip"] == "2001:db8::1"
    assert res["expected_ip"] == ""


def test_evaluate_exit_ip_offline_and_error_cases() -> None:
    offline = evaluate_exit_ip(None)
    assert offline["status"] == "offline"
    assert offline["matched"] is False

    err = evaluate_exit_ip(None, error="SOCKS5 timeout")
    assert err["status"] == "error"
    assert "timeout" in err["message"]

    garbage = evaluate_exit_ip("<html>bad gateway</html>")
    assert garbage["status"] == "error"
    assert garbage["matched"] is False


def test_run_full_diagnostics_includes_separate_readiness_checks(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "app.network.inspect_tunnel_ports",
        lambda **kwargs: [
            {"key": "api", "port": 13425, "label": "13425 API", "remote_desc": "", "listening": True, "owner_pid": 100, "owner_name": "ssh.exe", "external_conflict": False},
            {"key": "web", "port": 13430, "label": "13430 Web", "remote_desc": "", "listening": True, "owner_pid": 100, "owner_name": "ssh.exe", "external_conflict": False},
            {"key": "socks5", "port": 10808, "label": "10808 SOCKS5", "remote_desc": "", "listening": True, "owner_pid": 100, "owner_name": "ssh.exe", "external_conflict": False},
        ],
    )
    monkeypatch.setattr("app.network.measure_vps_rtt", lambda **kwargs: 52)
    monkeypatch.setattr(
        "app.network.check_exit_ip_via_socks5",
        lambda **kwargs: evaluate_exit_ip("203.0.113.10", latency_ms=140),
    )
    monkeypatch.setattr(
        "app.network._probe_http_via_socks5",
        lambda name, url, **kw: {
            "id": name,
            "url": url,
            "ok": True,
            "status": "ok",
            "http_status": 200,
            "latency_ms": 210,
            "detail": "HTTP 200 (210 ms)",
        },
    )
    monkeypatch.setattr(
        "app.network._probe_local_http",
        lambda check_id, label, port, url, **kw: {
            "id": check_id,
            "label": label,
            "url": url,
            "ok": True,
            "status": "ok",
            "http_status": 200,
            "latency_ms": 35,
            "detail": "端口存活 · HTTP 200 (35 ms)",
        },
    )

    monkeypatch.setattr(
        "app.network.inspect_isolation_health",
        lambda **kwargs: {
            "ok": True,
            "summary": "免 TUN 与隔离核验 3/3 通过",
            "items": [
                *[{"id": check, "ok": True} for check in ("gemini_proxy", "codex_proxy", "cc_switch")],
                {"id": "codex_magpie", "ok": False, "status": "skip", "optional": True},
            ],
        },
    )

    report = run_full_diagnostics(tunnel_running=True, managed_pid=100)
    assert report["ok"] is True
    assert report["passed"] == 10
    assert report["total"] == 10
    ids = [item["id"] for item in report["items"]]
    assert ids == [
        "tunnel",
        "exit_ip",
        "gemini_web",
        "chatgpt_web",
        "openai_api",
        "magpie_web",
        "magpie_api",
        "gemini_proxy",
        "codex_proxy",
        "cc_switch",
        "codex_magpie",
    ]


def test_inspect_tunnel_ports_passive_uses_tcp_table_without_active_probe(monkeypatch: Any) -> None:
    probe_calls: list[int] = []

    monkeypatch.setattr(
        "app.network.get_listening_port_owners",
        lambda ports: {10808: {"pid": 555, "name": "ssh.exe", "bind": "127.0.0.1"}},
    )
    monkeypatch.setattr(
        "app.network.probe_tcp_port",
        lambda port, host="127.0.0.1", timeout=0.35: (probe_calls.append(port), True)[1],
    )

    passive = inspect_tunnel_ports(managed_pid=555, active_probe=False)
    assert probe_calls == []
    by_port = {p["port"]: p for p in passive}
    assert by_port[10808]["listening"] is True
    assert by_port[10808]["external_conflict"] is False
    assert by_port[13425]["listening"] is False

    active = inspect_tunnel_ports(managed_pid=555, active_probe=True)
    assert set(probe_calls) == {13425, 13430, 10808}
    assert all(p["listening"] for p in active)
