"""Explicit, cache-first pulls of on-device Ollama chat models.

The LAN registry is a trusted, read-only source. WI fetches one manifest and
its missing blobs directly so a registry redirect cannot change the destination.
Ollama imports the original manifest, retaining vision, templates and licenses.
"""
from contextlib import closing, contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import re
import threading
import time

from wi import agent, config, gguf_library, model_preferences, ollama
from wi.result import UNAVAILABLE, USAGE, WiError

_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))
_MEDIA = "application/vnd.docker.distribution.manifest.v2+json"
_MAX = 1024 * 1024
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _invalid():
    return WiError("cache_invalid", "The model cache response failed validation.", "Check the registry and the exact tag.", UNAVAILABLE)


def _endpoint(registry):
    if isinstance(registry, str) and (m := re.fullmatch(r"([0-9.]+):([1-9][0-9]{0,4})", registry)):
        try:
            addr = ipaddress.IPv4Address(m[1])
            if any(addr in net for net in _NETWORKS) and 1024 <= int(m[2]) <= 65535:
                return str(addr), int(m[2])
        except ValueError:
            pass
    raise WiError("cache_config", "Use a trusted private IPv4 address and port for the model registry.", "", USAGE)


def _manifest(endpoint, path):
    # A cache miss or unreachable host can permit an explicitly requested
    # upstream pull. Never substitute upstream weights after a validation error.
    with closing(HTTPConnection(*endpoint, timeout=5)) as conn:
        try:
            conn.request("GET", path, headers={"Accept": _MEDIA})
            reply = conn.getresponse()
        except OSError:
            return None
        with reply:
            if reply.status == 404:
                return None
            if reply.status != 200:
                raise _invalid()
            raw = reply.read(_MAX + 1)
            digest = hashlib.sha256(raw).hexdigest()
            if len(raw) > _MAX or reply.getheader("Docker-Content-Digest") != "sha256:" + digest:
                raise _invalid()
    try:
        item = json.loads(raw)
        if (not isinstance(item, dict) or item.get("schemaVersion") != 2 or item.get("mediaType") != _MEDIA
                or not isinstance(item.get("layers"), list) or not 1 <= len(item["layers"]) <= 128):
            raise _invalid()
        layers = [item["config"], *item["layers"]]
        for layer in layers:
            if (not isinstance(layer, dict) or not isinstance(layer.get("digest"), str) or not _DIGEST.fullmatch(layer["digest"])
                    or type(layer.get("size")) is not int or layer["size"] < 0 or layer.get("urls")):
                raise _invalid()
        if not any(layer.get("mediaType") == "application/vnd.ollama.image.model" for layer in item["layers"]):
            raise _invalid()
        return raw, digest, layers
    except (ValueError, KeyError, RecursionError):
        raise _invalid() from None


def _transfer(port, endpoint, repo, layer, deadline):
    digest, size = layer["digest"], layer["size"]
    key = "blobs/" + digest
    if gguf_library._request(port, "HEAD", key):
        return
    obj = "/objects/" + digest.replace(":", "-")
    for path in (f"/v2/library/{repo}/{key}", obj):
        with closing(HTTPConnection(*endpoint, timeout=30)) as conn:
            conn.request("GET", path)
            with conn.getresponse() as reply:
                if path != obj and reply.status == 307 and reply.getheader("Location") == obj:
                    continue
                if (reply.status != 200 or reply.getheader("Content-Length") != str(size)
                        or reply.getheader("Docker-Content-Digest") != digest):
                    raise _invalid()

                def chunks():
                    remaining = size
                    h = hashlib.sha256()
                    while remaining:
                        block = reply.read(min(remaining, 4 * _MAX))
                        if not block or time.monotonic() > deadline:
                            raise _invalid()
                        remaining -= len(block)
                        h.update(block)
                        if not remaining and "sha256:" + h.hexdigest() != digest:
                            raise _invalid()
                        yield block

                gguf_library._request(port, "POST", key, chunks(), size=size)
                return


def _api(port, method, path, payload):
    # /api/copy and /api/delete can return 200 with an empty body.
    with closing(HTTPConnection("127.0.0.1", port, timeout=1800 if path == "pull" else 30)) as conn:
        conn.request(method, "/api/" + path, json.dumps(payload), {"Content-Type": "application/json"})
        with conn.getresponse() as reply:
            if reply.status != 200:
                raise ValueError
            raw = reply.read(_MAX + 1)
            if len(raw) > _MAX:
                raise ValueError
            result = json.loads(raw) if raw else {}
            if (not isinstance(result, dict) or result.get("error")
                    or path == "pull" and result.get("status") != "success"):
                raise ValueError


