# -*- coding: utf-8 -*-
"""
全局共享的 HTTP 会话与认证头部。
普通目录和详情请求不携带登录信息。仅在下载文件、读取书签映射等需要鉴权的请求中。
调用 request_headers()，为实际访问的可信 HTTPS 地址生成签名。不要向 URL 添加凭据。
"""

import re
from collections.abc import Callable
from threading import Event
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import requests

from . import auth, config

REQUEST_TIMEOUT = (10, 60) # 连接 / 相邻两次收数据的超时秒数
_400_RETRY_DELAYS = (1.0, 3.0)
_AUTH_HEADERS = ("Authorization", "X-ND-AUTH")
_HIDDEN = "<已隐藏>"
# 日志可能在用户更新凭据后才被展示，也可能来自重定向、异常或剪贴板，不能只匹配当前值。
_HEADER_SECRET = re.compile(
    r"""(\b(?:authorization|proxy-authorization|x-nd-auth|cookie|set-cookie)["']?\s*[:=]\s*)[^\r\n]+""",
    re.IGNORECASE,
)
_FIELD_SECRET = re.compile(
    r"""(?<![\w-])((?:(?:(?:access|refresh|auth|id|session)(?:[-_]|%5f)?)?token|mac(?:[-_]|%5f)?key|"""
    r"""signature|sig|x-(?:oss|amz|goog)-(?:signature|security-token|credential)|password|api[-_]?key|"""
    r"""client[-_]?secret|session[-_]?id|ticket|jwt)(?:\\?["']|%22)?\s*(?:[:=]|%3d|%3a)\s*)"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s&#,;}]+)""",
    re.IGNORECASE,
)
_BEARER_SECRET = re.compile(r"""\bBearer\s+[^\s,'"&;]+""", re.IGNORECASE)
_MAC_SECRET = re.compile(r"""\bMAC\s+id\s*=[^\r\n]+""", re.IGNORECASE)
_URL_USERINFO = re.compile(r"(https?://)[^/\s?#]+@", re.IGNORECASE)
_PUBLIC_VIDEO_HOST = r"v[0-9]+\.ykt\.cbern\.com\.cn"


def get_resource(fetch: Callable[[], requests.Response], cancel: Event | None = None) -> requests.Response:
    """附件和章节页码偶尔会短暂返回 400。只重试同一地址，每次重新生成请求头。"""
    response = fetch()
    for delay in _400_RETRY_DELAYS:
        if response.status_code != 400:
            break
        response.close()
        if (cancel or Event()).wait(delay):
            raise requests.RequestException("已停止")
        response = fetch()
    return response


def is_public_video_url(url: str) -> bool:
    """官网公开的静态视频，只接受没有账号、签名和查询参数的原始地址。"""
    return re.fullmatch(
        rf"https://{_PUBLIC_VIDEO_HOST}/(?:[\w-][\w.-]*/)*[\w-][\w.-]*\.(?:m3u8|mp4)", url,
    ) is not None


def redact_sensitive(text: str) -> str:
    """隐藏日志、任务详情和异常中的凭据，保留可用于排查的主机、路径及非敏感参数。"""
    text = _HEADER_SECRET.sub(r"\1" + _HIDDEN, text)
    text = _FIELD_SECRET.sub(r"\1" + _HIDDEN, text)
    text = _BEARER_SECRET.sub("Bearer " + _HIDDEN, text)
    text = _MAC_SECRET.sub("MAC " + _HIDDEN, text)
    text = _URL_USERINFO.sub(r"\1" + _HIDDEN + "@", text)
    credentials = config.current_credentials()
    for secret in (credentials.access_token, credentials.mac_key):
        if secret:
            text = text.replace(secret, _HIDDEN).replace(quote(secret, safe=""), _HIDDEN)
    return text


def explain_error(error: Exception, *, private: bool = False) -> str:
    if isinstance(error, requests.HTTPError) and error.response is not None:
        code = error.response.status_code
        if code == 401 and private and uses_platform_credentials(error.response.url):
            return "需要登录或更新登录信息（HTTP 401）"
        reason = {401: "无法访问此页面，请在官网确认是否可用", 403: "当前访问受限，请在官网确认可用范围",
                  404: "资源不存在或已下线", 429: "请求过于频繁，请稍后重试"}.get(code, "平台暂时无法提供资源")
        return f"{reason}（HTTP {code}）"
    if isinstance(error, requests.Timeout):
        return "连接平台超时，请稍后重试"
    if isinstance(error, requests.RequestException):
        return "网络请求失败，请检查网络连接"
    return redact_sensitive(str(error)) or "无法读取平台返回的数据"


