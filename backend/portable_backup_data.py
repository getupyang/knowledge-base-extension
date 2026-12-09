"""Versioned Margin archive format and browser/Markdown data handling."""

import hashlib
import json
import re
import sqlite3
import tempfile
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


VERSION = 1
FORMAT = "margin-portable-backup"
MAX_BYTES = 128 * 1024 * 1024
MAX_EXPANDED = 384 * 1024 * 1024
MAX_BROWSER = 32 * 1024 * 1024
MAX_MEMORY = 4 * 1024 * 1024
MEMORY = {
    "user_profile.md": "画像",
    "project_context.md": "项目上下文",
    "learned_rules.json": "已学习习惯",
    "project_context.md.bak": "项目上下文上一版",
    "learned_rules.json.bak": "已学习习惯上一版",
}
DEFAULTS = {
    "user_profile.md": "# 用户画像\n\n（空白，系统会根据这台电脑上的本地批注逐步学习。）\n",
    "project_context.md": "# 项目上下文\n\n（空白，用户还没有填写项目背景。AI 不能假设用户正在做某个项目。）\n",
    "learned_rules.json": '{\n  "rules": []\n}\n',
}
EXCLUSIONS = [
    "设备配对、API 密钥、登录和外部连接授权需在新设备重新设置。",
    "诊断、模型请求日志、遥测、草稿、界面设置和自动备份历史留在原设备。",
    "网页正文可能变化或需要登录。锚点一并恢复，由 Margin 在原网页重新定位。",
]

BROWSER_OMISSIONS = {
    "ambiguous_comments": "条仅存浏览器的批注缺少可确认的原网页",
    "ambiguous_highlights": "条独立高亮缺少可确认的原网页",
    "foreign_origin_buckets": "个浏览器存储项的网页地址和存储来源不一致",
}


def clean_browser_omissions(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict) or any(
        key not in BROWSER_OMISSIONS or type(value) is not int or not 0 <= value <= 1_000_000
        for key, value in raw.items()
    ):
        raise BackupError("浏览器迁移统计无效。")
    return raw


COMMENT_FIELDS = {
    "id", "excerpt", "text", "createdAt", "updatedAt", "agentCommentId",
    "clientCaptureId", "sourceTitle", "sourceUrl", "pageIdentityVersion",
    "pageKey", "position", "anchor", "color",
}
HIGHLIGHT_FIELDS = {
    "id", "excerpt", "createdAt", "updatedAt", "position", "anchor", "color",
    "pageIdentityVersion", "pageKey", "sourceTitle", "sourceUrl",
}
REPLY_FIELDS = {"id", "backendReplyId", "createdAt", "isAI", "author", "content", "text"}
ANCHOR_FIELDS = {
    "startOffset", "endOffset", "startXPath", "endXPath", "text", "exact",
    "prefix", "suffix", "start", "end", "type", "selector",
}


class BackupError(ValueError):
    pass


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _load_json(raw):
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise BackupError("文件包含重复字段。")
            value[key] = item
        return value

    def invalid_number(_value):
        raise BackupError("JSON 数值无效。")

    return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_number)


def _url_ok(value):
    if not isinstance(value, str) or len(value) > 16384:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return ((parts.scheme in {"http", "https"} and bool(parts.hostname))
            or (parts.scheme == "file" and bool(parts.path)))


