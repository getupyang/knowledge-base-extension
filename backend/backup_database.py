"""Transfer Margin's portable rows between SQLite databases with a trusted target schema."""

from collections import Counter
import json
import re
import sqlite3


class BackupDatabaseError(ValueError):
    """The database cannot be transferred without breaking its relationships."""


# In order of identity dependency. Forward/cyclic references are handled after
# every identity is allocated. The primary key itself may also be a reference.
IDENTITY_FIELDS = {
    "comments": (),
    "page_cache": ("page_url",),
    "page_exposure_events": ("page_url", "source_type", "capture_reason"),
    "replies": ("comment_id", "author", "agent_type", "content", "created_at"),
    "memory_input_events": ("source_type", "source_id", "event_type"),
    "jobs": ("kind", "created_at", "payload_json"),
    "rule_candidates": ("comment_id", "event_id", "rule_text", "created_at"),
    "skill_generations": ("kind", "created_at", "trigger_reason", "job_id"),
    "working_skills": ("generation_id", "name", "description", "created_at"),
    "profile_snapshots": ("generation_id", "one_liner", "created_at"),
    "memory_revisions": ("generation_id", "kind", "created_at"),
    "memory_intake_ledger": ("comment_id",),
    "comment_interpretations": ("comment_id",),
    "memory_event_interpretations": ("event_id",),
    "active_question_signals": ("comment_id", "event_id", "question", "created_at"),
    "theme_signals": ("comment_id", "event_id", "theme", "created_at"),
    "project_signals": ("comment_id", "event_id", "signal_json", "created_at"),
    "profile_signals": ("comment_id", "event_id", "signal_json", "created_at"),
    "thinking_summaries": ("produced_by_job_id", "title", "created_at"),
    "context_packs": ("source_type", "reply_id", "comment_id", "query_text", "created_at"),
    "memory_chat_messages": ("role", "content", "context_pack_id", "created_at"),
}
PORTABLE_TABLES = tuple(IDENTITY_FIELDS)
EXCLUDED_TABLES = ("telemetry_outbox", "llm_call_ledger", "llm_request_snapshots", "support_reports", "memory_events")

COLUMN_REFS = {
    "page_exposure_events": {"page_cache_id": "page_cache"},
    "replies": {"comment_id": "comments"},
    "memory_input_events": {"comment_id": "comments", "reply_id": "replies"},
    "rule_candidates": {"comment_id": "comments", "event_id": "memory_input_events", "produced_by_job_id": "jobs"},
    "skill_generations": {"job_id": "jobs"},
    "working_skills": {"generation_id": "skill_generations"},
    "profile_snapshots": {"generation_id": "skill_generations"},
    "memory_revisions": {"generation_id": "skill_generations"},
    "memory_intake_ledger": {"comment_id": "comments"},
    "comment_interpretations": {"comment_id": "comments", "produced_by_job_id": "jobs"},
    "memory_event_interpretations": {"event_id": "memory_input_events", "comment_id": "comments", "produced_by_job_id": "jobs"},
    "thinking_summaries": {"produced_by_job_id": "jobs"},
    "context_packs": {"reply_id": "replies", "comment_id": "comments", "chat_message_id": "memory_chat_messages",
                      "identity_snapshot_id": "profile_snapshots"},
    "memory_chat_messages": {"context_pack_id": "context_packs"},
}
for _table in ("active_question_signals", "theme_signals", "project_signals", "profile_signals"):
    COLUMN_REFS[_table] = {"comment_id": "comments", "event_id": "memory_input_events", "produced_by_job_id": "jobs"}

