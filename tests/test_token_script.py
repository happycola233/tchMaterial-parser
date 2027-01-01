# 控制台取凭据脚本必须指向 ND_UC_AUTH-...&token，避免误读账号缓存（#89）。
import unittest
from src.tchmaterial_parser.ui.token_window import ACCESS_TOKEN_SCRIPT


class AccessTokenScriptTest(unittest.TestCase):
    def test_selects_token_suffix_not_first_auth_key(self) -> None:
        self.assertIn('/^ND_UC_AUTH-[^&]+&[^&]+&token$/.test(key)', ACCESS_TOKEN_SCRIPT)
        self.assertNotIn(
            'key.startsWith("ND_UC_AUTH")\n',
            ACCESS_TOKEN_SCRIPT,
        )

    def test_script_only_formats_the_three_required_fields(self) -> None:
        self.assertIn("JSON.stringify({ access_token, mac_key, diff })", ACCESS_TOKEN_SCRIPT)
        for forbidden in ("refresh_token", "&sdk_cache", "fetch(", "XMLHttpRequest", "navigator.clipboard"):
            self.assertNotIn(forbidden, ACCESS_TOKEN_SCRIPT)
