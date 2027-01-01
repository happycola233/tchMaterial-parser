import json
import os
import secrets
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from src.tchmaterial_parser import config
from src.tchmaterial_parser.auth import TokenCredentials, TokenInputError, format_token_json


posix_only = pytest.mark.skipif(os.name != "posix", reason="Unix 配置文件权限测试")


@posix_only
def test_saving_credentials_creates_a_private_config_file(tmp_path, monkeypatch):
    path = tmp_path / "settings" / "data.json"
    monkeypatch.setattr(config, "config_file_path", lambda: path)

    config.save_config(access_token="sample-test-token", theme="dark")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert config.load_config() == {"access_token": "sample-test-token", "theme": "dark"}


@posix_only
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


class SyntheticRegistry:
    """所有平台都用内存里的合成配置测试注册表，不接触当前用户的注册表。"""
    HKEY_CURRENT_USER = 1
    REG_SZ = 1
    REG_BINARY = 3
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    KEY_READ = 3

    def __init__(self):
        self.values = {}
        self.edits = []
        self.fail_on = None

    def CreateKeyEx(self, root, path, reserved, access):
        assert access == self.KEY_QUERY_VALUE | self.KEY_SET_VALUE
        return nullcontext(self)

    def OpenKey(self, root, path, reserved, access):
        return nullcontext(self)

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError
        value = self.values[name]
        return value, self.REG_BINARY if isinstance(value, bytes) else self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        assert kind == (self.REG_BINARY if isinstance(value, bytes) else self.REG_SZ)
        if self.fail_on == name:
            raise PermissionError("模拟注册表写入失败")
        self.edits.append(("set", name))
        self.values[name] = value

    def DeleteValue(self, key, name):
        if self.fail_on == name:
            raise PermissionError("模拟注册表删除失败")
        self.edits.append(("delete", name))
        del self.values[name]


class SyntheticDPAPI:
    """随机生成不透明的引用，只在测试进程中保留对应数据。"""

    def __init__(self):
        self.records = {}

    def CryptProtectData(self, data, description, entropy, reserved, prompt, flags):
        assert (entropy, reserved, prompt, flags) == (None, None, None, 1)
        blob = secrets.token_bytes(32)
        self.records[blob] = (description, data)
        return blob

    def CryptUnprotectData(self, blob, entropy, reserved, prompt, flags):
        assert (entropy, reserved, prompt, flags) == (None, None, None, 1)
        return self.records[blob]


@pytest.fixture
def memory_registry(monkeypatch):
    settings = SyntheticRegistry()
    monkeypatch.setattr(config, "os_name", "Windows")
    monkeypatch.setattr(config, "winreg", settings)
    for name in ("access_token", "mac_key", "token_diff", "_persisted", "_invalid_stored"):
        monkeypatch.setattr(config, name, getattr(config, name))
    config.load_access_token({})
    return settings


@pytest.fixture
def registry(memory_registry, monkeypatch):
    monkeypatch.setitem(sys.modules, "win32crypt", SyntheticDPAPI())
    monkeypatch.setitem(sys.modules, "win32cryptcon", SimpleNamespace(CRYPTPROTECT_UI_FORBIDDEN=1))
    return memory_registry


@pytest.mark.skipif(sys.platform != "win32", reason="使用 Windows 当前用户 DPAPI 验证合成样本")
def test_native_dpapi_round_trip_in_memory(memory_registry):
    token, key = secrets.token_hex(25), secrets.token_hex(32)
    config.set_access_token(format_token_json(token, key, -42))
    assert set(memory_registry.values) == {"ProtectedCredentials"}
    blob = memory_registry.values["ProtectedCredentials"]
    assert isinstance(blob, bytes) and token.encode() not in blob and key.encode() not in blob
    config.load_access_token({})
    config.load_access_token(config.load_config())
    assert config.current_credentials() == TokenCredentials(token, key, -42)
    config.set_access_token("")
    assert memory_registry.values == {}