JSON_LIST_REFS = {
    "memory_input_events": {"growth_job_ids": "jobs"},
    "memory_intake_ledger": {"growth_job_ids": "jobs"},
    "thinking_summaries": {"evidence_comment_ids": "comments"},
    "theme_signals": {"representative_comment_ids": "comments"},
    "context_packs": {"selected_skill_ids": "working_skills", "episodic_comment_ids": "comments",
                      "same_page_comment_ids": "comments", "exposure_page_ids": "page_cache"},
}
PRIVATE_COLUMNS = ("anonymous_install_id", "app_session_id", "page_view_id", "thread_telemetry_id")
JOB_PAYLOAD_FIELDS = frozenset((
    "active_rule_count", "comment_id", "delta", "event_id", "last_max_candidate_id",
    "last_max_rule_id", "max_candidate_id_at_distill", "max_rule_id_at_distill",
    "source_kind", "source_item_ids", "threshold", "trigger_reason", "since_generation",
))
LOCAL_JOBS = frozenset(("memory_growth_for_comment", "synthesize_skills", "synthesize_thinking"))
REPLY_METADATA_FIELDS = frozenset((
    "agent_type", "context_layers", "context_pack_id", "context_refs", "evidence_need", "intent",
    "is_plan", "is_quick", "primary_action", "reply_strategy", "requested_search_mode",
    "response_budget", "role", "search_decision", "search_policy", "secondary_intents",
    "source_plan", "status", "strategy_policy_version", "style_contract", "style_lint_flags", "version",
    "why_not_search", "why_search",
))
STATUS_PROGRESS = {
    "pending": 0, "queued": 1, "enqueued": 1, "running": 2, "restore_paused": 3, "historical": 4,
    "skipped": 4, "failed": 5, "done": 6,
}
COMMENT_CITATION = re.compile(r"\[c#([0-9]+)\]")


