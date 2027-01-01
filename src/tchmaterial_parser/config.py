# -*- coding: utf-8 -*-
"""
配置文件管理。
Windows 使用当前用户注册表，其他平台使用当前用户私有的 JSON 文件。
只保存平台请求所需的三项凭据，不保存账号资料和 refresh_token。
"""

import json
import os
import stat
import tempfile
import threading
from pathlib import Path

from .auth import TokenCredentials, TokenInputError, parse_token_input, validate_credentials
from .platform_utils import os_name, print_error, winreg

_lock = threading.RLock()
access_token: str | None = None
mac_key: str | None = None
token_diff: int = 0
_persisted = False
_invalid_stored = False

REGISTRY_PATH = "Software\\tchMaterial-parser"
_PROTECTED_VALUE = "ProtectedCredentials"
_CREDENTIAL_KEYS = ("access_token", "mac_key", "token_diff")
CONFIG_KEYS = {
    "access_token": "AccessToken",
    "mac_key": "MacKey",
    "token_diff": "TokenDiff",
    "theme": "Theme",
    "download_dir": "DownloadDir",
    "animations": "Animations",
    "check_updates": "CheckUpdates",
}


def config_file_path() -> Path | None:
    if os_name == "Windows":
        return Path(
            os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local",
            "tchMaterial-parser",
            "data.json",
        )
    if os_name in ("Linux", "Android"):
        return Path.home() / ".config" / "tchMaterial-parser" / "data.json"
    if os_name == "Darwin":
        return Path.home() / "Library" / "Application Support" / "tchMaterial-parser" / "data.json"
    return None


def config_location() -> str:
    if os_name == "Windows":
        return f"已写入注册表：HKEY_CURRENT_USER\\{REGISTRY_PATH}"
    if os_name in ("Linux", "Android"):
        return "已保存至文件：~/.config/tchMaterial-parser/data.json"
    if os_name == "Darwin":
        return "已保存至文件：~/Library/Application Support/tchMaterial-parser/data.json"
    return "当前系统不支持保存登录凭据，请选择仅本次使用。"


def _read_file(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "r", encoding="utf-8") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise PermissionError("配置文件必须是当前用户拥有的普通文件")
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(f.fileno(), 0o600)  # 收紧旧版本写入的凭据文件权限
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("配置文件的根节点必须是对象")
    return data


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """使用当前 Windows 用户的 DPAPI，禁止弹出系统对话框。"""
    try:
        import win32crypt
        from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

        if protect:
            return win32crypt.CryptProtectData(
                data, "tchMaterial-parser", None, None, None, CRYPTPROTECT_UI_FORBIDDEN,
            )
        return win32crypt.CryptUnprotectData(data, None, None, None, CRYPTPROTECT_UI_FORBIDDEN)[1]
    except Exception:
        # pywintypes.error 并非 OSError。组件缺失、系统拒绝或数据损坏时都不能回退到明文。
        raise OSError("Windows 无法保护或读取登录凭据，请重新设置或选择仅本次使用。") from None


def _credential_values(data: dict) -> dict[str, str]:
    credentials = validate_credentials(
        data.get("access_token"), data.get("mac_key"), data.get("token_diff", "0"), legacy=True,
    )
    return {
        "access_token": credentials.access_token, "mac_key": credentials.mac_key or "",
        "token_diff": str(credentials.diff),
    }


def _query_value(key, name: str) -> tuple | None:
    try:
        return winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None


def _registry_credentials(key) -> dict[str, str]:
    protected = _query_value(key, _PROTECTED_VALUE)
    if protected is None:
        # 旧版可能只设置过 AccessToken。读取时不迁移，等用户主动保存。
        return {
            name: item[0] for name in _CREDENTIAL_KEYS
            if (item := _query_value(key, CONFIG_KEYS[name])) is not None and item[1] == winreg.REG_SZ
        }
    blob, kind = protected
    if kind != winreg.REG_BINARY or not isinstance(blob, bytes) or not blob:
        raise ValueError("本机登录凭据无法读取。")
    data = json.loads(_dpapi(blob, protect=False))
    if not isinstance(data, dict) or not all(isinstance(data.get(name), str) for name in _CREDENTIAL_KEYS):
        raise ValueError("本机登录凭据格式有误。")
    return _credential_values(data)


def _read_registry() -> dict[str, str]:
    if winreg is None:
        raise OSError("无法访问 Windows 注册表。")
    data = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_PATH, 0, winreg.KEY_READ) as key:
            for name, value_name in CONFIG_KEYS.items():
                if name not in _CREDENTIAL_KEYS:
                    item = _query_value(key, value_name)
                    if item is not None and isinstance(item[0], str):
                        data[name] = item[0]
            try:
                data.update(_registry_credentials(key))
            except (OSError, ValueError, RecursionError):
                # 独立标记只传给 load_access_token，不写回注册表，也不影响普通设置。
                data["_credentials_unavailable"] = "1"
    except FileNotFoundError:
        pass
    return data


def load_config() -> dict[str, str]:
    """启动时容忍缺失或损坏的配置。写入时则不能用空配置替换读取失败的文件。"""
    with _lock:
        try:
            if os_name == "Windows":
                return _read_registry()
            path = config_file_path()
            data = _read_file(path) if path else {}
        except (OSError, ValueError, RecursionError):
            print_error(RuntimeError("无法读取本地设置，本次使用默认值。"))
            return {}
        return {key: data[key] for key in CONFIG_KEYS if isinstance(data.get(key), str)}


