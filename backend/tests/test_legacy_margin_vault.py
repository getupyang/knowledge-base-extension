import json
import sqlite3

import pytest


@pytest.fixture
def merge(hermetic):
    from legacy_margin_vault import augment_legacy_vault

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE comments(id INTEGER,page_url TEXT,page_title TEXT,client_capture_id TEXT,comment TEXT,selected_text TEXT)")
    db.execute("CREATE TABLE replies(id INTEGER,comment_id INTEGER,author TEXT,content TEXT)")
    try:
        yield db, lambda vault, buckets: augment_legacy_vault(vault, buckets, db)
    finally:
        db.close()


O = "https://example.org"
A = O + "/a"
B = O + "/b"
W = "https://mp.weixin.qq.com"
WHEN = "2026-01-02T03:04:05Z"


def bucket(url, records, current=False, kind="comments", origin=O):
    key = "kb_" + kind + "_" + ("v2:" if current else "") + url
    return origin, key, json.dumps(records)


def comment(ident=1, text="note", **extra):
    return dict(id=ident, text=text, excerpt="quote", createdAt=WHEN, **extra)


def mark():
    return dict(id=1, excerpt="quote", createdAt=WHEN,
                position=dict(startXPath="/p", endXPath="/p", startOffset=0, endOffset=5))


def vault(url, comments=(), highlights=()):
    return {"version": 1, "pages": {url: {"comments": list(comments), "highlights": list(highlights)}}}


def test_legacy_thread_unions_distinct_replies_and_validates_server_refs(merge):
    db, run = merge
    db.execute("INSERT INTO comments VALUES(1,?,?,?,?,?)", (A, "title", "capture", "note", "quote"))
    db.execute("INSERT INTO replies VALUES(1,1,'agent','answer')")
    old = comment(agentCommentId=1, replies=[dict(id=7, isAI=True, text="answer", backendReplyId=1)])
    newer = comment(clientCaptureId="capture", replies=[dict(id=8, isAI=False, text="next?", backendReplyId=1)])
    result, skipped = run(vault(A, [old]), [bucket(A, [old]), bucket(A, [newer], True)])
    c, = result["pages"][A]["comments"]
    assert c["agentCommentId"] == 1
    assert {(r["text"], r.get("backendReplyId")) for r in c["replies"]} == {("answer", 1), ("next?", None)}
    assert not skipped


def test_comment_id_collision_keeps_foreign_threads_separate(merge):
    db, run = merge
    db.execute("INSERT INTO comments VALUES(1,?,?,?,?,?)", (A, "title", None, "first", "quote"))
    result, _ = run(None, [bucket(A,[comment(text="first", agentCommentId=1)]),
                           bucket(B,[comment(text="second", agentCommentId=1)])])
    assert result["pages"][A]["comments"][0]["agentCommentId"] == 1
    assert not result["pages"][B]["comments"][0].get("agentCommentId")


def test_shared_wechat_bucket_requires_corroboration(merge):
    _, run = merge
    a = W + "/s?__biz=sample&mid=2&idx=1"
    item = mark()
    other = dict(item, id=2, excerpt="uncertain")
    result, skipped = run(vault(a + "&share=outside", highlights=[item]), [
        bucket(W + "/s", [item, other], kind="highlights", origin=W),
        bucket(a, [item], current=True, kind="highlights", origin=W),
    ])
    assert len(result["pages"][a]["highlights"]) == 1
    assert skipped == {"ambiguous_highlights": 1}
    assert result["pages"][a]["highlights"][0]["sourceUrl"] == a


def test_conflicting_hints_omit_ambiguous_record(merge):
    _, run = merge
    result, skipped = run(vault(A, highlights=[mark()]), [bucket(B, [mark()], kind="highlights")])
    assert skipped == {"ambiguous_highlights": 1}
    assert not result["pages"]


def test_cross_origin_claims_and_empty_newer_bucket(merge):
    _, run = merge
    result, skipped = run(vault(A, highlights=[mark()]), [
        bucket(A, [mark()], kind="highlights"), bucket(A, [], current=True, kind="highlights"),
        bucket("https://wrong.example/a",[comment()]), bucket(B,[comment(sourceUrl="https://wrong.example/b")]),
    ])
    assert not result["pages"]
    assert skipped == {"foreign_origin_buckets": 1, "ambiguous_comments": 1}


def test_local_ids_remain_safe_for_html_and_selection(merge):
    _, run = merge
    result, skipped = run(None, [bucket(A, [comment(ident="old id with spaces", replies=[
        dict(id="reply with spaces", text="answer", isAI=True)])])])
    row, = result["pages"][A]["comments"]
    assert row["id"].startswith("restored-") and row["replies"][0]["id"].startswith("restored-")
    assert not skipped


def test_portable_and_legacy_sanitize_only_dom_bound_ids(hermetic):
    from portable_backup_data import clean_vault
    raw = vault(A, [comment(ident="odd id", agentCommentId=123, replies=[
        {"id": "reply with spaces", "backendReplyId": 456}]), comment(ident=4),
        comment(ident="already-safe_9")], [dict(mark(), id="old anchor id")])
    normalized = clean_vault(raw)
    rows = normalized["pages"][A]["comments"]
    assert rows[0]["agentCommentId"] == 123 and rows[0]["replies"][0]["backendReplyId"] == 456
    assert rows[1]["id"] == 4 and rows[2]["id"] == "already-safe_9"
    assert rows[0]["id"].startswith("restored-") and rows[0]["replies"][0]["id"].startswith("restored-")
    assert normalized["pages"][A]["highlights"][0]["id"].startswith("restored-")
    assert clean_vault(normalized) == normalized


def test_chrome_numeric_ids_match_whole_number_mirror_and_json(merge):
    _, run = merge
    disk_row = dict(mark(), id=8980000000001.0)
    js_row = dict(mark(), id=8980000000001)
    from_disk = run(vault(A, highlights=[disk_row]), [bucket(B, [js_row], kind="highlights")])
    from_js = run(vault(A, highlights=[js_row]), [bucket(B, [js_row], kind="highlights")])
    assert from_disk == from_js
    assert from_disk[0]["pages"] == {}
    assert from_disk[1] == {"ambiguous_highlights": 1}
    same, skipped = run(vault(A, highlights=[disk_row]), [bucket(A, [js_row], kind="highlights")])
    assert not skipped and len(same["pages"][A]["highlights"]) == 1
    assert type(same["pages"][A]["highlights"][0]["id"]) is int