def _record(raw, fields):
    if not isinstance(raw, dict):
        raise BackupError("浏览器记录格式无效。")
    result = {}
    for key, value in raw.items():
        # Chrome's on-disk extension mirror stores whole-number IDs as doubles.
        # JSON.stringify emits the same values as integers when the popup exports.
        if key == "id" and type(value) is float and value.is_integer() and abs(value) < 2**53:
            value = int(value)
        if key in fields and (value is None or type(value) in (str, int, bool)):
            result[key] = value
        if key in fields and key in {"position", "anchor"} and isinstance(value, dict):
            result[key] = {k: v for k, v in value.items()
                           if k in ANCHOR_FIELDS and type(v) in (str, int)}
    # These local identifiers appear in the reader's HTML attributes. Preserve
    # stable safe ids, including numeric pre-vault captures and migrated hashes.
    ident = result.get("id")
    if ident is not None and not (
        type(ident) is int or isinstance(ident, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", ident)
    ):
        digest = hashlib.sha256(json_bytes(ident)).hexdigest()
        result["id"] = "restored-" + digest
    return result


def clean_vault(raw):
    if raw is None:
        return {"version": 1, "pages": {}}
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("pages"), dict):
        raise BackupError("浏览器数据版本不受支持。")
    pages = {}
    for url, page in raw["pages"].items():
        if not _url_ok(url) or not isinstance(page, dict):
            raise BackupError("浏览器数据包含无法识别的页面。")
        clean = {k: v for k, v in page.items()
                 if k in {"title", "updatedAt"} and isinstance(v, str)}
        for kind, fields in (("comments", COMMENT_FIELDS), ("highlights", HIGHLIGHT_FIELDS)):
            records = page.get(kind, [])
            if not isinstance(records, list):
                raise BackupError("浏览器记录格式无效。")
            clean[kind] = []
            for row in records:
                item = _record(row, fields)
                if kind == "comments":
                    replies = row.get("replies", [])
                    if not isinstance(replies, list):
                        raise BackupError("浏览器回复格式无效。")
                    item["replies"] = [_record(reply, REPLY_FIELDS) for reply in replies]
                clean[kind].append(item)
        pages[url] = clean
    clean = {"version": 1, "pages": pages}
    if len(json_bytes(clean)) > MAX_BROWSER:
        raise BackupError("浏览器数据超过大小限制。")
    return clean


def _reference(value, mapping):
    try:
        return mapping.get(int(value))
    except (ValueError, TypeError):
        return None


def _key(row, kind):
    if kind == "comments":
        if row.get("agentCommentId"):
            return ("database", row["agentCommentId"])
        if row.get("clientCaptureId"):
            return ("capture", row["clientCaptureId"])
        return ("source", row.get("id") if not row.get("createdAt") else None,
                row.get("createdAt"), row.get("excerpt"), row.get("text"), row.get("sourceUrl"))
    if kind == "replies":
        if row.get("backendReplyId"):
            return ("database", row["backendReplyId"])
        return ("source", row.get("id") if not row.get("createdAt") else None,
                row.get("createdAt"), row.get("isAI", row.get("author")),
                row.get("text", row.get("content")))
    return ("highlight", row.get("createdAt"), row.get("excerpt"), row.get("sourceUrl"),
            tuple(sorted((row.get("position") or {}).items())))


def _join_items(local, incoming, kind):
    result = list(local)
    by_key = {_key(item, kind): i for i, item in enumerate(result)}
    ids = {str(item["id"]) for item in result if item.get("id") is not None}
    for item in incoming:
        key = _key(item, kind)
        if key in by_key:
            if kind == "comments":
                index = by_key[key]
                existing = result[index]
                result[index] = {**item, **existing, "replies": _join_items(
                    existing["replies"], item["replies"], "replies")}
            continue
        if item.get("id") is None or str(item["id"]) in ids:
            digest = hashlib.sha256(json_bytes(key)).hexdigest()
            item = {**item, "id": f"restored-{digest}"}
        ids.add(str(item["id"]))
        by_key[key] = len(result)
        result.append(item)
    return result


def merge_vault(local, incoming, comment_ids, reply_ids, *, replace):
    merged = clean_vault(None if replace else local)
    for url, page in clean_vault(incoming)["pages"].items():
        local_page = merged["pages"].get(url, {})
        for row in page["comments"]:
            if row.get("agentCommentId") is not None:
                row["agentCommentId"] = _reference(row["agentCommentId"], comment_ids)
            for reply in row["replies"]:
                if reply.get("backendReplyId") is not None:
                    reply["backendReplyId"] = _reference(reply["backendReplyId"], reply_ids)
        merged["pages"][url] = {
            **page, **local_page,
            "comments": _join_items(local_page.get("comments", []), page["comments"], "comments"),
            "highlights": _join_items(local_page.get("highlights", []), page["highlights"], "highlights"),
        }
    return clean_vault(merged)


