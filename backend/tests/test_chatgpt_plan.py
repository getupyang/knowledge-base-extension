"""Synthetic OAuth issuer, actual JWT verification, encrypted disk and ASGI."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chatgpt_http as http
import chatgpt_plan as plan
import chatgpt_store as store
import llm_client as llm

ORIGIN = "chrome-extension://" + "a" * 32
SECRET = "fixture-secret"
MODEL = {"slug": "test-model", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]}


class Vault:
    key = None

    def get_password(self, *args):
        return self.key

    def set_password(self, *args):
        self.key = args[-1]


@pytest.fixture
def issuer(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_DATA_DIR", str(tmp_path))
    vault = Vault()
    monkeypatch.setattr(store, "vault", lambda: vault)

    class OfflineListener:
        server_port = 12345

        def __init__(self, *args):
            global listener
            listener = self

        def server_close(self):
            pass

        def listen(self):
            pass

    monkeypatch.setattr(plan, "Listener", OfflineListener)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    state = dict(calls=[], claims={}, scope=plan.SCOPES)

    def request(url, **kw):
        state["calls"].append(url)
        if url.endswith("openid-configuration"):
            return dict(
                issuer=http.ISSUER,
                jwks_uri=http.ISSUER + "/keys",
                revocation_endpoint=http.ISSUER + "/revoke",
            )
        if url.endswith("/keys"):
            return {
                "keys": [
                    dict(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), kid="test")
                ]
            }
        if url == http.TOKEN:
            form = kw["form"]
            assert form["client_id"] == "issued" and form["resource"] == http.API
            if form["grant_type"] == "refresh_token":
                assert form["refresh_token"] == SECRET and "scope" not in form
                if state.get("invalid"):
                    raise http.failure(400, {"error": "invalid_grant"})
                return dict(access_token=SECRET + "2", refresh_token=SECRET + "3", expires_in=3600)
            q = state["query"]
            assert form["redirect_uri"] == q["redirect_uri"]
            challenge = hashlib.sha256(form["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(challenge).decode().rstrip("=") == q["code_challenge"]
            claims = dict(
                iss=http.ISSUER,
                sub="account",
                aud="issued",
                iat=int(time.time()),
                exp=int(time.time()) + 600,
                nonce=q["nonce"],
                email="reader@example.invalid",
            )
            claims.update(state["claims"])
            signed = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})
            return dict(
                id_token=signed,
                access_token=SECRET,
                refresh_token=SECRET,
                expires_in=3600,
                scope=state["scope"],
            )
        if url.endswith("/revoke"):
            assert kw["form"]["token_type_hint"] == "refresh_token"
            return {}
        if url.endswith("/models"):
            return {"models": [MODEL, dict(MODEL, visibility="hide")]}
        if url.endswith("/responses"):
            state["body"] = kw["body"]
            if state.get("error"):
                raise state["error"]
            return "answer", True
        raise AssertionError("unexpected endpoint")

    monkeypatch.setattr(http, "request", request)
    return state


def begin(state):
    url = urlsplit(plan.start(ORIGIN))
    assert url.hostname == "auth.openai.com"
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    state["query"] = q
    return q


def callback(q, **changes):
    fields = dict(state=q["state"], code=SECRET, client_id="issued")
    fields.update(changes)
    assert SECRET not in plan.finish(listener.attempt, fields)


def test_missing_login_dependency_is_actionable_and_private(issuer, monkeypatch):
    with monkeypatch.context() as missing:
        missing.setitem(sys.modules, "jwt", None)
        with pytest.raises(http.PlanError, match="requirements.txt"):
            plan.start(ORIGIN)
    assert not plan.status(ORIGIN)["pending"]

    def missing_vault():
        raise ImportError(SECRET)

    monkeypatch.setattr(store, "vault", missing_vault)
    with pytest.raises(http.PlanError, match="requirements.txt") as exc:
        plan.start(ORIGIN)
    assert SECRET not in str(exc.value)
    assert not plan.status(ORIGIN)["pending"]


@pytest.mark.parametrize("provider", ["auto", "claude_code", "chatgpt_plan"])
def test_callback_distinguishes_authorization_and_activation(issuer, monkeypatch, provider):
    monkeypatch.setenv("MEMAI_LLM_PROVIDER", provider)
    q = begin(issuer)
    message = plan.finish(listener.attempt, dict(state=q["state"], code=SECRET, client_id="issued"))
    assert plan.status(ORIGIN)["enabled"]
    assert ("保存并使用 ChatGPT 订阅" in message) == (provider != "chatgpt_plan")
    assert os.environ["MEMAI_LLM_PROVIDER"] == provider


def test_registration_refresh_reload_logout(issuer, capsys):
    q = begin(issuer)
    import uuid

    host = uuid.UUID(q["ext_agent_host_id"])
    assert host.version == 4 and host.urn == q["ext_agent_host_id"]
    assert q["client_id"] == plan.DYNAMIC and q["agent_name_hint"] == "Margin"
    callback(q)
    assert plan.status(ORIGIN)["enabled"]
    assert SECRET not in json.dumps(plan.status(ORIGIN))
    assert SECRET.encode() not in (store.directory() / "session").read_bytes()
    assert plan.models(ORIGIN) == [dict(id="test-model", name="test-model", efforts=["low"])]
    with store.locked():
        store.save(dict(store.read(), expires=0))
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(plan.models, [ORIGIN] * 2))
    assert issuer["calls"].count(http.TOKEN) == 2
    assert store.read()["refresh"] == SECRET + "3"
    old = plan.grant(ORIGIN)
    plan.manage(ORIGIN, "logout")
    assert issuer["calls"][-1].endswith("/revoke") and "access" not in store.read()
    q2 = begin(issuer)
    assert q2["client_id"] == "issued" and q2["ext_agent_host_id"] == q["ext_agent_host_id"]
    assert "agent_name_hint" not in q2 and q2["state"] != q["state"]
    callback(q2)
    with pytest.raises(http.PlanError):
        plan.generate(old, "test-model", "", "question", "", "auto", 3)
    assert SECRET not in str(capsys.readouterr())


@pytest.mark.parametrize("claims", [{"nonce": "wrong"}, {"aud": "wrong"}, {"iss": "wrong"}, {"exp": 1}])
def test_identity_rejected(issuer, claims):
    issuer["claims"] = claims
    callback(begin(issuer))
    assert not plan.status(ORIGIN)["signedIn"]
    assert store.read()["client"] == "issued"


def test_cancel_denial_and_permission(issuer):
    q = begin(issuer)
    plan.manage(ORIGIN, "cancel")
    callback(q)
    callback(begin(issuer), error="access_denied")
    assert http.TOKEN not in issuer["calls"]
    issuer["scope"] = "openid email"
    callback(begin(issuer))
    assert plan.status(ORIGIN)["signedIn"] and not plan.status(ORIGIN)["enabled"]
    with pytest.raises(http.PlanError):
        plan.models(ORIGIN)
    with pytest.raises(http.PlanError):
        plan.status(ORIGIN.replace("a" * 32, "b" * 32))


def test_expired_and_revoked(issuer):
    callback(begin(issuer))
    store.save(dict(store.read(), expires=0))
    issuer["invalid"] = True
    with pytest.raises(http.PlanError, match="重新登录"):
        plan.models(ORIGIN)
    assert not plan.status(ORIGIN)["signedIn"]


def test_no_background_no_billing_fallback_and_quota(issuer, monkeypatch):
    callback(begin(issuer))
    monkeypatch.setenv("MEMAI_LLM_PROVIDER", "chatgpt_plan")
    monkeypatch.setenv("MEMAI_LLM_API_KEY", SECRET)
    monkeypatch.setenv("MEMAI_LLM_FALLBACK", "api")
    monkeypatch.setenv("MEMAI_CHATGPT_MODEL", "test-model")
    monkeypatch.setenv("MEMAI_CHATGPT_EFFORT", "low")
    monkeypatch.setattr(llm, "OpenAICompatibleProvider", lambda: pytest.fail("billing fallback"))
    client = llm.get_llm_client()
    with pytest.raises(llm.LLMError):
        client.generate_text("worker")
    marker = llm.plan_grant.set(plan.grant(ORIGIN))
    try:
        assert client.generate_text("q", "s", search_mode="required") == "answer"
        assert issuer["body"] == dict(
            model="test-model",
            store=False,
            stream=True,
            instructions="s",
            input=[dict(role="user", content="q")],
            reasoning={"effort": "low"},
            tools=[{"type": "web_search"}],
        )
        assert client.last_call_meta["runtime"] == "responses"
        issuer["error"] = http.failure(
            429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": SECRET}}
        )
        for _ in range(2):
            with pytest.raises(llm.LLMError, match="额度"):
                client.generate_text("q")
        assert issuer["calls"].count(http.API + "/responses") == 2
        assert SECRET not in str(client.last_call_meta)
        plan.manage(ORIGIN, "resume")
        issuer["error"] = http.failure(401, {})
        with pytest.raises(llm.LLMError, match="重新登录"):
            client.generate_text("q")
        assert not plan.status(ORIGIN)["signedIn"]
    finally:
        llm.plan_grant.reset(marker)


def test_sse_completion():
    delta = b'data: {"type":"response.output_text.delta","delta":"ok"}\r\n\r\n'
    assert http.consume(io.BytesIO(delta + b'data: {"type":"response.completed"}\n\n')) == ("ok", False)
    for end in [
        b"[DONE]",
        b'{"type":"response.incomplete"}',
        b'{"type":"response.failed"}',
        b'{"type":"error"}',
    ]:
        with pytest.raises(http.PlanError):
            http.consume(io.BytesIO(delta + b"data: " + end + b"\n\n"))


def test_pairing_worker_and_manual_notebook(hermetic, issuer, monkeypatch):
    from fastapi.testclient import TestClient
    import sqlite3

    api = hermetic.agent_api
    client = TestClient(api.app)
    monkeypatch.setenv("MEMAI_REQUIRE_TOKEN", "off")
    monkeypatch.setenv("MEMAI_ALLOWED_EXTENSION_IDS", "")
    monkeypatch.setenv("MEMAI_LLM_PROVIDER", "chatgpt_plan")
    monkeypatch.setenv("MEMAI_CHATGPT_MODEL", "test-model")
    headers = {"origin": ORIGIN, "x-margin-token": api._pair_token()}
    endpoint = "/config/chatgpt/status"
    assert client.post(endpoint, headers={"origin": ORIGIN}).status_code == 401
    callback(begin(issuer))
    assert SECRET not in client.post(endpoint, headers=headers).text
    other = dict(headers, origin="chrome-extension://" + "b" * 32)
    assert client.post(endpoint, headers=other).status_code == 409
    assert client.post("/notebook/chat", headers=other, json={"message": "q"}).status_code == 403
    assert client.post("/notebook/chat", json={"message": "q"}).status_code == 401
    result = client.post("/notebook/chat", headers=headers, json={"message": "q"})
    assert result.status_code == 200 and "answer" in result.text
    assert issuer["calls"].count(http.API + "/responses") == 1
    with sqlite3.connect(api.DB_PATH) as db:
        db.execute("INSERT INTO jobs(kind,created_at) VALUES ('memory_growth_for_comment','2026-01-01')")
        before = db.execute("SELECT id,status,attempts FROM jobs").fetchall()
        assert any(status == "queued" for _, status, _ in before)
        assert hermetic.worker.lease_next_job(db) is None
        assert db.execute("SELECT id,status,attempts FROM jobs").fetchall() == before
        db.rollback()
    with pytest.raises(llm.LLMError):
        llm.get_llm_client().generate_text("background")
    assert issuer["calls"].count(http.API + "/responses") == 1


def test_page_translation_uses_only_authorized_subscription(hermetic, issuer, monkeypatch):
    from fastapi.testclient import TestClient

    api = hermetic.agent_api
    client = TestClient(api.app)
    endpoint = "/translate/page"
    body = {"blocks": ["English paragraph", "Run `/resume`."]}
    monkeypatch.setenv("MEMAI_REQUIRE_TOKEN", "off")
    monkeypatch.setenv("MEMAI_ALLOWED_EXTENSION_IDS", "")
    monkeypatch.setenv("MEMAI_LLM_PROVIDER", "codex_cli")
    headers = {"origin": ORIGIN, "x-margin-token": api._pair_token()}
    assert client.post(endpoint, headers={"origin": ORIGIN}, json=body).status_code == 401
    assert client.post(endpoint, headers=dict(headers, origin="https://example.com"), json=body).status_code == 403
    assert client.post(endpoint, headers=headers, json=body).status_code == 409
    callback(begin(issuer))
    other = dict(headers, origin="chrome-extension://" + "b" * 32)
    assert client.post(endpoint, headers=other, json=body).status_code == 409
    assert client.post(endpoint, headers=headers, json={"blocks": ["English"] * 9}).status_code == 422
    assert client.post(endpoint, headers=headers, json={"blocks": ["a" * 12001]}).status_code == 422

    def responses(url, **kwargs):
        assert url == http.API + "/responses"
        sent = kwargs["body"]
        assert sent["model"] == "gpt-6-luna" and not sent["store"] and "tools" not in sent
        assert sent["input"] == [{"role": "user", "content": "0\tEnglish paragraph\n1\tRun `/resume`."}]
        for delta in ("0\t英文", "段落\n1\t运行 `/resume`。"):
            kwargs["on_delta"](delta)
        return "0\t英文段落\n1\t运行 `/resume`。", False

    monkeypatch.setattr(http, "request", responses)
    result = client.post(endpoint, headers=headers, json=body)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert [json.loads(line) for line in result.text.splitlines()] == [
        {"index": 0, "text": "英文段落"}, {"index": 1, "text": "运行 `/resume`。"}, {"done": True},
    ]
    assert os.environ["MEMAI_LLM_PROVIDER"] == "codex_cli"


def test_no_cross_login_or_retry(issuer):
    callback(begin(issuer))
    plan.manage(ORIGIN, "logout")
    stale = plan.grant(ORIGIN)
    callback(begin(issuer))
    with pytest.raises(http.PlanError):
        plan.generate(stale, "test-model", "", "q", "", "auto", 2)
    assert http.API + "/responses" not in issuer["calls"]


def test_different_identity_and_transient_failure(issuer):
    callback(begin(issuer))
    original = plan.grant(ORIGIN)
    issuer["claims"] = {"sub": "other"}
    callback(begin(issuer))
    assert plan.grant(ORIGIN) == original
    issuer["error"] = http.failure(503, {"error": {"message": SECRET}})
    with pytest.raises(http.PlanError) as exc:
        plan.generate(original, "test-model", "", "q", "", "auto", 2)
    assert SECRET not in str(exc.value) and plan.grant(ORIGIN) == original


def test_bad_signature_and_unconfirmed_logout(issuer, monkeypatch):
    original = http.request

    def wrong_keys(url, **kwargs):
        if url.endswith("/keys"):
            other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            return {
                "keys": [
                    dict(
                        jwt.algorithms.RSAAlgorithm.to_jwk(other.public_key(), as_dict=True), kid="test"
                    )
                ]
            }
        return original(url, **kwargs)

    monkeypatch.setattr(http, "request", wrong_keys)
    callback(begin(issuer))
    assert not plan.status(ORIGIN)["signedIn"]
    monkeypatch.setattr(http, "request", original)
    callback(begin(issuer))
    monkeypatch.setattr(http, "discovery", lambda: {})
    plan.manage(ORIGIN, "logout")
    assert "未确认" in plan.status(ORIGIN)["message"]
    assert "refresh" not in store.read()


def test_router_stops_on_plan_failure(hermetic, issuer, monkeypatch):
    api = hermetic.agent_api
    callback(begin(issuer))
    monkeypatch.setenv("MEMAI_LLM_PROVIDER", "chatgpt_plan")
    monkeypatch.setenv("MEMAI_CHATGPT_MODEL", "test-model")
    issuer["error"] = http.failure(403, {"error": {"message": SECRET}})
    marker = llm.plan_grant.set(plan.grant(ORIGIN))
    try:
        with pytest.raises(llm.LLMConfigError, match="权限"):
            api.run_router("https://example.invalid", "title", "selection", "context", "question")
        assert issuer["calls"].count(http.API + "/responses") == 1
    finally:
        llm.plan_grant.reset(marker)


def test_macos_loopback_exclusion_keeps_system_proxy(monkeypatch):
    u = http.urllib.request
    env = {"no": "localhost,127.0.0.1,::1,"}
    system = {"https": "http://proxy.invalid:8080"}
    with monkeypatch.context() as m:
        m.setattr(sys, "platform", "darwin")
        # Linux aliases getproxies to getproxies_environment at import time.
        # Exercise the real environment parser on both platforms.
        for key in list(os.environ):
            if key.lower().endswith("_proxy"):
                m.delenv(key)
        m.setenv("no_proxy", env["no"])
        m.setattr(u, "getproxies_macosx_sysconf", lambda: system, raising=False)
        m.setattr(u, "proxy_bypass_macosx_sysconf", lambda host: host == "api.openai.com", raising=False)
        assert http.proxy_handler(http.TOKEN).proxies == system
        assert http.proxy_handler(http.API).proxies == {}
        env["https"] = "http://explicit.invalid"
        m.setenv("https_proxy", env["https"])
        assert http.proxy_handler(http.TOKEN).proxies == env


def test_region_error_is_specific_and_private():
    error = http.failure(403, {"error": {"code": "unsupported_country_region_territory", "message": SECRET}})
    assert "地区" in str(error) and SECRET not in str(error)
