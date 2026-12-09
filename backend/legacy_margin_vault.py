"""Reconcile Margin's pre-vault website records with the paired extension mirror."""

from collections import Counter, defaultdict
import hashlib
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from portable_backup_data import (
    BackupError, COMMENT_FIELDS, HIGHLIGHT_FIELDS, MAX_BROWSER, REPLY_FIELDS,
    _join_items, _record, clean_vault,
)


def _url(value):
    if not isinstance(value, str) or len(value) > 16384:
        return ""
    try:
        u = urlsplit(value)
        if u.scheme not in ("https", "http", "file") or u.username or u.password:
            return ""
        if u.scheme != "file" and not u.hostname:
            return ""
        default = {"https": 443, "http": 80}.get(u.scheme)
        host = (u.hostname or "").lower()
        if ":" in host:
            host = f"[{host}]"
        if u.port is not None and u.port != default:
            host = f"{host}:{u.port}"
        path = u.path or "/"
        query, fragment = u.query, u.fragment
        if u.hostname == "mp.weixin.qq.com" and path == "/s":
            fields = ("__biz", "mid", "idx")
            params = parse_qs(query, keep_blank_values=True)
            if not all(len(params.get(k, [])) == 1 and params[k][0] for k in fields):
                return ""
            if not all(params[k][0].isascii() and params[k][0].isdigit() for k in fields[1:]):
                return ""
            query = urlencode([(k, params[k][0]) for k in fields])
            fragment = ""
        return urlunsplit((u.scheme, host, path, query, fragment))
    except (ValueError, UnicodeError):
        return ""


def _origin(value):
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value)
        if u.scheme not in ("http", "https", "file") or u.username or u.password:
            return None
        if u.scheme != "file" and not u.hostname:
            return None
        return (u.scheme, u.hostname or "", u.port or {"http": 80, "https": 443}.get(u.scheme))
    except ValueError:
        return None


def _signature(row, kind):
    # CreatedAt plus the local capture id and original selection separate duplicate
    # aliases from unrelated records with equal SQLite or JavaScript numeric ids.
    fields = (row.get("id"), row.get("createdAt"), row.get("excerpt"), row.get("text"))
    if kind == "highlights":
        return fields + (json.dumps(row.get("position"), sort_keys=True),)
    return fields


def _portable_record(raw, fields):
    row = _record(raw, fields)
    ident = row.get("id")
    if ident is not None and not (type(ident) is int or
                                  isinstance(ident, str) and re.fullmatch(r"[A-Za-z0-9_:-]{1,200}", ident)):
        digest = hashlib.sha256(str(ident).encode("utf-8")).hexdigest()
        row["id"] = "restored-" + digest
    return row


def _clean_row(raw, kind):
    row = _portable_record(raw, COMMENT_FIELDS if kind == "comments" else HIGHLIGHT_FIELDS)
    for field in ("text", "excerpt", "createdAt", "clientCaptureId", "sourceUrl", "pageKey"):
        if row.get(field) is not None and not isinstance(row[field], str):
            raise BackupError("旧版网页记录包含无效字段。")
    if kind == "comments":
        replies = raw.get("replies", [])
        if not isinstance(replies, list):
            raise BackupError("旧版网页批注中的回复格式无效。")
        row["replies"] = [_portable_record(item, REPLY_FIELDS) for item in replies]
    return row


def _database_match(row, origin, captures, comments):
    capture = row.get("clientCaptureId")
    match = captures.get(capture) if capture else None
    if not match:
        match = comments.get(str(row.get("agentCommentId")))
        if not match or not row.get("text") or (
            (row.get("text") or "").strip(), (row.get("excerpt") or "").strip()
        ) != (match[4].strip(), match[5].strip()):
            return None
    return match if _origin(match[1]) == origin else None


