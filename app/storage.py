"""SQLite WAL recorder.

Commit batches to the append-only hot table. Compact completed minutes in
short transactions. The raw block and its rollup are replaced atomically.
A read transaction sees either hot rows or the block, never half of each.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import sqlite3
import uuid
import zlib
from collections import defaultdict
from dataclasses import fields
from pathlib import Path

from .model import Sample, UNKNOWN
from .settings import validate
from .timeutil import DAY, MINUTE, utc_ms

VERSION = 2
FAST_KINDS = frozenset(("event","gap","health","counters","wifi","route","switch","router"))
V2 = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS auxiliary(
    ms INTEGER PRIMARY KEY, payload BLOB NOT NULL,
    FOREIGN KEY(ms) REFERENCES minutes(ms) ON DELETE CASCADE);
CREATE TRIGGER IF NOT EXISTS expire_aux AFTER UPDATE OF raw ON minutes WHEN NEW.raw IS NULL
BEGIN DELETE FROM auxiliary WHERE ms=NEW.ms; END;
PRAGMA user_version=2;
COMMIT;
"""
COLS = tuple(f.name for f in fields(Sample))
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS hot(
    id INTEGER PRIMARY KEY, ms INTEGER NOT NULL, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS hot_time ON hot(ms);
CREATE TABLE IF NOT EXISTS minutes(
    ms INTEGER PRIMARY KEY, n INTEGER NOT NULL, first_ms INTEGER NOT NULL,
    last_ms INTEGER NOT NULL, raw BLOB, stats BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS daily(ms INTEGER PRIMARY KEY, stats BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS records(
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, ts_ms INTEGER NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS record_time ON records(kind,ts_ms);
CREATE TABLE IF NOT EXISTS pins(
    id TEXT PRIMARY KEY, from_ms INTEGER NOT NULL, to_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS pinned ON pins(to_ms);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS growth(day INTEGER PRIMARY KEY, bytes INTEGER NOT NULL);
PRAGMA user_version=1;
COMMIT;
"""
MAX_BLOB = 32 * 1024 * 1024
DIMS = ("path", "kind", "target")
ADDITIVE = ("n", "ok", "failed", "missing", "verified", "latency_sum", "latency_count",
            "observed_ms", "up_ms", "down_ms", "loss_n", "timeouts")


def encode(x) -> str:
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def pack(x) -> bytes:
    return zlib.compress(encode(x).encode(), level=4)


def unpack(x):
    d = zlib.decompressobj()
    data = d.decompress(x, MAX_BLOB)
    if not d.eof or d.unused_data or d.unconsumed_tail:
        raise ValueError("Invalid or oversized recording block")
    return json.loads(data)


def empty_rollup(key, minute):
    return {**dict(zip(DIMS, key)), **dict.fromkeys(ADDITIVE, 0), "minute_ms": minute,
            "latency_min": None, "latency_max": None, "latency_min_ms": None,
            "latency_max_ms": None}


def reduce_row(total, item):
    for name in ADDITIVE:
        total[name] += item[name]
    for name, fn in (("latency_min", min), ("latency_max", max)):
        if item[name] is not None and (total[name] is None or
                                       fn(item[name], total[name]) == item[name]):
            total[name] = item[name]
            total[name + "_ms"] = item.get(name + "_ms")
    return total


def merge_rollups(items, period_ms: int = 0, keys=DIMS):
    result = {}
    for item in items:
        key = tuple(item[k] for k in keys)
        if key not in result:
            result[key] = empty_rollup(tuple(item[k] if k in keys else "" for k in DIMS), period_ms)
        reduce_row(result[key], item)
    return list(result.values())


def summarize(rows, start, end):
    """Half-open intervals. Never project a sample beyond one requested cadence."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[tuple(row[k] for k in DIMS)].append(row)
    out = []
    for key, group in grouped.items():
        s = empty_rollup(key, start)
        s["outside"] = any(r["details"].get("site_state") in ("WRONG_NETWORK","VPN_INTERFERENCE")
                           or r["verification"] in ("WRONG_NETWORK","VPN_INTERFERENCE") for r in group)
        if key[1] in ("wifi","counters"):
            values = []
            for r in group:
                details = r["details"]
                value = details.get("quality") if key[1]=="wifi" else (
                    details["rx_mbps"]+details["tx_mbps"] if
                    isinstance(details.get("rx_mbps"), (int,float)) and
                    isinstance(details.get("tx_mbps"), (int,float)) else None)
                if value is not None and r["outcome"]=="SUCCESS":
                    values.append((value,r["requested_ms"]))
            if values:
                s["low"], s["high"] = min(values),max(values)
            if key[1]=="wifi":
                s["bssid"] = group[-1]["details"].get("bssid")
            if key[1]=="counters":
                s["errors"] = sum((r["details"].get("rx_errors_delta") or 0) +
                                  (r["details"].get("tx_errors_delta") or 0) for r in group)
        for i, row in enumerate(group):
            outcome = row["outcome"]
            t = row["requested_ms"]
            stop = group[i+1]["requested_ms"] if i + 1 < len(group) else end
            dt = max(0, min(t + row["interval_ms"], end, stop) - max(t, start))
            s["n"] += 1
            s["verified"] += int(row["verification"] == "VERIFIED")
            if outcome in UNKNOWN or (not row["baseline"] and outcome != "SUCCESS"):
                s["missing"] += 1
                continue
            if row["kind"] in ("gateway","device") and (
                    row["details"].get("site") is False or
                    row["details"].get("site_state") in ("WRONG_NETWORK","VPN_INTERFERENCE") or
                    row["verification"] not in ("VERIFIED","PARTIALLY_VERIFIED")):
                s["missing"] += 1
                continue
            if (row["kind"] in ("tcp", "tcp6", "internet", "service", "dns", "https") and
                    (row["verification"] != "VERIFIED" or row["details"].get("site") is False)):
                s["missing"] += 1
                continue
            good = outcome in ("SUCCESS", "LATE_RESPONSE")
            s["ok" if good else "failed"] += 1
            s["observed_ms"] += dt
            s["up_ms" if good else "down_ms"] += dt
            if row["kind"] in ("gateway", "device") and (good or outcome == "TIMEOUT"):
                s["loss_n"] += 1
                s["timeouts"] += int(outcome == "TIMEOUT")
            v = row["latency_ms"]
            if good and v is not None and math.isfinite(v):
                s["latency_count"] += 1
                s["latency_sum"] += v
                for name, better in (("latency_min", lambda a, b: a < b),
                                     ("latency_max", lambda a, b: a > b)):
                    if s[name] is None or better(v, s[name]):
                        s[name], s[name + "_ms"] = v, t
        out.append(s)
    return out


def compact_row(row):
    return [row[col] for col in COLS]


def expand(values):
    return dict(zip(COLS, values, strict=True))


def set_meta(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, encode(value)))


def get_meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def store_record(conn, kind, ts_ms, data, record_id=None):
    rid = record_id or uuid.uuid4().hex
    conn.execute("INSERT INTO records VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE "
                 "SET ts_ms=excluded.ts_ms,data=excluded.data WHERE kind=excluded.kind",
                 (rid, kind, ts_ms, encode(data)))
    if kind in ("staff", "incident"):
        # Pins survive a restart, and remain open across a long outage.
        stop = ts_ms if kind == "staff" else data.get("end_ms")
        stop = stop if stop is not None else 253402300799000
        conn.execute("INSERT OR REPLACE INTO pins VALUES (?,?,?)",
                     (rid, ts_ms - 5 * MINUTE, stop + 5 * MINUTE))
    return rid


class Database:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()

    def connect(self, readonly=False):
        uri = self.path.as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
        conn = sqlite3.connect(uri, timeout=4, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_autocheckpoint=512")
        return conn

    @contextlib.contextmanager
    def transaction(self, readonly=False):
        with contextlib.closing(self.connect(readonly)) as conn:
            with conn:
                conn.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
                yield conn

    def initialize(self):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with contextlib.closing(self.connect()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > VERSION:
                raise RuntimeError("Newer VERA recording schema detected. Upgrade the application.")
            if version == 0 and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                raise RuntimeError("Refusing to initialize an unrelated database.")
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("WAL mode requires a writable local disk.")
            if version == 0:
                conn.executescript(SCHEMA)
            if version<2:
                conn.executescript(V2)
            if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("SQLite quick check failed. Preserve the file and restore a backup.")
        return self

    def check(self):
        with self.transaction(True) as conn:
            return conn.execute("PRAGMA integrity_check(1)").fetchone()[0]

    def get(self, key, default=None):
        with self.transaction(True) as conn:
            return get_meta(conn, key, default)

    def set(self, key, value):
        with self.transaction() as conn:
            set_meta(conn, key, value)

    def settings(self, changes=None):
        with self.transaction(changes is None) as conn:
            cfg = validate({**get_meta(conn, "settings", {}), **(changes or {})})
            if changes is not None:
                set_meta(conn, "settings", cfg)
            return cfg

    def add_record(self, kind, ts_ms, data, *, record_id=None):
        with self.transaction() as conn:
            return store_record(conn, kind, int(ts_ms), data, record_id)

    def records(self, kind, start_ms=0, end_ms=None, limit=500):
        with self.transaction(True) as conn:
            rows = conn.execute("SELECT * FROM records WHERE kind=? AND ts_ms>=? AND ts_ms<? "
                                "ORDER BY ts_ms DESC, rowid DESC LIMIT ?",
                                (kind, start_ms, end_ms if end_ms is not None else 2**63-1, limit))
            return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    @staticmethod
    def write(conn, rows):
        conn.executemany("INSERT INTO hot(ms,payload) VALUES(?,?)",
                         ((r["requested_ms"], encode(compact_row(r)).encode()) for r in rows))

    @staticmethod
    def put_minute(conn, ms, rows):
        if not rows:
            return
        raw = pack([compact_row(r) for r in rows])
        stats = pack(summarize(rows, ms, ms + MINUTE))
        conn.execute("INSERT OR REPLACE INTO minutes VALUES (?,?,?,?,?,?)",
                     (ms, len(rows), rows[0]["requested_ms"], rows[-1]["requested_ms"], raw, stats))
        # Small redundant projection avoids decompressing millions of unrelated
        # TCP/DNS rows to find rare events and radio readings in a long report.
        projection=pack([compact_row(r) for r in rows if r["kind"] in FAST_KINDS])
        conn.execute("INSERT OR REPLACE INTO auxiliary VALUES (?,?)",(ms,projection))

    def compact(self, before_ms, limit=8):
        before = (before_ms // MINUTE) * MINUTE
        done = 0
        for _ in range(limit):
            with self.transaction() as conn:
                head = conn.execute("SELECT ms FROM hot WHERE ms<? ORDER BY ms LIMIT 1", (before,)).fetchone()
                if head is None:
                    break
                ms = head[0] // MINUTE * MINUTE
                old = conn.execute("SELECT raw FROM minutes WHERE ms=?", (ms,)).fetchone()
                values = unpack(old[0]) if old and old[0] else []
                values.extend(json.loads(r[0]) for r in conn.execute(
                    "SELECT payload FROM hot WHERE ms>=? AND ms<? ORDER BY ms,id", (ms, ms + MINUTE)))
                rows = [expand(x) for x in sorted(values, key=lambda x: x[0])]
                self.put_minute(conn, ms, rows)
                conn.execute("DELETE FROM hot WHERE ms>=? AND ms<?", (ms, ms + MINUTE))
                done += 1
        return done

    def _read(self, start_ms, end_ms, kind, path, reverse, aggregates):
        # Small read transactions release the WAL even during a 30-day export.
        first = start_ms // MINUTE * MINUTE
        # Skip to the first existing minute when querying an entire archive.
        with self.transaction(True) as conn:
            bounds = self._bounds(conn)
        if bounds[0] is None:
            return
        first = max(first, bounds[0] // MINUTE * MINUTE)
        last = min(end_ms, (bounds[1] // MINUTE + 1) * MINUTE)
        step = MINUTE * (360 if aggregates else 10)
        chunks = range(first, last, step)
        for lo in reversed(chunks) if reverse else chunks:
            hi = min(lo + step, last)
            with self.transaction(True) as conn:
                hot = defaultdict(list)
                for r in conn.execute("SELECT ms,payload FROM hot WHERE ms>=? AND ms<? ORDER BY ms,id",
                                      (lo, hi)):
                    hot[r[0] // MINUTE * MINUTE].append(json.loads(r[1]))
                cols = "ms,stats" if aggregates else "ms,raw"
                if (not aggregates and kind in FAST_KINDS and
                        conn.execute("PRAGMA user_version").fetchone()[0]>=2):
                    blocks = dict(conn.execute("SELECT m.ms,coalesce(a.payload,m.raw) FROM minutes m "
                        "LEFT JOIN auxiliary a ON a.ms=m.ms WHERE m.ms>=? AND m.ms<?",(lo,hi)))
                else:
                    blocks = dict(conn.execute(f"SELECT {cols} FROM minutes WHERE ms>=? AND ms<?", (lo, hi)))
                partial = {}
                if aggregates:
                    for ms in blocks:
                        if ms in hot or ms < start_ms or ms + MINUTE > end_ms:
                            raw = conn.execute("SELECT raw FROM minutes WHERE ms=?", (ms,)).fetchone()[0]
                            if raw:
                                partial[ms] = unpack(raw)
            for ms in sorted(blocks.keys() | hot.keys(), reverse=reverse):
                if aggregates and ms in blocks and ms not in partial:
                    if ms < start_ms or ms + MINUTE > end_ms:
                        continue  # No raw data for the partial minute. Never guess.
                    items = unpack(blocks[ms])
                else:
                    raw = partial.get(ms, []) if aggregates else (unpack(blocks[ms]) if blocks.get(ms) else [])
                    values = raw + hot.get(ms, [])
                    items = [expand(v) for v in sorted(values, key=lambda v: v[0])
                             if start_ms <= v[0] < end_ms and
                             (kind is None or v[6]==kind) and (path is None or v[5]==path)]
                    if aggregates:
                        items = summarize(items, max(start_ms, ms), min(end_ms, ms + MINUTE))
                for item in reversed(items) if reverse else items:
                    if (kind is None or kind == item["kind"]) and (path is None or path == item["path"]):
                        yield item

    def iter_samples(self, start_ms, end_ms, *, kind=None, path=None):
        yield from self._read(start_ms, end_ms, kind, path, False, False)

    def samples(self, start_ms, end_ms, *, kind=None, path=None, limit=10000):
        from itertools import islice
        rows = self._read(start_ms, end_ms, kind, path, True, False)
        return list(reversed(list(islice(rows, limit))))

    def rollups(self, start_ms, end_ms):
        yield from self._read(start_ms, end_ms, None, None, False, True)

    @staticmethod
    def _bounds(conn):
        a = conn.execute("SELECT min(ms) FROM hot").fetchone()[0]
        b = conn.execute("SELECT max(ms) FROM hot").fetchone()[0]
        c = conn.execute("SELECT first_ms FROM minutes ORDER BY ms LIMIT 1").fetchone()
        d = conn.execute("SELECT last_ms FROM minutes ORDER BY ms DESC LIMIT 1").fetchone()
        return (min((t for t in (a, c[0] if c else None) if t is not None), default=None),
                max((t for t in (b, d[0] if d else None) if t is not None), default=None))

    def bounds(self):
        with self.transaction(True) as conn:
            return self._bounds(conn)

    def size(self):
        return sum(p.stat().st_size for p in (self.path, Path(str(self.path) + "-wal")) if p.exists())

    def health(self):
        size = self.size()
        free = shutil.disk_usage(self.path.parent).free
        with self.transaction(True) as conn:
            first, last = self._bounds(conn)
            points = conn.execute("SELECT * FROM growth ORDER BY day DESC LIMIT 8").fetchall()
            latest = get_meta(conn, "heartbeat", {})
        daily = None
        if len(points) >= 2:
            daily = max(0, (points[0][1] - points[-1][1]) * DAY / (points[0][0] - points[-1][0]))
        return dict(size=size, free=free, daily_bytes=daily, days_left=free/daily if daily else None,
                    oldest_ms=first, latest_ms=last, heartbeat=latest)

    def maintain(self, now, cfg):
        today = now // DAY * DAY
        with self.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO growth VALUES (?,?)", (today, self.size()))
            conn.execute("DELETE FROM growth WHERE day<?", (today - DAY * 60,))
            # Keep the original evidence window even if the raw series expires.
            conn.execute("DELETE FROM pins WHERE to_ms<?", (now - cfg["evidence_days"]*DAY,))
            conn.execute("DELETE FROM records WHERE kind='incident' AND ts_ms<? AND id NOT IN "
                         "(SELECT id FROM pins) AND json_extract(data,'$.end_ms') IS NOT NULL",
                         (now - cfg["incident_days"]*DAY,))
            pin = "NOT EXISTS (SELECT 1 FROM pins WHERE from_ms<minutes.ms+60000 AND to_ms>=minutes.ms)"
            conn.execute("UPDATE minutes SET raw=NULL WHERE ms IN (SELECT ms FROM minutes WHERE "
                         "ms<? AND raw IS NOT NULL AND " + pin + " LIMIT 240)", (now - cfg["raw_days"]*DAY,))
            conn.execute("DELETE FROM minutes WHERE ms IN (SELECT ms FROM minutes WHERE ms<? "
                         "AND raw IS NULL AND ms/86400000*86400000 IN (SELECT ms FROM daily) "
                         "LIMIT 240)", (now - cfg["minute_days"]*DAY,))
            conn.execute("DELETE FROM daily WHERE ms<?", (now - cfg["summary_days"] * DAY,))
            row = conn.execute("SELECT ms/86400000*86400000 FROM minutes WHERE ms<? AND "
                               "ms/86400000*86400000 NOT IN (SELECT ms FROM daily) ORDER BY ms LIMIT 1",
                               (today if now >= today + 3 * MINUTE else today - DAY,)).fetchone()
        if row:
            day = row[0]
            items = merge_rollups(self.rollups(day, day + DAY), day)
            with self.transaction() as conn:
                conn.execute("INSERT OR REPLACE INTO daily VALUES (?,?)", (day, pack(items)))

    def backup(self, dest: Path):
        dest = Path(dest)
        dest.parent.mkdir(exist_ok=True, parents=True)
        with dest.open("xb"):
            pass
        with contextlib.closing(self.connect(True)) as src, contextlib.closing(sqlite3.connect(dest)) as dst:
            src.backup(dst, pages=256)
            if dst.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("Backup integrity check failed")
        return dest

    @staticmethod
    def restore(source: Path, dest: Path):
        # Always restore into a fresh location. Never replace a running recording.
        candidate = Database(source)
        with candidate.transaction(True) as src:
            if src.execute("PRAGMA user_version").fetchone()[0] not in (1,VERSION):
                raise ValueError("Choose a supported VERA backup.")
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"hot", "minutes", "daily", "records", "pins", "meta", "growth"} <= tables:
                raise ValueError("This file is missing VERA recording tables.")
        if candidate.check() != "ok":
            raise sqlite3.DatabaseError("Backup failed integrity check.")
        return candidate.backup(dest)
