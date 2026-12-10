import zipfile

import pytest



def test_rejects_path_outside_format_before_reading(tmp_path, hermetic):
    from portable_backup_data import BackupError, inspect_archive

    path = tmp_path / "unsafe.marginbackup"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("../database.sqlite3", "fake")
    with pytest.raises(BackupError):
        with inspect_archive(path, tmp_path):
            pass
    assert not (tmp_path.parent / "database.sqlite3").exists()


def test_vault_rekeys_joined_threads_across_numeric_id_collision(hermetic):
    from portable_backup_data import merge_vault

    url = "https://example.com/article"
    def vault(text):
        return {"version": 1, "pages": {url: {
            "comments": [{"id": 1, "agentCommentId": 1, "text": text,
                          "replies": [{"id": 1, "backendReplyId": 1, "text": text}]}],
            "highlights": [],
        }}}
    result = merge_vault(vault("local"), vault("source"), {1: 2}, {1: 3}, replace=False)
    rows = result["pages"][url]["comments"]
    assert [(r["agentCommentId"], r["replies"][0]["backendReplyId"]) for r in rows] == [(1, 1), (2, 3)]
    assert rows[0]["id"] != rows[1]["id"]
    assert merge_vault(result, vault("source"), {1: 2}, {1: 3}, replace=False) == result


def backup_stores(tmp_path, hermetic):
    from portable_backup import PortableBackup

    stores = []
    for name in ("source", "destination"):
        data_dir = tmp_path / name
        store = PortableBackup(data_dir)
        store.initialize_database = hermetic.agent_api.init_db
        store.initialize_database(store.database)
        stores.append(store)
    return stores


def test_restore_rolls_back_database_after_memory_write_failure(tmp_path, hermetic, monkeypatch):
    import sqlite3
    from contextlib import closing

    import portable_backup
    from portable_backup_data import clean_vault

    src, dst = backup_stores(tmp_path, hermetic)
    name = "project_context.md"
    for store, text in ((src, "From old computer"), (dst, "On this computer")):
        (store.data_dir / name).write_text(text)
        with closing(sqlite3.connect(store.database)) as db, db:
            db.execute(
                "INSERT INTO comments(page_url,comment,created_at,updated_at) VALUES(?,?,?,?)",
                ("https://example.com", text, "2026-01-01", "2026-01-01"),
            )
    ident = "a" * 64
    tx = dst._transaction(ident)
    tx.mkdir()
    src.export(tx / "upload.marginbackup", clean_vault(None))
    dst.preview(ident)
    dst.prepare(ident, "replace", clean_vault(None))
    with dst.activity() as available:
        assert not available
    original = portable_backup._atomic_write
    errors = []

    def fail_once(path, content):
        if path == dst.data_dir / name and not errors:
            errors.append(path)
            with closing(sqlite3.connect(dst.database)) as db:
                assert db.execute("SELECT comment FROM comments").fetchone()[0] == "From old computer"
            raise OSError("simulated memory write error after SQLite apply")
        return original(path, content)

    monkeypatch.setattr(portable_backup, "_atomic_write", fail_once)
    with pytest.raises(OSError, match="simulated memory write error"):
        dst.commit(ident)
    assert dst.status(ident)["status"] == "aborted"
    with closing(sqlite3.connect(dst.database)) as db:
        assert db.execute("SELECT comment FROM comments").fetchone()[0] == "On this computer"
    assert (dst.data_dir / name).read_text() == "On this computer"
    assert (tx / "restore-point" / "browser.json").is_file()
    with dst.activity() as available:
        assert available


def test_replace_preflight_rejects_changes_since_user_saw_preview(tmp_path, hermetic):
    from fastapi import HTTPException

    from portable_backup_data import clean_vault

    src, dst = backup_stores(tmp_path, hermetic)
    ident = "b" * 64
    tx = dst._transaction(ident)
    tx.mkdir()
    src.export(tx / "upload.marginbackup", clean_vault(None))
    dst.preview(ident)
    (dst.data_dir / "project_context.md").write_text("New local context after preview")
    with pytest.raises(HTTPException) as error:
        dst.prepare(ident, "replace", clean_vault(None))
    assert error.value.status_code == 409
    assert dst.status(ident)["status"] == "unknown"


