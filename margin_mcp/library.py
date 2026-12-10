"""Read-only projection. No imports from the write-capable Margin runtime."""

import base64
import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def dump(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(x):
    return hashlib.sha256(dump(x).encode()).hexdigest()[:24]


def pack(x):
    return base64.urlsafe_b64encode(dump(x).encode()).decode()


def unpack(x):
    try:
        return json.loads(base64.b64decode(x, altchars=b"-_", validate=True))
    except (ValueError, TypeError) as e:
        raise ValueError("invalid_reference") from e


def stamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError, OverflowError):
        return float("-inf")


def in_time(row, opts):
    t = stamp(row.get("time"))
    return (
        (not (opts.get("since") or opts.get("until")) or t != float("-inf"))
        and (not opts.get("since") or t >= stamp(opts["since"]))
        and (not opts.get("until") or t < stamp(opts["until"]))
    )


def identity(url):
    try:
        u = urlsplit(url)
        if u.hostname == "mp.weixin.qq.com" and u.path == "/s":
            q = parse_qs(u.query, keep_blank_values=True)
            keys = ("__biz", "mid", "idx")
            if all(len(q.get(k, [])) == 1 and q[k][0] for k in keys):
                return ("wechat", *(q[k][0] for k in keys))
    except ValueError:
        pass
    return url


def ids(value, prefix):
    try:
        data = json.loads(value or "[]")
        return [prefix + str(int(i)) for i in data] if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


# Explicit projection keeps diagnostics, credentials and jobs out of the service.
NOTES = {
    "thinking_summaries": ("synthesis", "title synthesis_md window_start window_end"),
    "working_skills": ("skill", "name description triggers"),
    "profile_snapshots": (
        "profile",
        "one_liner field_who field_doing field_focus field_phase",
    ),
    "rule_candidates": ("rule", "rule_text applies_to decision confidence"),
    "active_question_signals": ("map", "question"),
    "theme_signals": ("map", "theme"),
    "project_signals": ("project", "signal_json"),
    "profile_signals": ("profile", "signal_json"),
    "memory_revisions": ("map", "kind diff_summary"),
}


