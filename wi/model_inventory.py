"""Read-only Ollama inventory. Also runs alone on the cache host over SSH."""
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import re


LIMIT = 1024 * 1024
_TAG = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/){0,2}[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?")
_CLOUD = re.compile(r"cloud\b|[-:]cloud", re.I)
_DIGEST = re.compile(r"(?:sha256:)?([0-9a-f]{64})", re.I)


def _modified(value):
    if not isinstance(value, str) or len(value) > 64:
        return 0
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return max(0, int(stamp.timestamp()))
    except (ValueError, OSError, OverflowError):
        return 0


def ollama(port: int):
    """List local weights on this machine, without loading a model or following redirects."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid Ollama port")
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
            conn.request("GET", "/api/tags")
            with conn.getresponse() as reply:
                if reply.status != 200:
                    raise ValueError
                raw = reply.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("error"):
            raise ValueError
        models = data.get("models")
        if not isinstance(models, list) or len(models) > 4096:
            raise ValueError
    except (ValueError, HTTPException, RecursionError):
        raise ValueError("Invalid Ollama inventory") from None

    entries, blocked = {}, set()
    for row in models:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not isinstance(name, str) or len(name) > 128 or not _TAG.fullmatch(name):
            continue
        # A conflicting local entry must never reintroduce a remote alias.
        key = name.lower().removeprefix("registry.ollama.ai/").removeprefix("library/").removesuffix(":latest")
        if row.get("remote_host") or row.get("remote_model") or _CLOUD.search(name):
            blocked.add(key)
            continue
        size = row.get("size")
        if type(size) is not int or not 0 <= size < 2**63:
            continue
        digest = row.get("digest")
        match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
        entries[key] = {"name": name, "bytes": size, "modified": _modified(row.get("modified_at")),
                        "sha256": match[1].lower() if match else ""}
    return [row for key, row in entries.items() if key not in blocked]
