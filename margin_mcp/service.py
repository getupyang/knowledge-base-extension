import threading
from pathlib import Path

from .library import Library, digest, pack, unpack
from .reading import fragments, paginate
from .retrieval import Encoder, Index


def signature(root):
    result = []
    for name in (
        "comments.db",
        "comments.db-wal",
        "user_profile.md",
        "project_context.md",
    ):
        try:
            s = (root / name).stat()
            result.append((s.st_ino, s.st_size, s.st_mtime_ns))
        except FileNotFoundError:
            result.append(None)
    return result


class Service:
    def __init__(self, directory, model=None, cache=None):
        self.root = Path(directory).expanduser().resolve()
        self.model = model
        self.cache = Path(cache or Path.home() / ".cache" / "margin-mcp") / (
            digest(str(self.root)) + ".sqlite"
        )
        self.lock = threading.Lock()
        self.sig = self.lib = self.encoder = self.index = None

    def call(self, name, args):
        with self.lock:
            sig = signature(self.root)
            if sig != self.sig:
                current = Library(self.root)
                if self.lib is None or current.version != self.lib.version:
                    self.lib = current
                    self.index = None
                self.sig = sig
            return self.run(name, dict(args))

    def ranked(self, opts):
        lib = self.lib
        if not self.index:
            if self.model and not self.encoder:
                try:
                    self.encoder = Encoder(self.model, self.cache)
                except (FileNotFoundError, ImportError):
                    self.encoder = None
            self.index = Index(lib, self.encoder)
        return self.index.search(opts)

    def run(self, name, opts):
        lib = self.lib
        cursor = opts.pop("cursor", None)
        fingerprint = digest([lib.version, name, opts])
        offset = 0
        if cursor:
            token = unpack(cursor)
            if not (
                isinstance(token, list)
                and len(token) == 2
                and token[0] == fingerprint
                and isinstance(token[1], int)
                and token[1] >= 0
            ):
                raise ValueError("stale_cursor")
            offset = token[1]
        if name == "browse":
            result, next_offset = lib.browse(opts, offset)
        elif name == "read":
            result, next_offset = paginate(
                fragments(lib, opts), offset, opts.get("budget", 2400)
            )
        elif name == "recall":
            result, next_offset = paginate(
                self.ranked(opts),
                offset,
                opts.get("budget", 1200),
                opts.get("limit", 5),
            )
            if self.model and not self.encoder:
                result["warning"] = "embedding_model_unavailable"
            result["status"] = "candidates" if result["items"] else "empty"
            result["retrieval"] = (
                "hybrid"
                if self.encoder and opts.get("query")
                else ("lexical_only" if opts.get("query") else "recent")
            )
        elif name == "search":
            results = []
            try:
                key = lib.resolve(opts["query"])
                p = lib.records.get(key, {}).get("page", key)
                info = lib.pages.get(p, {})
                return {
                    "results": [
                        {
                            "id": key,
                            "title": info.get("title") or key,
                            "url": info.get("url") or "margin:" + key,
                        }
                    ]
                }
            except ValueError:
                pass
            for hit in self.ranked(opts):
                q = hit["quotes"][-1]
                item = "part:" + pack(
                    [lib.version, q["id"], q["offset"], len(q["text"])]
                )
                results.append(
                    {
                        "id": item,
                        "title": hit["title"] + " · " + q["text"][:56],
                        "url": hit["url"] or "margin:" + q["id"],
                    }
                )
                if len(results) >= 6:
                    break
            return {"results": results}
        elif name == "fetch":
            return self.fetch(opts["id"])
        else:
            raise ValueError("unknown_tool")
        result.update(
            scope="local_saved_only",
            browser_sync="unknown",
            version=lib.version,
            partial=next_offset is not None,
            next=pack([fingerprint, next_offset]) if next_offset is not None else None,
        )
        return result

    def fetch(self, ref):
        lib = self.lib
        start, size = 0, None
        if ref.startswith("part:"):
            version, key, start, size = unpack(ref[5:])
            if version != lib.version:
                raise ValueError("stale_reference")
        else:
            key = lib.resolve(ref)
        r = lib.records.get(key, {})
        p = r.get("page", key)
        info = lib.pages.get(p, {})
        title = info.get("title") or key
        if size is not None:
            original = r.get("text", title)
            text = original[start : start + size]
            meta = {
                "record": key,
                "parent": r.get("thread", p),
                "role": r.get("role", "source"),
                "offset": start,
                "total_chars": len(original),
                "time": r.get("time"),
            }
            title += " · " + text[:56]
        else:
            from .library import dump

            text = "\n".join(
                dump(x)
                for x in fragments(
                    lib,
                    {"refs": [key], "view": "bundle" if key in lib.pages else "auto"},
                )
            )
            meta = {"record": key}
        return {
            "id": ref,
            "title": title,
            "url": info.get("url") or "margin:" + key,
            "text": text,
            "metadata": meta,
        }
