import json
import sqlite3

import pytest


def make_db(tmp_path, hermetic, monkeypatch, name):
    path = tmp_path / f"{name}.db"
    with monkeypatch.context() as patch:
        patch.setattr(hermetic.agent_api, "DB_PATH", str(path))
        hermetic.agent_api.init_db()
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def insert(db, table, **row):
    columns = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)
    db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(row.values()))


NOW = "2026-01-02T03:04:05"
LATER = "2026-01-03T03:04:05"


def seed(db, tag):
    insert(db, "comments", id=1, page_url=f"https://{tag}.example", selected_text="selected",
           comment=f"{tag} question", client_capture_id=f"{tag}-capture", created_at=NOW, updated_at=NOW)
    insert(db, "replies", id=1, comment_id=1, author="agent", content=f"{tag} response",
           debug_meta=json.dumps({"context_pack_id": 1, "strategy_policy_version": "v1",
                                  "llm": {"answer_call": {"api_base_url": "https://secret.example"}}}),
           created_at=NOW)
    insert(db, "memory_input_events", id=1, comment_id=1, reply_id=1, actor="agent",
           event_type="agent_reply_added", source_type="reply", source_id=1, content="answer",
           growth_status="done", growth_job_ids="[1,2]", created_at=NOW, updated_at=NOW)
    for job_id, status in ((1, "done"), (2, "running")):
        insert(db, "jobs", id=job_id, kind="memory_growth_for_comment", status=status,
               payload_json='{"comment_id":1,"event_id":1,"_runtime":{"api_key":"synthetic-secret"}}',
               created_at=NOW if job_id == 1 else LATER, lease_expires_at=LATER)
    insert(db, "rule_candidates", id=1, comment_id=1, event_id=1, rule_text=f"{tag} rule",
           produced_by_job_id=1, created_at=NOW)
    insert(db, "skill_generations", id=1, kind="skills", trigger_reason="manual", job_id=1,
           trigger_payload='{"source_kind":"rule_candidates","max_candidate_id_at_distill":1,"source_item_ids":["candidate_1"]}',
           created_at=NOW)
    insert(db, "working_skills", id=1, name="skill", description=tag, generation_id=1,
           evidence_rule_ids='["candidate_1","rule_001"]', created_at=NOW)
    insert(db, "profile_snapshots", id=1, one_liner=tag, generation_id=1,
           uncategorized_rule_ids='["candidate_1"]', created_at=NOW)
    insert(db, "context_packs", id=1, comment_id=1, reply_id=1, identity_snapshot_id=1, query_text=tag,
           selected_skill_ids="[1]", episodic_comment_ids="[1]", created_at=NOW)
    insert(db, "thinking_summaries", id=1, title="Thinking", synthesis_md=f"Inspect [c#1] for {tag}",
           evidence_comment_ids="[1]", produced_by_job_id=1, created_at=NOW)
    insert(db, "memory_intake_ledger", id=1, comment_id=1, growth_status="done", growth_job_ids="[1]",
           notion_status="pending", created_at=NOW, updated_at=NOW)
    db.commit()


