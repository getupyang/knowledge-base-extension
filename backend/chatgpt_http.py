"""Public SIWC endpoints only. Never propagate raw bodies, headers or transport errors."""

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
TOKEN = ISSUER + "/api/accounts/oauth/token"
USAGE = "https://chatgpt.com/settings/usage"
LOGIN = "ChatGPT 授权已失效，请在 Margin 重新登录。"
LIMIT = "ChatGPT 订阅或应用额度已达上限。请管理用量，恢复后在设置中继续使用。 " + USAGE
NETWORK = "无法连接 OpenAI 或响应异常，请检查网络后重试。"
INVALID = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
    "invalid_token",
}


class PlanError(Exception):
    def __init__(self, message, status=0, code=""):
        super().__init__(message)
        self.status, self.code = status, code
        self.request_id = ""


def failure(status, data):
    error = data.get("error", data) if isinstance(data, dict) else {}
    code = error.get("code") if isinstance(error, dict) else error
    code = code if isinstance(code, str) else ""
    if code in INVALID or status == 401:
        return PlanError(LOGIN, status, code)
    if code == "subscription_sharing_usage_limit_exceeded" or (
        status == 429 and code == "insufficient_quota"
    ):
        return PlanError(LIMIT, status, "limit")
    if status == 429 or code == "rate_limit_exceeded":
        return PlanError("ChatGPT 请求过于频繁或用量受限，请稍后重试或管理用量。 " + USAGE, status)
    if code == "unsupported_country_region_territory":
        return PlanError("OpenAI 不支持当前网络所在的国家或地区。请检查系统网络设置和服务可用地区。", status, code)
    if status == 403 or code.endswith(
        ("_not_eligible", "_not_authorized", "_invalid_authorization_context")
    ):
        return PlanError("账号、工作区或策略不支持此次订阅调用。请检查 ChatGPT 权限和用量。", status)
    if status == 400 or code.endswith("_unsupported_capability"):
        return PlanError("ChatGPT 不支持当前请求。请刷新模型，检查推理强度和网页搜索权限。", status)
    return PlanError(NETWORK, status)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def proxy_handler(url):
    # start.sh sets NO_PROXY for loopback. On macOS even that alone makes
    # urllib ignore System Settings. Respect both sets of exclusions.
    u = urllib.request
    if sys.platform == "darwin" and set(u.getproxies_environment()) == {"no"}:
        host = urllib.parse.urlsplit(url).hostname
        if u.proxy_bypass_macosx_sysconf(host):
            return u.ProxyHandler({})
        # ProxyHandler also checks NO_PROXY before connecting.
        return u.ProxyHandler(u.getproxies_macosx_sysconf())
    return u.ProxyHandler()


def request(url, *, form=None, token=None, body=None, timeout=20, stream=False, on_delta=None):
    headers = {"Accept": "text/event-stream" if stream else "application/json"}
    payload = None
    if form is not None:
        payload = urllib.parse.urlencode(form).encode()
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        req = urllib.request.Request(url, payload, headers)
        with urllib.request.build_opener(NoRedirect, proxy_handler(url)).open(req, timeout=timeout) as response:
            if stream:
                return consume(response, on_delta)
            raw = response.read(4_000_000)
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        with e:
            try:
                data = json.loads(e.read(65536))
            except Exception:
                data = {}
        error = failure(e.code, data)
        request_id = e.headers.get("x-request-id", "")
        if re.fullmatch(r"req_[A-Za-z0-9_-]{1,96}", request_id):
            error.request_id = request_id
        raise error from None
    except PlanError:
        raise
    except Exception:
        raise PlanError(NETWORK) from None


def discovery():
    doc = request(ISSUER + "/.well-known/openid-configuration")
    if doc.get("issuer") != ISSUER or any(
        not doc.get(k, "").startswith(ISSUER + "/") for k in ("jwks_uri", "revocation_endpoint")
    ):
        raise PlanError("OpenAI 身份服务配置校验失败。")
    return doc


def catalog(data):
    result = []
    for m in data.get("models", []):
        slug = m.get("slug", "")
        if m.get("visibility") != "list" or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", slug):
            continue
        levels = []
        for item in m.get("supported_reasoning_levels") or []:
            level = item.get("effort") if isinstance(item, dict) else item
            if isinstance(level, str) and re.fullmatch("[a-z0-9_-]{1,32}", level):
                levels.append(level)
        result.append(dict(id=slug, name=m.get("display_name") or slug, efforts=levels))
    if not result:
        raise PlanError("此账号没有可用模型，请检查工作区及订阅权限。")
    return result


def events(lines):
    data = []
    for raw in lines:
        line = raw.decode().rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line and data:
            value = "\n".join(data)
            data.clear()
            if value == "[DONE]":
                break
            yield json.loads(value)


def consume(lines, on_delta=None):
    chunks, searched = [], False
    for event in events(lines):
        kind = event.get("type")
        response = event.get("response") or {}
        if kind == "response.output_text.delta":
            chunks.append(event["delta"])
            if on_delta:
                on_delta(event["delta"])
        elif kind == "response.web_search_call.completed":
            searched = True
        elif kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
            raise failure(0, response or event)
        elif kind == "response.completed":
            if response.get("status", "completed") != "completed":
                raise failure(0, response)
            output = response.get("output", [])
            searched |= any(i.get("type") == "web_search_call" for i in output)
            final = "".join(
                p["text"]
                for i in output
                if i.get("type") == "message"
                for p in i.get("content", [])
                if p.get("type") == "output_text"
            )
            text = final or "".join(chunks)
            if text.strip():
                return text, searched
            break
    raise PlanError("ChatGPT 响应中断或没有完整文本，请重试。")
