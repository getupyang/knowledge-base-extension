"""Check the serialized reporting requests with a disposable DB and no network."""
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def check():
    import agent_api as api

    since = "2025-01-01T00:00:00Z"
    now = "2025-01-02T00:00:00Z"
    install = "synthetic-install"
    legacy = "page_synthetic_hash"
    nested = json.dumps({"rows": [{"page_id": legacy, "status": "ok"}]})
    with sqlite3.connect(api.DB_PATH) as conn:
        conn.execute("""INSERT INTO telemetry_outbox
            (event_id,event_name,anonymous_install_id,page_id,created_at,properties_json)
            VALUES ('e','highlight_saved',?,?,?,?)""", (install, legacy, now, nested))
        conn.execute("""INSERT INTO llm_call_ledger
            (call_id,stage,status,anonymous_install_id,page_id,created_at,updated_at,actual_usage_json)
            VALUES ('c','reply','done',?,?,?,?,?)""", (install, legacy, now, now, nested))
        conn.execute("""INSERT INTO support_reports
            (report_id,anonymous_install_id,page_id,created_at,updated_at,diagnostic_json,user_note)
            VALUES ('r',?,?,?,?,?, 'explicit feedback')""", (install, legacy, now, now, nested))

    sent = {}

    def capture(request, **kwargs):
        sent[request.selector] = json.loads(request.data)
        response = io.BytesIO(b'{}')
        response.status = 200
        return response

    with patch.object(api, "CLOUD_ENDPOINT", "https://example.invalid"), \
            patch.object(api, "CLOUD_INGEST_TOKEN", "synthetic"), \
            patch.object(api._ingest, "active", return_value={install: since}) as active, \
            patch.object(api._ingest.http, "open", side_effect=capture):
        active.return_value = {}
        assert not api._cloud_post("/api/events", {}, install, since)[0] and not sent
        active.return_value = {install: since}
        for sync in (api._cloud_sync_events_once, api._cloud_sync_ledger_once,
                     api._cloud_sync_support_reports_once):
            assert sync(install, since) == 1
            assert sync(install, since) == 0
    assert sent["/api/events"]["events"][0]["event_name"] == "highlight_saved"
    assert sent["/api/ledger"]["rows"][0]["call_id"] == "c"
    assert sent["/api/support-reports"]["rows"][0]["user_note"] == "explicit feedback"
    for payload in sent.values():
        serialized = json.dumps(payload)
        assert legacy not in serialized and '"page_id"' not in serialized
        assert '"status": "ok"' in serialized
    script = (ROOT / "src/content/index.js").read_text()
    assert "getTelemetryPageId" not in script and "page_id:" not in script
    print("PASS consent, queued events, AI ledger, support reports, nested diagnostics, extension")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(HOME=tmp, KB_DATA_DIR=tmp, MARGIN_CLOUD_ENDPOINT="disabled")
        check()
