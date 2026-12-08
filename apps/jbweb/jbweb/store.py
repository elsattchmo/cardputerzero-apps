"""SQLite store: one connection, one lock, WAL."""
import hashlib
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hist(series TEXT NOT NULL, ts REAL NOT NULL, value REAL NOT NULL);
CREATE INDEX IF NOT EXISTS hist_s_ts ON hist(series, ts);
CREATE INDEX IF NOT EXISTS hist_ts ON hist(ts);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  started REAL NOT NULL, ended REAL);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT, who TEXT,
  src TEXT, text TEXT, job_id INTEGER);
CREATE INDEX IF NOT EXISTS log_job ON log(job_id);
CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS schedules(id INTEGER PRIMARY KEY, kind TEXT NOT NULL,
  spec TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
"""


class Store:
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        old = os.umask(0o077)  # db, -wal and -shm are created private
        try:
            self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA cache_size=-512")  # KiB: about 0.5 MB, not the 2 MB default
            self._db.executescript(SCHEMA)
        finally:
            os.umask(old)
        # a job still open at start means the previous run crashed
        self._db.execute("UPDATE jobs SET ended=? WHERE ended IS NULL", (time.time(),))

    def _q(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args)

    # settings
    def get(self, key, default=None):
        r = self._q("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r[0][0]) if r else default

    def set(self, key, value):
        self._x("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))

    # history
    def hist_add(self, series, ts, value):
        self._x("INSERT INTO hist VALUES(?,?,?)", (series, ts, value))

    def hist_add_many(self, rows):
        """(series, ts, value) rows in one transaction."""
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.executemany("INSERT INTO hist VALUES(?,?,?)", rows)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def hist_get(self, series, since, max_points=300):
        if max_points < 1:
            raise ValueError("max_points must be >= 1")
        n, t0, t1 = self._q("SELECT COUNT(*), MIN(ts), MAX(ts) FROM hist WHERE series=? AND ts>=?",
                            (series, since))[0]
        if n <= max_points:
            return [(r[0], r[1]) for r in self._q(
                "SELECT ts, value FROM hist WHERE series=? AND ts>=? ORDER BY ts", (series, since))]
        w = (t1 - t0) / max_points or 1.0
        return [(r[0], r[1]) for r in self._q(
            "SELECT AVG(ts), AVG(value) FROM hist WHERE series=? AND ts>=? "
            "GROUP BY MIN(CAST((ts-?)/? AS INTEGER), ?) ORDER BY 1",
            (series, since, t0, w, max_points - 1))]

    def hist_prune(self, retention, max_bytes=20_000_000, now=None):
        now = time.time() if now is None else now
        with self._lock:
            for series, secs in retention.items():
                self._db.execute("DELETE FROM hist WHERE series=? AND ts<?", (series, now - secs))
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if os.path.getsize(self.path) <= max_bytes:
                return
            target = max_bytes * 0.9  # leave headroom so VACUUM is rare
            # hist and log are trimmed together (oldest 10% of each per pass), so a huge log can't wipe history
            for tables in ((("hist", "ts", "hist"), ("log", "id", "log")),
                           (("jobs WHERE ended IS NOT NULL", "id", "jobs"),)):
                while self._used() > target:
                    trimmed = False
                    for table, order, name in tables:
                        n = self._db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                        if n:
                            self._db.execute(
                                "DELETE FROM %s WHERE rowid IN (SELECT rowid FROM %s ORDER BY %s LIMIT ?)"
                                % (name, table, order), (max(1, n // 10),))
                            trimmed = True
                    if not trimmed:
                        break
            self._db.execute("VACUUM")
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def _used(self):
        pc = self._db.execute("PRAGMA page_count").fetchone()[0]
        fl = self._db.execute("PRAGMA freelist_count").fetchone()[0]
        return (pc - fl) * self._db.execute("PRAGMA page_size").fetchone()[0]

    # jobs and log
    def job_start(self, name):
        return self._x("INSERT INTO jobs(name, started) VALUES(?,?)", (name, time.time())).lastrowid

    def job_end(self, job_id):
        self._x("UPDATE jobs SET ended=? WHERE id=?", (time.time(), job_id))

    def job_current(self):
        r = self._q("SELECT * FROM jobs WHERE ended IS NULL ORDER BY id DESC LIMIT 1")
        return dict(r[0]) if r else None

    def log(self, kind, who, src, text, job_id=None):
        with self._lock:
            if job_id is None:  # attach to the running job, if any
                cur = self.job_current()
                job_id = cur["id"] if cur else None
            return self._db.execute(
                "INSERT INTO log(ts,kind,who,src,text,job_id) VALUES(?,?,?,?,?,?)",
                (time.time(), kind, who, src, text, job_id)).lastrowid

    def log_get(self, job_id=None, limit=200, kind=None):
        where, args = [], []
        for col, v in (("job_id", job_id), ("kind", kind)):
            if v is not None:
                where.append(col + "=?")
                args.append(v)
        r = self._q("SELECT * FROM log %sORDER BY id DESC LIMIT ?" % ("WHERE " + " AND ".join(where) + " " if where else ""),
                    (*args, limit))
        return [dict(x) for x in r]

    def jobs(self, limit=50):
        return [dict(x) for x in self._q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    def job(self, job_id):
        r = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return dict(r[0]) if r else None

    def sessions(self):
        return Sessions(self)

    def schedules(self):
        return Schedules(self)


class Sessions:
    def __init__(self, store):
        self.s = store

    @staticmethod
    def _h(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def put(self, token, csrf, expires):
        self.s._x("INSERT OR REPLACE INTO sessions VALUES(?,?,?)", (self._h(token), csrf, expires))

    def get(self, token, now=None):
        r = self.s._q("SELECT csrf, expires FROM sessions WHERE hash=?", (self._h(token),))
        if not r or r[0]["expires"] <= (time.time() if now is None else now):
            return None
        return dict(r[0])

    def delete(self, token):
        self.s._x("DELETE FROM sessions WHERE hash=?", (self._h(token),))

    def clear(self):
        self.s._x("DELETE FROM sessions")

    def expire(self, now=None):
        return self.s._x("DELETE FROM sessions WHERE expires<=?",
                         (time.time() if now is None else now,)).rowcount


class Schedules:
    def __init__(self, store):
        self.s = store

    def list(self):
        return [{"id": r["id"], "kind": r["kind"], "spec": json.loads(r["spec"]),
                 "enabled": bool(r["enabled"])}
                for r in self.s._q("SELECT * FROM schedules ORDER BY id")]

    def add(self, kind, spec, enabled=True):
        return self.s._x("INSERT INTO schedules(kind,spec,enabled) VALUES(?,?,?)",
                         (kind, json.dumps(spec), int(enabled))).lastrowid

    def delete(self, sid):
        self.s._x("DELETE FROM schedules WHERE id=?", (sid,))

    def update(self, sid, kind=None, spec=None, enabled=None):
        """One UPDATE statement, so a failure leaves the row as it was. Returns rows changed."""
        cols = [("kind", kind), ("spec", None if spec is None else json.dumps(spec)),
                ("enabled", None if enabled is None else int(enabled))]
        cols = [(c, v) for c, v in cols if v is not None]
        if not cols:
            return 0
        return self.s._x("UPDATE schedules SET %s WHERE id=?" % ",".join(c + "=?" for c, _ in cols),
                         [v for _, v in cols] + [sid]).rowcount
