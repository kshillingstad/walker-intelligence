"""wi memory: what working memory holds, and an opt-in copy of a legacy store to a versioned layout.

Never prints captured text. Stats read counts and sizes only. Migration never modifies or deletes the original.
"""
import argparse
from datetime import datetime
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

from core import memory
from wi import render, stores
from wi.result import NO_ANSWER, OK, UNAVAILABLE, USAGE, WiError, emit, envelope, fail

CARRIED = ("screen",)          # kinds copied. Everything else in memory stays behind in the original.
HEADROOM = 1.25
MIN_FREE = 1024 * 1024
AMBIGUOUS = ("Window captures mix text saved from a review with samples taken by `recall capture`; the legacy "
             "layout does not record which, so all are carried (both were started by you).",
             "Command failures mix automatic shell records with logs given to `recall error`; they cannot be "
             "told apart, so none are carried.")
UNITS = ((1 << 30, "GiB"), (1 << 20, "MiB"), (1 << 10, "KiB"))


def size(value):
    if value is None:
        return ""
    for unit, name in UNITS:
        if value >= unit:
            return f"{value / unit:.1f} {name}"
    return f"{value} B"


def age(stamp, now):
    if stamp is None:
        return ""
    gap = max(0, now - stamp)
    if gap < 90:
        return "now"
    if gap < 5400:
        return f"{gap // 60:.0f} min ago"
    if gap < 2 * 86400:
        return f"{gap / 3600:.0f} h ago"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")


def limit_text(limit):
    if not limit:
        return ""
    parts = [f"{limit['items']:,}" if limit.get("items") else "", size(limit.get("bytes"))]
    return " · ".join(p for p in parts if p)


def stats_text(result, style, now):
    rows = [r for r in result["stores"] if r["state"] != "missing"]
    lines = [render.heading(["Memory", f"{len(rows)} stores", f"{size(result['on_disk_bytes']) or '0 B'} on disk"], style), ""]
    cells = []
    for r in result["stores"]:
        place = "runtime/" if r["location"] == "runtime" else "state/"
        ok = r["state"] == "ok"
        shown = r["state"] in ("ok", "newer_schema")
        cells.append({"store": place + r["label"], "class": r["class"],
                      "items": f"{r['items']:,}" if shown else r["state"].replace("_", " "),
                      "size": size(r["logical_bytes"]) if shown and r["items"] else "",
                      "disk": size(r["allocated_bytes"]) if r["allocated_bytes"] else "",
                      "oldest": age(r["oldest"], now) if shown else "", "limit": limit_text(r["limit"]),
                      "life": r["lifetime"] if ok or shown else ""})
    columns = [{"key": "store", "label": "STORE"}, {"key": "class", "label": "CLASS"},
               {"key": "items", "label": "ITEMS", "align": "right"}, {"key": "size", "label": "SIZE", "align": "right"},
               {"key": "disk", "label": "ON DISK", "align": "right"}, {"key": "oldest", "label": "OLDEST"},
               {"key": "limit", "label": "LIMIT"}, {"key": "life", "label": "LIFETIME"}]
    lines += render.table(columns, cells, style)
    notes = ["Pausing (recall off) stops new captures and clears runtime/screenshots. state/ stores stay until you "
             "delete them or change retention.",
             "runtime/ lives in RAM-backed tmpfs: it counts against memory, can be swapped out if swap is enabled, "
             "and disappears at logout or reboot.",
             "SIZE is the stored text and vectors; ON DISK is what the filesystem allocated, including -wal and -shm."]
    if result["paused"]:
        notes.insert(0, "Paused: the disabled marker is present.")
    if any(r["state"] == "busy" for r in result["stores"]):
        notes.append("busy: a collector holds the store right now. Run it again in a moment.")
    if any(r["state"] == "newer_schema" for r in result["stores"]):
        notes.append("newer schema: written by a newer version, so it is read only and never migrated or evicted.")
    return "\n".join(lines + [""] + [style.dim(n) for n in notes])


def stats(args):
    result = stores.collect(os.environ)
    emit(envelope("memory.stats", result), args.json, stats_text(result, render.style_for(sys.stdout), time.time()))
    return OK


# ---- migration -------------------------------------------------------------------------------------------------

def free_space(path):
    return shutil.disk_usage(path).free


def newer(version, name):
    if version > memory.SCHEMA:
        raise WiError("newer_schema", f"{name} uses schema {version}; this version understands {memory.SCHEMA}.",
                      "Update wi, or leave this store alone.", UNAVAILABLE)