def memory_files(data_dir, *, preserve_defaults=False):
    files = {}
    for name in MEMORY:
        path = data_dir / name
        if path.is_symlink():
            raise BackupError("记忆目录包含符号链接，请先修复本地目录。")
        if path.is_file():
            if path.stat().st_size > MAX_MEMORY:
                raise BackupError("单个记忆文件超过大小限制。")
            raw = path.read_bytes()
            if preserve_defaults or raw.decode() != DEFAULTS.get(name):
                _validate_memory(name, raw)
                files[name] = raw
    return files


def _validate_memory(name, raw):
    contents = raw.decode()
    if name.startswith("learned_rules.json"):
        data = _load_json(contents)
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            raise BackupError("习惯文件格式无效。")
        if any(not isinstance(row, dict) or not isinstance(row.get("rule"), str)
               for row in data["rules"]):
            raise BackupError("习惯条目格式无效。")


def _merge_rules(local, incoming):
    previous = _load_json(local) if local else {"rules": []}
    data = _load_json(incoming)
    rules = previous["rules"]
    signatures = {(item["rule"], item.get("scope")): item.get("id") for item in rules}
    ids = {item.get("id") for item in rules}
    mapping = {}
    for rule in data["rules"]:
        old_id = rule.get("id")
        signature = (rule["rule"], rule.get("scope"))
        if signature in signatures:
            mapping[old_id] = signatures[signature]
            continue
        new_id = old_id
        if not new_id or new_id in ids:
            n = max((int(item[5:]) for item in ids if isinstance(item, str)
                     and item.startswith("rule_") and item[5:].isdigit()), default=0) + 1
            new_id = f"rule_{n:03d}"
        mapping[old_id] = new_id
        ids.add(new_id)
        signatures[signature] = new_id
        rules.append({**rule, "id": new_id})
    return json_bytes({**data, **previous, "rules": rules}), mapping


def merge_memory(local, incoming, *, replace):
    result = {} if replace else dict(local)
    rule_ids = {}
    for name, contents in incoming.items():
        before = result.get(name)
        if name == "learned_rules.json":
            result[name], rule_ids = _merge_rules(before, contents)
        elif not before:
            result[name] = contents
        elif before != contents:
            if name.endswith(".json.bak"):
                result[name], _ = _merge_rules(before, contents)
            else:
                digest = hashlib.sha256(contents).hexdigest()
                marker = f"<!-- margin-import:{digest} -->".encode()
                if marker not in before:
                    result[name] = before.rstrip() + b"\n\n" + marker + (
                        "\n\n## 从另一台设备迁入的记录\n\n".encode() + contents
                    )
    for name, default in DEFAULTS.items():
        result.setdefault(name, default.encode())
    if any(len(contents) > MAX_MEMORY for contents in result.values()):
        raise BackupError("合并后的记忆文件超过大小限制。")
    return result, rule_ids


def database_modules(counts, files, vault):
    groups = {
        "批注": ("comments",), "回复与追问": ("replies",),
        "画像历史": ("profile_snapshots",), "习惯与版本": ("working_skills", "skill_generations"),
        "思考整理与版本": ("thinking_summaries", "memory_revisions"),
        "Growth 事件与入库记录": ("memory_input_events", "memory_intake_ledger"),
        "Growth 处理任务": ("jobs",), "证据上下文": ("context_packs",),
        "Growth 候选、解读与信号": ("rule_candidates", "comment_interpretations",
                            "memory_event_interpretations", "active_question_signals",
                            "theme_signals", "project_signals", "profile_signals"),
        "记忆对话": ("memory_chat_messages",),
        "文章缓存与接触记录": ("page_cache", "page_exposure_events"),
    }
    modules = [{"name": name, "count": sum(counts.get(t, 0) for t in tables)}
               for name, tables in groups.items()]
    modules.extend({"name": MEMORY[name], "count": 1} for name in files)
    for kind, name in (("highlights", "独立高亮与锚点"), ("comments", "浏览器批注镜像")):
        modules.append({"name": name, "count": sum(len(page[kind]) for page in vault["pages"].values())})
    return modules


