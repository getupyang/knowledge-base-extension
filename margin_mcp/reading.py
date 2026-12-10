"""Expand references to lossless, independently attributable fragments."""

from .library import dump


def summaries(lib, keys, pages):
    found = set()
    covered = set()
    for k, r in lib.records.items():
        if k in keys and r["role"] == "derived":
            found.add(k)
        if r["kind"] != "synthesis":
            continue
        refs = set(r.get("evidence", []))
        if refs & keys:
            found.add(k)
            covered.update(refs & keys)
            yield dict(
                r,
                outside_scope=sorted(refs - keys),
                missing_evidence=sorted(refs - lib.records.keys()),
            )
        elif k in found:
            yield r
    for k in sorted(found):
        if lib.records[k]["kind"] != "synthesis":
            yield lib.records[k]
    for p in pages:
        targets = [
            k
            for k in lib.members[p]
            if k in keys
            and (lib.records[k]["kind"] == "page" or lib.records[k].get("thread") == k)
        ]
        yield {
            "page": p,
            "kind": "summary_coverage",
            "missing": [k for k in targets if k not in covered],
            "linked": [k for k in targets if k in covered],
            "freshness": "unknown",
        }
    if not found:
        yield {"status": "summary_missing", "raw_available": True}


def expand(lib, ref, view, material, focus):
    row = {}
    if ref.startswith("set:"):
        selected = lib.selection(ref)
    else:
        key = lib.resolve(ref)
        row = lib.records.get(key, {})
        p = row.get("page", key)
        if view == "evidence" and material == "raw":
            yield row
            for e in row.get("evidence", []):
                try:
                    yield from expand(lib, e, "auto", "raw", None)
                except ValueError:
                    yield {"id": e, "error": "missing_evidence"}
            return
        if p not in lib.pages:
            if material == "summary" and row["role"] != "derived":
                yield {"status": "summary_missing", "raw_available": True}
            else:
                yield row
            return
        selected = {p: set(lib.members[p])}
    keys = set()
    for p, hits in selected.items():
        yield dict(lib.pages[p], kind="page_info", focus_id=row.get("id"))
        threads = {lib.records[k].get("thread") for k in hits}
        if row.get("thread") and view not in ("bundle", "related", "annotations"):
            threads = {row["thread"]}
        all_threads = None in threads or view in ("bundle", "related", "annotations")
        body_found = False
        for k in lib.members[p]:
            r = lib.records[k]
            kind = r["kind"]
            if r.get("thread") and not all_threads and r["thread"] not in threads:
                continue
            if r["role"] != "derived" or row.get("id") == k:
                keys.add(k)
            if material == "summary":
                continue
            if view == "outline":
                if kind == "page" or r.get("thread") == k:
                    yield {
                        "id": k,
                        "kind": kind,
                        "chars": len(r["text"]),
                        "time": r.get("time"),
                    }
                continue
            if r["role"] == "derived":
                if row.get("id") == k or view == "related":
                    yield r
                continue
            if kind == "page":
                if view not in ("bundle", "text", "passage") and row.get("id") != k:
                    continue
                if not r["text"]:
                    continue
                body_found = True
                if view == "passage":
                    needle = focus or next(
                        (
                            lib.records[h]["text"]
                            for h in lib.members[p]
                            if lib.records[h]["kind"] == "highlight"
                            and row.get("thread")
                            and lib.records[h].get("thread") == row["thread"]
                        ),
                        None,
                    )
                    pos = r["text"].find(needle) if needle else -1
                    if pos < 0 or r["text"].find(needle, pos + 1) >= 0:
                        yield {"id": k, "error": "passage_missing_or_ambiguous"}
                    else:
                        start = max(0, pos - 350)
                        yield dict(
                            r,
                            source_offset=start,
                            text=r["text"][start : pos + len(needle) + 350],
                        )
                    continue
            elif view in ("text", "passage") or (
                kind == "exposure" and view != "bundle" and row.get("id") != k
            ):
                continue
            yield dict(r, context_only=k not in hits) if ref.startswith("set:") else r
        if (
            material == "raw"
            and view in ("text", "passage", "bundle")
            and not body_found
        ):
            yield {"page": p, "error": "saved_text_missing"}
    if material == "summary":
        yield from summaries(lib, keys, selected)


def fragments(lib, opts):
    seen = set()
    for ref in opts["refs"]:
        try:
            for r in expand(
                lib,
                ref,
                opts.get("view", "auto"),
                opts.get("material", "raw"),
                opts.get("focus"),
            ):
                key = (r.get("id"), r.get("kind"))
                if key[0] and key in seen and r.get("kind") != "page_info":
                    continue
                seen.add(key)
                text = r.get("text", "")
                if len(text) <= 360:
                    yield r
                else:
                    for start in range(0, len(text), 360):
                        yield dict(
                            r,
                            offset=start,
                            total_chars=len(text),
                            text=text[start : start + 360],
                        )
        except ValueError as e:
            yield {"ref": ref, "error": str(e)}


def paginate(rows, offset, budget, limit=None):
    # Conservative estimate, not the client's tokenizer. Always make progress.
    out, used = [], 0
    for i, r in enumerate(rows):
        if i < offset:
            continue
        cost = len(dump(r).encode()) / 2
        if out and (used + cost > budget or (limit and len(out) >= limit)):
            return {"items": out}, i
        used += cost
        out.append(r)
    return {"items": out}, None
