"""Single bounded observation writer. Recording is independent of Qt and exports."""
from __future__ import annotations

import copy
import json
import os
import queue
import shutil
import sqlite3
import threading
import time
from collections import deque

from .runtime import LOG
from .storage import get_meta, set_meta, store_record
from .timeutil import MINUTE, utc_ms

FLOOR = 256 * 1024**2


class Writer(threading.Thread):
    def __init__(self, db, engine, cfg):
        super().__init__(daemon=True, name="vera-db")
        self.db, self.engine, self.cfg = db, engine, cfg
        self.q = queue.Queue(maxsize=64)
        self.finish = threading.Event()
        self.started_ms = utc_ms()
        self.last_commit = 0
        self.loss = self.errors = self.analysis_errors = 0
        self.write_ms = 0.0
        self.problem = ""
        self.active = {}
        self.low = False
        self.failed = False
        self.last_analysis = None
        self.reported_loss = 0

    def submit(self, rows, telemetry):
        try:
            self.q.put_nowait((rows, telemetry))
            return True
        except queue.Full:
            self.loss += len(rows)
            self.problem = "Observation queue full"
            return False

    def heartbeat(self, now, state, telemetry):
        return {**telemetry, "pid":os.getpid(), "time_ms":now, "started_ms":self.started_ms,
                "status":state, "write_ms":round(self.write_ms,2), "queue":self.q.qsize(),
                "lost":self.loss, "errors":self.errors, "last_error":self.problem,
                "analysis_errors":self.analysis_errors, "analysis_ms":self.last_analysis,
                "last_commit_ms":self.last_commit}

    def flush(self, rows, updates, telemetry):
        started = time.perf_counter()
        now = utc_ms()
        loss = self.loss
        with self.db.transaction() as conn:
            self.db.write(conn, rows)
            for incident in updates:
                store_record(conn, "incident", incident["start_ms"], incident, incident["id"])
            for sample in rows:
                if sample["kind"] in ("event","gap"):
                    store_record(conn, "event", sample["requested_ms"],
                                 {**sample["details"], "path":sample["path"],
                                  "outcome":sample["outcome"], "target":sample["target"]})
            if loss > self.reported_loss:
                store_record(conn, "event", now, {"category":"observations_lost",
                                                  "count":loss-self.reported_loss})
            set_meta(conn, "heartbeat", self.heartbeat(now, "recording", telemetry))
        self.reported_loss = loss
        self.last_commit = now
        self.write_ms = (time.perf_counter()-started) * 1000

    def analyze(self, rows):
        if self.engine is None:
            return []
        try:
            merge_ms = self.cfg["merge_seconds"] * 1000
            if getattr(self.engine,"merge_ms",merge_ms) != merge_ms:
                self.engine.merge_ms = self.engine.book.merge_ms = merge_ms
            updates = self.engine.feed(rows, utc_ms())
            self.last_analysis = utc_ms()
            return copy.deepcopy(updates)
        except Exception as exc:
            self.analysis_errors += 1
            self.problem = "Analysis unavailable (" + type(exc).__name__ + ")"
            LOG.exception("Incident analysis error. Raw data retained.")
            return []

    def run(self):
        try:
            self.work()
        except BaseException:
            self.failed = True
            LOG.exception("Database writer failed")

    def work(self):
        next_compact = next_maintain = next_space = 0
        telemetry = {}
        while not self.finish.is_set() or not self.q.empty():
            try:
                rows, telemetry = self.q.get(timeout=0.25)
            except queue.Empty:
                continue
            for _ in range(7):
                try:
                    extra, telemetry = self.q.get_nowait()
                    rows.extend(extra)
                except queue.Empty:
                    break
            rows.sort(key=lambda r:r["requested_ms"])
            updates = self.analyze(rows)
            for attempt in range(4):
                try:
                    now = time.perf_counter()
                    if now >= next_space:
                        self.low = shutil.disk_usage(self.db.path.parent).free < FLOOR
                        next_space = now + (3 if self.low else 10)
                    if self.low:
                        self.loss += len(rows)
                        self.problem = "Recording suspended to protect free space. Free at least 256 MiB."
                        self.db.set("heartbeat", self.heartbeat(utc_ms(), "low_storage", telemetry))
                        break
                    self.flush(rows, updates, telemetry)
                    break
                except (OSError, sqlite3.Error) as exc:
                    self.errors += 1
                    self.problem = f"Database write error ({type(exc).__name__})"
                    LOG.warning("Database write failed, attempt %d", attempt+1, exc_info=True)
                    if attempt == 3:
                        # Trigger supervisor recovery instead of a false healthy heartbeat.
                        self.loss += len(rows)
                        raise
                    time.sleep(0.15 * (attempt+1))
            if not self.low:
                try:
                    if now >= next_compact:
                        count = self.db.compact(utc_ms() - 2 * MINUTE, limit=4)
                        next_compact = now + (2 if count == 4 else 30)
                    if now >= next_maintain:
                        self.db.maintain(utc_ms(), self.cfg)
                        next_maintain = now + 1800
                except Exception as exc:
                    self.errors += 1
                    self.problem = "Storage maintenance error ("+type(exc).__name__+")"
                    LOG.exception("Retrying retention and compaction later")
                    next_maintain = next_compact = now+60
        self.db.set("heartbeat", self.heartbeat(utc_ms(), "stopped", telemetry))
