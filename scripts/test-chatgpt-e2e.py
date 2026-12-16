"""Run the packaged Chrome extension with synthetic OpenAI responses and an isolated engine."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def main(tmp):
    os.environ.update(
        HOME=tmp,
        KB_DATA_DIR=tmp,
        MEMAI_CONFIG_FILE=tmp + "/.kb_config",
        MEMAI_REQUIRE_TOKEN="on",
        MEMAI_LLM_PROVIDER="auto",
        MEMAI_LOCAL_AGENT="none",
        MEMAI_ALLOWED_EXTENSION_IDS="",
        MARGIN_CLOUD_ENDPOINT="disabled",
        MARGIN_INGEST_TOKEN="disabled",
        KB_DISABLE_LEGACY_DB_MIGRATION="1",
        MEMAI_BACKUP_DIR=tmp + "/backups",
        NOTION_TOKEN="",
        NOTION_DATABASE_ID="",
        KB_NOTION_TOKEN="",
        KB_NOTION_DATABASE_ID="",
    )
    import chatgpt_http as http
    import chatgpt_store
    import llm_client

    # Reproduce a fresh installation even on machines with CLI tools or API keys.
    llm_client.find_claude_bin = lambda: None
    llm_client.find_codex_bin = lambda: None
    llm_client._api_key = lambda: ""
    import agent_api
    import time

    class Vault:
        key = None

        def get_password(self, *args):
            return self.key

        def set_password(self, *args):
            self.key = args[-1]

    vault = Vault()
    chatgpt_store.vault = lambda: vault
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    answers = []

    def fake(url, **kw):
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
            claims = dict(
                iss=http.ISSUER,
                sub="reader",
                aud="issued",
                iat=int(time.time()),
                exp=int(time.time()) + 600,
                nonce=kw["form"]["code"],
            )
            return dict(
                id_token=jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"}),
                access_token="fixture-secret",
                refresh_token="fixture-secret",
                expires_in=3600,
                scope="resource.invoke chatgpt.tokens.use.direct",
            )
        if url.endswith("/models"):
            return {
                "models": [dict(slug="fixture", visibility="list", supported_reasoning_levels=["low"])]
            }
        if url.endswith("/revoke"):
            return {}
        assert url == http.API + "/responses"
        body = kw["body"]
        assert body["reasoning"]["effort"] == "low" and not body["store"] and body["stream"]
        if body["model"] == "gpt-6-luna":
            assert body["input"][0]["content"] == "0\tThe blue notebook contains exactly seven pages."
            assert os.environ["MEMAI_LLM_PROVIDER"] == "auto"
            text = "0\t这本蓝色笔记本恰好有七页。"
        elif "意图路由器" in body["instructions"]:
            text = json.dumps(dict(intent="dialogue", role="sparring_partner"))
        else:
            prompt = body["input"][0]["content"]
            assert "seven pages" in prompt
            if "double the number" in prompt:
                text = "14"
            elif answers:
                assert "Add two" in prompt and "7" in prompt
                text = "9"
            else:
                text = "7"
            answers.append(text)
        return http.consume(
            [
                b"data: " + json.dumps(dict(type="response.output_text.delta", delta=text)).encode(),
                b"",
                b'data: {"type":"response.completed"}',
                b"",
            ],
            kw.get("on_delta"),
        )

    http.request = fake
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        os.environ.update(MARGIN_TEST_PORT=str(sock.getsockname()[1]), MARGIN_TEST_DIR=tmp)
        server = uvicorn.Server(uvicorn.Config(agent_api.app, access_log=False, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            subprocess.run(
                ["node", str(ROOT / "scripts/test-chatgpt-extension.cjs"), "mock"], check=True
            )
            assert answers == ["7", "9", "14"]
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(tmp)
