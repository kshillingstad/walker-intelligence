"""Temporary loopback servers stand in for both the registry and Ollama."""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from wi import config, model_preferences, ollama_cache as cache
from wi.result import WiError


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def serve(case, reply):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            code, body, headers = reply(self, data)
            if isinstance(body, dict):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except ConnectionError:
                    pass  # WI closes invalid blob transfers before completing an upload.

        do_GET = do_POST = do_HEAD = do_DELETE = answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    case.addCleanup(server.server_close)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    case.addCleanup(server.shutdown)
    return server.server_port


TAG = "sample:12b"
MANIFEST = "/v2/library/sample/manifests/12b"


class Pull(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {"HOME": str(self.root)}
        self.api_port, self.cache_port = serve(self, self.local), serve(self, self.registry)
        self.url = f"127.0.0.1:{self.cache_port}"
        path = config.path(self.env)
        path.parent.mkdir(mode=0o700, parents=True)
        path.write_text(json.dumps({"ollama_port": self.api_port, "engine_models": ["initial:1b"]}))
        self.cfg = {"model_cache": {"registry": self.url}}
        load = config.load
        self.enterContext(patch.object(config, "load", side_effect=lambda env: {**load(env), **self.cfg}))
        self.calls, self.hits, self.tags, self.uploads = [], [], {}, set()
        self.blobs = {digest(data): data for data in [b"parameters", b"weights", b"vision"]}
        layers = [{"mediaType": "application/vnd.ollama.image." + kind, "digest": key, "size": len(blob)}
                  for kind, (key, blob) in zip(["config", "model", "projector"], self.blobs.items())]
        self.manifest = json.dumps({"schemaVersion": 2, "mediaType": cache._MEDIA, "config": layers[0], "layers": layers[1:]}).encode()
        self.bad_digest = self.corrupt = self.redirect = self.conflict = False
        self.manifest_status, self.pull_error = 200, False

    def registry(self, request, data):
        path = request.path
        self.hits.append(path)
        if request.command != "GET" or data or "Authorization" in request.headers:
            return 400, b"", {}
        if path == MANIFEST:
            h = digest(b"other" if self.bad_digest else self.manifest)
            return self.manifest_status, self.manifest, {"Docker-Content-Digest": h}
        if path.startswith("/v2/library/sample/blobs/"):
            target = "/objects/" + path.rsplit("/", 1)[1].replace(":", "-")
            return 307, b"", {"Location": "https://invalid/" if self.redirect else target}
        if path.startswith("/objects/"):
            key = path.split("/")[-1].replace("-", ":")
            body = self.blobs[key]
            if self.corrupt:
                body = b"!" * len(body)
            return 200, body, {"Docker-Content-Digest": key}
        return 404, b"", {}

    def local(self, request, data):
        path = request.path.removeprefix("/api/")
        self.calls.append((request.command, path))
        if path == "tags":
            return 200, {"models": [{"name": k, **v} for k, v in self.tags.items()]}, {}
        if path.startswith("blobs/"):
            key = path.split("/")[-1]
            if request.command == "HEAD":
                return (200 if key in self.uploads else 404), b"", {}
            if digest(data) != key:
                return 400, b"", {}
            self.uploads.add(key)
            return 201, b"", {}
        body = json.loads(data)
        model = body.get("model")
        if path == "pull":
            if self.pull_error:
                return 400, {"error": "secret detail"}, {}
            if model != TAG:
                if not model.startswith("127.0.0.1:") or not model.endswith("/library/" + TAG) or not body.get("insecure"):
                    return 400, b"", {}
                conn = HTTPConnection(model.partition("/")[0], timeout=2)
                try:
                    conn.request("GET", MANIFEST)
                    original = conn.getresponse().read()
                    if original != self.manifest or set(self.blobs) != self.uploads:
                        return 400, b"", {}
                finally:
                    conn.close()
                if self.conflict:
                    self.tags[TAG] = {"digest": "someone else"}
            self.tags[model] = {"digest": sha256(self.manifest).hexdigest()}
            return 200, {"status": "success"}, {}
        if path == "show" and model.endswith(":local") and model.removesuffix(":local") in self.tags:
            return 200, {"capabilities": ["completion", "vision"]}, {}
        if path == "copy":
            if body["destination"] in self.tags:
                return 400, b"", {}
            self.tags[body["destination"]] = self.tags[body["source"]]
            return 200, b"", {}
        if path == "delete" and model.startswith("127.0.0.1:"):
            del self.tags[model]
            return 200, b"", {}
        return 400, b"", {}

    def test_local_copy_and_preserve_settings(self):
        model_preferences.save({"local": {"alpha:1b": "Other"}, "library": str(self.root)}, self.env)
        existing = next(iter(self.blobs))
        self.uploads.add(existing)
        result = cache.pull(TAG, self.env)
        self.assertEqual(result, {"tag": TAG, "source": "cache", "added": True})
        self.assertEqual(set(self.tags), {TAG})
        self.assertEqual(self.uploads, set(self.blobs))
        self.assertNotIn(("POST", "blobs/" + existing), self.calls)
        self.assertEqual(model_preferences.inventory(self.env)["user"],
                         {"local": {"alpha:1b": "Other", TAG: TAG}, "hosts": {}, "library": str(self.root)})
        self.hits.clear()
        self.assertEqual(cache.pull(TAG, self.env), {"tag": TAG, "source": "installed", "added": False})
        self.assertFalse(self.hits)

    def test_installed_does_not_contact_registry_or_overwrite(self):
        self.tags[TAG] = {"digest": "different"}
        self.assertEqual(cache.pull(TAG, self.env)["source"], "installed")
        self.assertFalse(self.hits)
        self.assertNotIn(("POST", "pull"), self.calls)
        self.assertEqual(self.tags[TAG]["digest"], "different")

    def test_managed_picker_entry_preserved(self):
        self.cfg["engine_models"] = [TAG]
        self.assertFalse(cache.pull(TAG, self.env)["added"])
        self.assertFalse((self.root / ".config/wi/models.json").exists())

    def test_allow_upstream_required_for_miss(self):
        self.manifest_status = 404
        with self.assertRaises(WiError) as cm:
            cache.pull(TAG, self.env)
        self.assertEqual(cm.exception.code, "cache_miss")
        self.assertNotIn(("POST", "pull"), self.calls)
        self.assertEqual(cache.pull(TAG, self.env, allow_upstream=True)["source"], "upstream")

    def test_no_registry_is_offline_by_default(self):
        self.cfg.pop("model_cache")
        with self.assertRaises(WiError):
            cache.pull(TAG, self.env)
        self.assertFalse(self.hits)
        self.assertNotIn(("POST", "pull"), self.calls)

    def test_malformed_registry_only_accepts_private_endpoints(self):
        for addr in ("example.com:9188", "127.0.0.1", "https://10.0.0.1:9188", "1.1.1.1:9188", "10.0.0.1:99",
                     "foo@127.0.0.1:8800", "127.0.0.1:9191/another", "10.0.0.1:66000", "169.254.169.254:9188"):
            self.cfg["model_cache"]["registry"] = addr
            with self.assertRaises(WiError):
                cache.pull(TAG, self.env, allow_upstream=True)
        self.assertEqual(cache._endpoint("10.1.2.3:9188"), ("10.1.2.3", 9188))
        self.assertFalse(self.hits)
        self.assertNotIn(("POST", "pull"), self.calls)

    def test_official_tags_only(self):
        for tag in ("team/example:1b", "name", "localhost:5000/a:1b", "name:cloud", "name:1b-cloud", "name:local",
                    "name:1b:local", "name:../foo", "model:1b\n", "Bad:repo", "wi-file-123:latest", ""):
            with self.assertRaises(WiError):
                cache.pull(tag, self.env, allow_upstream=True)
        self.assertFalse(self.calls)
        self.assertFalse(self.hits)

    def test_invalid_data_never_falls_back(self):
        for attr in ("bad_digest", "corrupt", "redirect", "pull_error"):
            setattr(self, attr, True)
            with self.assertRaises(WiError) as cm:
                cache.pull(TAG, self.env, allow_upstream=True)
            self.assertNotIn("secret detail", str(cm.exception))
            self.assertFalse(self.tags)
            setattr(self, attr, False)
        self.assertEqual(self.calls.count(("POST", "pull")), 1)
        self.assertFalse(model_preferences.inventory(self.env)["user"]["local"])

    def test_new_installation_during_transfer_not_overwritten(self):
        self.conflict = True
        with self.assertRaises(WiError):
            cache.pull(TAG, self.env)
        self.assertEqual(self.tags, {TAG: {"digest": "someone else"}})
        self.assertNotIn(("POST", "copy"), self.calls)

    def test_concurrent_settings_change_is_preserved_and_a_retry_keeps_the_weights(self):
        verify = cache._verify

        def changed(port, name, digest):
            verify(port, name, digest)
            if name == TAG:
                model_preferences.save({"local": {"small:2b": "Laptop"}}, self.env)
        with patch.object(cache, "_verify", changed), self.assertRaises(WiError) as cm:
            cache.pull(TAG, self.env)
        self.assertEqual(cm.exception.code, "model_conflict")
        self.assertEqual(model_preferences.inventory(self.env)["user"]["local"], {"small:2b": "Laptop"})
        self.assertEqual(cache.pull(TAG, self.env), {"tag": TAG, "source": "installed", "added": True})
        self.assertEqual(model_preferences.inventory(self.env)["user"]["local"], {"small:2b": "Laptop", TAG: TAG})

    def test_bad_manifest_never_attempts_public_or_credentialed_requests(self):
        for malformed in [b"{}", b"secret response", b"[]", self.manifest.replace(b"sha256:", b"sha257:")]:
            self.manifest = malformed
            with self.assertRaises(WiError):
                cache.pull(TAG, self.env, allow_upstream=True)
        self.assertNotIn(("POST", "pull"), self.calls)
        self.assertEqual(set(self.hits), {MANIFEST})

    def test_paused_disables_all_network(self):
        self.cfg["pause_file"] = str(self.root)
        with self.assertRaises(WiError) as cm:
            cache.pull(TAG, self.env, allow_upstream=True)
        self.assertEqual(cm.exception.code, "paused")
        self.assertFalse(self.calls)
        self.assertFalse(self.hits)

    def test_remote_alias_is_never_accepted(self):
        self.tags[TAG] = {"remote_host": "https://invalid/"}
        with self.assertRaises(WiError):
            cache.pull(TAG, self.env, allow_upstream=True)
        self.assertFalse(self.hits)
        self.assertFalse(model_preferences.inventory(self.env)["user"]["local"])

    def test_stale_context_copy_without_base_is_refused(self):
        self.tags[TAG + "-32k"] = {}
        with self.assertRaises(WiError):
            cache.pull(TAG, self.env)
        self.assertFalse(self.hits)
