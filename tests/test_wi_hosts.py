"""Private model discovery against synthetic inventories on ephemeral loopback ports only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest import mock

from wi import hosts


def config(*ports):
    return {"engine_hosts": {f"lab{i}": {"label": f"Lab {i}", "port": port, "tool_models": ["test:2b"],
                                          "models": {"test:2b": "Test", "example/other": "Other"}}
                             for i, port in enumerate(ports)}}


def llama_config(port):
    return {"engine_hosts": {"lab": {"backend": "llama.cpp", "label": "Lab", "port": port, "tool_models": [],
                                     "models": {"sample-mini": "Mini", "sample-mini:latest": "Other"}}}}


def llama_inventory(**overrides):
    return {"object": "list", "data": [{"id": "sample-mini", "object": "model", "owned_by": "llamacpp",
                                        "meta": {"n_vocab": 32000, "n_ctx_train": 8192, "n_embd": 3072},
                                        "architecture": {"output_modalities": ["text"]}, **overrides}]}


class Hosts(unittest.TestCase):
    def server(self, response):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.server.calls.append((self.path, self.headers.get("Authorization"), self.headers.get("Content-Length")))
                status, data = self.server.response()
                try:
                    self.send_response(status)
                    if status == 302:
                        self.send_header("Location", data)
                    self.end_headers()
                    self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())
                except ConnectionError:
                    pass  # The timeout and size-limit tests deliberately close early.

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls, server.response = [], response
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        return server

    def test_discovery_is_opt_in_and_configuration_does_no_io(self):
        with mock.patch.object(hosts, "HTTPConnection") as conn:
            self.assertEqual(hosts.models({}), [])
            first, second = hosts.configured(config(60000))
            self.assertEqual(first, {"name": "lab0@test:2b", "id": "test:2b", "provider": "wi-lab0", "host": "lab0",
                                     "host_label": "Lab 0", "port": 60000, "tools": True,
                                     "label": "Lab 0 · Test", "default": False})
            self.assertEqual(second["id"], "example/other:latest")
            self.assertFalse(second["tools"])
            conn.assert_not_called()

    def test_parallel_one_request_per_host_and_no_proxies(self):
        barrier = threading.Barrier(2, timeout=2)

        def reply(tag):
            barrier.wait()
            return 200, {"models": [{"name": tag}, {"name": "unlisted:latest"}]}

        a, b = self.server(lambda: reply("test:2b")), self.server(lambda: reply("example/other:latest"))
        proxy = self.server(lambda: (500, {}))
        with mock.patch.dict(os.environ, {"http_proxy": f"http://127.0.0.1:{proxy.server_port}", "no_proxy": ""}):
            found = hosts.models(config(a.server_port, b.server_port))
        self.assertEqual([(m["name"], m["available"], m["note"]) for m in found],
                         [("lab0@test:2b", True, ""), ("lab0@example/other", False, "not installed"),
                          ("lab1@test:2b", False, "not installed"), ("lab1@example/other", True, "")])
        self.assertEqual(a.calls, [("/api/tags", None, None)])
        self.assertEqual(b.calls, a.calls)
        self.assertEqual(proxy.calls, [])

    def test_availability_is_checked_again_and_cloud_aliases_are_refused(self):
        server = self.server(lambda: (200, {"models": [{"name": "test:2b"}]}))
        cfg = config(server.server_port)
        first = hosts.configured(cfg)[0]
        self.assertTrue(hosts.reachable(first))
        server.response = lambda: (200, {"models": [{"name": "test:2b"}, {"name": "test:2b", "remote_model": "test"},
                                                    {"name": "example/other:latest", "remote_host": "example.org"}]})
        self.assertFalse(hosts.reachable(first))
        self.assertEqual([m["note"] for m in hosts.models(cfg)], ["not installed", "not installed"])
        server.response = lambda: (200, {"models": [{"name": "test:2b", "capabilities": ["embedding"]}]})
        self.assertFalse(hosts.reachable(first))

    def test_llama_cpp_uses_exact_id_read_only_and_independent_of_ollama(self):
        server = self.server(lambda: (200, llama_inventory()))
        local = self.server(lambda: (200, {"models": [{"name": "test:2b"}]}))
        cfg = llama_config(server.server_port)
        cfg["engine_hosts"].update(config(local.server_port)["engine_hosts"])
        mini, other, test, _ = hosts.models(cfg)
        self.assertEqual((mini["name"], mini["id"], mini["provider"], mini["backend"]),
                         ("lab@sample-mini", "sample-mini", "gguf-lab", "llama.cpp"))
        self.assertTrue(test["available"] and mini["available"])
        self.assertFalse(other["available"])
        self.assertTrue(hosts.reachable(mini))
        self.assertEqual(server.calls, [("/v1/models", None, None)] * 2)
        self.assertEqual(local.calls, [("/api/tags", None, None)])
        server.response = lambda: (200, llama_inventory(id="sample-mini:latest", aliases=["sample-mini"]))
        self.assertFalse(hosts.reachable(mini))
        self.assertTrue(hosts.reachable(other))

    def test_llama_cpp_refuses_generic_openai_servers_cloud_and_unready_models(self):
        server = self.server(None)
        cfg = llama_config(server.server_port)
        for response in [{"object": "list", "data": [{"id": "sample-mini", "object": "model"}]},
                         {"models": [{"name": "sample-mini"}]}, llama_inventory(owned_by="another-provider"),
                         llama_inventory(remote_host="example.org"), llama_inventory(remote_model="remote"),
                         llama_inventory(meta=None), llama_inventory(meta={"n_vocab": 1}),
                         llama_inventory(architecture={"output_modalities": ["decisions"]})]:
            with self.subTest(response=response):
                server.response = lambda: (200, response)
                self.assertFalse(any(m["available"] for m in hosts.models(cfg)))
        target = self.server(lambda: (200, llama_inventory()))
        server.response = lambda: (302, f"http://127.0.0.1:{target.server_port}/v1/models")
        self.assertFalse(hosts.reachable(hosts.configured(cfg)[0]))
        self.assertEqual(target.calls, [])

    def test_never_follow_redirects_or_accept_bad_inventory(self):
        other = self.server(lambda: (200, {"models": [{"name": "test:2b"}]}))
        server = self.server(None)
        for response in [(302, f"http://127.0.0.1:{other.server_port}/api/tags"), (503, {}), (200, b"oops"),
                         (200, {"models": {}}), (200, b'{"models":[{"name":"test:2b"}]}' + b" " * hosts.LIMIT)]:
            server.response = lambda: response
            self.assertEqual([m["note"] for m in hosts.models(config(server.server_port))], ["host offline"] * 2)
        self.assertEqual(other.calls, [])

    def test_offline_does_not_block_other_routes(self):
        release = threading.Event()
        slow = self.server(lambda: (200, {"models": []}) if release.wait(1) else (500, {}))
        fast = self.server(lambda: (200, {"models": [{"name": "test:2b"}]}))
        self.addCleanup(release.set)
        with mock.patch.object(hosts, "TIMEOUT", 0.25):
            found = hosts.models(config(slow.server_port, fast.server_port))
        self.assertEqual([m["note"] for m in found], ["host offline", "host offline", "", "not installed"])