def _write_value(key, name: str, item: tuple | None) -> None:
    if item is None:
        winreg.DeleteValue(key, name)
    else:
        winreg.SetValueEx(key, name, 0, item[1], item[0])


def _save_registry(updates: dict[str, str]) -> None:
    if winreg is None:
        raise OSError("无法访问 Windows 注册表。")
    changes = {
        CONFIG_KEYS[name]: (value, winreg.REG_SZ)
        for name, value in updates.items() if name not in _CREDENTIAL_KEYS
    }
    if any(name in updates for name in _CREDENTIAL_KEYS):
        # 保存时先写入整组密文再删除旧值。清除时反向操作，避免旧凭据重新生效。
        if updates.get("access_token") != "":
            payload = json.dumps(_credential_values(updates)).encode("utf-8")
            changes[_PROTECTED_VALUE] = (_dpapi(payload, protect=True), winreg.REG_BINARY)
        for name in _CREDENTIAL_KEYS:
            changes[CONFIG_KEYS[name]] = None
        changes.setdefault(_PROTECTED_VALUE, None)

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_PATH, 0, access) as key:
        previous = {}
        try:
            for name, item in changes.items():
                old = _query_value(key, name)
                if old != item:
                    # 先登记快照，覆盖系统已写入、Python 刚收到 Ctrl+C 的窗口。
                    previous[name] = old
                    _write_value(key, name, item)
        except BaseException:
            failed = False
            for name, old in reversed(previous.items()):
                try:
                    if _query_value(key, name) != old:
                        _write_value(key, name, old)
                except OSError:
                    failed = True
            if failed:
                raise OSError("本机设置未能完全恢复，请检查注册表写入权限。") from None
            raise


def save_config(**updates: str) -> None:
    """串行合并设置，保留其他窗口刚刚保存的选项，不把仅本次使用的凭据写入文件。"""
    for name, value in updates.items():
        if name not in CONFIG_KEYS or not isinstance(value, str):
            raise ValueError("配置项无效，必须使用已支持的名称和字符串值。")
    with _lock:
        if os_name == "Windows":
            _save_registry(updates)
            return
        path = config_file_path()
        if path is None:
            raise OSError(config_location())
        try:
            data = _read_file(path)
        except (ValueError, RecursionError):
            raise OSError("原有配置无法读取，未覆盖文件。") from None
        data.update(updates)
        data.pop("refresh_token", None)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temporary_path = Path(temporary.name)
        try:
            with temporary as f:
                os.fchmod(f.fileno(), 0o600)
                json.dump(data, f, indent=4, ensure_ascii=False)
            temporary_path.replace(path)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise


def current_credentials() -> TokenCredentials:
    """一次取齐同一组凭据，避免后台请求在用户切换凭据时混用新旧字段。"""
    with _lock:
        return TokenCredentials(access_token or "", mac_key, token_diff)


def can_clear_credentials() -> bool:
    """即使旧凭据已损坏或无法读取，也允许用户清除。"""
    with _lock:
        return bool(access_token or _invalid_stored)


def credentials_status() -> str:
    """只说明本地状态，凭据是否有效取决于平台对具体资源的响应。"""
    with _lock:
        if _invalid_stored:
            return "本机凭据格式有误或无法读取，请重新设置"
        if not access_token:
            return "未设置登录凭据"
        if not mac_key:
            return "旧版凭据待更新"
        return "已保存在本机" if _persisted else "仅本次使用"


def apply_credentials(credentials: TokenCredentials, *, persisted: bool = False) -> None:
    global access_token, mac_key, token_diff, _persisted, _invalid_stored
    with _lock:
        access_token = credentials.access_token or None
        mac_key = credentials.mac_key if access_token else None
        token_diff = credentials.diff if access_token else 0
        _persisted = bool(access_token and persisted)
        _invalid_stored = False


def load_access_token(config: dict[str, str]) -> None:
    """保留只有 AccessToken 的旧版配置。损坏的值不发送，仍允许用户获取公开资源。"""
    global _invalid_stored
    with _lock:
        token = config.get("access_token")
        key = config.get("mac_key")
        if not token and not key:
            apply_credentials(TokenCredentials(""))
            _invalid_stored = config.get("_credentials_unavailable") == "1"
            return
        try:
            credentials = validate_credentials(token, key, config.get("token_diff") or 0, legacy=True)
        except TokenInputError:
            apply_credentials(TokenCredentials(""))
            _invalid_stored = True
            return
        apply_credentials(credentials, persisted=True)


def set_access_token(raw: str, *, persist: bool = True) -> str:
    """先保存再切换。仅本次使用不替换本机已有凭据，显式清除则同时清除两处。"""
    credentials = parse_token_input(raw)
    with _lock:
        if persist or not credentials.access_token:
            save_config(
                access_token=credentials.access_token,
                mac_key=credentials.mac_key or "",
                token_diff=str(credentials.diff),
            )
        apply_credentials(credentials, persisted=persist)
    if not credentials.access_token:
        return "已清除本工具中的登录凭据。"
    return "登录凭据已保存在本机。" if persist else "登录凭据仅本次使用，未更改本机保存的凭据。"
