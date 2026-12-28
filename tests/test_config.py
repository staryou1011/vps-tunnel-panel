import json
from dataclasses import asdict

import pytest

from app.config import DEFAULT_CONFIG, PanelConfig, config_path, load_config, save_config, validate_config
from app.tunnel import build_ssh_command


def test_first_run_prompts_instead_of_connecting(tmp_path):
    path = tmp_path / "config.json"
    assert load_config(path) == DEFAULT_CONFIG
    assert not DEFAULT_CONFIG.configured
    assert not path.exists()
    assert DEFAULT_CONFIG.expected_exit_ip == ""


def test_example_is_valid_but_not_a_live_target():
    from app.config import PROJECT_ROOT
    example = load_config(PROJECT_ROOT / "config.example.json")
    assert example.server_label == "My VPS"
    assert example.expected_exit_ip == "203.0.113.10"
    assert not example.configured


def test_config_roundtrip_precedence_and_port_values(tmp_path):
    root, profile = tmp_path / "project", tmp_path / "profile"
    user_path = profile / "config.json"
    root_path = root / "config.json"
    assert config_path(root, profile) == user_path
    project_settings = PanelConfig(ssh_target="operator@198.51.100.20", server_label="我的节点")
    save_config(project_settings, root_path)
    assert config_path(root, profile) == root_path
    assert load_config(root_path) == project_settings
    user_settings = PanelConfig(ssh_target="edge-test", ssh_port=2202, expected_exit_ip="2001:db8::1")
    save_config(user_settings, user_path)
    assert config_path(root, profile) == user_path
    assert load_config(user_path) == user_settings
    assert list(profile.iterdir()) == [user_path]


def test_malformed_config_is_not_overwritten(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        load_config(path)
    assert path.read_text(encoding="utf-8") == "{"


def test_legacy_settings_keep_connection_fields_and_drop_retired_paths_on_save(tmp_path):
    path = tmp_path / "config.json"
    old_settings = {
        "ssh_target": "my-ssh-alias", "local_socks_port": 11808,
        "gemini_path": "old-gemini", "antigravity_path": "old-agy", "codex_path": "old-codex",
        "codex_desktop_path": "old-codex-desktop", "codex_official_dir": "old-home",
        "codex_magpie_dir": "old-magpie", "browser_path": str(tmp_path / "chrome.exe"),
    }
    path.write_text(json.dumps(old_settings), encoding="utf-8")
    settings = load_config(path)
    assert settings.ssh_target == "my-ssh-alias"
    assert settings.local_socks_port == 11808
    assert settings.browser_executable == tmp_path / "chrome.exe"
    save_config(settings, path)
    assert json.loads(path.read_text(encoding="utf-8")) == asdict(settings)


@pytest.mark.parametrize("values", [
    {"ssh_target": "-oProxyCommand=example"},
    {"ssh_target": "operator@host -L"},
    {"ssh_target": "operator@host:2222"},
    {"ssh_target": "user@@host"},
    {"ssh_port": True},
    {"local_api_port": 0},
    {"local_web_port": 65536},
    {"local_api_port": DEFAULT_CONFIG.local_socks_port},
    {"expected_exit_ip": "example.invalid"},
    {"browser_path": "relative-browser.exe"},
    {"unknown_field": "rejected"},
])
def test_rejects_invalid_or_unsafe_settings(values):
    with pytest.raises(ValueError):
        validate_config(values)


def test_custom_ports_reach_ssh_exactly():
    config = validate_config({"ssh_target": "operator@198.51.100.20", "ssh_port": 2222,
                              "remote_api_port": 3427, "remote_web_port": 3432,
                              "local_api_port": 14427, "local_web_port": 14432, "local_socks_port": 11808})
    cmd = build_ssh_command("ssh.exe", config=config)
    assert cmd[cmd.index("-p") + 1] == "2222"
    assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-L"] == [
        "127.0.0.1:14427:127.0.0.1:3427", "127.0.0.1:14432:127.0.0.1:3432",
    ]
    assert cmd[cmd.index("-D") + 1] == "127.0.0.1:11808"
    assert cmd[-2:] == ["--", "operator@198.51.100.20"]
    assert config.api_v1_url == "http://127.0.0.1:14427/v1"
    assert validate_config(asdict(config)) == config