def test_token_is_required_even_when_legacy_engine_routes_allow_no_token(hermetic):
    from fastapi.testclient import TestClient

    client = TestClient(hermetic.agent_api.app)
    path = "/backup/portable/export-preview"
    assert client.post(path, json={"vault": None}).status_code == 401
    headers = {"X-Margin-Token": hermetic.agent_api._pair_token()}
    assert client.post(path, json={"vault": None}, headers=headers).status_code == 200
    assert client.post(path, json={"vault": None},
                       headers={**headers, "Origin": "https://example.com"}).status_code == 403


def test_public_exports_use_the_saved_vault_with_a_stale_extension_tab(hermetic, monkeypatch):
    import io
    import json
    import sys
    from fastapi.testclient import TestClient

    # Simulate a platform where Chrome's profile is unavailable.
    monkeypatch.setitem(sys.modules, "chrome_margin_storage", None)
    client = TestClient(hermetic.agent_api.app)
    headers = {"X-Margin-Token": hermetic.agent_api._pair_token(),
               "Origin": "chrome-extension://" + "a" * 32}
    url = "https://example.com/reading"
    vault = {"version": 1, "pages": {url: {"comments": [], "highlights": [
        {"id": 1, "excerpt": "Saved synthetic highlight"}]}}}
    body = {"vault": vault, "profile_proof": "a" * 64}
    prefix = "/backup/portable/"
    preview = client.post(prefix + "export-preview", json=body, headers=headers)
    assert preview.status_code == 200
    assert all("旧版" not in message for message in preview.json()["exclusions"])
    reading = client.post(prefix + "reading", json=body, headers=headers)
    assert reading.status_code == 200 and "Saved synthetic highlight" in reading.text
    download = client.post(prefix + "export", json=body, headers=headers)
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert json.loads(archive.read("browser.json"))["pages"][url]["highlights"] == vault["pages"][url]["highlights"]
        assert json.loads(archive.read("manifest.json"))["browser_scope"] == "mirror"


def test_existing_complete_backup_keeps_its_saved_anchors_and_specific_omissions(tmp_path, hermetic):
    from portable_backup_data import clean_vault

    src, dst = backup_stores(tmp_path, hermetic)
    ident = "c" * 64
    tx = dst._transaction(ident)
    tx.mkdir()
    url = "https://example.com/archive"
    vault = clean_vault({"version": 1, "pages": {url: {"highlights": [
        {"id": 7, "excerpt": "Archived highlight", "position": {"startOffset": 4}}]}}})
    src.export(tx / "upload.marginbackup", vault, {"ambiguous_highlights": 2}, "verified_profile")
    preview = dst.preview(ident)
    assert any("2 条独立高亮缺少可确认的原网页" in message for message in preview["exclusions"])
    prepared = dst.prepare(ident, "merge", clean_vault(None))
    assert prepared["vault"]["pages"][url]["highlights"] == vault["pages"][url]["highlights"]


def test_markdown_keeps_one_article_and_the_full_thread_across_share_urls(tmp_path, hermetic):
    import sqlite3
    from contextlib import closing

    from portable_backup_data import reading_markdown

    src, _dst = backup_stores(tmp_path, hermetic)
    url = "https://mp.weixin.qq.com/s?__biz=sample&mid=2&idx=1"
    with closing(sqlite3.connect(src.database)) as db, db:
        db.execute("INSERT INTO comments(id,page_url,page_title,selected_text,comment,created_at,updated_at)"
                   "VALUES(?,?,?,?,?,?,?)",
                   (1, url, "Article", "Selected quote", "What happened?", "2026-01-01", "2026-01-01"))
        db.executemany("INSERT INTO replies(comment_id,author,content,created_at) VALUES(1,?,?,?)",
                       [("agent", "First answer", "2026-01-02"), ("user", "And next?", "2026-01-03")])
        md = reading_markdown(db, {"version": 1, "pages": {url + "&share=1": {
            "comments": [{"id": 9, "agentCommentId": 1, "replies": [
                {"backendReplyId": 1, "text": "First answer", "isAI": True}]}],
            "highlights": [{"id": 4, "excerpt": "Other anchor", "createdAt": "2026-01-04"}],
        }}})
    assert md.count("## Article") == 1
    assert md.count("First answer") == 1
    assert "用户问题" in md and "追问／补充" in md and "独立高亮" in md
    assert "> Selected quote" in md and "> Other anchor" in md and f"<{url}>" in md