def test_merge_remaps_collision_and_is_idempotent(tmp_path, hermetic, monkeypatch):
    from backup_database import merge_backup_database

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "destination")
    seed(src, "source")
    seed(dst, "local")
    result = merge_backup_database(src, dst, rule_ids={"rule_001": "rule_009"})
    comment_id = result["comment_ids"][1]
    reply_id = result["reply_ids"][1]
    assert comment_id != 1 and reply_id != 1
    assert dst.execute("SELECT comment_id FROM replies WHERE id=?", (reply_id,)).fetchone()[0] == comment_id
    event = dst.execute("SELECT * FROM memory_input_events WHERE comment_id=?", (comment_id,)).fetchone()
    assert (event["source_id"], event["reply_id"], event["growth_status"]) == (reply_id, reply_id, "done")
    jobs = [dst.execute("SELECT * FROM jobs WHERE id=?", (i,)).fetchone()
            for i in json.loads(event["growth_job_ids"])]
    assert [job["status"] for job in jobs] == ["done", "restore_paused"]
    assert all(job["lease_expires_at"] is None for job in jobs)
    assert json.loads(jobs[0]["payload_json"]) == {"comment_id": comment_id, "event_id": event["id"]}
    candidate = dst.execute("SELECT * FROM rule_candidates WHERE comment_id=?", (comment_id,)).fetchone()
    assert (candidate["event_id"], candidate["produced_by_job_id"]) == (event["id"], jobs[0]["id"])
    skills = dst.execute("SELECT * FROM working_skills WHERE description='source'").fetchone()
    assert json.loads(skills["evidence_rule_ids"]) == [f"candidate_{candidate['id']}", "rule_009"]
    generation = dst.execute("SELECT * FROM skill_generations WHERE id=?", (skills["generation_id"],)).fetchone()
    payload = json.loads(generation["trigger_payload"])
    assert payload["max_candidate_id_at_distill"] == candidate["id"]
    assert payload["source_item_ids"] == [f"candidate_{candidate['id']}"]
    pack = dst.execute("SELECT * FROM context_packs WHERE comment_id=?", (comment_id,)).fetchone()
    assert json.loads(pack["selected_skill_ids"]) == [skills["id"]]
    assert json.loads(pack["episodic_comment_ids"]) == [comment_id]
    metadata = json.loads(dst.execute("SELECT debug_meta FROM replies WHERE id=?", (reply_id,)).fetchone()[0])
    assert metadata == {"context_pack_id": pack["id"], "strategy_policy_version": "v1"}
    assert dst.execute("SELECT synthesis_md FROM thinking_summaries WHERE produced_by_job_id=?",
                       (jobs[0]["id"],)).fetchone()[0] == f"Inspect [c#{comment_id}] for source"
    assert not dst.execute("PRAGMA foreign_key_check").fetchall()
    assert merge_backup_database(src, dst, rule_ids={"rule_001": "rule_009"})["comment_ids"] == result["comment_ids"]
    assert dst.execute("SELECT count(*) FROM replies").fetchone()[0] == 2
    assert dst.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4
    assert dst.execute("SELECT count(*) FROM context_packs").fetchone()[0] == 2


def test_snapshot_preserves_ids_and_reports_omissions(tmp_path, hermetic, monkeypatch):
    from backup_database import snapshot_for_backup

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "snapshot")
    seed(src, "source")
    insert(src, "replies", id=10, comment_id=99, author="agent", content="orphan", created_at=NOW)
    insert(src, "telemetry_outbox", id=1, event_id="device-event", event_name="test",
           anonymous_install_id="device-id", properties_json="{}", created_at=NOW)
    src.commit()

    result = snapshot_for_backup(src, dst)
    assert result["comment_ids"] == {1: 1}
    assert result["omitted"]["replies"] == 1
    assert result["omitted"]["telemetry_outbox"] == 1
    assert dst.execute("SELECT count(*) FROM telemetry_outbox").fetchone()[0] == 0
    assert dst.execute("SELECT count(*) FROM replies").fetchone()[0] == 1
    assert not dst.execute("PRAGMA foreign_key_check").fetchall()
    assert src.execute("SELECT count(*) FROM replies").fetchone()[0] == 2


def test_replace_uses_new_ids_and_keeps_done(tmp_path, hermetic, monkeypatch):
    from backup_database import merge_backup_database

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "destination")
    seed(src, "source")
    seed(dst, "local")

    result = merge_backup_database(src, dst, replace=True)
    assert result["comment_ids"][1] != 1
    assert [row[0] for row in dst.execute("SELECT comment FROM comments")] == ["source question"]
    assert [row[0] for row in dst.execute("SELECT status FROM jobs ORDER BY id")] == ["done", "restore_paused"]
    assert not dst.execute("PRAGMA foreign_key_check").fetchall()


