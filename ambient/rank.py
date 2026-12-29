"""Optional local extractive ranking. No notification content goes into the runtime file."""
from contextlib import closing
import http.client
import json
import math
import os
from pathlib import Path
import socket
import time

from .intelligence import excerpt, groups, snapshot, token


def embed(path, text):
    with closing(http.client.HTTPConnection("localhost")) as client:
        client.sock = socket.socket(socket.AF_UNIX)
        client.sock.settimeout(4)
        client.sock.connect(path)
        payload = {"model": "gemma", "input": "title: none | text: " + text[:512]}
        client.request("POST", "/v1/embeddings", json.dumps(payload), {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Embedding server unavailable")
        values = json.load(response)["data"][0]["embedding"]
        norm = math.hypot(*values)
        if not norm or not math.isfinite(norm):
            raise ValueError("Invalid embedding")
        return [v / norm for v in values]


def representative(vectors):
    center = [sum(column) for column in zip(*vectors, strict=True)]
    # The digest always shows the newest excerpt. Select a second one near the center.
    return max(range(1, len(vectors)), key=lambda i: sum(x*y for x, y in zip(vectors[i], center)))


def rank(owner, items, cache, encode):
    selected = {}
    for key, entries in groups(items):
        samples = list(dict.fromkeys(excerpt(i) for i in entries))[:12]
        if len(samples) < 3:
            continue
        for text in samples:
            if text not in cache:
                cache[text] = encode(text)
        best = representative([cache[t] for t in samples])
        selected[token(owner, *key)] = token(samples[best])
    return selected


def run():
    from gi.repository import GLib
    path = os.environ["INTELLIGENCE_SOCKET"]
    out = Path(os.environ["XDG_RUNTIME_DIR"]) / "workstation-intelligence-rank.json"
    cache = {}
    while True:
        try:
            if Path(path).is_socket():
                owner, items = snapshot()
                current = {excerpt(i) for i in items}
                cache = {k: v for k, v in cache.items() if k in current}
                scores = rank(owner, items, cache, lambda text: embed(path, text))
                if not out.exists() or out.read_text() != json.dumps(scores):
                    tmp = out.with_suffix(".tmp")
                    tmp.write_text(json.dumps(scores))
                    tmp.replace(out)
            else:
                cache.clear()
                out.unlink(missing_ok=True)
        except (GLib.Error, RuntimeError, OSError, ValueError, KeyError, IndexError,
                TypeError, http.client.HTTPException):
            cache.clear()
            out.unlink(missing_ok=True)
        time.sleep(15)
