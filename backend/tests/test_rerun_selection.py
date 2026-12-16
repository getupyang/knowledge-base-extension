import sqlite3

from fastapi.testclient import TestClient


def test_rerun_selection_is_quote_bound_and_request_scoped(hermetic, monkeypatch):
    api = hermetic.agent_api
    client = TestClient(api.app)
    seen = []
    monkeypatch.setattr(api, "_start_backup_aware_thread", lambda target, args: target(*args))
    monkeypatch.setattr(api, "run_router", lambda *args, **kw: seen.append(args[3]))
    monkeypatch.setattr(api, "run_agent_v1_fallback", lambda *args, **kw: seen.append(args[4]))
    with sqlite3.connect(api.DB_PATH) as conn:
        ident = conn.execute(
            "INSERT INTO comments (page_url, selected_text, surrounding_text, comment, created_at, updated_at)"
            " VALUES ('https://example.org/test', 'Echo', 'index Echo', 'why?', '2026', '2026')"
        ).lastrowid
    path = f"/comments/{ident}/rerun"
    for quote, context in [("Else", "Else here"), ("Echo", "unrelated")]:
        assert client.post(path, json={"selected_text": quote, "surrounding_text": context}).status_code == 400
    assert not seen
    assert client.post(path, json={"selected_text": "Echo", "surrounding_text": "body Echo"}).status_code == 200
    assert seen == ["body Echo", "body Echo"]
    assert client.post(path).status_code == 200
    assert seen[-2:] == ["index Echo", "index Echo"]
