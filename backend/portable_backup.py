"""Coordinate Margin backup and recovery across SQLite, memory files and Chrome."""

import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

import backup_database as database
from portable_backup_data import (
    BROWSER_OMISSIONS, BackupError, EXCLUSIONS, MAX_BROWSER, MAX_BYTES, MEMORY, VERSION, clean_browser_omissions, clean_vault,
    database_modules, inspect_archive, json_bytes, memory_files, merge_memory,
    merge_vault, readonly, reading_markdown, write_archive,
)

PREFIX = "/backup/portable"
LEASE_SECONDS = 15 * 60
RETENTION_SECONDS = 24 * 60 * 60
TRANSACTION_ID = re.compile(r"[0-9a-f]{64}")
logger = logging.getLogger(__name__)


def _sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic_write(path, contents):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as staged:
            staged.write(contents)
            staged.flush()
            os.fsync(staged.fileno())
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _copy_database(source, target):
    with closing(readonly(source)) as origin, closing(sqlite3.connect(target)) as destination:
        origin.backup(destination)


def _counts(connection):
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            for name in database.PORTABLE_TABLES if name in tables}


def _fingerprint(connection, files):
    digest = hashlib.sha256()
    for table in _counts(connection):
        digest.update(table.encode() + b"\0")
        for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
            digest.update(repr(row).encode() + b"\0")
    for name, raw in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(raw).digest())
    return digest.hexdigest()


def _check_database(connection):
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise BackupError("备份数据库未通过完整性检查。")


