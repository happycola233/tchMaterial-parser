import json
import os
import stat

import pytest

from src.tchmaterial_parser import config


pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix 配置文件权限测试")


def test_saving_credentials_creates_a_private_config_file(tmp_path, monkeypatch):
    path = tmp_path / "settings" / "data.json"
    monkeypatch.setattr(config, "config_file_path", lambda: path)

    config.save_config(access_token="sample-test-token", theme="dark")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert config.load_config() == {"access_token": "sample-test-token", "theme": "dark"}


def test_loading_tightens_existing_permissions_and_saving_preserves_other_settings(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"access_token": "sample-test-token", "theme": "light"}), encoding="utf-8")
    path.chmod(0o644)
    monkeypatch.setattr(config, "config_file_path", lambda: path)

    assert config.load_config()["access_token"] == "sample-test-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    config.save_config(theme="dark")
    assert config.load_config() == {"access_token": "sample-test-token", "theme": "dark"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
