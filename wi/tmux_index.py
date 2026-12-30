"""Search the latest local tmux pane tails. A private runtime snapshot, never a transcript."""
import http.client
import json
import os
import re
import stat
import time

from wi import asks, config, indexing, semantic, tmux
from wi.result import WiError
from wi.tmux import redact

FILE = "tmux-index.json"
MAX_PANES, CAPTURES, EMBEDDINGS = 32, 8, 2
TAIL, EXCERPT, LIMIT = 2400, 700, 2 << 20
MAX_AGE = 120  # Drop abandoned snapshots even when the indexer was killed.
POLL_BUDGET = 1.5  # Do not start another capture or embedding after this many seconds.


def clear(env=None):
    if base := asks.folder(env):
        (base / FILE).unlink(missing_ok=True)


def _enabled(cfg, env=None):
    # The assistant can pause indexing while a pane is being captured or embedded.
    return (cfg.get("tmux_enabled") is True and cfg.get("tmux_index_enabled", True) is True
            and not config.paused(cfg) and indexing.enabled("terminal", env))


def _vector(value):
    if isinstance(value, list) and 0 < len(value) <= 2048 and all(asks.number(v) and abs(v) <= 1 for v in value):
        return [round(v, 5) for v in value]
    return []


def _embed(socket, text):
    try:
        return _vector(semantic.embed(socket, text[-400:], timeout=0.45))
    except (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, RecursionError, http.client.HTTPException):
        return []


def _load(path):
    """The record might be missing, incomplete, replaced by a symlink, or written by an older version."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > LIMIT:
                return {}
            raw = json.loads(os.read(fd, LIMIT + 1))
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError):
        return {}
    return raw if isinstance(raw, dict) and len(raw) <= MAX_PANES else {}


def _current(cfg, env, capture):
    if not _enabled(cfg, env):
        clear(env)
        return None, {}, {}
    base = asks.folder(env, create=capture)
    if not base:
        return None, {}, {}
    path = base / FILE
    saved = _load(path)
    if not capture and not saved:
        return None, {}, {}
    try:
        # A bare pane number can be reused when the server restarts.
        live = {p["ref"]: p for p in tmux.panes(env)[:MAX_PANES]}
    except WiError:
        live = {}
    now = time.monotonic()
    rows = {}
    for key, row in saved.items():
        if (key in live and isinstance(row, dict) and asks.number(row.get("at")) and 0 <= now - row["at"] <= MAX_AGE
                and isinstance(row.get("text"), str) and len(row["text"]) <= TAIL):
            # A live cache can survive an upgrade to stricter filters. Don't
            # search, reuse or re-embed a vector made from the previous text.
            text = redact(row["text"])[-TAIL:]
            vector = _vector(row.get("vector")) if text == row["text"] else []
            rows[key] = {"at": row["at"], "text": text, "vector": vector}
    if not capture and rows != saved:
        _store(path, rows, cfg, env)
    return path, live, rows


def _store(path, rows, cfg, env):
    if not rows or not _enabled(cfg, env):
        clear(env)
        return
    data = json.dumps(rows, separators=(",", ":"))
    if len(data) <= LIMIT:
        asks.write(path, data)
    else:
        clear(env)
    if not _enabled(cfg, env):
        clear(env)


def refresh(cfg, env=None):
    """Sample the least recently checked panes first, sharing the local embedding server with desktop memory."""
    empty = {"panes": 0, "indexed": 0, "embedded": 0}
    deadline = time.monotonic() + POLL_BUDGET
    path, live, rows = _current(cfg, env, True)
    if path is None:
        return empty
    for key in sorted(live, key=lambda k: rows.get(k, {}).get("at", -1))[:CAPTURES]:
        if time.monotonic() >= deadline:
            break
        if not _enabled(cfg, env):
            clear(env)
            return empty
        try:
            text = redact(tmux.read(live[key], env=env, lines=40))[-TAIL:]
        except WiError:
            text = ""
        if key not in rows or rows[key]["text"] != text:
            # Put changing panes at the end of the embedding queue so busy builds don't starve quieter panes.
            rows.pop(key, None)
            rows[key] = {"text": text, "vector": []}
        rows[key]["at"] = time.monotonic()

    socket = cfg.get("embedding_socket")
    if socket:
        pending = [r for r in rows.values() if r["text"] and not r["vector"]]
        for row in pending[:EMBEDDINGS]:
            if time.monotonic() >= deadline:
                break
            if not _enabled(cfg, env):
                clear(env)
                return empty
            row["vector"] = _embed(socket, row["text"])
            if not row["vector"]:
                break  # The local model is unavailable. Keep lexical search working.
    _store(path, rows, cfg, env)
    if not _enabled(cfg, env):
        return empty
    return {"panes": len(live), "indexed": sum(bool(r["text"]) for r in rows.values()),
            "embedded": sum(bool(r["vector"]) for r in rows.values())}


def search(query, cfg, env=None, limit=5):
    """Rank live panes by term coverage and optional local similarity. Send only an excerpt to the caller."""
    _, live, rows = _current(cfg, env, False)
    query = redact(query)[:400]
    if not _enabled(cfg, env):
        clear(env)
        return []
    if not query or not rows:
        return []
    socket = cfg.get("embedding_socket")
    vector = _embed(socket, query) if socket and any(r["vector"] for r in rows.values()) else []
    words = set(re.findall(r"\w+", query.casefold()))
    hits = []
    for key, row in rows.items():
        pane = live[key]
        if not row["text"]:
            continue
        text = row["text"].casefold()
        name = redact(pane["name"])
        matches = [w for w in words if w in text or w in name.casefold()]
        similarity = 0
        if vector and len(vector) == len(row["vector"]):
            similarity = sum(x * y for x, y in zip(vector, row["vector"]))
        if not matches and similarity < 0.60:
            continue
        score = len(matches) / max(1, len(words)) + max(0, similarity)
        pos = max((text.rfind(w) for w in matches), default=-1)
        start = max(0, len(text) - EXCERPT)
        if pos >= 0:
            start = min(start, max(0, pos - EXCERPT // 3))
        hit = {"session": pane["session"], "name": name, "pane": pane["pane"], "window": pane["window"],
               "text": row["text"][start:start + EXCERPT]}
        hits.append((score, row["at"], hit))
    if not _enabled(cfg, env):
        clear(env)
        return []
    hits.sort(key=lambda match: match[:2], reverse=True)
    return [hit for _, _, hit in hits[:max(0, min(5, limit))]]