def page_link(url: str) -> str:
    """保留可共享的官网页面参数或公开的静态视频地址。"""
    if is_public_video_url(url):
        return url
    if any(char in url for char in "\r\n\t\\"):
        return ""
    try:
        page = urlsplit(url)
        if page.port not in (None, 80, 443) or page.username is not None:
            return ""
    except ValueError:
        return ""
    if page.scheme not in ("http", "https") or page.hostname not in ("basic.smartedu.cn", "www.zxx.edu.cn"):
        return ""
    # 仅保留可复用的页面定位参数，去除分享链接的跟踪参数、凭据和片段。
    fields = {
        "contentId", "contentType", "catalogType", "subCatalog", "activityId", "courseId", "resourceId",
        "resourceType", "teachingmaterialId", "defaultTag", "chapterId", "classHourId", "fromPrepare",
    }
    query = urlencode([(key, value) for key, value in parse_qsl(page.query) if key in fields])
    return page._replace(scheme="https", netloc=page.hostname, query=query, fragment="").geturl()


def is_trusted_auth_url(url: str | None) -> bool:
    if not url or any(char in url for char in "\r\n\t\0"):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and parts.username is None
            and parts.port in (None, 443)
            and (host in ("basic.smartedu.cn", "ykt.cbern.com.cn") or host.endswith(".ykt.cbern.com.cn"))
            and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host) is not None
        )
    except ValueError:
        return False


def uses_platform_credentials(url: str) -> bool:
    # 公开视频所在的 CDN 只需普通请求。播放清单引用的子目录、分段和重定向同样处理。
    return is_trusted_auth_url(url) and not re.fullmatch(_PUBLIC_VIDEO_HOST, urlsplit(url).hostname or "")


class TimeoutSession(requests.Session):
    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        return super().request(method, url, **kwargs)

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        # 以 requests 最终准备发送的地址为准，包括手动传入请求头和自动重定向的情况。
        if not uses_platform_credentials(request.url):
            for name in _AUTH_HEADERS:
                request.headers.pop(name, None)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request: requests.PreparedRequest, response: requests.Response) -> None:
        super().rebuild_auth(prepared_request, response)
        if prepared_request.url != response.request.url:
            # Range 和 If-Range 只适用于取得原数据的地址。
            prepared_request.headers.pop("Range", None)
            prepared_request.headers.pop("If-Range", None)
        # 重定向到站外时立即清除，包括没有自动跟随、仅返回 Response.next 的情况。
        if not uses_platform_credentials(prepared_request.url) or not uses_platform_credentials(response.request.url):
            for name in _AUTH_HEADERS:
                prepared_request.headers.pop(name, None)
        elif "X-ND-AUTH" in prepared_request.headers:
            signed = request_headers(prepared_request.url, prepared_request.method)
            # 同站跳转可能沿用上一跳的 Bearer。按当前凭据重新生成，也不为播放器补发 Bearer。
            for name in _AUTH_HEADERS:
                prepared_request.headers.pop(name, None)
                if name in response.request.headers and name in signed:
                    prepared_request.headers[name] = signed[name]


session = TimeoutSession()
session.trust_env = False # 不读取系统或环境变量中的代理配置

headers = {
    "Origin": "https://basic.smartedu.cn",
    "Referer": "https://basic.smartedu.cn/",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
}


def request_headers(
    url: str, method: str = "GET", *, purpose: Literal["attachment", "playback", "outline"] = "attachment",
) -> dict[str, str]:
    """为可信地址生成当前请求的认证头。保留未登录和旧版仅 Token 的兼容格式。"""
    result = headers.copy()
    if not uses_platform_credentials(url):
        return result

    credentials = config.current_credentials()
    # 游客播放视频时不带凭据。教材、听力和书签仍需保留游客或旧版仅 Token 的请求格式。
    if purpose == "playback" and not credentials.access_token:
        return result
    # 有密钥时只发送平台签名。多余的 Bearer 可能被对象存储当作自己的凭据，返回 400 InvalidArgument。
    if purpose != "playback" and not credentials.mac_key:
        result["Authorization"] = f"Bearer {credentials.access_token or '0'}"
    result["X-ND-AUTH"] = auth.build_nd_auth(
        url, method, credentials.access_token, credentials.mac_key, credentials.diff,
    )
    return result
