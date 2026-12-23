"""Bound the volatile screenshot index independently of durable memory."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import sqlite3

LIMIT = 100
TTL = 8 * 3600
BYTES = 512 * 1024 * 1024      # stored text, keys and vectors together
MAX_ITEM = 64 * 1024           # one ingested item, text plus vector
SCHEMA = 1                     # PRAGMA user_version this code understands. Legacy stores read 0.
SIZE = "length(CAST(text AS BLOB))+length(CAST(key AS BLOB))+coalesce(length(vector),0)"


class NewerSchema(RuntimeError):
    """The store was written by a newer version. Read it, but never evict from it."""


def fits(text, vector=None):
    return len(text.encode()) + len(vector or b"") <= MAX_ITEM


def accepting(directory):
    """False once the pause marker exists, so a collector drops a write that finished after pause."""
    return not (Path(directory) / "disabled").exists()


@contextmanager
def worker(directory):
    with (directory / "ocr.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def enforce(db, limit=LIMIT, ttl=TTL, budget=BYTES, kinds=("screenshot",)):
    """Drop expired rows, then the oldest until both the count and byte budgets hold. Return rows removed.

    Only `kinds` are touched (None means every row), so saved items never fall to runtime eviction.
    """
    if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
        raise NewerSchema("memory store was written by a newer version")
    where, marks = ("kind IN (%s)" % ",".join("?" * len(kinds)), tuple(kinds)) if kinds else ("1", ())
    removed = db.execute(f"DELETE FROM memory WHERE {where} AND stamp <= unixepoch()-?", marks + (ttl,)).rowcount
    count = total = 0
    stale = []
    for rowid, size in db.execute(f"SELECT rowid,{SIZE} FROM memory WHERE {where} ORDER BY stamp DESC,rowid DESC", marks):
        count, total = count + 1, total + size
        if count > limit or total > budget or stale:   # once over, everything older goes too
            stale.append((rowid,))
    db.executemany("DELETE FROM memory WHERE rowid=?", stale)
    return removed + len(stale)


def expire(db):
    """The runtime store holds only volatile rows, so every row is subject to the limits, as before."""
    enforce(db, kinds=None)


def recent(path, vectors=False):
    if not path.exists():
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            columns = "kind,key,text,stamp" + (",vector" if vectors else "")
            return db.execute(f"SELECT {columns} FROM memory WHERE stamp > unixepoch()-? "
                              "ORDER BY stamp DESC,rowid DESC LIMIT ?", (TTL, LIMIT)).fetchall()
        finally:
            db.close()
    except sqlite3.OperationalError:
        # The service may be stopping or initializing.
        return []