def augment_legacy_vault(vault, buckets, db_connection):
    """Return only page-attributable records; callers supply current (non-deleted) Chrome values."""
    vault = clean_vault(vault)
    comments, captures, replies = {}, {}, {}
    for values in db_connection.execute(
        "SELECT id,page_url,page_title,client_capture_id,coalesce(comment,''),coalesce(selected_text,'') FROM comments"
    ):
        comments[str(values[0])] = values
        if values[3]:
            captures[values[3]] = values
    for rid, cid, author, text in db_connection.execute("SELECT id,comment_id,author,content FROM replies"):
        replies[str(rid)] = (cid, author, text)

    records, empty_v2 = [], set()
    omissions = Counter()
    foreign = getattr(buckets, "foreign_origin_buckets", 0)
    if foreign:
        omissions["foreign_origin_buckets"] = foreign
    titles, explicit, hints = {}, defaultdict(set), defaultdict(set)

    def add(raw, kind, page, owner, rank, title=""):
        row = _clean_row(raw, kind)
        sig = (owner, kind, _signature(row, kind))
        page = _url(page)
        source = row.get("sourceUrl") or raw.get("page_url")
        declared = row.get("pageKey") if row.get("pageIdentityVersion") == 2 else None
        sources = {_url(value) for value in (source, declared) if value}
        if len(sources) > 1 or any(_origin(u) != owner for u in sources):
            # A website cannot create a record in another origin's namespace.
            records.append((sig, rank, row, "", "", False))
            return
        chosen = next(iter(sources), "")
        db = _database_match(row, owner, captures, comments) if kind == "comments" else None
        if kind == "comments":
            if db and chosen and chosen != _url(db[1]):
                db = None
            if db:
                chosen = _url(db[1]) or chosen
                row["agentCommentId"] = db[0]
                if db[3]:
                    row["clientCaptureId"] = db[3]
            else:
                row.pop("agentCommentId", None)
                if row.get("clientCaptureId") in captures:
                    row.pop("clientCaptureId")
            for reply in row["replies"]:
                parent = replies.get(str(reply.get("backendReplyId")))
                who = "agent" if reply.get("isAI") or reply.get("author") == "agent" else "user"
                if not db or not parent or parent != (db[0], who, reply.get("text", reply.get("content"))):
                    reply.pop("backendReplyId", None)
        if chosen:
            explicit[sig].add(chosen)
        if page:
            hints[sig].add(page)
        if title and page:
            titles[page] = title
        if db and db[2] and chosen:
            titles.setdefault(chosen, db[2])
        records.append((sig, rank, row, page, chosen, True))

    for url, page in vault["pages"].items():
        for kind in ("comments", "highlights"):
            for row in page[kind]:
                add(row, kind, url, _origin(url), 2, page.get("title"))

    for origin, key, value in buckets:
        if not isinstance(key, str) or not key.startswith(("kb_comments_", "kb_highlights_")):
            continue
        _, kind, url = key.split("_", 2)
        current = url.startswith("v2:")
        if current:
            url = url[3:]
        owner = _origin(origin)
        if owner is None or _origin(url) != owner:
            omissions["foreign_origin_buckets"] += 1
            continue
        try:
            if not isinstance(value, str) or len(value) > MAX_BROWSER:
                raise BackupError("旧版网页记录超过大小限制或格式无效。")
            rows = json.loads(value)
            if not isinstance(rows, list):
                raise BackupError("旧版网页记录格式无效。")
            if current and not rows:
                empty_v2.add((_url(url), kind))
            for row in rows:
                add(row, kind, url, owner, 3 if current else 1)
        except (ValueError, RecursionError) as exc:
            raise BackupError("旧版网页记录无法读取，导出已停止。") from exc

    pages, omitted = {}, set()
    # Prefer the current v2 representation, then the mirror, then legacy aliases.
    # Each card receives the union of distinct replies in its own thread only.
    for sig, rank, row, page, chosen, permitted in sorted(records, key=lambda item: -item[1]):
        owner, kind, signature = sig
        candidates = explicit.get(sig) or hints.get(sig, set())
        if not chosen:
            chosen = next(iter(candidates)) if len(candidates) == 1 else ""
        if not chosen or not permitted:
            omitted.add(sig)
            continue
        if (chosen, kind) in empty_v2:
            continue
        row.update(sourceUrl=chosen, pageKey=chosen, pageIdentityVersion=2)
        destination = pages.setdefault(chosen, {
            "comments": [], "highlights": [], "title": titles.get(chosen) or row.get("sourceTitle") or "",
            "updatedAt": vault["pages"].get(chosen, {}).get("updatedAt", ""),
        })
        destination[kind].append(row)
    for page in pages.values():
        for kind in ("comments", "highlights"):
            page[kind] = _join_items([], page[kind], kind)
    for _, kind, _ in omitted:
        omissions["ambiguous_" + kind] += 1
    return clean_vault({"version": 1, "pages": pages}), dict(omissions)
