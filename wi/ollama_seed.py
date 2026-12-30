"""Single-purpose helper for seeding an exact library tag on an SSH cache host."""
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
import re


def valid_tag(tag):
    return (isinstance(tag, str) and len(tag) <= 128 and not tag.startswith("wi-file-")
            and bool(re.fullmatch(r"[a-z0-9][a-z0-9_.-]*:[a-zA-Z0-9][a-zA-Z0-9_.-]*", tag))
            and not re.search(r"cloud\b|[-:]cloud|:local$", tag, re.I))


def _request(tag=None):
    try:
        with closing(HTTPConnection("127.0.0.1", 11434, timeout=3500 if tag else 5)) as conn:
            if tag:
                conn.request("POST", "/api/pull", json.dumps({"model": tag, "stream": False}),
                             {"Content-Type": "application/json"})
            else:
                conn.request("GET", "/api/tags")
            with conn.getresponse() as reply:
                raw = reply.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024 or reply.status != 200:
                    raise ValueError
                result = json.loads(raw)
                if not isinstance(result, dict) or result.get("error"):
                    raise ValueError
                return result
    except (HTTPException, OSError, ValueError, RecursionError):
        raise ValueError("Ollama cache request failed") from None


def _present(tag):
    rows = _request().get("models")
    if not isinstance(rows, list) or len(rows) > 4096:
        raise ValueError
    found = False
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"]:
            raise ValueError
        name = row["name"].removeprefix("registry.ollama.ai/").removeprefix("library/")
        name = name if ":" in name else name + ":latest"
        if name.casefold() == tag.casefold():
            if found or name != tag or row.get("remote_host") or row.get("remote_model"):
                raise ValueError
            found = True
    return found


def seed(tag):
    """Never refresh an existing tag, follow redirects or copy any client data."""
    if not valid_tag(tag):
        raise ValueError
    if _present(tag):
        return "cached"
    if _request(tag).get("status") != "success" or not _present(tag):
        raise ValueError
    return "seeded"
