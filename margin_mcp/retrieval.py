"""Local hybrid search. Embeddings are optional and never sent to a provider."""

import math
import re
import sqlite3
from array import array
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from .library import digest, in_time, stamp


def terms(text):
    out = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9_]+", text.lower()):
        if ord(word[0]) > 127 and len(word) > 1:
            out.update(word[i : i + 2] for i in range(len(word) - 1))
        else:
            out.add(word)
    return out


class Encoder:
    def __init__(self, folder, cache):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        root = Path(folder)
        model = root / "model_quantized.onnx"
        tok = root / "tokenizer.json"
        self.signature = [
            (f.stat().st_size, f.stat().st_mtime_ns) for f in (model, tok)
        ]
        self.np = np
        self.cache = cache
        self.tokenizer = Tokenizer.from_file(str(tok))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(model), opts, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts):
        np = self.np
        tokens = self.tokenizer.encode_batch(texts)
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        inputs = {
            x.name: np.asarray(
                [getattr(t, fields[x.name]) for t in tokens], dtype=np.int64
            )
            for x in self.session.get_inputs()
        }
        vectors = self.session.run(None, inputs)[0][:, 0, :].astype("float32")
        return vectors / np.maximum(
            np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9
        )

    def matrix(self, texts):
        keys = [digest([self.signature, t]) for t in texts]
        pending = dict(zip(keys, texts))
        self.cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.cache, timeout=30)) as c:
            c.execute("create table if not exists vectors(k text primary key, v blob)")
            known = {
                k: self.np.frombuffer(v, dtype="float32")
                for k, v in c.execute("select k,v from vectors")
                if k in pending
            }
            misses = [k for k in pending if k not in known]
            for i in range(0, len(misses), 16):
                batch = misses[i : i + 16]
                vectors = self.encode([pending[k] for k in batch])
                known.update(zip(batch, vectors))
                with c:
                    c.executemany(
                        "insert or replace into vectors values(?,?)",
                        [(k, known[k].tobytes()) for k in batch],
                    )
            with c:
                c.executemany(
                    "delete from vectors where k=?",
                    [
                        (k,)
                        for (k,) in c.execute("select k from vectors")
                        if k not in pending
                    ],
                )
        return self.np.stack([known[k] for k in keys])


class Index:
    def __init__(self, lib, encoder):
        self.lib = lib
        self.encoder = encoder
        self.rows = []
        self.postings = defaultdict(lambda: array("I"))
        self.matrix = None
        previous = {}
        for p, r in lib.pages.items():
            self.add(p, r["title"], "title")
        for k, r in lib.records.items():
            text = r["text"]
            for offset in range(0, len(text), 300):
                self.add(k, text[offset : offset + 340], "quote", offset)
            t = r.get("thread")
            if t and r["role"] in ("user", "assistant"):
                if t in previous:
                    prev = previous[t]
                    self.add(
                        k,
                        lib.records[prev]["text"][-170:] + "\n" + text[:170],
                        "adjacent",
                        prev=prev,
                    )
                previous[t] = k

    def add(self, k, text, field, offset=0, prev=None):
        if text.strip():
            words = terms(text)
            for word in words:
                self.postings[word].append(len(self.rows))
            self.rows.append((k, text, field, offset, prev, len(words)))

    def prepare(self):
        if self.encoder and self.rows and self.matrix is None:
            self.matrix = self.encoder.matrix([x[1] for x in self.rows])

    def search(self, opts):
        lib = self.lib
        q = opts.get("query", "").strip()
        within = opts.get("within")
        allowed = None
        if within and within.startswith("set:"):
            selected = lib.selection(within)
            allowed = {record for records in selected.values() for record in records}
            within = None
        elif within:
            within = lib.resolve(within)
        literal_scores = Counter()
        for word in sorted(terms(q)):
            matches = self.postings.get(word, ())
            weight = math.log1p(len(self.rows) / (1 + len(matches)))
            for i in matches:
                literal_scores[i] += weight
        sims = None
        if self.encoder and q and self.rows:
            self.prepare()
            sims = self.matrix @ self.encoder.encode([q])[0]
        hint = opts.get("hint", "auto")
        scores = defaultdict(dict)
        for i, (k, text, field, offset, prev, word_count) in enumerate(self.rows):
            r = lib.records.get(k, {"kind": "page", "page": k, "role": "source"})
            p = r.get("page")
            if allowed is not None and (
                k not in allowed or (prev and prev not in allowed)
            ):
                continue
            if within and within not in (p, k, r.get("thread")):
                continue
            if opts.get("speaker") and (prev or opts["speaker"] != r["role"]):
                continue
            if opts.get("kinds") and r["kind"] not in opts["kinds"]:
                continue
            if field == "title":
                if not any(in_time(lib.records[h], opts) for h in lib.members[p]):
                    continue
            elif not in_time(r, opts):
                continue
            if not opts.get("history") and r.get("status") in (
                "archived",
                "superseded",
            ):
                continue
            boost = (
                1.15
                if (
                    (hint == "article" and r["kind"] == "page")
                    or (hint == "discussion" and r.get("thread"))
                )
                else 1
            )
            if opts.get("intent") == "views" and r["role"] == "user":
                boost *= 1.15
            if opts.get("intent") == "work" and r["kind"] in (
                "skill",
                "project",
                "rule",
                "profile",
            ):
                boost *= 1.15
            if not q:
                scores["recent"][i] = stamp(r.get("time"))
                continue
            exact = q.lower() in text.lower()
            lexical = literal_scores[i]
            if exact or lexical:
                scores["literal"][i] = boost * (
                    lexical / (1 + word_count / 160) + 100 * exact
                )
            if sims is not None and sims[i] >= 0.50:
                scores["semantic"][i] = float(sims[i]) + (boost - 1) * 0.20
        # Fuse by parent, so repeated passages in one article cannot monopolize the list.
        totals, best, methods = Counter(), {}, defaultdict(list)
        for method, values in scores.items():
            seen = set()
            for i in sorted(values, key=values.get, reverse=True):
                k = self.rows[i][0]
                r = lib.records.get(k, {})
                group = r.get("thread") or (
                    r.get("page", k) if r.get("kind") == "page" else k
                )
                if group in seen:
                    continue
                seen.add(group)
                weight = 1 / (5 + len(seen))
                if method == "literal" and values[i] >= 100:
                    weight *= 3
                totals[group] += weight
                methods[group].append(method)
                if (
                    method == "semantic"
                    and hint == "discussion"
                    and self.rows[i][2] == "adjacent"
                ):
                    weight *= 1.2
                if group not in best or weight > best[group][0]:
                    best[group] = (weight, i)
        for group, _ in totals.most_common():
            k, text, field, offset, prev, _ = self.rows[best[group][1]]
            r = lib.records.get(k, {})
            p = r.get("page", k)
            info = lib.pages.get(p, {})
            quotes = []
            if prev:
                a = lib.records[prev]
                quotes.append({"id": prev, "role": a["role"], "text": a["text"][-170:]})
                text = r["text"][:170]
            quotes.append(
                {
                    "id": k,
                    "role": r.get("role", "source"),
                    "text": text,
                    "offset": offset,
                }
            )
            yield {
                "id": group,
                "hit": k,
                "ref": "margin:" + group,
                "page": info.get("id"),
                "title": info.get("title") or k,
                "url": info.get("url"),
                "time": r.get("time"),
                "kind": r.get("kind", "page"),
                "matched_by": methods[group],
                "quotes": quotes,
            }
