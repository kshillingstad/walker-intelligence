"""Bound the volatile screenshot index independently of durable memory."""
from contextlib import contextmanager
import fcntl
import sqlite3

LIMIT = 100
TTL = 8 * 3600


@contextmanager
def worker(directory):
    with (directory / "ocr.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def expire(db):
    db.execute("DELETE FROM memory WHERE stamp <= unixepoch()-?", (TTL,))
    db.execute("DELETE FROM memory WHERE rowid IN (SELECT rowid FROM memory "
               "ORDER BY stamp DESC,rowid DESC LIMIT -1 OFFSET ?)", (LIMIT,))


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
