"""Read-only inventory of the Desktop Memory stores and wi's own follow-up snapshots.

Layout facts come from the recall adapter: `<state>/desktop-memory/index.sqlite` (persistent) and
`<runtime>/desktop-memory/screenshots.sqlite` (tmpfs) both hold `memory(kind,key,text,stamp,vector)`; the
persistent one adds `forgotten` (exclusions) and `settings` (retention days). Nothing here creates a file,
and only counts, sizes and times are read, never stored text.
"""
import os
from pathlib import Path
import sqlite3
from urllib.parse import quote

from core import memory

KINDS = {  # kind -> (label, class, item limit, lifetime)
    "screen": ("window captures", "saved", 1000, "retention"),
    "error": ("command failures", "saved", 500, "retention"),
    "clipboard": ("clipboard mirror", "index", 100, "mirrors source"),
    "file": ("document chunks", "index", 2000, "mirrors source"),
}
DAYS = (1, 3, 7, 14, 30, 90)
SNAPSHOT_TTL = 600
SNAPSHOT_LIMIT = 256 * 1024
SUFFIXES = ("", "-wal", "-shm", "-journal")


def locations(env):
    runtime, home = env.get("XDG_RUNTIME_DIR") or "", env.get("HOME") or ""
    state = env.get("XDG_STATE_HOME") or (os.path.join(home, ".local/state") if home else "")
    return (Path(runtime) if runtime else None), (Path(state) if state else None)


def allocated(path):
    """Bytes the filesystem really holds for the database and its sidecar files."""
    total = 0
    for suffix in SUFFIXES:
        try:
            total += os.lstat(str(path) + suffix).st_blocks * 512
        except OSError:
            pass
    return total


def open_ro(path):
    """Strictly read-only. Not immutable: a live writer would make an immutable snapshot lie."""
    return sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=0.25)


def row(key, label, where, klass, **extra):
    return {"store": key, "label": label, "location": where, "class": klass, "state": "ok", "items": 0,
            "logical_bytes": 0, "allocated_bytes": 0, "oldest": None, "limit": None, "lifetime": "", **extra}


def failure(exc):
    """Locked or initialising is "busy". Anything else about the file is "unreadable"."""
    text = str(exc).lower()
    return "busy" if isinstance(exc, sqlite3.OperationalError) and ("lock" in text or "busy" in text) else "unreadable"


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def inspect(path):
    """Return (state, version, per-kind (count, bytes, oldest), retention days, exclusions) for one memory file."""
    if not path or not path.exists():
        return "missing", 0, {}, None, 0
    try:
        db = open_ro(path)
    except sqlite3.Error:
        return "unreadable", 0, {}, None, 0
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        kinds = {}
        if has_table(db, "memory"):
            for kind, count, size, oldest in db.execute(f"SELECT kind,count(*),sum({memory.SIZE}),min(stamp) "
                                                        "FROM memory GROUP BY kind"):
                kinds[kind] = (count, size or 0, oldest)
        days, excluded = None, 0
        if has_table(db, "settings"):
            found = db.execute("SELECT value FROM settings WHERE name='days'").fetchone()
            days = found[0] if found and found[0] in DAYS else None
        if has_table(db, "forgotten"):
            excluded = db.execute("SELECT count(*) FROM forgotten").fetchone()[0]
        return ("newer_schema" if version > memory.SCHEMA else "ok"), version, kinds, days, excluded
    except sqlite3.Error as exc:
        return failure(exc), 0, {}, None, 0
    finally:
        db.close()


def memory_rows(runtime, state):
    rows = []
    shots = row("screenshots", "screenshots", "runtime", "runtime", limit={"items": memory.LIMIT, "bytes": memory.BYTES},
                lifetime=f"{memory.TTL // 3600} h")
    path = runtime / "desktop-memory" / "screenshots.sqlite" if runtime else None
    shots["state"], shots["schema"], kinds, _, _ = inspect(path)
    if path:
        shots["allocated_bytes"] = allocated(path)
    shots["items"] = sum(k[0] for k in kinds.values())
    shots["logical_bytes"] = sum(k[1] for k in kinds.values())
    shots["oldest"] = min((k[2] for k in kinds.values() if k[2] is not None), default=None)
    rows.append(shots)
    # A migrated store, once it exists, is the one the collector uses. The legacy file stays as a fallback.
    legacy = state / "desktop-memory" / "index.sqlite" if state else None
    migrated = state / "desktop-memory" / f"v{memory.SCHEMA}" / "index.sqlite" if state else None
    path = migrated if migrated and migrated.exists() else legacy
    name = f"v{memory.SCHEMA}/index.sqlite" if path is migrated and path else "index.sqlite"
    status, version, kinds, days, excluded = inspect(path)
    disk = allocated(path) if path else 0
    first = True
    for kind, (label, klass, limit, life) in KINDS.items():
        count, size, oldest = kinds.get(kind, (0, 0, None))
        item = row("index." + kind, label, "state", klass, state=status, schema=version, items=count, logical_bytes=size,
                   oldest=oldest, limit={"items": limit, "bytes": None},
                   lifetime=f"{days or 7} days" if life == "retention" else life,
                   allocated_bytes=disk if first else None, file=name)
        first = False
        rows.append(item)
    if path is migrated and path and legacy.exists():
        rows.append(row("index.legacy", "legacy store (unused)", "state", "legacy", state="present", items=None,
                        allocated_bytes=allocated(legacy), lifetime="until you delete it", file="index.sqlite"))
    extra = {"retention_days": days or 7, "retention_set": days is not None, "exclusions": excluded}
    return rows, extra


def snapshot_row(runtime):
    item = row("sessions", "wi follow-ups", "runtime", "session", limit={"items": None, "bytes": SNAPSHOT_LIMIT},
               lifetime=f"{SNAPSHOT_TTL // 60} min")
    folder = runtime / "wi" if runtime else None
    try:
        for entry in (os.scandir(folder) if folder else ()):
            if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
                info = entry.stat(follow_symlinks=False)
                item["items"] += 1
                item["logical_bytes"] += info.st_size
                item["allocated_bytes"] += info.st_blocks * 512
                item["oldest"] = min(info.st_mtime, item["oldest"] or info.st_mtime)
    except OSError:
        pass
    if item["oldest"] is not None:
        item["oldest"] = int(item["oldest"])
    return item


def collect(env):
    runtime, state = locations(env)
    rows, extra = memory_rows(runtime, state)
    rows.append(snapshot_row(runtime))
    paused = bool(state and not memory.accepting(state / "desktop-memory"))
    return {"stores": rows, "paused": paused, "runtime_dir": str(runtime or ""), "state_dir": str(state or ""),
            "on_disk_bytes": sum(r["allocated_bytes"] or 0 for r in rows), **extra}