def _checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_archive(output, database, vault, files, *, omitted=None, missing_references=None, browser_omissions=None, browser_scope="mirror"):
    entries = {"database.sqlite3": database, "browser.json": json_bytes(vault)}
    entries.update({f"memory/{name}": raw for name, raw in files.items()})
    checks = {}
    for name, value in entries.items():
        checks[name] = {
            "bytes": value.stat().st_size if isinstance(value, Path) else len(value),
            "sha256": _checksum(value) if isinstance(value, Path) else hashlib.sha256(value).hexdigest(),
        }
    if sum(item["bytes"] for item in checks.values()) > MAX_EXPANDED:
        raise BackupError("备份解包后超过大小限制。")
    manifest = {"format": FORMAT, "version": VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(), "entries": checks,
                "omitted": omitted or {}, "missing_references": missing_references or {},
                "browser_omissions": clean_browser_omissions(browser_omissions), "browser_scope": browser_scope}
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries.items():
            if isinstance(value, Path):
                archive.write(value, name)
            else:
                archive.writestr(name, value)
        archive.writestr("manifest.json", json_bytes(manifest))
    if output.stat().st_size > MAX_BYTES:
        raise BackupError("备份文件超过大小限制。")


@contextmanager
def inspect_archive(path, scratch):
    sizes = {"manifest.json": 64 * 1024, "browser.json": MAX_BROWSER, "database.sqlite3": MAX_EXPANDED}
    sizes.update({f"memory/{name}": MAX_MEMORY for name in MEMORY})
    try:
        if not 0 < path.stat().st_size <= MAX_BYTES:
            raise BackupError("备份为空或超过大小限制。")
        with tempfile.TemporaryDirectory(dir=scratch) as work, zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = {item.filename for item in entries}
            required = {"manifest.json", "database.sqlite3", "browser.json"}
            if len(entries) != len(names) or not required <= names or names - sizes.keys():
                raise BackupError("文件缺少必需部分，或包含未知、重复的包内路径。")
            if (sum(item.file_size for item in entries) > MAX_EXPANDED
                    or any(item.file_size > sizes[item.filename] or item.flag_bits & 1
                           or ((item.external_attr >> 16) & 0o170000) == 0o120000 for item in entries)):
                raise BackupError("备份包包含不受支持的内容或超过大小限制。")
            manifest = _load_json(archive.read("manifest.json"))
            if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                    or type(manifest.get("version")) is not int or manifest["version"] != VERSION):
                raise BackupError("此备份版本不受支持。")
            created_at = datetime.fromisoformat(manifest["created_at"])
            if created_at.tzinfo is None:
                raise BackupError("备份时间格式无效。")
            for field in ("omitted", "missing_references"):
                counts = manifest.get(field, {})
                if not isinstance(counts, dict) or any(
                    type(count) is not int or count < 0 for count in counts.values()
                ):
                    raise BackupError("备份清单的计数无效。")
            clean_browser_omissions(manifest.get("browser_omissions"))
            checks = manifest["entries"]
            if not isinstance(checks, dict) or checks.keys() != names - {"manifest.json"}:
                raise BackupError("备份的校验清单不完整。")
            verified = {}
            for name, check in checks.items():
                if not isinstance(check, dict) or archive.getinfo(name).file_size != check.get("bytes"):
                    raise BackupError("备份文件大小校验失败。")
                target = Path(work) / name.rsplit("/", 1)[-1]
                if target.exists():
                    raise BackupError("备份路径重复。")
                digest = hashlib.sha256()
                with archive.open(name) as reader, target.open("xb") as writer:
                    for block in iter(lambda: reader.read(1024 * 1024), b""):
                        digest.update(block)
                        writer.write(block)
                if digest.hexdigest() != check.get("sha256"):
                    raise BackupError("备份文件完整性校验失败。")
                verified[name] = target
            database = verified["database.sqlite3"]
            if database.stat().st_size < 100:
                raise BackupError("备份数据库为空。")
            files = {}
            for name in MEMORY:
                item = verified.get(f"memory/{name}")
                if item:
                    raw = item.read_bytes()
                    _validate_memory(name, raw)
                    files[name] = raw
            vault = clean_vault(_load_json(verified["browser.json"].read_bytes()))
            yield database, vault, files, manifest
    except (zipfile.BadZipFile, KeyError, TypeError, OSError, UnicodeError, ValueError,
            RecursionError, NotImplementedError, RuntimeError) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError("无法读取此文件。请选择 Margin 新版完整备份。") from exc


