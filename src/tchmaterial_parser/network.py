# -*- coding: utf-8 -*-
# 全局共享的 HTTP 会话与认证头部（两者都只被原地修改，因此可以直接导入使用）
#
# headers 里的 X-ND-AUTH 只是占位，给公开 JSON 解析等不按 URL 签名的请求用。
# 私有 CDN（ndr-private、ebook_mapping 等）必须走 request_headers()，按当前 URL 现算签名。
# 不要把这里的静态头直接拿去下私有文件。accessToken 查询参数也不要在这里拼：
# 官网只有专题课 docplayer 会拼，UC SDK 和普通教材 pdf.js 都不会；本工具统一不拼。

from urllib.parse import urlsplit

import requests

REQUEST_TIMEOUT = (10, 60) # 连接 / 相邻两次收数据的超时秒数；requests 没有全局默认超时，缺失时卡住的请求会永久挂起
_AUTH_HEADERS = ("Authorization", "X-ND-AUTH")


def _is_trusted_auth_url(url: str | None) -> bool:
    try:
        parts = urlsplit(url or "")
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and parts.username is None
            and parts.port in (None, 443)
            and (host in ("basic.smartedu.cn", "ykt.cbern.com.cn") or host.endswith(".ykt.cbern.com.cn"))
        )
    except ValueError:
        return False


class TimeoutSession(requests.Session):
    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        return super().request(method, url, **kwargs)

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        # 包括重定向在内，每次发送前按实际地址限制凭据的使用范围。
        if not _is_trusted_auth_url(request.url):
            for name in _AUTH_HEADERS:
                request.headers.pop(name, None)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request: requests.PreparedRequest, response: requests.Response) -> None:
        super().rebuild_auth(prepared_request, response)
        if prepared_request.url != response.request.url:
            # Range 和 If-Range 只适用于取得原数据的地址。
            prepared_request.headers.pop("Range", None)
            prepared_request.headers.pop("If-Range", None)
        if "X-ND-AUTH" in prepared_request.headers and _is_trusted_auth_url(prepared_request.url):
            signed = request_headers(prepared_request.url, prepared_request.method)
            prepared_request.headers.update({name: signed[name] for name in _AUTH_HEADERS})

session = TimeoutSession() # 详情、目录、音频与封面请求统一使用默认超时
session.trust_env = False # 不读取系统或环境变量中的代理配置

headers = { # 设置请求头部，包含认证信息
    "Authorization": "Bearer 0",
    "Origin": "https://basic.smartedu.cn",
    "Referer": "https://basic.smartedu.cn/",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36",
    "X-ND-AUTH": 'MAC id="0",nonce="0",mac="0"',
}

def request_headers(url: str, method: str = "GET") -> dict[str, str]:
    """复制全局请求头，只为可信的 HTTPS 地址添加登录凭据。

    有 mac_key 时生成官网真实签名；只有 Access Token 时仍是占位头，但 id 会换成该 Token。
    延迟导入 config/auth，避免与 config 循环引用。
    """
    from . import auth, config

    result = {name: value for name, value in headers.items() if name not in _AUTH_HEADERS}
    if not _is_trusted_auth_url(url):
        return result

    token = config.access_token
    result["Authorization"] = f"Bearer {token or '0'}"
    result["X-ND-AUTH"] = auth.build_nd_auth(
        url,
        method,
        token,
        config.mac_key,
        config.token_diff,
    )
    return result
