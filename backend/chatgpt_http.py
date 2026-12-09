"""Public SIWC endpoints only. Never propagate raw bodies, headers or transport errors."""

import json
import re
import time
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


class StreamResult(tuple):
    """A (text, searched) result with allowlisted transport metadata."""

    def __new__(cls, text, searched, trace):
        result = super().__new__(cls, (text, searched))
        result.trace = trace
        return result


def _request_id(headers):
    value = headers.get("x-request-id", "") if headers is not None else ""
    return value if re.fullmatch(r"req_[A-Za-z0-9_-]{1,96}", value) else ""


def request(url, *, form=None, token=None, body=None, timeout=20, stream=False):
    headers = {"Accept": "text/event-stream" if stream else "application/json"}
    payload = None
    if form is not None:
        payload = urllib.parse.urlencode(form).encode()
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    request_id = ""
    try:
        req = urllib.request.Request(url, payload, headers)
        started_at = time.monotonic()
        with urllib.request.build_opener(NoRedirect).open(req, timeout=timeout) as response:
            if stream:
                request_id = _request_id(response.headers)
                trace = {
                    "request_id": request_id,
                    "http_status": response.status,
                    "wire_trace": {"endpoint": "/v1/responses", "transport": "sse"},
                }
                text, searched = consume(response, trace=trace, started_at=started_at)
                return StreamResult(text, searched, trace)
            raw = response.read(4_000_000)
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        with e:
            try:
                data = json.loads(e.read(65536))
            except Exception:
                data = {}
        error = failure(e.code, data)
        error.request_id = _request_id(e.headers)
        raise error from None
    except PlanError as e:
        e.request_id = request_id
        raise
    except Exception:
        error = PlanError(NETWORK)
        error.request_id = request_id
        raise error from None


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


def consume(lines, *, trace=None, started_at=None):
    chunks, search_events = [], set()
    first_text_ms = None
    started_at = time.monotonic() if started_at is None else started_at
    for event in events(lines):
        kind = event.get("type")
        response = event.get("response") or {}
        if kind == "response.output_text.delta":
            delta = event["delta"]
            if delta and first_text_ms is None:
                first_text_ms = round((time.monotonic() - started_at) * 1000, 1)
            chunks.append(delta)
        elif kind == "response.web_search_call.completed":
            search_events.add(event.get("item_id") or event.get("output_index"))
        elif kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
            raise failure(0, response or event)
        elif kind == "response.completed":
            if response.get("status", "completed") != "completed":
                raise failure(0, response)
            output = response.get("output", [])
            output_search_calls = sum(i.get("type") == "web_search_call" for i in output)
            search_calls = max(len(search_events), output_search_calls)
            final = "".join(
                p["text"]
                for i in output
                if i.get("type") == "message"
                for p in i.get("content", [])
                if p.get("type") == "output_text"
            )
            text = final or "".join(chunks)
            if text.strip():
                if trace is not None:
                    model = response.get("model") or ""
                    usage = response.get("usage") or {}
                    trace.update(
                        actual_model=(model if isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", model) else None),
                        input_tokens_actual=_usage_tokens(usage, "input_tokens"),
                        output_tokens_actual=_usage_tokens(usage, "output_tokens"),
                        first_text_ms=first_text_ms,
                        tool_calls_actual=search_calls if "output" in response or search_calls else None,
                    )
                    trace["wire_trace"].update(completion_event=kind, web_search_calls=search_calls)
                return text, bool(search_calls)
            break
    raise PlanError("ChatGPT 响应中断或没有完整文本，请重试。")


def _usage_tokens(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None
