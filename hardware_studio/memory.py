"""Local durable conversation archive and branch-aware, bounded retrieval.

SQLite stores history on disk; Python caches only revision metadata. This does
not claim to enlarge the LLM context or move its GPU weights into system RAM.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading

MAX_CACHE_RECORDS = 256
MAX_CACHE_BYTES = 2 * 1024 * 1024
MAX_ANCESTOR_RECORDS = 20_000


class ProjectMemory:
    def __init__(self, path, *, max_cache_records=MAX_CACHE_RECORDS,
                 max_cache_bytes=MAX_CACHE_BYTES, max_ancestor_records=MAX_ANCESTOR_RECORDS):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 1
               for value in (max_cache_records, max_cache_bytes, max_ancestor_records)):
            raise ValueError("History cache and traversal limits must be positive integers")
        self.cache_record_limit = min(max_cache_records, MAX_CACHE_RECORDS)
        self.cache_byte_limit = min(max_cache_bytes, MAX_CACHE_BYTES)
        self.ancestor_record_limit = min(max_ancestor_records, MAX_ANCESTOR_RECORDS)
        # Cache immutable serialized payloads, never all database records or
        # caller-owned mutable dictionaries. Accounting is an explicit estimate.
        self._records = OrderedDict()
        self._cache_bytes = 0
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
                INSERT OR IGNORE INTO settings VALUES ('session', 1);
                CREATE TABLE IF NOT EXISTS messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, session INTEGER NOT NULL,
                    id TEXT NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL,
                    UNIQUE(session,id));
                CREATE INDEX IF NOT EXISTS message_session_seq ON messages(session,seq);
                CREATE TABLE IF NOT EXISTS revisions (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            """)

    @contextmanager
    def connection(self):
        with self.lock:
            db = sqlite3.connect(str(self.path), timeout=15)
            db.execute("PRAGMA busy_timeout=15000")
            db.execute("PRAGMA cache_size=-2048")
            try:
                yield db
                db.commit()
            finally:
                db.close()

    def archive(self, messages):
        if not messages:
            return
        with self.connection() as db:
            session = db.execute("SELECT value FROM settings WHERE key='session'").fetchone()[0]
            for message in messages:
                identifier = message.get("id")
                if not identifier:
                    continue
                payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
                checksum = hashlib.sha256(payload.encode()).hexdigest()
                db.execute("""INSERT INTO messages(session,id,payload,digest) VALUES(?,?,?,?)
                    ON CONFLICT(session,id) DO UPDATE SET payload=excluded.payload,digest=excluded.digest
                    WHERE messages.digest != excluded.digest""", (session, identifier, payload, checksum))

    def new_session(self):
        with self.connection() as db:
            db.execute("UPDATE settings SET value=value+1 WHERE key='session'")

    def page(self, before=None, limit=200):
        limit = max(1, min(int(limit), 200))
        with self.connection() as db:
            session = db.execute("SELECT value FROM settings WHERE key='session'").fetchone()[0]
            bound = 9223372036854775807
            if before is not None:
                row = db.execute("SELECT seq FROM messages WHERE session=? AND id=?", (session, before)).fetchone()
                if row is None:
                    raise ValueError("이전 대화 위치를 찾을 수 없습니다. 대화를 새로고침하세요.")
                bound = row[0]
            rows = db.execute("SELECT payload FROM messages WHERE session=? AND seq<? ORDER BY seq DESC LIMIT ?",
                              (session, bound, limit + 1)).fetchall()
            more = len(rows) > limit
            messages = [json.loads(row[0]) for row in reversed(rows[:limit])]
            return {"messages": messages, "has_more": more,
                    "before_cursor": messages[0]["id"] if messages else None}

    def sync_revisions(self, records):
        with self.connection() as db:
            for record in records:
                if record["id"] in self._records:
                    continue
                db.execute("INSERT OR IGNORE INTO revisions VALUES (?,?)",
                           (record["id"], json.dumps(record, ensure_ascii=False, separators=(",", ":"))))

    @staticmethod
    def _record_bytes(identifier, payload):
        return len(identifier.encode("utf-8")) + len(payload.encode("utf-8"))

    def _get_record(self, db, identifier):
        if identifier in self._records:
            self._records.move_to_end(identifier)
            return json.loads(self._records[identifier])
        row = db.execute("SELECT payload FROM revisions WHERE id=?", (identifier,)).fetchone()
        if row is None:
            return None
        payload = row[0]
        size = self._record_bytes(identifier, payload)
        if size <= self.cache_byte_limit:
            self._records[identifier] = payload
            self._cache_bytes += size
            while len(self._records) > self.cache_record_limit or self._cache_bytes > self.cache_byte_limit:
                old_id, old_payload = self._records.popitem(last=False)
                self._cache_bytes -= self._record_bytes(old_id, old_payload)
        # Oversized individual records are read transiently and never cached.
        return json.loads(payload)

    def retrieve(self, current_id, query, *, max_chars=1600, max_items=4):
        max_chars = max(0, min(int(max_chars), 1600))
        max_items = max(0, min(int(max_items), 4))
        terms = {word.casefold() for word in re.findall(r"[\w]+", query) if len(word) > 2}
        recent, best, seen = [], [], set()
        ancestor_requests = 0
        stopped = None
        recent_limit = min(2, max_items)
        best_limit = max_items - recent_limit
        with self.connection() as db:
            while current_id:
                if current_id in seen:
                    stopped = "cycle"
                    break
                if len(seen) >= self.ancestor_record_limit:
                    stopped = "record_limit"
                    break
                seen.add(current_id)
                record = self._get_record(db, current_id)
                if record is None:
                    stopped = "missing_parent"
                    break
                prompt = record.get("user_prompt", "")
                if prompt:
                    ancestor_requests += 1
                    item = {"revision_id": record["id"], "version_number": record.get("version_number"),
                            "request": prompt, "position": len(seen)}
                    if len(recent) < recent_limit:
                        recent.append(item)
                    elif best_limit:
                        score = sum(term in prompt.casefold() for term in terms)
                        if score:
                            best.append((score, len(seen), item))
                            best.sort(key=lambda entry: (-entry[0], entry[1]))
                            del best[best_limit:]
                current_id = record.get("parent_id")
        selected = recent + [entry[2] for entry in best]
        selected.sort(key=lambda item: item["position"], reverse=True)
        snippets, used = [], 0
        # Give every selected ancestor space: an old match cannot consume the
        # entire budget before the newest requests are represented.
        per_item = min(600, max_chars // len(selected)) if selected else 0
        for row in selected:
            if not per_item:
                break
            source = row["request"]
            start = 0
            if row not in recent:
                positions = [source.casefold().find(term) for term in terms if term in source.casefold()]
                if positions:
                    start = max(0, min(positions) - min(80, per_item // 4))
            text = source[start:start + per_item]
            snippets.append({"revision_id": row["revision_id"], "version_number": row["version_number"], "request": text})
            used += len(text)
        return {"items": snippets, "ancestor_requests": ancestor_requests, "retrieved_records": len(snippets),
                "characters": used, "scope": "active_revision_ancestors_only",
                "ancestor_records_scanned": len(seen), "lineage_truncated": stopped is not None,
                "lineage_stop_reason": stopped, "ancestor_record_limit": self.ancestor_record_limit}

    def stats(self):
        with self.connection() as db:
            current_session = db.execute("SELECT value FROM settings WHERE key='session'").fetchone()[0]
            current = db.execute("SELECT count(*) FROM messages WHERE session=?", (current_session,)).fetchone()[0]
            total = db.execute("SELECT count(*) FROM messages").fetchone()[0]
            cache_bytes, cache_records = self._cache_bytes, len(self._records)
        return {"history_records": current, "archived_history_records": total,
                "memory_cache_bytes": cache_bytes, "memory_cache_records": cache_records,
                "memory_cache_limit_records": self.cache_record_limit, "memory_cache_limit_bytes": self.cache_byte_limit,
                "memory_cache_estimate": "UTF-8 serialized revision payloads and IDs; excludes Python object overhead",
                "memory_disk_bytes": self.path.stat().st_size, "storage": "local_disk_and_ram"}
