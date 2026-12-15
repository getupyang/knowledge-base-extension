"""Local public OAuth client. Only explicitly authorized Margin requests may use a plan."""

import base64
import hashlib
import html
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

import chatgpt_http as http
from chatgpt_http import PlanError
from chatgpt_store import locked, read, save

DYNAMIC = "dynamic_agent_client"
DIRECT = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + DIRECT
CALLBACK = "/auth/callback"


def owned(origin):
    r = read()
    if r.get("owner", origin) != origin:
        raise PlanError("请使用最初连接 ChatGPT 的 Margin 扩展管理此账号。")
    return r


def enabled(r):
    return bool(r.get("access") and {DIRECT, "resource.invoke"} <= set(r.get("scope", "").split()))


def status(origin):
    with locked():
        r = owned(origin)
        if r.get("until") and r["until"] <= time.time():
            r.update(until=0, message="登录已超时，请重新发起。")
            save(r)
        return dict(
            signedIn=bool(r.get("access")),
            account=r.get("email") or r.get("sub", ""),
            enabled=enabled(r),
            pending=r.get("until", 0) > time.time(),
            message=r.get("message", ""),
            welcome=enabled(r) and not r.get("welcomed"),
            paused=bool(r.get("paused")),
            registered=bool(r.get("client")),
        )


def cleared(r):
    return {k: r[k] for k in ("host", "owner", "client", "sub", "email", "welcomed") if k in r}


def verify(raw, client, nonce, previous):
    try:
        import jwt

        keys = http.request(http.discovery()["jwks_uri"])["keys"]
        kid = jwt.get_unverified_header(raw)["kid"]
        key = next(k for k in keys if k.get("kid") == kid and k.get("use", "sig") == "sig")
        claims = jwt.decode(
            raw,
            jwt.PyJWK.from_dict(key, algorithm="RS256").key,
            algorithms=["RS256"],
            issuer=http.ISSUER,
            audience=client,
            options={"require": ["exp", "sub", "iat", "nonce"]},
        )
        if (
            claims["nonce"] != nonce
            or not claims["sub"]
            or claims.get("azp", client) != client
            or (
                isinstance(claims["aud"], list)
                and len(claims["aud"]) > 1
                and claims.get("azp") != client
            )
            or (previous and claims["sub"] != previous)
        ):
            raise ValueError
        return claims
    except Exception:
        raise PlanError("ChatGPT 身份校验失败，请使用原账号重新登录。") from None


def credentials(data, old):
    try:
        if data.get("token_type", "Bearer").lower() != "bearer" or not data["access_token"]:
            raise ValueError
        return dict(
            access=data["access_token"],
            refresh=data.get("refresh_token", ""),
            scope=data.get("scope", old.get("scope", "")),
            expires=time.time() + int(data["expires_in"]),
        )
    except Exception:
        raise PlanError("ChatGPT 返回的授权不完整，请重新登录。") from None


def finish(attempt, query):
    with locked():
        r = read()
        if r.get("attempt") != attempt["id"] or r.get("until", 0) <= time.time():
            return "此登录已取消或超时，请返回 Margin。"
        r.pop("attempt")
        r.pop("until")
        try:
            if "error" in query:
                raise PlanError("登录已取消或授权被拒绝。可返回 Margin 重新授权。")
            client = query.get("client_id", r.get("client", ""))
            if (
                not re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", client)
                or client == DYNAMIC
                or client != r.get("client", client)
                or not query.get("code")
            ):
                raise PlanError("授权回调无效，请重新登录。")
            r["client"] = client
            save(r)  # Registration survives an expired one-time code.
            data = http.request(
                http.TOKEN,
                form=dict(
                    grant_type="authorization_code",
                    client_id=client,
                    code=query["code"],
                    code_verifier=attempt["verifier"],
                    redirect_uri=attempt["uri"],
                    resource=http.API,
                ),
            )
            claims = verify(data.get("id_token"), client, attempt["nonce"], r.get("sub"))
            r = dict(cleared(r), **credentials(data, {}), session=secrets.token_hex(16))
            r.update(sub=claims["sub"], email=claims.get("email", ""))
            r["message"] = "" if enabled(r) else "已登录，但尚未授权订阅用量。请重新授权。"
        except PlanError as e:
            r["message"] = str(e)
        except Exception:
            r["message"] = "登录未完成，请重试。"
        save(r)
        if r["message"]:
            return r["message"]
        if os.getenv("MEMAI_LLM_PROVIDER", "").strip().lower() == "chatgpt_plan":
            return "ChatGPT 已重新授权。请打开 Margin，确认当前模型仍可用。"
        return (
            "ChatGPT 已授权。回到网页，在 Margin 评注栏的翻译方式中选择「GPT 订阅」。"
            "如需在评注里使用订阅，请点击浏览器工具栏的 Margin 图标，选择模型，"
            "再点「保存并使用 ChatGPT 订阅」。"
        )


class Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Even malformed requests may contain authorization codes.

    def do_GET(self):
        a = self.server.attempt
        url = urlsplit(self.path)
        fields = parse_qs(url.query, keep_blank_values=True)
        if (
            self.headers.get("Host") != urlsplit(a["uri"]).netloc
            or url.path != CALLBACK
            or any(len(v) != 1 for v in fields.values())
            or not secrets.compare_digest(fields.get("state", [""])[0].encode(), a["state"].encode())
        ):
            self.send_error(400)
            return
        self.server.done = True
        try:
            message = finish(a, {k: v[0] for k, v in fields.items()})
        except Exception:
            message = "登录未完成，请返回 Margin 检查连接。"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(
            (
                '<!doctype html><html lang="zh"><meta charset="utf-8"><title>Margin · ChatGPT 授权</title>'
                "<script>history.replaceState(null,'','/')</script><h2>Margin · ChatGPT 授权</h2><p>"
                + html.escape(message)
                + "</p><p>可以关闭此页。若工具栏没有 Margin，请在拼图菜单中打开。</p></html>"
            ).encode()
        )


class Listener(HTTPServer):
    done = False
    timeout = 0.5

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(4)
        return sock, addr

    def handle_error(self, *args):
        pass

    def listen(self):
        with self:
            while not self.done and time.time() < self.attempt["until"]:
                self.handle_request()


def start(origin):
    with locked():
        # Check the verifier before sending the user through browser consent.
        from jwt import PyJWK  # noqa: F401

        r = owned(origin)
        server = Listener(("127.0.0.1", 0), Callback)
        a = {k: secrets.token_urlsafe(32) for k in ("id", "nonce", "state", "verifier")}
        a.update(uri=f"http://127.0.0.1:{server.server_port}{CALLBACK}", until=time.time() + 300)
        server.attempt = a
        r.update(
            owner=origin,
            host=uuid.UUID(r["host"]).urn if r.get("host") else uuid.uuid4().urn,
            attempt=a["id"],
            until=a["until"],
            message="请在官方页面完成登录，随后重新打开 Margin。",
        )
        try:
            save(r)
            threading.Thread(target=server.listen, daemon=True).start()
        except Exception:
            server.server_close()
            raise
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(a["verifier"].encode()).digest())
            .decode()
            .rstrip("=")
        )
        params = dict(
            client_id=r.get("client", DYNAMIC),
            ext_agent_host_id=r["host"],
            redirect_uri=a["uri"],
            response_type="code",
            scope=SCOPES,
            resource=http.API,
            state=a["state"],
            nonce=a["nonce"],
            code_challenge_method="S256",
            code_challenge=challenge,
        )
        if not r.get("client"):
            params["agent_name_hint"] = "Margin"
        elif not enabled(r):
            params["prompt"] = "consent"
        return http.ISSUER + "/api/accounts/authorize?" + urlencode(params)