class PortableBackup:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.database = self.data_dir / "comments.db"
        self.root = self.data_dir / ".portable-backup"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.active = self.root / "active"
        self.lock_file = self.root / "lock"
        self.initialize_database = None

    @contextmanager
    def lock(self, *, exclusive=False):
        """A nonblocking lock common to API requests, worker, and sync threads."""
        with self.lock_file.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if exclusive else msvcrt.LK_NBRLCK, 1)
                except OSError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                try:
                    fcntl.flock(handle, mode | fcntl.LOCK_NB)
                except BlockingIOError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    @contextmanager
    def activity(self):
        with self.lock() as locked:
            if locked and not self.active.exists():
                yield True
                return
        # Only take the exclusive lock on the exceptional path. A stale
        # handoff is resolved before the next API or worker operation.
        with self.lock(exclusive=True) as locked:
            if locked:
                self.recover_locked()
        with self.lock() as locked:
            yield locked and not self.active.exists()

    @contextmanager
    def change(self):
        with self.lock(exclusive=True) as locked:
            if not locked:
                raise HTTPException(409, "Margin 正在处理已有任务，请稍后重试。")
            self.recover_locked()
            yield

    def _transaction(self, ident):
        if not isinstance(ident, str) or not TRANSACTION_ID.fullmatch(ident):
            raise BackupError("无效的恢复编号。")
        return self.root / ident

    @staticmethod
    def _state(transaction):
        state = transaction / "state.json"
        if not state.exists():
            return {}
        return json.loads(state.read_bytes())

    @staticmethod
    def _save_state(transaction, status, **extra):
        _atomic_write(transaction / "state.json",
                      json_bytes({"status": status, "updated_at": time.time(), **extra}))

    def _copy_state(self, restore_dir):
        _copy_database(restore_dir / "comments.db", self.database)
        files = restore_dir / "memory"
        for name in MEMORY:
            path = self.data_dir / name
            source = files / name
            if source.is_file():
                _atomic_write(path, source.read_bytes())
            elif path.exists():
                path.unlink()
                _sync_dir(path.parent)

    def _discard_staged(self, tx):
        for path in (tx / "upload.marginbackup", tx / "staged" / "comments.db"):
            path.unlink(missing_ok=True)
        files = tx / "staged" / "memory"
        if files.is_dir():
            for name in MEMORY:
                (files / name).unlink(missing_ok=True)

    def _clear_active(self, ident):
        if self.active.exists() and self.active.read_text() == ident:
            self.active.unlink()
            _sync_dir(self.root)

    def recover_locked(self):
        if not self.active.exists():
            return
        ident = self.active.read_text()
        tx = self._transaction(ident)
        state = self._state(tx)
        status = state.get("status")
        if status == "applying":
            self._copy_state(tx / "restore-point")
        elif status == "prepared" and state["updated_at"] + LEASE_SECONDS > time.time():
            return
        if status not in {"committed", "aborted"}:
            self._save_state(tx, "aborted")
        self._clear_active(ident)
        self._discard_staged(tx)

    def startup_recover(self):
        for _attempt in range(50):
            with self.lock(exclusive=True) as locked:
                if locked:
                    self.recover_locked()
                    return
            time.sleep(0.1)
        raise RuntimeError("无法安全检查恢复状态：现有 Margin 任务未释放数据锁。")

    def _prune_uploads(self):
        now = time.time()
        for path in self.root.glob("*/upload.marginbackup"):
            if now - path.stat().st_mtime > RETENTION_SECONDS:
                path.unlink(missing_ok=True)

    @contextmanager
    def _portable_snapshot(self):
        with self.change(), tempfile.TemporaryDirectory(dir=self.root) as tmp:
            if self.active.exists():
                raise HTTPException(409, "恢复完成后可重新导出。")
            staging = Path(tmp) / "portable.sqlite3"
            self.initialize_database(staging)
            with closing(readonly(self.database)) as source, closing(sqlite3.connect(staging)) as dest:
                summary = database.snapshot_for_backup(source, dest)
                dest.commit()
                _check_database(dest)
            files = memory_files(self.data_dir)
            omitted = {name: count for name, count in summary.get("omitted", {}).items()
                       if name not in database.EXCLUDED_TABLES}
            yield staging, files, omitted, summary.get("missing_references", {})

    @staticmethod
    def _describe(counts, files, vault, omissions=None, references=None, browser_omissions=None, browser_scope="mirror"):
        info = {"version": VERSION, "modules": database_modules(counts, files, vault),
                "exclusions": list(EXCLUSIONS), "max_bytes": MAX_BYTES}
        info["browser_scope"] = browser_scope
        if browser_scope != "verified_profile":
            info["exclusions"].append("浏览器部分仅含扩展已保存的记录。旧版仅留在网站本地的划线可能未包含。")
        omitted = sum((omissions or {}).values())
        missing = sum((references or {}).values())
        if omitted:
            info["exclusions"].append(f"{omitted} 条旧记录缺少原关联，未纳入此备份。")
        if missing:
            info["exclusions"].append(f"{missing} 处旧关联指向已不存在的记录，已断开这些关联。")
        for key, count in (browser_omissions or {}).items():
            if count:
                info["exclusions"].append(f"{count} {BROWSER_OMISSIONS[key]}，未纳入此备份。")
        return info

    def export_preview(self, vault, browser_omissions=None, browser_scope="mirror"):
        with self._portable_snapshot() as (staging, files, omitted, references):
            with closing(readonly(staging)) as source:
                return self._describe(_counts(source), files, vault, omitted, references, browser_omissions, browser_scope)

    def export(self, output, vault, browser_omissions=None, browser_scope="mirror"):
        with self._portable_snapshot() as (staging, files, omitted, references):
            write_archive(output, staging, vault, files, omitted=omitted,
                          missing_references=references, browser_omissions=browser_omissions, browser_scope=browser_scope)

    def preview(self, ident):
        tx = self._transaction(ident)
        with self.change(), inspect_archive(tx / "upload.marginbackup", self.root) as archive:
            db, vault, files, manifest = archive
            with closing(readonly(db)) as incoming, closing(readonly(self.database)) as local:
                _check_database(incoming)
                if not set(database.PORTABLE_TABLES) <= _counts(incoming).keys():
                    raise BackupError("备份数据库缺少此版本需要的表。")
                info = self._describe(_counts(incoming), files, vault,
                                      manifest.get("omitted"), manifest.get("missing_references"),
                                      manifest.get("browser_omissions"), manifest.get("browser_scope", "mirror"))
                local_files = memory_files(self.data_dir)
                info["local_modules"] = database_modules(_counts(local), local_files, clean_vault(None))
                _atomic_write(tx / "local-fingerprint", _fingerprint(local, local_files).encode())
            info.update(preview_id=ident, created_at=manifest["created_at"], options=["merge", "replace"])
            self._prune_uploads()
            return info

    @staticmethod
    def _write_memory(folder, payload):
        folder.mkdir(mode=0o700, exist_ok=True)
        for name, contents in payload.items():
            _atomic_write(folder / name, contents)

    def prepare(self, ident, mode, local_vault):
        if mode not in {"merge", "replace"}:
            raise BackupError("请选择合并或替换。")
        tx = self._transaction(ident)
        with self.change():
            if self.active.exists():
                raise HTTPException(409, "另一项 Margin 恢复尚未完成。")
            if self._state(tx) or not (tx / "upload.marginbackup").is_file():
                raise HTTPException(409, "此预览已用过或过期，请重新选择文件。")
            if mode == "replace":
                with closing(readonly(self.database)) as local:
                    current = _fingerprint(local, memory_files(self.data_dir))
                if current != (tx / "local-fingerprint").read_text():
                    raise HTTPException(409, "此电脑的数据已变化。请重新选择备份，确认新的替换范围。")
            with inspect_archive(tx / "upload.marginbackup", self.root) as archive:
                source_db, imported_vault, imported_files, _manifest = archive
                point = tx / "restore-point"
                point.mkdir(mode=0o700, exist_ok=True)
                staging = tx / "staged"
                staging.mkdir(mode=0o700, exist_ok=True)
                _copy_database(self.database, point / "comments.db")
                local_files = memory_files(self.data_dir, preserve_defaults=True)
                self._write_memory(point / "memory", local_files)
                _atomic_write(point / "browser.json", json_bytes(local_vault))
                _copy_database(point / "comments.db", staging / "comments.db")
                current_files = memory_files(self.data_dir)
                current_rules = json.loads(current_files.get("learned_rules.json", b'{"rules":[]}'))["rules"]
                local_rule_ids = {rule["id"] for rule in current_rules if isinstance(rule.get("id"), str)}
                files, rule_ids = merge_memory(current_files, imported_files, replace=mode == "replace")
                self._write_memory(staging / "memory", files)
                with closing(readonly(source_db)) as source, closing(sqlite3.connect(staging / "comments.db")) as dest:
                    _check_database(source)
                    merged = database.merge_backup_database(
                        source, dest, replace=mode == "replace", rule_ids=rule_ids,
                        local_rule_ids=local_rule_ids,
                    )
                    dest.commit()
                    _check_database(dest)
                vault = merge_vault(local_vault, imported_vault, merged["comment_ids"],
                                    merged["reply_ids"], replace=mode == "replace")
                self._save_state(tx, "prepared", paused_jobs=merged.get("paused_jobs", 0))
                _atomic_write(self.active, ident.encode())
                return {"transaction_id": ident, "vault": vault}

    def status(self, ident):
        tx = self._transaction(ident)
        with self.change():
            state = self._state(tx)
            return {"status": state.get("status", "unknown"), "paused_jobs": state.get("paused_jobs", 0)}

    def abort(self, ident):
        tx = self._transaction(ident)
        with self.change():
            state = self._state(tx)
            if state.get("status") == "committed":
                return {"status": "committed"}
            tx.mkdir(mode=0o700, exist_ok=True)
            self._save_state(tx, "aborted")
            self._clear_active(ident)
            self._discard_staged(tx)
            return {"status": "aborted"}

    def commit(self, ident):
        tx = self._transaction(ident)
        with self.change():
            state = self._state(tx)
            if state.get("status") == "committed":
                return {"status": "committed", "paused_jobs": state.get("paused_jobs", 0)}
            if (state.get("status") != "prepared" or not self.active.exists()
                    or self.active.read_text() != ident):
                raise HTTPException(409, "恢复已取消或过期，请重新选择文件。")
            self._save_state(tx, "applying")
            try:
                self._copy_state(tx / "staged")
            except Exception:
                logger.exception("Portable restore failed; restoring from local restore point")
                self.recover_locked()
                raise
            paused = state.get("paused_jobs", 0)
            self._save_state(tx, "committed", paused_jobs=paused)
            self._clear_active(ident)
            self._discard_staged(tx)
            return {"status": "committed", "paused_jobs": paused}