@pytest.mark.parametrize("with_key", [True, False])
def test_legacy_values_migrate_only_on_explicit_save(registry, with_key):
    token, key = secrets.token_hex(), secrets.token_hex()
    registry.values["AccessToken"] = token
    if with_key:
        registry.values.update(MacKey=key, TokenDiff="9")
    original = registry.values.copy()
    config.load_access_token(config.load_config())
    assert config.current_credentials() == TokenCredentials(token, key if with_key else None, 9 if with_key else 0)
    assert not registry.edits
    raw = format_token_json(secrets.token_hex(), secrets.token_hex(), 5)
    config.set_access_token(raw, persist=False)
    config.save_config(theme="dark")
    assert registry.edits == [("set", "Theme")]
    assert registry.values == {**original, "Theme": "dark"}

    config.set_access_token(raw)
    assert set(registry.values) == {"Theme", "ProtectedCredentials"}
    assert isinstance(registry.values["ProtectedCredentials"], bytes)
    assert registry.edits[1] == ("set", "ProtectedCredentials")
    assert not any(action == "set" and name in original for action, name in registry.edits)
    assert config.load_config()["access_token"] == config.current_credentials().access_token


def test_session_only_does_not_leak_into_other_saves_or_replace_saved_login(registry):
    old = format_token_json("old-test", "old-key", -2)
    new = format_token_json("new-test", "new-key", 3)
    config.set_access_token(old)
    assert config.credentials_status() == "已保存在本机"
    config.set_access_token(new, persist=False)
    assert config.credentials_status() == "仅本次使用"
    assert config.current_credentials() == TokenCredentials("new-test", "new-key", 3)
    config.save_config(theme="light", animations="0", check_updates="0", download_dir="test-dir")
    assert config.load_config() == {
        "access_token": "old-test", "mac_key": "old-key", "token_diff": "-2",
        "theme": "light", "animations": "0", "check_updates": "0", "download_dir": "test-dir",
    }
    config.load_access_token(config.load_config())
    assert config.current_credentials() == TokenCredentials("old-test", "old-key", -2)
    config.set_access_token(new, persist=False)
    config.set_access_token("")
    assert config.current_credentials() == TokenCredentials("")
    assert config.credentials_status() == "未设置登录凭据"
    assert config.load_config()["theme"] == "light"
    assert not any(value in str(registry.values) for value in ("old-test", "old-key", "new-test", "new-key"))


@pytest.mark.parametrize("failure", ["AccessToken", "MacKey", "TokenDiff", "ProtectedCredentials"])
@pytest.mark.parametrize("protected", [True, False])
def test_partial_registry_failure_restores_previous_values_and_active_state(registry, failure, protected):
    if protected:
        config.set_access_token(format_token_json(secrets.token_hex(), secrets.token_hex(), 12))
    registry.values.update(AccessToken=secrets.token_hex(), MacKey=secrets.token_hex(), TokenDiff="3", Theme="light")
    previous = registry.values.copy()
    config.load_access_token(config.load_config())
    before = config.current_credentials(), config.credentials_status()
    registry.fail_on = failure
    for raw in (format_token_json("new-test", "new-key", 45), ""):
        if not raw and failure not in previous:
            continue
        with pytest.raises(PermissionError):
            config.set_access_token(raw)
        assert (config.current_credentials(), config.credentials_status()) == before
        assert registry.values == previous
    config.set_access_token(format_token_json("new-test", "new-key", 45), persist=False)
    assert config.current_credentials().access_token == "new-test"
    assert registry.values == previous


@pytest.mark.parametrize("clear", [True, False])
def test_interrupt_after_registry_change_restores_binary_and_legacy_values(registry, monkeypatch, clear):
    config.set_access_token(format_token_json(secrets.token_hex(), secrets.token_hex(), 15))
    registry.values.update(AccessToken=secrets.token_hex(), MacKey=secrets.token_hex(), TokenDiff="-2", Theme="dark")
    previous = registry.values.copy()
    current = config.current_credentials()
    method = "DeleteValue" if clear else "SetValueEx"
    original = getattr(registry, method)

    def interrupt(key, name, *args):
        original(key, name, *args)
        if name == "ProtectedCredentials":
            monkeypatch.setattr(registry, method, original)
            raise KeyboardInterrupt

    monkeypatch.setattr(registry, method, interrupt)
    with pytest.raises(KeyboardInterrupt):
        if clear:
            config.set_access_token("")
        else:
            config.save_config(access_token=secrets.token_hex(), mac_key=secrets.token_hex(), token_diff="8",
                               theme="light", animations="0")
    assert registry.values == previous
    assert config.current_credentials() == current


