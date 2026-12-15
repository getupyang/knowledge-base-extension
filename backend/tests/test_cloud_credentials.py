def test_cloud_settings_have_no_bundled_bearer(hermetic):
    settings = hermetic.agent_api._cloud_settings
    endpoint, token = settings({})
    assert endpoint.startswith("https://")
    assert token == ""
    assert settings({"MARGIN_INGEST_TOKEN": "disabled"}) == (endpoint, "")


def test_configured_ingest_credentials_and_opt_out(hermetic):
    settings = hermetic.agent_api._cloud_settings
    env = {"MARGIN_CLOUD_ENDPOINT": "https://stats.example/", "MARGIN_INGEST_TOKEN": "fixture-token"}
    assert settings(env) == ("https://stats.example", "fixture-token")
    assert settings({**env, "MARGIN_CLOUD_ENDPOINT": "disabled"})[0] == ""


def test_enrollment_and_upload_follow_paired_consent(hermetic, monkeypatch):
    import io
    import json
    import sqlite3
    import time
    from fastapi.testclient import TestClient

    api = hermetic.agent_api
    install_id = "install-credential-test"
    since = "2026-01-01T00:00:00+00:00"
    client = TestClient(api.app)
    payload = {"install_id": install_id, "since": since}
    headers = {"origin": "chrome-extension://" + "a" * 32, "x-margin-token": api._pair_token()}
    assert client.post("/telemetry/consent", json=payload).status_code == 403
    calls = []

    def receive(req, timeout):
        data = json.loads(req.data)
        if req.full_url.endswith("/enroll"):
            calls.append(("enroll", data["proof"]))
            return io.BytesIO(json.dumps({"token": "mi1.fixture", "expires_at": int(time.time()) + 3600}).encode())
        calls.append(("events", [r["event_id"] for r in data["events"]]))
        assert req.get_header("Authorization") == "Bearer mi1.fixture"
        response = io.BytesIO(b'{"accepted":1}')
        response.status = 200
        return response

    monkeypatch.setattr(api, "CLOUD_INGEST_TOKEN", "")
    monkeypatch.setattr(api, "CLOUD_ENDPOINT", "https://stats.example")
    monkeypatch.setattr(api._ingest.http, "open", receive)
    with sqlite3.connect(api.DB_PATH) as db:
        for key, owner, ts in [("pre", install_id, "2024-01-01"), ("post", install_id, "2026-02-01"),
                               ("other", "other-install", "2026-02-01")]:
            db.execute("""INSERT INTO telemetry_outbox
                (event_id,event_name,anonymous_install_id,created_at) VALUES (?,?,?,?)""",
                (key, "fixture", owner, ts))
    assert api._cloud_sync_events_once(install_id, since) == 0
    assert calls == []
    assert client.post("/telemetry/consent", json=payload, headers=headers).status_code == 200
    assert api._cloud_sync_events_once(install_id, since) == 1
    assert [call[0] for call in calls] == ["enroll", "events"]
    assert calls[1][1] == ["post"]
    from install_ingest import installation_proof
    assert calls[0][1] == installation_proof(api.DATA_DIR, install_id)
    assert installation_proof(api.DATA_DIR, "other-install") != calls[0][1]
    assert api._ingest.bearer(api.CLOUD_ENDPOINT, install_id) == "mi1.fixture"
    assert len(calls) == 2
    assert client.post("/telemetry/consent", json={**payload, "since": None}, headers=headers).status_code == 200
    assert not api._cloud_post("/api/events", {}, install_id, since)[0]
    assert len(calls) == 2