def test_older_notebook_links_dedupe_with_alternate_capture_id(tmp_path, hermetic, monkeypatch):
    from backup_database import merge_backup_database

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "destination")
    seed(src, "source")
    seed(dst, "local")
    for db in (src, dst):
        db.execute("UPDATE comments SET notion_page_id='shared-notion-page', page_url='https://shared.example'")
        db.commit()
    result = merge_backup_database(src, dst)
    assert result["comment_ids"] == {1: 1}
    assert result["matched"]["comments"] == 1
    assert [tuple(row) for row in dst.execute("SELECT content, comment_id FROM replies ORDER BY id")] == [
        ("local response", 1), ("source response", 1),
    ]


def test_running_task_pauses_associated_growth_state(tmp_path, hermetic, monkeypatch):
    from backup_database import snapshot_for_backup

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "snapshot")
    seed(src, "source")
    src.execute("UPDATE memory_input_events SET growth_status='enqueued'")
    src.execute("UPDATE memory_intake_ledger SET growth_status='enqueued', growth_job_ids='[2]'")
    src.commit()
    snapshot_for_backup(src, dst)
    assert dst.execute("SELECT growth_status FROM memory_input_events").fetchone()[0] == "restore_paused"
    assert dst.execute("SELECT growth_status FROM memory_intake_ledger").fetchone()[0] == "restore_paused"


def test_merge_keeps_unprocessed_candidate_on_existing_install(tmp_path, hermetic, monkeypatch):
    from backup_database import merge_backup_database

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "destination")
    seed(src, "source")
    seed(dst, "local")
    insert(dst, "rule_candidates", id=2, comment_id=1, event_id=1, rule_text="unprocessed local rule",
           produced_by_job_id=1, created_at=LATER)
    dst.commit()

    result = merge_backup_database(src, dst)
    source_candidate = dst.execute(
        "SELECT id FROM rule_candidates WHERE comment_id=?", (result["comment_ids"][1],)
    ).fetchone()[0]
    generation = dst.execute("SELECT trigger_payload FROM skill_generations ORDER BY created_at DESC,id DESC LIMIT 1").fetchone()
    payload = json.loads(generation[0])
    assert set(payload["processed_candidate_ids"]) == {1, source_candidate}
    assert dst.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4

    monkeypatch.setattr(hermetic.worker, "_SKILLS_CANDIDATE_AUTO_TRIGGER_THRESHOLD", 1)
    hermetic.worker._maybe_enqueue_skills_distillation_from_candidates(dst)
    task = dst.execute("SELECT payload_json FROM jobs WHERE kind='synthesize_skills' AND status='queued'").fetchone()
    assert json.loads(task[0])["delta"] == 1
    dst.commit()
    merge_backup_database(src, dst)
    assert dst.execute("SELECT count(*) FROM jobs").fetchone()[0] == 5


def test_merge_keeps_unprocessed_legacy_rule_on_existing_install(tmp_path, hermetic, monkeypatch):
    from backup_database import merge_backup_database, unprocessed_legacy_rule_ids

    src = make_db(tmp_path, hermetic, monkeypatch, "source")
    dst = make_db(tmp_path, hermetic, monkeypatch, "destination")
    for label, db in (("source", src), ("local", dst)):
        seed(db, label)
        db.execute("UPDATE skill_generations SET trigger_payload=?",
                   ('{"source_kind":"legacy_rules","max_rule_id_at_distill":1}',))
        db.commit()
    merge_backup_database(src, dst, rule_ids={"rule_001": "rule_003"}, local_rule_ids={"rule_001", "rule_002"})
    payload = json.loads(dst.execute(
        "SELECT trigger_payload FROM skill_generations ORDER BY created_at DESC,id DESC LIMIT 1"
    ).fetchone()[0])
    assert set(payload["processed_legacy_rule_ids"]) == {"rule_001", "rule_003"}
    assert unprocessed_legacy_rule_ids({"rule_001", "rule_002", "rule_003"}, payload) == {"rule_002"}