@pytest.mark.parametrize("failure", ["missing", "damaged", "type", "payload"])
def test_unreadable_protected_credentials_never_revive_old_plaintext(registry, monkeypatch, failure):
    config.set_access_token(format_token_json(secrets.token_hex(), secrets.token_hex(), 24))
    registry.values.update(Theme="dark", AccessToken=secrets.token_hex(), MacKey=secrets.token_hex(), TokenDiff="0")
    if failure == "missing":
        monkeypatch.setitem(sys.modules, "win32crypt", None)
    elif failure == "damaged":
        registry.values["ProtectedCredentials"] = secrets.token_bytes(32)
    elif failure == "type":
        registry.values["ProtectedCredentials"] = "invalid-type"
    else:
        registry.values["ProtectedCredentials"] = config._dpapi(b"{}", protect=True)
    snapshot = registry.values.copy()
    saved = config.load_config()
    assert saved["theme"] == "dark" and "access_token" not in saved and "mac_key" not in saved
    config.load_access_token(saved)
    assert not config.current_credentials().access_token and "无法读取" in config.credentials_status()
    assert config.can_clear_credentials()
    config.save_config(animations="0")
    assert registry.values == {**snapshot, "Animations": "0"}
    config.set_access_token("")
    assert registry.values == {"Theme": "dark", "Animations": "0"}
    assert config.credentials_status() == "未设置登录凭据"


def test_protection_failure_leaves_legacy_data_and_session_intact(registry, monkeypatch):
    registry.values.update(AccessToken=secrets.token_hex(), Theme="dark")
    snapshot = registry.values.copy()
    config.load_access_token(config.load_config())
    monkeypatch.setitem(sys.modules, "win32crypt", None)
    raw = format_token_json(secrets.token_hex(), secrets.token_hex(), 5)
    with pytest.raises(OSError):
        config.set_access_token(raw)
    assert registry.values == snapshot and not registry.edits
    assert config.current_credentials().access_token == snapshot["AccessToken"]
    config.set_access_token(raw, persist=False)
    assert config.credentials_status() == "仅本次使用"
    config.set_access_token("")
    assert registry.values == {"Theme": "dark"}


def test_bad_input_and_bad_saved_values_do_not_block_public_requests(registry):
    config.load_access_token({"access_token": "legacy-test"})
    assert config.credentials_status() == "旧版凭据待更新"
    assert config.can_clear_credentials()
    assert config.current_credentials() == TokenCredentials("legacy-test")
    with pytest.raises(TokenInputError):
        config.set_access_token(format_token_json("非 ASCII", "test-key"))
    assert config.current_credentials() == TokenCredentials("legacy-test")
    for data in ({"access_token": "bad\nheader"}, {"mac_key": "orphaned-key"}):
        config.load_access_token(data)
        assert config.current_credentials() == TokenCredentials("")
        assert "格式有误" in config.credentials_status()


def test_concurrent_saves_never_mix_credential_fields(registry):
    def change(index):
        config.set_access_token(format_token_json(f"sample-{index}", f"test-key-{index}", index))
        config.save_config(theme="dark")
        active = config.current_credentials()
        assert active.access_token == f"sample-{active.diff}"
        assert active.mac_key == f"test-key-{active.diff}"
        data = config.load_config()
        assert data["access_token"] == f"sample-{data['token_diff']}"
        assert data["mac_key"] == f"test-key-{data['token_diff']}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(change, range(64)))
    assert config.load_config()["theme"] == "dark"


def test_unreadable_config_is_never_silently_replaced(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    path.write_bytes(b"{broken")
    monkeypatch.setattr(config, "os_name", "Linux")
    monkeypatch.setattr(config, "config_file_path", lambda: path)

    def read_json(file):
        return json.loads(file.read_text(encoding="utf-8"))

    # 此处只测试合并和替换逻辑，真实 Unix 权限检查由文件开头两例覆盖。
    monkeypatch.setattr(config, "_read_file", read_json)
    monkeypatch.setattr(config, "os", SimpleNamespace(fchmod=lambda *_: None))
    with pytest.raises(OSError):
        config.save_config(theme="dark")
    assert path.read_bytes() == b"{broken"
    path.write_text('{"theme":"light","other":"keep","access_token":"sample-value"}', encoding="utf-8")
    config.save_config(theme="dark")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "theme": "dark", "other": "keep", "access_token": "sample-value",
    }