def counts(db):
    """Aggregate numbers only: per-kind item counts and bytes, settings rows and exclusions."""
    out = {"kinds": {}, "settings": 0, "exclusions": 0}
    if stores.has_table(db, "memory"):
        out["kinds"] = {k: {"items": n, "bytes": b or 0} for k, n, b in
                        db.execute(f"SELECT kind,count(*),sum({memory.SIZE}) FROM memory GROUP BY kind")}
    for table, key in (("settings", "settings"), ("forgotten", "exclusions")):
        if stores.has_table(db, table):
            out[key] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return out


def inventory(source, target, free=None):
    try:
        db = stores.open_ro(source)
    except sqlite3.Error:
        raise WiError("busy", "The store could not be opened.", "Try again shortly.", UNAVAILABLE) from None
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        newer(version, source.name)
        found = counts(db)
    except sqlite3.Error as exc:
        raise WiError(stores.failure(exc), "The store is busy or unreadable.", "Try again shortly.", UNAVAILABLE) from None
    finally:
        db.close()
    kept = {k: v for k, v in found["kinds"].items() if k in CARRIED}
    left = {k: v for k, v in found["kinds"].items() if k not in CARRIED}
    probe = target.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    needed = int(stores.allocated(source) * HEADROOM) + MIN_FREE
    available = (free or free_space)(probe)
    return {"source": str(source), "target": str(target), "schema": {"from": version, "to": memory.SCHEMA},
            "carry": {"saved_captures": kept.get("screen", {"items": 0, "bytes": 0}),
                      "retention_settings": found["settings"], "exclusions": found["exclusions"]},
            "left_behind": {k: left[k] for k in sorted(left)},
            "space": {"needed_bytes": needed, "free_bytes": available, "ok": available > needed},
            "ambiguous": list(AMBIGUOUS)}


def verified(path):
    """Return the carried counts of a finished store, or None when it is not a complete versioned store."""
    try:
        db = stores.open_ro(path)
    except sqlite3.Error:
        return None
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        newer(version, path.name)
        if version != memory.SCHEMA or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return None
        return counts(db)
    except sqlite3.Error:
        return None
    finally:
        db.close()


def build(source, temp, hook):
    """Online-backup the original into `temp`, drop what stays behind, prove the copy, stamp the version."""
    src = stores.open_ro(source)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        dst = sqlite3.connect(temp)
        try:
            return finish(src, dst, temp, hook)
        finally:
            dst.close()
    finally:
        src.close()