class Library:
    def __init__(self, directory):
        self.root = Path(directory).expanduser().resolve()
        self.db = self.root / "comments.db"
        self.records, self.pages, self.urls = {}, {}, defaultdict(list)
        self.members = defaultdict(list)
        self.files = {}
        for name in ("user_profile.md", "project_context.md"):
            f = self.root / name
            if (
                f.is_file()
                and not f.is_symlink()
                and not any(
                    (p / ".git").exists() for p in [self.root, *self.root.parents]
                )
            ):
                self.files[name] = f.read_text(encoding="utf8")
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as c:
            c.row_factory = sqlite3.Row
            c.execute("pragma query_only=on")
            c.execute("begin")
            tables = {
                r[0]
                for r in c.execute("select name from sqlite_master where type='table'")
            }
            if "comments" not in tables:
                raise ValueError("not_a_margin_library")

            def rows(table):
                if table in tables:
                    for row in c.execute(f'SELECT * FROM "{table}" ORDER BY id'):
                        yield dict(row)

            self.load(rows)
        self.version = digest([str(self.root), self.pages, self.records])

    def add(self, key, kind, role, text, time=None, page=None, thread=None, **meta):
        row = dict(
            id=key,
            kind=kind,
            role=role,
            text=text or "",
            time=time,
            page=page,
            thread=thread,
            **meta,
        )
        self.records[key] = {k: v for k, v in row.items() if v is not None}
        if page:
            self.members[page].append(key)

    def page(self, row, fallback):
        url = row.get("page_url") or ""
        key = "p" + digest(identity(url) if url else ["unknown", fallback])
        info = self.pages.setdefault(
            key, {"id": key, "title": "", "url": url, "source_completeness": "unknown"}
        )
        info["title"] = info["title"] or row.get("page_title") or ""
        if url and key not in self.urls[identity(url)]:
            self.urls[identity(url)].append(key)
        return key

    def load(self, rows):
        for r in rows("page_cache"):
            k = "body" + str(r["id"])
            p = self.page(r, k)
            self.add(
                k,
                "page",
                "source",
                r.get("full_text"),
                r.get("created_at"),
                p,
                url=r.get("page_url"),
            )
            if r.get("summary"):
                self.add(
                    "summary" + k,
                    "synthesis",
                    "derived",
                    r["summary"],
                    page=p,
                    evidence=[k],
                    scope="article_only",
                    freshness="unknown",
                )
        for r in rows("page_exposure_events"):
            k = "seen" + str(r["id"])
            self.add(
                k,
                "exposure",
                "system",
                r.get("source_type"),
                r.get("created_at"),
                self.page(r, k),
                updated=r.get("updated_at"),
            )
        replies = defaultdict(list)
        for r in rows("replies"):
            replies[r["comment_id"]].append(r)
        for r in rows("comments"):
            n = str(r["id"])
            t = "t" + n
            p = self.page(r, t)
            when = r.get("created_at")
            self.add(
                t,
                "thread",
                "system",
                "",
                when,
                p,
                t,
                status=r.get("status"),
                url=r.get("page_url"),
                notion_linked=bool(r.get("notion_page_id")),
            )
            if r.get("selected_text"):
                self.add("h" + n, "highlight", "source", r["selected_text"], when, p, t)
            if r.get("surrounding_text"):
                self.add(
                    "ctx" + n, "context", "source", r["surrounding_text"], when, p, t
                )
            if r.get("comment"):
                self.add(
                    "u" + n, "thread", "user", r["comment"], when, p, t, after_ai=False
                )
            answered = False
            for a in sorted(
                replies[r["id"]], key=lambda x: (stamp(x.get("created_at")), x["id"])
            ):
                role = {
                    "user": "user",
                    "agent": "assistant",
                    "assistant": "assistant",
                }.get(a["author"], "unknown")
                self.add(
                    "r" + str(a["id"]),
                    "thread",
                    role,
                    a["content"],
                    a.get("created_at"),
                    p,
                    t,
                    after_ai=answered if role == "user" else None,
                )
                answered |= role == "assistant"
        for r in rows("memory_chat_messages"):
            self.add(
                "chat" + str(r["id"]),
                "chat",
                r["role"],
                r["content"],
                r.get("created_at"),
            )
        for table, (kind, fields) in NOTES.items():
            for r in rows(table):
                evidence = ids(
                    r.get("evidence_comment_ids")
                    or r.get("representative_comment_ids"),
                    "t",
                )
                evidence += ids(r.get("evidence_rule_ids"), "rule_candidates-")
                if r.get("comment_id"):
                    evidence.append("t" + str(r["comment_id"]))
                text = "\n".join(
                    f"{f}: {r[f]}" for f in fields.split() if r.get(f) is not None
                )
                self.add(
                    table + "-" + str(r["id"]),
                    kind,
                    "derived",
                    text,
                    r.get("created_at"),
                    evidence=evidence,
                    status=r.get("status"),
                    freshness="unknown",
                )
        for name, text in self.files.items():
            self.add(
                name,
                "profile" if name.startswith("user") else "project",
                "unknown",
                text,
                origin="local_file",
            )

    def resolve(self, ref):
        ref = ref.removeprefix("margin:")
        if ref in self.records or ref in self.pages:
            return ref
        found = self.urls.get(identity(ref), [])
        if len(found) == 1:
            return found[0]
        raise ValueError("not_found_or_ambiguous")

    def select(self, opts):
        allowed = set()
        for ref in opts.get("pages", []):
            k = self.resolve(ref)
            allowed.add(k if k in self.pages else self.records[k].get("page"))
        selected = defaultdict(set)
        activity = opts.get("activity", "any")
        for k, r in self.records.items():
            p = r.get("page")
            if not p or (allowed and p not in allowed) or not in_time(r, opts):
                continue
            if r["role"] == "derived" or (
                r["kind"] == "page" and any(opts.get(f) for f in ("since", "until"))
            ):
                continue
            if activity == "exposure" and r["kind"] != "exposure":
                continue
            if activity == "highlight" and r["kind"] != "highlight":
                continue
            if activity == "user_turn" and r["role"] != "user":
                continue
            if activity == "after_ai" and not r.get("after_ai"):
                continue
            selected[p].add(k)
        return selected

    def selection(self, ref):
        data = unpack(ref[4:])
        if not isinstance(data, list) or len(data) != 2 or data[0] != self.version:
            raise ValueError("stale_set")
        if not isinstance(data[1], dict) or not set(data[1]) <= {
            "pages",
            "activity",
            "since",
            "until",
        }:
            raise ValueError("invalid_set")
        return self.select(data[1])

    def browse(self, opts, offset):
        scope = {k: v for k, v in opts.items() if k != "limit"}
        selected = self.select(scope)
        pages = sorted(
            selected,
            key=lambda p: (
                max(stamp(self.records[k].get("time")) for k in selected[p]),
                p,
            ),
            reverse=True,
        )
        matches = [self.records[k] for ks in selected.values() for k in ks]
        stop = offset + opts.get("limit", 30)
        return {
            "set_id": "set:" + pack([self.version, scope]),
            "filters": scope,
            "counts": {
                "pages": len(pages),
                "threads": len({r["thread"] for r in matches if r.get("thread")}),
                "user_turns": sum(r["role"] == "user" for r in matches),
                "ai_turns": sum(r["role"] == "assistant" for r in matches),
            },
            "items": [self.pages[p] for p in pages[offset:stop]],
        }, stop if stop < len(pages) else None