def manage(origin, action):
    with locked():
        r = owned(origin)
        if action == "welcome":
            r["welcomed"] = True
        elif action == "resume":
            r.update(paused=False, message="")
        elif action == "cancel":
            r.update(until=0, message="已取消登录。")
        elif action == "logout":
            confirmed = not r.get("access")
            if r.get("refresh"):
                for delay in (0, 0.5):
                    time.sleep(delay)
                    try:
                        http.request(
                            http.discovery()["revocation_endpoint"],
                            timeout=8,
                            form=dict(
                                token=r["refresh"],
                                token_type_hint="refresh_token",
                                client_id=r["client"],
                            ),
                        )
                        confirmed = True
                        break
                    except Exception:
                        pass
            r = cleared(r)
            r["message"] = (
                "已退出登录。"
                if confirmed
                else "已在本机退出，未确认远端撤销。请到 ChatGPT 设置断开连接。"
            )
        else:
            raise PlanError("未知操作。")
        save(r)


def access(r):
    if not enabled(r):
        raise PlanError("请在 Margin 登录 ChatGPT 并授权订阅使用。")
    if r.get("expires", 0) <= time.time() + 90:
        if not r.get("refresh"):
            raise PlanError(http.LOGIN, code="invalid_refresh_token")
        data = http.request(
            http.TOKEN,
            form=dict(
                grant_type="refresh_token",
                client_id=r["client"],
                refresh_token=r["refresh"],
                resource=http.API,
            ),
        )
        r.update(credentials(data, r))
        save(r)
        if not enabled(r):
            raise PlanError(http.LOGIN, code="invalid_token")
    return r["access"]


def authorized(origin, session, path, **kwargs):
    token = None
    try:
        with locked():
            r = owned(origin)
            if path == "/responses" and (not session or r.get("session") != session):
                raise PlanError("ChatGPT 连接已变化，请重新发起请求。")
            if path == "/responses" and r.get("paused"):
                raise PlanError(http.LIMIT)
            try:
                token = access(r)
            except PlanError as e:
                if e.code in http.INVALID or e.status == 401:
                    save(dict(cleared(r), message=http.LOGIN))
                raise
        return http.request(http.API + path, token=token, **kwargs)
    except PlanError as e:
        if token and (e.status == 401 or e.code in http.INVALID or e.code == "limit"):
            with locked():
                r = read()
                if r.get("access") == token:
                    save(
                        dict(r, paused=True, message=http.LIMIT)
                        if e.code == "limit"
                        else dict(cleared(r), message=http.LOGIN)
                    )
        raise


def models(origin):
    return http.catalog(authorized(origin, None, "/models"))


def grant(origin, *, require_active=False):
    with locked():
        r = read()
        if require_active and not enabled(r):
            raise PlanError("请在 Margin 扩展的 ChatGPT 订阅设置中登录并授权使用订阅。")
        if origin != r.get("owner") and origin not in ("http://localhost:8765", "http://127.0.0.1:8765"):
            raise PlanError("请使用已授权的 Margin 扩展。")
        return r.get("owner"), r.get("session")


def generate(grant, model, effort, prompt, instructions, search_mode, timeout, *, on_delta=None):
    if not grant or not model:
        raise PlanError("ChatGPT 订阅仅用于已授权的手动请求，请检查模型和连接。")
    body = dict(
        model=model,
        store=False,
        stream=True,
        instructions=instructions,
        input=[dict(role="user", content=prompt)],
    )
    if effort:
        body["reasoning"] = {"effort": effort}
    if search_mode in ("auto", "required"):
        body["tools"] = [{"type": "web_search"}]
    kwargs = {"on_delta": on_delta} if on_delta else {}
    return authorized(*grant, "/responses", body=body, stream=True, timeout=timeout, **kwargs)


def readiness():
    with locked():
        r = read()
        if not enabled(r):
            return "请登录 ChatGPT 并授权订阅使用。"
        return http.LIMIT if r.get("paused") else None