def finish(src, dst, temp, hook):
    """Steps run on the open temp copy; the caller closes it."""
    src.backup(dst, pages=64, progress=lambda *_: hook("copy"))
    hook("copied")
    before = counts(dst)
    dst.execute("PRAGMA secure_delete=ON")
    with dst:
        if stores.has_table(dst, "memory"):
            dst.execute("DELETE FROM memory WHERE kind NOT IN (%s)" % ",".join("?" * len(CARRIED)), CARRIED)
    hook("pruned")
    dst.execute("VACUUM")          # rebuild the file so left-behind rows leave no pages in the copy
    after = counts(dst)
    want = {k: v for k, v in before["kinds"].items() if k in CARRIED}
    if (after["kinds"] != want or after["settings"] != before["settings"]
            or after["exclusions"] != before["exclusions"]):
        raise WiError("verify_failed", "The copy did not match the original.", "Nothing was changed.")
    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise WiError("verify_failed", "The copy failed its integrity check.", "Nothing was changed.")
    dst.execute("PRAGMA journal_mode=DELETE")
    dst.execute(f"PRAGMA user_version={memory.SCHEMA}")
    dst.commit()
    fd = os.open(temp, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return after


def apply(source, target, hook=lambda stage: None):
    """Publish atomically with a hard link, which cannot replace an existing store. Always clean up the temp file."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    try:
        build(source, temp, hook)
        hook("verified")
        os.link(temp, target)
        dfd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except FileExistsError:
        raise WiError("target_exists", "The target appeared while copying.", "Nothing was changed.") from None
    except sqlite3.Error as exc:
        raise WiError(stores.failure(exc), "The original could not be read completely.",
                      "Nothing was changed. Try again shortly.", UNAVAILABLE) from None
    finally:
        for suffix in stores.SUFFIXES:
            Path(str(temp) + suffix).unlink(missing_ok=True)


def migrate_text(result, style):
    state = result["state"]
    head = {"dry_run": "Dry run, nothing written", "migrated": "Migrated", "already_migrated": "Already migrated",
            "missing": "Nothing to migrate"}[state]
    lines = [render.heading(["Memory migrate", head], style), ""]
    if state == "missing":
        return "\n".join(lines + [f"No store at {result['source']}."])
    c, s = result["carry"], result["space"]
    lines += [f"From  {result['source']}  (schema {result['schema']['from']})", f"To    {result['target']}  (schema {result['schema']['to']})", ""]
    rows = [{"what": "Saved window captures", "n": f"{c['saved_captures']['items']:,}", "b": size(c["saved_captures"]["bytes"]), "d": "carried"},
            {"what": "Retention settings", "n": f"{c['retention_settings']:,}", "b": "", "d": "carried"},
            {"what": "Exclusions", "n": f"{c['exclusions']:,}", "b": "", "d": "carried"}]
    rows += [{"what": k, "n": f"{v['items']:,}", "b": size(v["bytes"]), "d": "left in the original"}
             for k, v in result["left_behind"].items()]
    lines += render.table([{"key": "what", "label": "ITEM"}, {"key": "n", "label": "COUNT", "align": "right"},
                           {"key": "b", "label": "SIZE", "align": "right"}, {"key": "d", "label": "DECISION"}], rows, style)
    lines += ["", f"Space  {size(s['free_bytes'])} free, {size(s['needed_bytes'])} needed" + ("" if s["ok"] else " · too little, refusing")]
    notes = list(result["ambiguous"]) + ["The original files are never modified or deleted."]
    if state == "dry_run":
        notes.append("Run again with --apply to create the new store.")
    else:
        notes.append(f"Roll back by deleting {result['target']}. The original is untouched.")
    return "\n".join(lines + [""] + [style.dim(n) for n in notes])


def migrate(args):
    state = stores.locations(os.environ)[1]
    base = state / "desktop-memory" if state else None
    source = Path(args.source) if args.source else (base / "index.sqlite" if base else None)
    target = Path(args.target) if args.target else (base / f"v{memory.SCHEMA}" / "index.sqlite" if base else None)
    if not source or not target:
        raise WiError("no_state_dir", "No state directory: set HOME or XDG_STATE_HOME, or pass --from and --to.", "", USAGE)
    if source.resolve() == target.resolve():
        raise WiError("same_path", "--from and --to are the same file.", "", USAGE)
    if not source.exists():
        result = {"state": "missing", "source": str(source), "target": str(target)}
        emit(envelope("memory.migrate", result), args.json, migrate_text(result, render.style_for(sys.stdout)))
        return OK
    if target.exists():
        found = verified(target)
        if found is None:
            raise WiError("target_exists", f"{target} exists and is not a finished versioned store.",
                          "Move it away or choose another --to.", USAGE)
        result = dict(inventory(source, target), state="already_migrated")
        emit(envelope("memory.migrate", result), args.json, migrate_text(result, render.style_for(sys.stdout)))
        return OK
    result = dict(inventory(source, target), state="dry_run")
    if args.apply:
        if not result["space"]["ok"]:
            raise WiError("no_space", "Not enough free space for the copy.",
                          f"{size(result['space']['free_bytes'])} free, {size(result['space']['needed_bytes'])} needed. Nothing was changed.")
        apply(source, target)
        result["state"] = "migrated"
    emit(envelope("memory.migrate", result), args.json, migrate_text(result, render.style_for(sys.stdout)))
    return OK


def run(argv, prog="memory"):
    p = argparse.ArgumentParser(prog="wi memory", description="Inspect and migrate working memory. Never prints captured text.")
    sub = p.add_subparsers(dest="action")
    s = sub.add_parser("stats", help="items, sizes, limits and lifetimes of every store")
    m = sub.add_parser("migrate", help="copy a legacy store to a versioned layout (dry run unless --apply)")
    for q in (s, m):
        q.add_argument("--json", action="store_true")
    m.add_argument("--from", dest="source", help="legacy index.sqlite")
    m.add_argument("--to", dest="target", help="new versioned store")
    mode = m.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="show the inventory only (default)")
    mode.add_argument("--apply", action="store_true", help="create the new store")
    args = p.parse_args(argv)
    if not args.action:
        p.print_help()
        return OK
    try:
        return stats(args) if args.action == "stats" else migrate(args)
    except WiError as error:
        return fail("memory." + args.action, error, args.json)