async def _body(request, limit, sink):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "文件或浏览器数据超过大小限制。")
        sink(chunk)


def _bad_input(error):
    if isinstance(error, (BackupError, database.BackupDatabaseError)):
        return HTTPException(400, str(error))
    return HTTPException(400, "无法读取备份内容，请核对版本和文件完整性。")


def install_routes(app, store, allowed_origin, pair_token):
    import io
    from starlette.concurrency import run_in_threadpool

    def check_auth(request):
        origin = request.headers.get("origin", "")
        expected = pair_token()
        supplied = request.headers.get("x-margin-token", "")
        if origin and (not origin.startswith("chrome-extension://") or not allowed_origin(origin)):
            raise HTTPException(403, "请从 Margin 扩展打开备份与恢复。")
        if not expected or not secrets.compare_digest(expected, supplied):
            raise HTTPException(401, "需要连接本机 Margin 引擎。")

    async def payload(request):
        check_auth(request)
        buffer = io.BytesIO()
        await _body(request, MAX_BROWSER + 4096, buffer.write)
        try:
            value = json.loads(buffer.getvalue())
        except (ValueError, RecursionError) as error:
            raise _bad_input(error) from error
        if not isinstance(value, dict):
            raise HTTPException(400, "请求内容无效。")
        return value

    async def run(action, *args):
        try:
            return await run_in_threadpool(action, *args)
        except (BackupError, database.BackupDatabaseError, sqlite3.Error, ValueError) as error:
            raise _bad_input(error) from error

    async def export_input(request):
        data = await payload(request)
        vault = await run(clean_vault, data.get("vault"))
        omissions = await run(clean_browser_omissions, data.get("browser_omissions"))
        proof = data.get("profile_proof")
        if proof is None:
            return vault, omissions, "mirror"
        origin = re.fullmatch(r"chrome-extension://([a-p]{32})", request.headers.get("origin", ""))
        if not origin or not isinstance(proof, str) or not re.fullmatch(r"[a-f0-9]{64}", proof):
            raise HTTPException(400, "无法确认发起导出的 Chrome 配置。")

        def collect():
            from chrome_margin_storage import read_margin_buckets
            from legacy_margin_vault import augment_legacy_vault
            try:
                buckets = read_margin_buckets(origin.group(1), proof)
                with store.activity() as available:
                    if not available:
                        raise HTTPException(409, "恢复完成后可以导出。")
                    with closing(readonly(store.database)) as conn:
                        expanded, skipped = augment_legacy_vault(vault, buckets, conn)
            except (ValueError, OSError) as error:
                raise HTTPException(409, "未能完整读取当前 Chrome 配置的旧版网页记录。请稍后重试，或取消勾选旧版记录后仅导出扩展镜像。") from error
            return clean_vault(expanded), clean_browser_omissions(skipped), "verified_profile"
        return await run(collect)

    @app.post(f"{PREFIX}/export-preview")
    async def export_preview(request: Request):
        return await run(store.export_preview, *await export_input(request))

    @app.post(f"{PREFIX}/export")
    async def export(request: Request):
        vault, omissions, scope = await export_input(request)
        fd, name = tempfile.mkstemp(dir=store.root)
        os.close(fd)
        path = Path(name)
        try:
            await run(store.export, path, vault, omissions, scope)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return FileResponse(path, filename="Margin.marginbackup", media_type="application/zip",
                            background=BackgroundTask(path.unlink, missing_ok=True),
                            headers={"Cache-Control": "no-store"})

    @app.post(f"{PREFIX}/reading")
    async def reading(request: Request):
        vault, _omissions, _scope = await export_input(request)

        def render():
            with store.activity() as available:
                if not available:
                    raise HTTPException(409, "恢复完成后可重新导出。")
                with closing(readonly(store.database)) as conn:
                    return reading_markdown(conn, vault)

        text = await run(render)
        return Response(text, media_type="text/markdown",
                        headers={"Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="Margin.md"'})

    @app.post(f"{PREFIX}/preview")
    async def preview(request: Request):
        check_auth(request)
        ident = secrets.token_hex(32)
        tx = store._transaction(ident)
        tx.mkdir(mode=0o700)
        path = tx / "upload.marginbackup"
        try:
            with path.open("xb") as output:
                await _body(request, MAX_BYTES, output.write)
            return JSONResponse(await run(store.preview, ident), headers={"Cache-Control": "no-store"})
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    @app.post(f"{PREFIX}/prepare")
    async def prepare(request: Request):
        data = await payload(request)
        vault = await run(clean_vault, data.get("vault"))
        result = await run(store.prepare, data.get("preview_id"), data.get("mode"), vault)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post(f"{PREFIX}/commit")
    async def commit(request: Request):
        data = await payload(request)
        return await run(store.commit, data.get("transaction_id"))

    @app.post(f"{PREFIX}/abort")
    async def abort(request: Request):
        data = await payload(request)
        return await run(store.abort, data.get("transaction_id"))

    @app.get(f"{PREFIX}/transaction/{'{transaction_id}'}")
    async def status(transaction_id: str, request: Request):
        check_auth(request)
        return await run(store.status, transaction_id)