def _quoted(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse(raw, fallback):
    if not raw:
        return fallback
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _integer(value):
    return value if type(value) is int else int(value) if isinstance(value, str) and value.isdecimal() else None


def _covered_candidates(candidate_ids, payload):
    seen = payload.get("processed_candidate_ids")
    if isinstance(seen, list):
        return {number for value in seen if (number := _integer(value)) is not None} & set(candidate_ids)
    if payload.get("source_kind") == "rule_candidates":
        cutoff = _integer(payload.get("max_candidate_id_at_distill")) or 0
        return {number for number in candidate_ids if number <= cutoff}
    return set()


def unprocessed_candidate_ids(candidate_ids, payload):
    candidate_ids = set(candidate_ids)
    return candidate_ids - _covered_candidates(candidate_ids, payload)


def _covered_legacy_rule_ids(rule_ids, payload):
    seen = payload.get("processed_legacy_rule_ids")
    if isinstance(seen, list):
        return {value for value in seen if isinstance(value, str)} & set(rule_ids)
    if payload.get("source_kind") in (None, "legacy_rules"):
        cutoff = _integer(payload.get("max_rule_id_at_distill")) or 0
        return {value for value in rule_ids if isinstance(value, str) and value.startswith("rule_")
                and 0 < (_integer(value.removeprefix("rule_")) or 0) <= cutoff}
    return set()


def unprocessed_legacy_rule_ids(rule_ids, payload):
    rule_ids = set(rule_ids)
    return rule_ids - _covered_legacy_rule_ids(rule_ids, payload)


def _latest_skill_generation(rows):
    return max((row for row in rows if row.get("kind") == "skills"),
               key=lambda row: (row.get("created_at") or "", row["id"]), default={})


def _ordinary_tables(conn):
    # Refuse views and virtual/shadow tables in a user-supplied database.
    tables = list(conn.execute("PRAGMA table_list"))
    if tables:
        return {row[1] for row in tables if row[0] == "main" and row[2] == "table"}
    # macOS system Python can link an older SQLite without table_list.
    return {name for name, sql in conn.execute("SELECT name, sql FROM main.sqlite_master WHERE type='table'")
            if sql and not sql.upper().startswith("CREATE VIRTUAL TABLE")}


def _read_rows(conn, table, names, pk):
    columns = ",".join(map(_quoted, names))
    rows = conn.execute(f"SELECT {columns} FROM main.{_quoted(table)} ORDER BY {_quoted(pk)}")
    return [dict(zip(names, row)) for row in rows]


def _foreign_errors(conn):
    return {tuple(row) for row in conn.execute("PRAGMA foreign_key_check")}


def _upsert(conn, table, row, pk, exists):
    if exists:
        columns = [name for name in row if name != pk]
        assignments = ",".join(f"{_quoted(name)}=?" for name in columns)
        conn.execute(f"UPDATE {_quoted(table)} SET {assignments} WHERE {_quoted(pk)}=?",
                     [row[name] for name in columns] + [row[pk]])
    else:
        names = ",".join(map(_quoted, row))
        markers = ",".join("?" for _ in row)
        conn.execute(f"INSERT INTO {_quoted(table)} ({names}) VALUES ({markers})", tuple(row.values()))


def _comment_keys(row):
    keys = []
    for column in ("client_capture_id", "notion_page_id"):
        if row.get(column):
            keys.append((column, row[column]))
    # Older captures predate portable identifiers. The original page, quote and
    # creation time survive text edits and still distinguish repeated captures.
    keys.append(("legacy", row.get("page_url"), row.get("selected_text") or "", row.get("created_at")))
    return keys


def _job_identity_payload(raw):
    payload = _parse(raw, {})
    return tuple(payload.get(key) for key in ("comment_id", "event_id", "trigger_reason", "source_kind"))


def _identity(table, row):
    if table == "comments":
        return _comment_keys(row)
    if table == "jobs":
        return [(row.get("kind"), row.get("created_at"), _job_identity_payload(row.get("payload_json")))]
    return [tuple(row.get(key) for key in IDENTITY_FIELDS[table])]


def _matches(table, source, target):
    if table != "comments":
        return True
    stable = ("client_capture_id", "notion_page_id")
    if any(source.get(key) and source[key] == target.get(key) for key in stable):
        return True
    return all(not (source.get(key) and target.get(key)) for key in stable)


class Transfer:
    def __init__(self, source, target, *, snapshot=False, replacing=False, rule_ids=None, local_rule_ids=()):
        self.source = source
        self.target = target
        self.snapshot = snapshot
        self.replacing = replacing
        self.rule_ids = {old: new for old, new in (rule_ids or {}).items()
                         if isinstance(old, str) and isinstance(new, str)}
        self.local_rule_ids = () if replacing else local_rule_ids
        self.maps = {name: {} for name in PORTABLE_TABLES}
        self.inputs = {}
        self.targets = {}
        self.columns = {}
        self.pk = {}
        self.required = {}
        self.highwater = {}
        self.writes = {}
        self.omitted = Counter()
        self.references = Counter()
        self.inserted = Counter()
        self.matched = Counter()
        self.paused_jobs = 0

    def load(self):
        incoming = _ordinary_tables(self.source)
        local = _ordinary_tables(self.target)
        if not {"comments", "replies"} <= incoming or not set(PORTABLE_TABLES) <= local:
            raise BackupDatabaseError("Missing Margin database tables")
        for table in PORTABLE_TABLES:
            info = list(self.target.execute(f"PRAGMA main.table_info({_quoted(table)})"))
            self.columns[table] = [row[1] for row in info]
            self.pk[table] = next(row[1] for row in info if row[5] == 1)
            self.required[table] = {row[1] for row in info if row[3] or row[5]}
            destination_rows = _read_rows(self.target, table, self.columns[table], self.pk[table])
            self.targets[table] = {} if self.replacing else {r[self.pk[table]]: r for r in destination_rows}
            self.highwater[table] = max((r[self.pk[table]] for r in destination_rows), default=0)
            self.inputs[table] = []
            if table not in incoming:
                continue
            remote_info = list(self.source.execute(f"PRAGMA main.table_info({_quoted(table)})"))
            remote_columns = {row[1] for row in remote_info}
            if self.pk[table] not in remote_columns:
                raise BackupDatabaseError(f"Invalid Margin table shape: {table}")
            names = [name for name in self.columns[table] if name in remote_columns]
            self.inputs[table] = _read_rows(self.source, table, names, self.pk[table])
        if "sqlite_sequence" in local:
            for table, sequence in self.target.execute("SELECT name, seq FROM sqlite_sequence"):
                if table in self.highwater:
                    self.highwater[table] = max(self.highwater[table], sequence)
        if self.snapshot and any(self.targets.values()):
            raise BackupDatabaseError("Snapshot destination must be empty")
        for table in EXCLUDED_TABLES:
            if table in incoming:
                count = self.source.execute(f"SELECT count(*) FROM main.{_quoted(table)}").fetchone()[0]
                if count:
                    self.omitted[table] = count

    def ref(self, target, value, label=None):
        key = _integer(value)
        mapped = self.maps[target].get(key)
        if mapped is None and key and label:
            self.references[label] += 1
        return mapped

    def refs(self, target, values, label):
        return list(dict.fromkeys(
            mapped for value in values if (mapped := self.ref(target, value, label)) is not None
        ))

    def identity_row(self, table, row):
        data = row.copy()
        for field, parent in COLUMN_REFS.get(table, {}).items():
            if field in IDENTITY_FIELDS[table]:
                data[field] = self.ref(parent, row.get(field))
                if data[field] is None and field in self.required[table]:
                    return None
        if table == "memory_input_events":
            source = {"comment": "comments", "reply": "replies"}.get(row.get("source_type"))
            if not source:
                return None
            data["source_id"] = self.ref(source, row.get("source_id"))
            if data["source_id"] is None:
                return None
        if table == "jobs":
            payload = _parse(row.get("payload_json"), {})
            for key, parent in (("comment_id", "comments"), ("event_id", "memory_input_events")):
                if key in payload:
                    payload[key] = self.ref(parent, payload[key])
            data["payload_json"] = _json(payload)
        return data

    def allocate(self):
        for table in PORTABLE_TABLES:
            primary = self.pk[table]
            rows = self.targets[table]
            identities = {}
            for row in rows.values():
                for key in _identity(table, row):
                    identities.setdefault(key, row[primary])
            self.writes[table] = []
            pending = dict(rows)
            for raw in self.inputs[table]:
                old_id = raw[primary]
                if type(old_id) is not int or old_id <= 0 or old_id in self.maps[table]:
                    raise BackupDatabaseError(f"Invalid record identity: {table}")
                row = self.identity_row(table, raw)
                if row is None:
                    self.omitted[table] += 1
                    continue
                keys = _identity(table, row)
                new_id = None
                if self.snapshot:
                    new_id = old_id
                elif primary in COLUMN_REFS.get(table, {}):
                    new_id = row[primary]
                else:
                    new_id = next((identities[key] for key in keys
                                   if key in identities and _matches(table, row, pending[identities[key]])), None)
                if new_id is None:
                    self.highwater[table] += 1
                    new_id = self.highwater[table]
                self.maps[table][old_id] = new_id
                self.writes[table].append(raw)
                if new_id not in pending:
                    pending[new_id] = row
                for key in keys:
                    identities.setdefault(key, new_id)

    def _rule_refs(self, values, label):
        mapped = []
        for value in values:
            if isinstance(value, str) and value.startswith("candidate_"):
                number = self.ref("rule_candidates", value.removeprefix("candidate_"), label)
                if number is not None:
                    mapped.append(f"candidate_{number}")
            elif isinstance(value, str) and value.startswith("rule_"):
                mapped.append(self.rule_ids.get(value, value))
        return list(dict.fromkeys(mapped))

    def _watermark(self, target, old):
        if not isinstance(old, int):
            return 0
        return max((new for prior, new in self.maps[target].items() if prior <= old), default=0)

    def _payload(self, table, row):
        field = "payload_json" if table == "jobs" else "trigger_payload"
        raw = row.get(field)
        if raw is None:
            return
        decoded = _parse(raw, {})
        allowed = JOB_PAYLOAD_FIELDS if table == "jobs" else JOB_PAYLOAD_FIELDS | {
            "endpoint", "processed_candidate_ids", "processed_legacy_rule_ids",
        }
        payload = {key: value for key, value in decoded.items() if key in allowed}
        label = f"{table}.{field}"
        for key, parent in (("comment_id", "comments"), ("event_id", "memory_input_events"),
                            ("since_generation", "skill_generations")):
            if key in payload:
                mapped = self.ref(parent, payload[key], label)
                if mapped is None:
                    del payload[key]
                else:
                    payload[key] = mapped
        for key in ("max_candidate_id_at_distill", "last_max_candidate_id"):
            if key in payload:
                payload[key] = self._watermark("rule_candidates", payload[key])
        if table == "skill_generations" and ("processed_candidate_ids" in decoded or
                                             decoded.get("source_kind") == "rule_candidates"):
            mapping = self.maps["rule_candidates"]
            payload["processed_candidate_ids"] = sorted({
                mapping[number] for number in _covered_candidates(mapping, decoded)
            })
        for key in ("max_rule_id_at_distill", "last_max_rule_id"):
            if key in payload and self.rule_ids:
                cutoff = _integer(payload[key]) or 0
                mapped_rules = [
                    _integer(new.removeprefix("rule_")) or 0 for old, new in self.rule_ids.items()
                    if old.startswith("rule_") and 0 < (_integer(old.removeprefix("rule_")) or 0) <= cutoff
                ]
                payload[key] = max(mapped_rules, default=0)
        if table == "skill_generations" and self.rule_ids:
            legacy = _covered_legacy_rule_ids(self.rule_ids, decoded)
            if legacy or "processed_legacy_rule_ids" in decoded:
                payload["processed_legacy_rule_ids"] = sorted({self.rule_ids[key] for key in legacy})
        if isinstance(payload.get("source_item_ids"), list):
            payload["source_item_ids"] = self._rule_refs(payload["source_item_ids"], label)
        row[field] = _json(payload)

    def _rewrite_context(self, table, row):
        if table == "replies" and row.get("debug_meta"):
            meta = {key: value for key, value in _parse(row["debug_meta"], {}).items() if key in REPLY_METADATA_FIELDS}
            if "context_pack_id" in meta:
                meta["context_pack_id"] = self.ref("context_packs", meta["context_pack_id"], "replies.debug_meta")
            refs = meta.get("context_refs")
            if isinstance(refs, dict):
                for field, parent in JSON_LIST_REFS["context_packs"].items():
                    if isinstance(refs.get(field), list):
                        refs[field] = self.refs(parent, refs[field], "replies.debug_meta")
                if "identity_snapshot_id" in refs:
                    refs["identity_snapshot_id"] = self.ref("profile_snapshots", refs["identity_snapshot_id"],
                                                           "replies.debug_meta")
            row["debug_meta"] = _json(meta)
        if table == "context_packs":
            field = "exposure_refs_json"
            if field in row:
                refs = _parse(row[field], [])
                row[field] = _json([
                    {**item, "id": mapped}
                    for item in refs if isinstance(item, dict)
                    if (mapped := self.ref("page_cache", item.get("id"), f"{table}.{field}")) is not None
                ])
            field = "selection_reasons"
            reasons = _parse(row.get(field), {})
            memory_map = reasons.get("memory_map")
            if isinstance(memory_map, dict):
                for key, parent in (("active_question_ids", "active_question_signals"),
                                    ("theme_ids", "theme_signals"), ("project_ids", "project_signals")):
                    if isinstance(memory_map.get(key), list):
                        memory_map[key] = self.refs(parent, memory_map[key], f"{table}.{field}")
                row[field] = _json(reasons)

    def _rewrite(self, table, source):
        primary = self.pk[table]
        row = source.copy()
        row[primary] = self.maps[table][source[primary]]
        for field in PRIVATE_COLUMNS:
            if field in row:
                row[field] = None
        for column, parent in COLUMN_REFS.get(table, {}).items():
            if column in row and column != primary:
                row[column] = self.ref(parent, row[column], f"{table}.{column}")
        for column, parent in JSON_LIST_REFS.get(table, {}).items():
            if column in row and row[column] is not None:
                row[column] = _json(self.refs(parent, _parse(row[column], []), f"{table}.{column}"))
        if table == "memory_input_events":
            source_table = "comments" if row["source_type"] == "comment" else "replies"
            row["source_id"] = self.ref(source_table, row["source_id"])
        if table in ("memory_input_events", "memory_intake_ledger"):
            job_ids = _parse(source.get("growth_job_ids"), [])
            if any(_integer(job_id) in self.paused_source_ids for job_id in job_ids):
                if row.get("growth_status") in ("queued", "enqueued", "running", "pending"):
                    row["growth_status"] = "restore_paused"
            if "error_summary" in row:
                row["error_summary"] = None
        if table == "memory_intake_ledger":
            if row.get("notion_status") not in ("notion_synced", "notion_skipped"):
                row["notion_status"] = "restore_paused"
            if "notion_error" in row:
                row["notion_error"] = None
        if table in ("jobs", "skill_generations"):
            self._payload(table, row)
        if table == "jobs":
            if source[primary] in self.paused_source_ids:
                row["status"] = "restore_paused"
                self.paused_jobs += 1
            for field in ("error", "lease_expires_at", "heartbeat_at"):
                if field in row:
                    row[field] = None
        if table in ("working_skills", "profile_snapshots"):
            for field in ("evidence_rule_ids", "uncategorized_rule_ids"):
                if field in row and row[field] is not None:
                    row[field] = _json(self._rule_refs(_parse(row[field], []), f"{table}.{field}"))
        if table == "thinking_summaries" and row.get("synthesis_md"):
            def citation(match):
                mapped = self.ref("comments", match.group(1), "thinking_summaries.synthesis_md")
                return f"[c#{mapped}]" if mapped else "[历史证据已不可用]"
            row["synthesis_md"] = COMMENT_CITATION.sub(citation, row["synthesis_md"])
        self._rewrite_context(table, row)
        return row

    def _paused_source_ids(self):
        paused = set()
        for row in self.writes["jobs"]:
            status = row["status"]
            payload = _parse(row.get("payload_json"), {})
            missing_comment = row["kind"] == "memory_growth_for_comment" and not self.ref("comments", payload.get("comment_id"))
            missing_event = payload.get("event_id") and not self.ref("memory_input_events", payload["event_id"])
            started = row.get("started_at") or row.get("attempts", 0)
            if status not in ("done", "failed") and (
                status != "queued" or started or row["kind"] not in LOCAL_JOBS or missing_comment or missing_event
            ):
                paused.add(row["id"])
        return paused

    def run(self):
        self.load()
        self.allocate()
        self.paused_source_ids = self._paused_source_ids()
        existing_progress = self._distillation_progress()
        baseline = _foreign_errors(self.target)
        with self.target:
            self.target.execute("BEGIN IMMEDIATE")
            self.target.execute("PRAGMA defer_foreign_keys = ON")
            if self.replacing:
                # Diagnostics may refer to removed local IDs. Clear those rows
                # along with the portable store while preserving device config.
                for table in reversed((*PORTABLE_TABLES, *EXCLUDED_TABLES)):
                    if table in _ordinary_tables(self.target):
                        self.target.execute(f"DELETE FROM {_quoted(table)}")
            counts = {}
            for table in PORTABLE_TABLES:
                for source in self.writes[table]:
                    row = self._rewrite(table, source)
                    primary = self.pk[table]
                    old = self.targets[table].get(row[primary])
                    if old:
                        self.matched[table] += 1
                        row = _merge_fields(table, old, row)
                        if all(old.get(key) == value for key, value in row.items()):
                            continue
                    else:
                        self.inserted[table] += 1
                    _upsert(self.target, table, row, primary, bool(old))
                    self.targets[table][row[primary]] = row
                counts[table] = len(self.maps[table])
            if not self.snapshot:
                self._normalize_active()
                self._save_distillation_progress(existing_progress)
            errors = _foreign_errors(self.target) - baseline
            if errors:
                raise BackupDatabaseError("New database references could not be resolved")
        return {
            "counts": counts,
            "inserted": dict(self.inserted),
            "matched": dict(self.matched),
            "omitted": dict(self.omitted),
            "missing_references": dict(self.references),
            "paused_jobs": self.paused_jobs,
            "comment_ids": self.maps["comments"],
            "reply_ids": self.maps["replies"],
        }

    def _distillation_progress(self):
        local = _latest_skill_generation(self.targets["skill_generations"].values())
        incoming = _latest_skill_generation(self.writes["skill_generations"])
        local_payload = _parse(local.get("trigger_payload"), {})
        incoming_payload = _parse(incoming.get("trigger_payload"), {})
        candidate_ids = _covered_candidates(self.targets["rule_candidates"], local_payload)
        mapping = self.maps["rule_candidates"]
        candidate_ids.update(mapping[number] for number in _covered_candidates(mapping, incoming_payload))
        rule_ids = _covered_legacy_rule_ids(self.local_rule_ids, local_payload)
        rule_ids.update(self.rule_ids[key] for key in _covered_legacy_rule_ids(self.rule_ids, incoming_payload))
        return candidate_ids, rule_ids

    def _save_distillation_progress(self, processed):
        candidate_ids, rule_ids = processed
        if not (candidate_ids or rule_ids):
            return
        latest = _latest_skill_generation(self.targets["skill_generations"].values())
        if latest:
            payload = _parse(latest.get("trigger_payload"), {})
            if candidate_ids:
                payload["processed_candidate_ids"] = sorted(candidate_ids)
            if rule_ids:
                payload["processed_legacy_rule_ids"] = sorted(rule_ids)
            self.target.execute("UPDATE skill_generations SET trigger_payload=? WHERE id=?",
                                (_json(payload), latest["id"]))

    def _normalize_active(self):
        for table, archived, key in (
            ("thinking_summaries", "archived", "id"),
            ("working_skills", "superseded", "generation_id"),
            ("profile_snapshots", "superseded", "generation_id"),
        ):
            newest = self.target.execute(
                f"SELECT {_quoted(key)} FROM {_quoted(table)} WHERE status='active' ORDER BY created_at DESC, id DESC LIMIT 1"
            ).fetchone()
            if newest:
                self.target.execute(f"UPDATE {_quoted(table)} SET status=? WHERE status='active' AND {_quoted(key)}!=?",
                                    (archived, newest[0]))


def _progress(row, field):
    return STATUS_PROGRESS.get(row.get(field), 0)


def _merge_fields(table, local, incoming):
    """Keep local decisions unless the incoming copy has newer or completed state."""
    merged = local.copy()
    if table in ("comments", "page_cache", "page_exposure_events"):
        if (incoming.get("updated_at") or "") > (local.get("updated_at") or ""):
            merged.update({key: value for key, value in incoming.items() if key not in PRIVATE_COLUMNS})
        for key in ("client_capture_id", "notion_page_id"):
            if not merged.get(key) and incoming.get(key):
                merged[key] = incoming[key]
    if table == "replies" and not local.get("debug_meta") and incoming.get("debug_meta"):
        merged["debug_meta"] = incoming["debug_meta"]
    if table == "jobs" and _progress(incoming, "status") > _progress(local, "status"):
        merged.update(incoming)
    if table in ("memory_input_events", "memory_intake_ledger"):
        if _progress(incoming, "growth_status") > _progress(local, "growth_status"):
            for column in ("growth_status", "growth_enqueued_at", "growth_processed_at", "growth_decision", "error_summary"):
                if column in incoming:
                    merged[column] = incoming[column]
        ids = _parse(local.get("growth_job_ids"), []) + _parse(incoming.get("growth_job_ids"), [])
        merged["growth_job_ids"] = _json(list(dict.fromkeys(ids)))
        if incoming.get("notion_status") == "notion_synced" and local.get("notion_status") != "notion_synced":
            for column in ("notion_status", "notion_synced_at", "notion_error"):
                merged[column] = incoming[column]
    return merged


def _transfer(source, destination, **options):
    if source is destination or destination.in_transaction:
        raise BackupDatabaseError("The destination must be an independent, idle SQLite connection")
    source.execute("PRAGMA trusted_schema=OFF")
    source.execute("PRAGMA query_only=ON")
    owns_transaction = not source.in_transaction
    if owns_transaction:
        source.execute("BEGIN")
    try:
        return Transfer(source, destination, **options).run()
    except (TypeError, OverflowError, sqlite3.IntegrityError) as exc:
        raise BackupDatabaseError("Invalid values or duplicate identities in the backup database") from exc
    finally:
        if owns_transaction:
            source.rollback()


def snapshot_for_backup(source, destination):
    """Copy only portable fields into an empty trusted schema, retaining source IDs."""
    return _transfer(source, destination, snapshot=True)


def merge_backup_database(source, destination, *, replace=False, rule_ids=None, local_rule_ids=()):
    """Merge portable rows into a staged SQLite copy, returning browser link maps."""
    return _transfer(source, destination, replacing=replace, rule_ids=rule_ids, local_rule_ids=local_rule_ids)