def readonly(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA trusted_schema=OFF")
    connection.execute("PRAGMA query_only=ON")
    return connection


def _quote(text):
    return "\n".join(f"> {line}" for line in str(text).split("\n"))


def _article_key(url):
    try:
        parts = urlsplit(url)
        if parts.hostname == "mp.weixin.qq.com" and parts.path.rstrip("/") == "/s":
            parameters = parse_qs(parts.query)
            identity = tuple(parameters.get(name, [None])[0] for name in ("__biz", "mid", "idx"))
            if all(identity):
                return ("wechat", *identity)
    except ValueError:
        pass
    return ("url", url)


def reading_markdown(connection, raw_vault):
    vault = clean_vault(raw_vault)
    pages = {}
    threads = {}

    def page_for(url, title):
        return pages.setdefault(_article_key(url), (url, title, {}, []))

    for row in connection.execute(
        "SELECT id, page_url, page_title, selected_text, comment, created_at "
        "FROM comments ORDER BY created_at, id"
    ):
        ident, url, title, excerpt, text, created = row
        page = page_for(url, title)
        is_question = bool(text and (text.lstrip().startswith("@") or text.rstrip().endswith(("?", "？"))))
        threads[ident] = page[2][ident] = {
            "excerpt": excerpt, "text": text, "createdAt": created, "question": is_question, "replies": [],
        }
    for ident, reply_id, author, text, created in connection.execute(
        "SELECT r.comment_id,r.id,r.author,r.content,r.created_at "
        "FROM replies r JOIN comments c ON c.id=r.comment_id ORDER BY r.created_at,r.id"
    ):
        threads[ident]["replies"].append(
            {"backendReplyId": reply_id, "author": author, "text": text, "createdAt": created})
    for url, browser_page in vault["pages"].items():
        page = page_for(url, browser_page.get("title"))
        page[3].extend(browser_page["highlights"])
        for row in browser_page["comments"]:
            existing = _reference(row.get("agentCommentId"), threads)
            if existing is None:
                page[2][("browser", _key(row, "comments"))] = row
            else:
                existing["replies"] = _join_items(existing["replies"], row["replies"], "replies")
    lines = ["# Margin 阅读记录", "", f"导出时间 {datetime.now(timezone.utc).isoformat()}"]
    for url, title, comments, highlights in pages.values():
        if not comments and not highlights:
            continue
        lines.extend(["", "## " + " ".join((title or url).splitlines()), "", f"<{url}>"])
        for row in comments.values():
            lines.append("")
            if row.get("excerpt"):
                lines.extend([_quote(row["excerpt"]), ""])
            lines.extend([f"**{'用户问题' if row.get('question') else '批注'}** · {row.get('createdAt') or '时间未记录'}",
                          "", _quote(row.get("text") or "")])
            for reply in sorted(row["replies"], key=lambda item: str(item.get("createdAt") or "")):
                role = "AI 回复" if reply.get("isAI") or reply.get("author") == "agent" else "追问／补充"
                lines.extend(["", f"**{role}** · {reply.get('createdAt') or '时间未记录'}",
                              "", _quote(reply.get("text", reply.get("content")) or "")])
        for highlight in highlights:
            lines.extend(["", f"**独立高亮** · {highlight.get('createdAt') or '时间未记录'}", ""])
            lines.append(_quote(highlight.get("excerpt") or ""))
    return "\n".join(lines) + "\n"