@contextmanager
def _registration(path, raw, tag):
    """Ollama accepts complete manifests via pull only. Serve this one on loopback.

    No proxying, authorization headers or credential handling. Missing blobs
    fail here rather than letting the daemon follow remote redirects.
    """
    class Manifest(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", _MEDIA)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Manifest) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield f"127.0.0.1:{server.server_port}/library/{tag}"
        finally:
            server.shutdown()
            worker.join()


def _installed(port, tag, context=None):
    """Reject ambiguous aliases and stale WI context copies before writing."""
    wanted = {t.casefold() for t in (tag, context) if t}
    matches = {}
    for row in ollama._inventory(port, "tags"):
        name = row.get("name")
        if not isinstance(name, str):
            raise ValueError
        name = agent.known(name.removeprefix("registry.ollama.ai/").removeprefix("library/"))
        if name.casefold() not in wanted:
            continue
        if name not in (tag, context) or name in matches or not ollama._chat_capable(row):
            raise _invalid()
        matches[name] = row
    if matches and tag not in matches:
        raise _invalid()
    return matches.get(tag)


def _verify(port, tag, digest=None):
    row = _installed(port, tag)
    if not row or (digest and row.get("digest") != digest):
        raise _invalid()
    details = ollama._request(port, "show", {"model": tag + ":local"})
    if not details.get("capabilities") or not ollama._chat_capable(details):
        raise WiError("model_unavailable", "This is not an on-device chat model.", "", UNAVAILABLE)


def _cached(port, registry, tag, context):
    repo, version = tag.split(":")
    path = f"/v2/library/{repo}/manifests/{version}"
    endpoint = _endpoint(registry)
    manifest = _manifest(endpoint, path)
    if not manifest:
        return False
    raw, digest, layers = manifest
    deadline = time.monotonic() + 1800
    for layer in layers:
        _transfer(port, endpoint, repo, layer, deadline)
    with _registration(path, raw, tag) as stage:
        if _installed(port, stage):
            raise _invalid()
        _api(port, "POST", "pull", {"model": stage, "insecure": True, "stream": False})
        try:
            _verify(port, stage, digest)
            if _installed(port, tag, context):
                raise WiError("model_conflict", "This tag was installed during the download. Try again.")
            _api(port, "POST", "copy", {"source": stage, "destination": tag})
            _verify(port, tag, digest)
        finally:
            _api(port, "DELETE", "delete", {"model": stage})
    return True


def pull(tag, env=None, *, allow_upstream=False):
    """Install one exact library tag and add it to the on-device picker."""
    if (not config.host_model(tag) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*:[a-zA-Z0-9][a-zA-Z0-9_.-]*", tag)
            or tag.startswith("wi-file-")):
        raise WiError("invalid_argument", "Use an explicit Ollama library tag such as gemma4:12b.", "", USAGE)
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    port, registry = cfg.get("ollama_port"), cfg.get("model_cache", {}).get("registry", "")
    if not port:
        raise WiError("model_unavailable", "Configure on-device Ollama first.", "", UNAVAILABLE)
    saved = model_preferences.inventory(env)
    user = saved["user"]
    added = tag.casefold() not in {agent.known(model).casefold() for model in cfg["engine_models"]}
    proposed = {**user, "local": {**user["local"], tag: tag}} if added else user
    model_preferences.validate(proposed, env)
    context = agent.model_name(cfg, tag)
    try:
        if _installed(port, tag, context):
            _verify(port, tag)
            source = "installed"
        elif registry and _cached(port, registry, tag, context):
            source = "cache"
        elif allow_upstream is True:
            if _installed(port, tag, context):
                raise WiError("model_conflict", "This tag was just installed. Try again.")
            _api(port, "POST", "pull", {"model": tag, "stream": False})
            _verify(port, tag)
            source = "upstream"
        else:
            raise WiError("cache_miss", "The model is unavailable in the private cache.",
                          "Check the registry and exact tag, or allow an upstream download with --allow-upstream.", UNAVAILABLE)
    except (HTTPException, OSError, ValueError, RecursionError):
        raise WiError("model_unavailable", "Could not verify the model transfer.",
                      "Check on-device Ollama, the registry and free space.", UNAVAILABLE) from None
    if added:
        model_preferences.save(proposed, env, expected=user)
    return {"tag": tag, "source": source, "added": added}
