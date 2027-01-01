import hashlib
import http.client
import io
import json
import os
import queue
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from wi import asks, cli, voice, web
from wi.result import UNAVAILABLE, USAGE, WiError

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
ASKED = {"id": "per_one", "session": "ses_one", "tool": "wi_desk_act", "input": "action=go, workspace=2",
         "args": {"action": "go", "workspace": "2"}, "call": "call_1", "message": "msg_1"}


def wait(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class FakeClient:
    """engine.Client's surface as the server uses it, recording calls. events() blocks until close()."""

    def __init__(self):
        self.calls, self.asked, self.queue, self.closed = [], [dict(ASKED)], queue.Queue(), threading.Event()
        self.fail, self.fail_send, self.model = None, None, "example:9b"

    def check(self):
        if self.fail:
            raise self.fail

    def sessions(self, limit=50, search=""):
        self.check()
        self.calls.append(("sessions", limit, search))
        return [{"id": "ses_one", "title": "One"}]

    def create(self, text):
        self.check()
        self.calls.append(("create", text))
        return {"id": "ses_new", "title": text[:60]}

    def send(self, ident, text):
        self.check()
        self.calls.append(("send", ident, text))
        if self.fail_send:
            raise self.fail_send
        return "msg_sent"

    def get(self, ident):
        self.check()
        if ident != "ses_one":
            raise WiError("not_found", "That conversation no longer exists.", "", USAGE)
        return {"id": ident, "title": "One", "model": self.model}

    def messages(self, ident):
        return [{"id": "msg_1", "role": "user", "parts": [{"type": "text", "text": "<b>hi</b>"}]}]

    def permissions(self, ident=None):
        self.calls.append(("permissions", ident))
        return [dict(p) for p in self.asked if ident in (None, p["session"])]

    def reply_permission(self, ident, request, allow, message=""):
        self.calls.append(("reply", ident, request, allow, message))

    def abort(self, ident):
        self.calls.append(("abort", ident))

    def delete(self, ident):
        self.calls.append(("delete", ident))

    def events(self, callback):
        callback({"type": "sync", "running": [], "permissions": self.permissions()})
        while not self.closed.is_set():
            try:
                event = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if event is None:
                return
            callback(event)

    def close(self):
        self.closed.set()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        os.chmod(self.dir, 0o700)
        self.root = self.dir / "web"
        self.root.mkdir()
        for name, body in (("index.html", "<!doctype html><title>wi</title>"), ("app.css", "body{}"), ("app.js", "export {}"),
                           ("vibes.js", "export {}"), ("secret.txt", "not served")):
            (self.root / name).write_text(body)
        (self.dir / "outside.txt").write_text("outside")
        self.env = {"XDG_RUNTIME_DIR": str(self.dir), "WI_CONFIG": str(self.dir / "config.json"), "HOME": str(self.dir), "PATH": "/nonexistent"}
        self.configure(web_enabled=True)
        self.clients, self.connects, self.statuses = [], [], []
        self.client, self.engine_state = FakeClient(), "running"

    def configure(self, **values):
        (self.dir / "config.json").write_text(json.dumps({"pause_file": str(self.dir / "paused"), **values}))

    def connect(self, env):
        self.connects.append(1)
        return self.client

    def stream(self):
        """Each event stream gets a client of its own, reading the shared test queue. It attaches only, as the real one."""
        if not self.backend.running():
            raise web.stopped()
        fresh = FakeClient()
        fresh.queue, fresh.asked = self.client.queue, self.client.asked
        self.clients.append(fresh)
        return fresh

    def engine_status(self, env):
        self.statuses.append(1)
        return {"state": self.engine_state, "models": [{"name": "example:9b", "label": "Example", "default": True}]}

    def start_server(self):
        self.backend = web.EngineBackend(self.env, connect=self.connect, status=self.engine_status, identity=lambda env: (1, 2))
        self.backend.stream = self.stream
        self.server = web.Server(0, "t0ken-" + "x" * 30, self.backend, self.root)
        self.port = self.server.port
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def stop():
            self.server.stop_streams()
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
        self.addCleanup(stop)

    def request(self, method, path, body=None, headers=None, token=True, host=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        sent = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            sent["Authorization"] = "Bearer " + self.server.token
        if body is not None or raw is not None:
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        sent = {k: v for k, v in sent.items() if v is not None}
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in sent.items():
            conn.putheader(k, v)
        if data is not None:
            conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        reply = conn.getresponse()
        content = reply.read()
        conn.close()
        try:
            value = json.loads(content) if reply.getheader("Content-Type", "").startswith("application/json") else content
        except ValueError:
            value = content
        return reply.status, value, reply


class Static(Case):
    def setUp(self):
        super().setUp()
        self.start_server()

    def test_allowed_files_need_no_token_and_carry_the_security_headers(self):
        for path, kind in (("/", "text/html"), ("/index.html", "text/html"), ("/app.css", "text/css"), ("/app.js", "text/javascript"),
                           ("/vibes.js", "text/javascript"), ("/app.js?v=2", "text/javascript")):
            code, body, reply = self.request("GET", path, token=False)
            self.assertEqual(code, 200, path)
            self.assertTrue(reply.getheader("Content-Type").startswith(kind))
            self.assertEqual(reply.getheader("Content-Security-Policy"), CSP)
            self.assertEqual(reply.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(reply.getheader("Referrer-Policy"), "no-referrer")
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
            self.assertNotIn("Python", reply.getheader("Server"))
        code, body, reply = self.request("HEAD", "/app.css", token=False)
        self.assertEqual((code, body), (200, b""))

    def test_only_the_allow_list_is_served(self):
        for path in ("/secret.txt", "/web/index.html", "/../outside.txt", "/%2e%2e/outside.txt", "/..%2foutside.txt", "//secret.txt",
                     "/index.html/", "/./index.html", "/api/../index.html", "/app.js/..", "/index.html%00", "/.%2e/outside.txt", "/api", "http://evil/index.html"):
            code, body, reply = self.request("GET", path, token=False)
            self.assertIn(code, (401, 404), path)
            self.assertNotIn(b"outside", body if isinstance(body, bytes) else json.dumps(body).encode())
            self.assertNotIn(b"not served", body if isinstance(body, bytes) else b"")
            self.assertEqual(reply.getheader("Content-Security-Policy"), CSP)

    def test_a_page_write_is_refused_and_errors_are_json_not_html(self):
        code, body, _ = self.request("POST", "/", body={}, token=False)
        self.assertEqual(code, 405)
        self.assertEqual(set(body["error"]), {"code", "message", "hint"})
        code, body, reply = self.request("PUT", "/api/status")
        self.assertGreaterEqual(code, 400)
        self.assertEqual(reply.getheader("Content-Security-Policy"), CSP)
        self.assertIn("error", body)

    def test_missing_page_files_are_a_plain_404(self):
        (self.root / "vibes.js").unlink()
        code, body, _ = self.request("GET", "/vibes.js", token=False)
        self.assertEqual((code, body["error"]["code"]), (404, "not_found"))


class Guards(Case):
    def setUp(self):
        super().setUp()
        self.start_server()

    def test_the_token_is_required_on_every_api_path_and_compared_whole(self):
        for path in ("/api/status", "/api/sessions", "/api/permissions", "/api/voice", "/api/events", "/api/nothing"):
            code, body, reply = self.request("GET", path, token=False)
            self.assertEqual((code, body["error"]["code"]), (401, "unauthorized"), path)
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
        for auth in ("Bearer wrong", "Bearer " + self.server.token[:-1], "Bearer " + self.server.token + "x", "Basic " + self.server.token,
                     self.server.token, "bearer " + self.server.token):
            code, _, _ = self.request("GET", "/api/voice", token=False, headers={"Authorization": auth})
            self.assertEqual(code, 401, auth)
        with mock.patch.object(voice, "status", return_value={"state": "idle"}):
            code, body, reply = self.request("GET", "/api/voice")
        self.assertEqual((code, body), (200, {"state": "idle"}))
        self.assertEqual(reply.getheader("Cache-Control"), "no-store")
        self.assertEqual(reply.getheader("Content-Security-Policy"), CSP)

    def test_other_host_names_are_refused_before_anything_else(self):
        for host in ("evil.example", f"evil.example:{self.port}", f"127.0.0.1:{self.port + 1}", "127.0.0.1", f"localhost.evil:{self.port}",
                     f"[::1]:{self.port}", None):
            code, body, _ = self.request("GET", "/", token=False, headers={"Host": host} if host else {"Host": None}, host=host or "x")
            self.assertEqual(code, 403, host)
            code, _, _ = self.request("GET", "/api/status", headers={"Host": host} if host else {"Host": None}, host=host or "x")
            self.assertEqual(code, 403, host)
        code, _, _ = self.request("GET", "/", token=False, host=f"localhost:{self.port}")
        self.assertEqual(code, 200)

    def test_two_host_headers_are_refused(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(f"GET / HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\nHost: evil\r\n\r\n".encode())
            self.assertIn(b" 403 ", s.makefile("rb").readline())

    def test_requests_from_other_origins_are_refused(self):
        for origin in ("http://evil.example", "null", f"http://127.0.0.1:{self.port + 1}", f"https://127.0.0.1:{self.port}", f"http://127.0.0.1:{self.port}/"):
            code, body, reply = self.request("GET", "/api/sessions", headers={"Origin": origin})
            self.assertEqual((code, body["error"]["code"]), (403, "forbidden"), origin)
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
        for origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            code, _, reply = self.request("GET", "/api/sessions", headers={"Origin": origin})
            self.assertEqual(code, 200)
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))

    def test_preflight_gets_no_cors(self):
        code, _, reply = self.request("OPTIONS", "/api/sessions", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
        self.assertGreaterEqual(code, 400)
        self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))

    def test_bodies_are_json_objects_of_bounded_size(self):
        code, body, _ = self.request("POST", "/api/sessions", raw=b'{"text": "hi"}', headers={"Content-Type": "text/plain"})
        self.assertEqual((code, body["error"]["code"]), (415, "unsupported_media"))
        code, body, _ = self.request("POST", "/api/sessions", raw=b'{"text": "hi"}', headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(code, 415)
        code, body, _ = self.request("POST", "/api/sessions", raw=json.dumps({"text": "x" * (64 * 1024)}).encode())
        self.assertEqual((code, body["error"]["code"]), (413, "too_large"))
        for raw in (b"{", b"[1, 2]", b'"text"', b"nan", b"[" * 5000):
            code, body, _ = self.request("POST", "/api/sessions", raw=raw)
            self.assertEqual((code, body["error"]["code"]), (400, "invalid_argument"), raw[:10])
        for text in ("", "   ", 5, None, "x" * 8_001):
            code, body, _ = self.request("POST", "/api/sessions", body={"text": text})
            self.assertEqual(code, 400, repr(text)[:20])
        code, _, _ = self.request("POST", "/api/sessions", body={"text": "x" * 8_000})
        self.assertEqual(code, 200)
        self.assertNotIn("Traceback", json.dumps(body))

    def test_a_chunked_body_is_refused(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall((f"POST /api/sessions HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nAuthorization: Bearer {self.server.token}\r\n"
                       "Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{\"a\":\r\n0\r\n\r\n").encode())
            self.assertIn(b" 411 ", s.makefile("rb").readline())

    def test_ids_are_checked_against_the_engine_patterns(self):
        for path in ("/api/sessions/..", "/api/sessions/ses", "/api/sessions/msg_x", "/api/sessions/ses%2f..", "/api/sessions/ses_a;rm"):
            code, body, _ = self.request("GET", path)
            self.assertEqual(code, 400, path)
        code, body, _ = self.request("POST", "/api/permissions/evil", body={"session": "ses_one", "allow": False})
        self.assertEqual(code, 400)
        code, body, _ = self.request("POST", "/api/permissions/per_one", body={"session": "../x", "allow": False})
        self.assertEqual(code, 400)
        self.assertNotIn(("reply",), [c[:1] for c in self.client.calls])

    def test_unknown_paths_and_methods(self):
        self.assertEqual(self.request("GET", "/api/nothing")[0], 404)
        self.assertEqual(self.request("GET", "/api/sessions/ses_one/nothing")[0], 405)
        self.assertEqual(self.request("POST", "/api/sessions/ses_one/nothing", body={})[0], 404)
        self.assertEqual(self.request("DELETE", "/api/sessions")[0], 405)
        self.assertEqual(self.request("POST", "/api/status", body={})[0], 405)


class Peers(Case):
    """Only the server's own user may talk to it: any account can reach 127.0.0.1, and read a browser's command line."""

    HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

    def table(self, tcp="", tcp6=""):
        proc = self.dir / "net"
        proc.mkdir(exist_ok=True)
        (proc / "tcp").write_text(self.HEAD + tcp)
        (proc / "tcp6").write_text(self.HEAD + tcp6)
        return str(proc)

    @unittest.skipUnless(sys.byteorder == "little", "the kernel writes addresses in host byte order")
    def test_the_owner_of_the_client_end_is_read_from_the_kernel_table(self):
        server = "   1: 0100007F:1E50 0100007F:C350 01 00000000:00000000 00:00000000 00000000  1000        0 222 1\n"
        client = "   2: 0100007F:C350 0100007F:1E50 01 00000000:00000000 00:00000000 00000000  1001        0 333 1\n"
        listen = "   0: 0100007F:1E50 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1\n"
        ends = (("127.0.0.1", 50000), ("127.0.0.1", 7760))
        self.assertEqual(web.peer_uid(*ends, proc=self.table(listen + server + client)), 1001)
        self.assertIsNone(web.peer_uid(*ends, proc=self.table(listen + server)))        # our own end says nothing
        mapped = ("   3: 0000000000000000FFFF00000100007F:C350 0000000000000000FFFF00000100007F:1E50 01 "
                  "00000000:00000000 00:00000000 00000000  1002        0 444 1\n")
        self.assertEqual(web.peer_uid(*ends, proc=self.table(listen + server, mapped)), 1002)
        self.assertIsNone(web.peer_uid(*ends, proc=str(self.dir / "missing")))

    def test_another_users_connection_is_refused_before_anything_else(self):
        self.start_server()
        self.server.owner = os.getuid()
        for uid in (os.getuid() + 1, 0 if os.getuid() else 1, None):
            with mock.patch.object(web, "peer_uid", return_value=uid):
                for path, token in (("/", False), ("/api/status", True)):
                    code, body, _ = self.request("GET", path, token=token)
                    self.assertEqual((code, body["error"]["code"]), (403, "forbidden"), (uid, path))
        with mock.patch.object(web, "peer_uid", return_value=os.getuid()) as asked:
            self.assertEqual(self.request("GET", "/", token=False)[0], 200)
        client, server = asked.call_args.args[:2]
        self.assertEqual((client[0], server), ("127.0.0.1", ("127.0.0.1", self.port)))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the kernel table is Linux's")
    def test_on_linux_the_check_is_on_and_passes_for_the_owner(self):
        self.start_server()
        self.assertEqual(self.server.owner, os.getuid())
        self.assertEqual(self.request("GET", "/", token=False)[0], 200)


class Routes(Case):
    def setUp(self):
        super().setUp()
        self.start_server()

    def test_status_reads_state_without_starting_the_engine(self):
        self.engine_state = "stopped"
        (self.dir / "paused").write_text("")
        with mock.patch.object(voice, "status", return_value={"state": "off", "mode": "", "seconds": 0, "note": ""}):
            code, body, _ = self.request("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(body["engine"]["state"], "stopped")
        self.assertEqual(body["model"], {"name": "example:9b", "label": "Example"})
        self.assertEqual(body["voice"]["state"], "off")
        self.assertTrue(body["paused"])
        self.assertEqual(body["stop_on_pause"], 0.0)
        self.assertIn("version", body)
        self.assertEqual(self.connects, [])

    def test_sessions(self):
        code, body, _ = self.request("GET", "/api/sessions?search=router%20notes")
        self.assertEqual((code, body), (200, {"sessions": [{"id": "ses_one", "title": "One", "host": False}]}))
        self.assertIn(("sessions", 50, "router notes"), self.client.calls)
        self.assertEqual(self.request("GET", "/api/sessions?search=" + "x" * 201)[0], 400)
        code, body, _ = self.request("POST", "/api/sessions", body={"text": "what uses port 8080"})
        self.assertEqual((code, body), (200, {"session": {"id": "ses_new", "title": "what uses port 8080", "host": False}}))
        self.assertEqual(self.client.calls[-2:], [("create", "what uses port 8080"), ("send", "ses_new", "what uses port 8080")])
        code, body, _ = self.request("GET", "/api/sessions/ses_one")
        self.assertEqual(code, 200)
        self.assertEqual(body["session"]["id"], "ses_one")
        self.assertEqual(body["messages"][0]["parts"][0]["text"], "<b>hi</b>")
        self.assertEqual(body["permissions"][0]["digest"], web.digest(ASKED))
        self.assertEqual(self.request("GET", "/api/sessions/ses_gone")[0], 404)
        self.assertEqual(self.request("POST", "/api/sessions/ses_one/messages", body={"text": "and now?"})[:2], (200, {}))
        self.assertEqual(self.request("POST", "/api/sessions/ses_one/abort", body={})[:2], (200, {}))
        self.assertEqual(self.request("DELETE", "/api/sessions/ses_one")[:2], (200, {}))
        self.assertEqual(self.client.calls[-3:], [("send", "ses_one", "and now?"), ("abort", "ses_one"), ("delete", "ses_one")])
        self.assertEqual(len(self.connects), 1)               # one client for requests, reused

    def test_a_first_message_the_engine_refuses_leaves_no_empty_conversation(self):
        self.client.fail_send = WiError("invalid_argument", "The text is longer than 8000 characters.", "", USAGE)
        code, body, _ = self.request("POST", "/api/sessions", body={"text": "hello"})
        self.assertEqual((code, body["error"]["code"]), (400, "invalid_argument"))
        self.assertEqual(self.client.calls[-3:], [("create", "hello"), ("send", "ses_new", "hello"), ("delete", "ses_new")])

    def test_the_text_limit_is_the_engines(self):
        from wi import engine
        self.assertEqual(web.TEXT_LIMIT, engine.TEXT_LIMIT)
        self.assertEqual(self.request("POST", "/api/sessions/ses_one/messages", body={"text": "x" * (engine.TEXT_LIMIT + 1)})[0], 400)
        self.assertNotIn("send", [c[0] for c in self.client.calls])

    def test_a_stopped_engine_is_never_started_by_reading(self):
        self.engine_state = "stopped"
        for path in ("/api/sessions", "/api/sessions/ses_one", "/api/permissions", "/api/events"):
            code, body, _ = self.request("GET", path)
            self.assertEqual((code, body["error"]["code"]), (503, "engine_stopped"), path)
        for path in ("/api/sessions/ses_one/abort", "/api/permissions/per_one"):
            body = {"session": "ses_one", "allow": False} if "permissions" in path else {}
            self.assertEqual(self.request("POST", path, body=body)[0], 503, path)
        self.assertEqual(self.request("DELETE", "/api/sessions/ses_one")[0], 503)
        self.assertEqual(self.connects, [])
        self.assertEqual(self.clients, [])
        # Sending words is the one thing that starts it, as in the assistant window.
        self.assertEqual(self.request("POST", "/api/sessions/ses_one/messages", body={"text": "and now?"})[:2], (200, {}))
        self.assertEqual(len(self.connects), 1)

    def test_a_stopped_engine_with_no_record_is_not_even_asked_for_status(self):
        backend = web.EngineBackend(self.env, connect=self.connect, status=self.engine_status, identity=lambda env: None)
        with self.assertRaises(WiError) as caught:
            backend.client()
        self.assertEqual(caught.exception.code, "engine_stopped")
        with self.assertRaises(WiError):
            backend.stream()
        self.assertEqual((self.connects, self.statuses), ([], []))
        self.engine_state = "stopped"                           # a record, but nothing answers behind it
        backend = web.EngineBackend(self.env, connect=self.connect, status=self.engine_status, identity=lambda env: (1, 2))
        for attach in (backend.client, backend.stream):
            with self.assertRaises(WiError) as caught:
                attach()
            self.assertEqual(caught.exception.code, "engine_stopped")
        self.assertEqual(self.connects, [])

    def test_engine_errors_map_to_http_codes_without_tracebacks(self):
        for error, code in ((WiError("paused", "Intelligence is paused.", "", UNAVAILABLE), 503),
                            (WiError("engine_down", "The assistant engine is not answering.", "Run: wi engine start", UNAVAILABLE), 503),
                            (WiError("invalid_argument", "Say something to send.", "", USAGE), 400),
                            (WiError("engine_failed", "The engine refused the request (500)."), 502),
                            (RuntimeError("boom /secret/path"), 500)):
            self.client.fail = error
            with redirect_stderr(io.StringIO()):
                got, body, _ = self.request("GET", "/api/sessions")
            self.assertEqual(got, code, error)
            self.assertNotIn("Traceback", json.dumps(body))
            self.assertNotIn("/secret/path", json.dumps(body))
            if isinstance(error, WiError):
                self.assertEqual(body["error"], error.as_dict())

    def test_requests_share_a_client_and_each_stream_connects_its_own(self):
        made, ident = [], [(1, 2)]
        backend = web.EngineBackend(self.env, connect=lambda env: made.append(object()) or made[-1], status=self.engine_status,
                                    identity=lambda env: ident[0])
        self.assertIs(backend.client(), backend.client())
        self.assertIsNot(backend.stream(), backend.stream())
        self.assertEqual(len(made), 3)
        ident[0] = (3, 4)                                       # the engine restarted underneath: reconnect
        backend.client()
        self.assertEqual(len(made), 4)

    def test_engine_down_reconnects_on_the_next_request(self):
        self.request("GET", "/api/sessions")
        self.client.fail = WiError("engine_down", "The assistant engine is not answering.", "", UNAVAILABLE)
        self.request("GET", "/api/sessions")
        self.client.fail = None
        self.request("GET", "/api/sessions")
        self.assertEqual(len(self.connects), 2)

    def test_voice_routes_call_wi_voice_in_print_mode(self):
        seen = []
        with mock.patch.object(voice, "start", lambda env=None, then=None: seen.append(("start", then)) or {"state": "starting", "mode": then}), \
             mock.patch.object(voice, "finish", lambda env=None: seen.append("finish") or {"text": "open the notes", "then": "print", "cancelled": False, "note": ""}), \
             mock.patch.object(voice, "cancel", lambda env=None: seen.append("cancel") or {"state": "idle", "cancelled": True}), \
             mock.patch.object(voice, "status", return_value={"state": "listening", "mode": "print", "seconds": 1, "note": "", "level": 0.4, "quiet": 0.0}):
            self.assertEqual(self.request("POST", "/api/voice/start", body={})[:2], (200, {"state": "starting", "mode": "print"}))
            self.assertEqual(self.request("GET", "/api/voice")[1]["level"], 0.4)
            self.assertEqual(self.request("POST", "/api/voice/stop", body={})[:2], (200, {"text": "open the notes", "note": "", "cancelled": False}))
            self.assertEqual(self.request("POST", "/api/voice/cancel", body={})[:2], (200, {}))
        self.assertEqual(seen, [("start", "print"), "finish", "cancel"])
        self.assertEqual(self.client.calls, [])              # the words are never sent by themselves

    def test_voice_stop_leaves_a_push_to_talk_recording_alone(self):
        finish = mock.Mock()
        with mock.patch.object(voice, "finish", finish), \
             mock.patch.object(voice, "status", return_value={"state": "listening", "mode": "ask", "seconds": 1, "note": ""}):
            code, body, _ = self.request("POST", "/api/voice/stop", body={})
        self.assertEqual((code, body["error"]["code"]), (409, "not_ours"))
        finish.assert_not_called()

    def test_voice_cancel_leaves_a_push_to_talk_recording_alone(self):
        cancel = mock.Mock()
        with mock.patch.object(voice, "cancel", cancel), \
             mock.patch.object(voice, "status", return_value={"state": "listening", "mode": "type", "seconds": 1, "note": ""}):
            code, body, _ = self.request("POST", "/api/voice/cancel", body={})
        self.assertEqual((code, body["error"]["code"]), (409, "not_ours"))
        cancel.assert_not_called()

    def test_voice_errors(self):
        with mock.patch.object(voice, "start", side_effect=WiError("disabled", "Voice is not enabled.", "", UNAVAILABLE)):
            self.assertEqual(self.request("POST", "/api/voice/start", body={})[0], 503)
        with mock.patch.object(voice, "status", return_value={"state": "idle", "mode": ""}), \
             mock.patch.object(voice, "finish", side_effect=WiError("not_listening", "Not listening.", "", 1)):
            self.assertEqual(self.request("POST", "/api/voice/stop", body={})[0], 409)


class Approvals(Case):
    def setUp(self):
        super().setUp()
        self.start_server()

    def shown(self):
        code, body, _ = self.request("GET", "/api/permissions")
        self.assertEqual(code, 200)
        return body["permissions"][0]

    def test_the_digest_is_sha256_of_the_canonical_shown_fields(self):
        p = self.shown()
        expected = hashlib.sha256(json.dumps({k: ASKED[k] for k in ("tool", "input", "args")}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(p["digest"], expected)
        self.assertEqual(web.digest({**ASKED, "call": "other", "message": "other"}), expected)     # fields not shown do not count
        self.assertNotEqual(web.digest({**ASKED, "args": None}), expected)

    def test_allow_with_the_shown_digest(self):
        p = self.shown()
        code, body, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": True, "digest": p["digest"]})
        self.assertEqual((code, body), (200, {}))
        self.assertEqual(self.client.calls[-1], ("reply", "ses_one", "per_one", True, ""))
        self.assertIn(("permissions", "ses_one"), self.client.calls)         # fetched again before allowing

    def test_a_changed_or_missing_request_is_refused_with_409(self):
        p = self.shown()
        self.client.asked[0]["args"] = {"action": "close", "workspace": "2"}
        code, body, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": True, "digest": p["digest"]})
        self.assertEqual((code, body["error"]["code"]), (409, "changed"))
        self.client.asked[0]["args"] = dict(ASKED["args"])
        for sent in ({"digest": "0" * 64}, {"digest": None}, {}, {"digest": p["digest"].upper()}):
            code, _, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": True, **sent})
            self.assertEqual(code, 409, sent)
        code, _, _ = self.request("POST", "/api/permissions/per_two", body={"session": "ses_one", "allow": True, "digest": p["digest"]})
        self.assertEqual(code, 409)
        code, _, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_two", "allow": True, "digest": p["digest"]})
        self.assertEqual(code, 409)
        self.assertFalse([c for c in self.client.calls if c[0] == "reply"])

    def test_refusing_needs_no_digest(self):
        code, _, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": False, "message": "not now"})
        self.assertEqual(code, 200)
        self.assertEqual(self.client.calls[-1], ("reply", "ses_one", "per_one", False, "not now"))
        for allow in ("yes", 1, None):
            self.assertEqual(self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": allow})[0], 400)

    def allow(self, p):
        return self.request("POST", f"/api/permissions/{p['id']}", body={"session": p["session"], "allow": True, "digest": p["digest"]})

    def test_a_request_the_page_cannot_show_whole_is_not_allowed_from_it(self):
        # engine.permission sets args to None over ARGS_BYTES (or for input that is not an object) and cuts input short.
        for asked in ({**ASKED, "tool": "browser_type", "args": None, "input": "text=" + "x" * 154 + "…"},
                      {**ASKED, "args": {"action": "go", "workspace": "2", "monitor": "DP-1"}, "input": "action=go, workspace=2, monitor=DP-1"},
                      {**ASKED, "args": {"action": "shutdown"}, "input": "action=shutdown"}):
            self.client.asked = [asked]
            p = self.shown()
            self.assertTrue(p["window"], asked)
            code, body, _ = self.allow(p)
            self.assertEqual((code, body["error"]["code"]), (409, "window_only"), asked)
            self.assertEqual(self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": False})[0], 200)
        self.assertEqual([c[3] for c in self.client.calls if c[0] == "reply"], [False, False, False])
        self.client.asked = [{**ASKED, "tool": "wi_memory_search", "args": {}, "input": ""}]
        p = self.shown()
        self.assertEqual(p["window"], "")
        self.assertEqual(self.allow(p)[0], 200)

    def test_a_verified_desktop_request_can_be_allowed(self):
        p = self.shown()
        self.assertEqual(p["window"], "")
        self.assertEqual(self.allow(p)[0], 200)

    def test_conversations_on_a_host_model_are_answered_in_the_window(self):
        self.configure(web_enabled=True, engine_hosts={"box": {"label": "Box", "port": 11500, "models": {"big:70b": "Big"}}})
        self.client.model = "box@big:70b"
        p = self.shown()
        self.assertIn("another host", p["window"])
        self.assertEqual((self.allow(p)[0], self.allow(p)[1]["error"]["code"]), (409, "window_only"))
        code, body, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": False, "message": "use the other one"})
        self.assertEqual((code, body["error"]["code"]), (409, "window_only"))
        code, body, _ = self.request("POST", "/api/sessions/ses_one/messages", body={"text": "hi"})
        self.assertEqual((code, body["error"]["code"]), (409, "host_only"))
        self.assertTrue(self.request("GET", "/api/sessions/ses_one")[1]["session"]["host"])
        self.assertFalse([c for c in self.client.calls if c[0] in ("reply", "send")])
        self.assertEqual(self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": False})[0], 200)
        self.client.model = "example:9b"                        # an on-device model in the same setup is answered here
        p = self.shown()
        self.assertEqual(p["window"], "")
        self.assertEqual(self.allow(p)[0], 200)

    def test_tmux_and_remote_requests_are_answered_in_the_window(self):
        for extra in ({"tool": "tmux_build", "tmux": {"pane": "%3"}}, {"tool": "wi_work", "work": {"remote": True, "label": "Cloud"}}):
            self.client.asked = [{**ASKED, **extra}]
            p = self.shown()
            code, body, _ = self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": True, "digest": p["digest"]})
            self.assertEqual((code, body["error"]["code"]), (409, "window_only"))
        self.assertFalse([c for c in self.client.calls if c[0] == "reply"])
        self.client.asked = [{**ASKED, "tool": "wi_work", "work": {"remote": False}}]
        p = self.shown()
        self.assertEqual(self.request("POST", "/api/permissions/per_one", body={"session": "ses_one", "allow": True, "digest": p["digest"]})[0], 200)


class Events(Case):
    def setUp(self):
        super().setUp()
        self.start_server()

    def open(self, token=None):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall((f"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                   f"Authorization: Bearer {token or self.server.token}\r\n\r\n").encode())
        f = s.makefile("rb")
        head = []
        while (line := f.readline()) not in (b"\r\n", b""):
            head.append(line)
        return s, f, head

    def frame(self, f):
        """One event or comment, as the lines before its blank line."""
        lines = []
        while (line := f.readline()) not in (b"\n", b""):
            lines.append(line.rstrip(b"\n"))
        return lines

    def test_sync_first_then_events_then_disconnect_closes_the_client(self):
        s, f, head = self.open()
        self.assertIn(b" 200 ", head[0])
        joined = b"".join(head).lower()
        self.assertIn(b"content-type: text/event-stream", joined)
        self.assertIn(b"cache-control: no-store", joined)
        first = json.loads(self.frame(f)[0][len(b"data: "):])
        self.assertEqual(first["type"], "sync")
        self.assertEqual(first["permissions"][0]["id"], "per_one")
        self.assertEqual(first["permissions"][0]["digest"], web.digest(ASKED))     # what the page can allow from the stream
        self.client.queue.put({"type": "permission", **ASKED})
        asked = json.loads(self.frame(f)[0][len(b"data: "):])
        self.assertEqual((asked["type"], asked["digest"]), ("permission", web.digest(ASKED)))
        self.client.queue.put({"type": "delta", "session": "ses_one", "text": "hé\nllo"})
        event = self.frame(f)
        self.assertEqual(len(event), 1)
        self.assertEqual(json.loads(event[0][len(b"data: "):])["text"], "hé\nllo")
        self.assertEqual(len(self.server.streams), 1)
        s.close()
        f.close()
        self.assertTrue(wait(lambda: self.clients and self.clients[0].closed.is_set() and not self.server.streams))

    def test_keepalive_comments_on_a_quiet_stream(self):
        with mock.patch.object(web, "KEEPALIVE", 0.2):
            s, f, _ = self.open()
            self.frame(f)
            self.assertEqual(self.frame(f), [b": keepalive"])
            s.close()

    def test_the_stream_ends_when_the_engine_goes(self):
        s, f, _ = self.open()
        self.frame(f)
        self.client.queue.put({"type": "down", "error": "The assistant engine is not answering."})
        self.assertEqual(json.loads(self.frame(f)[0][6:])["type"], "down")
        self.client.queue.put(None)
        self.assertEqual(f.read(), b"")                         # the server closed the response
        s.close()

    def test_server_shutdown_ends_open_streams(self):
        s, f, _ = self.open()
        self.frame(f)
        self.server.stop_streams()
        self.assertEqual(f.read(), b"")
        self.assertTrue(self.clients[0].closed.is_set())
        s.close()

    def test_a_stream_needs_the_token(self):
        s, f, head = self.open(token="wrong")
        self.assertIn(b" 401 ", head[0])
        s.close()
        self.assertEqual(self.clients, [])

    def test_the_engine_not_starting_is_a_json_error(self):
        self.backend.stream = mock.Mock(side_effect=WiError("paused", "Intelligence is paused.", "", UNAVAILABLE))
        code, body, _ = self.request("GET", "/api/events")
        self.assertEqual((code, body["error"]["code"]), (503, "paused"))


class Lifecycle(Case):
    def run_server(self, **kw):
        started, errors = threading.Event(), []
        holder = {}

        def ready(server):
            holder["server"] = server
            started.set()

        def target():
            try:
                web.serve(self.env, port=0, backend=web.EngineBackend(self.env, connect=self.connect, status=self.engine_status),
                          root=self.root, ready=ready, **kw)
            except BaseException as error:
                errors.append(error)
                started.set()
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        started.wait(5)
        return thread, holder.get("server"), errors

    def test_web_json_is_private_and_removed_on_shutdown(self):
        thread, server, errors = self.run_server()
        self.assertFalse(errors)
        target = self.dir / "wi" / "web.json"
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        info = json.loads(target.read_text())
        self.assertEqual(set(info), {"port", "token", "pid", "start"})
        self.assertEqual((info["port"], info["token"], info["pid"]), (server.port, server.token, os.getpid()))
        self.assertGreaterEqual(len(info["token"]), 43)         # 32 random bytes, URL-safe
        self.assertEqual(web.running(self.env), info)
        self.assertEqual(web.url(info), f"http://127.0.0.1:{server.port}/#token={server.token}")
        with self.assertRaises(WiError) as caught:              # a second server refuses while one is alive
            web.serve(self.env, port=0, backend=web.EngineBackend(self.env, connect=self.connect, status=self.engine_status), root=self.root)
        self.assertEqual(caught.exception.code, "running")
        server.shutdown()
        thread.join(5)
        self.assertFalse(target.exists())
        self.assertIsNone(web.running(self.env))

    def test_a_dead_servers_record_is_removed_before_anything_else(self):
        base = self.dir / "wi"
        base.mkdir(mode=0o700)
        (base / "web.json").write_text(json.dumps({"port": 7760, "token": "dead", "pid": 4242, "start": 1}))
        os.chmod(base / "web.json", 0o600)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            with self.assertRaises(WiError) as caught:
                web.serve(self.env, port=busy.getsockname()[1], backend=web.EngineBackend(self.env, connect=self.connect, status=self.engine_status),
                          root=self.root)
        self.assertEqual(caught.exception.code, "port_busy")
        self.assertFalse((base / "web.json").exists())

    def test_a_probe_holding_the_lock_for_a_moment_does_not_stop_a_start(self):
        real, tries = web.fcntl.flock, []

        def flock(fd, op):
            if op == web.fcntl.LOCK_EX | web.fcntl.LOCK_NB and len(tries) < 3:
                tries.append(op)
                raise BlockingIOError(11, "Resource temporarily unavailable")
            return real(fd, op)
        with mock.patch.object(web.fcntl, "flock", flock):
            thread, server, errors = self.run_server()
        self.assertFalse(errors)
        self.assertEqual(len(tries), 3)
        server.shutdown()
        thread.join(5)

    def test_each_start_gets_a_new_token(self):
        tokens = []
        for _ in range(2):
            thread, server, _ = self.run_server()
            tokens.append(server.token)
            server.shutdown()
            thread.join(5)
        self.assertNotEqual(tokens[0], tokens[1])

    def test_a_record_that_is_not_private_is_ignored(self):
        base = self.dir / "wi"
        base.mkdir(mode=0o700)
        (base / "web.json").write_text(json.dumps({"port": 7760, "token": "t", "pid": 4242, "start": 1}))
        os.chmod(base / "web.json", 0o644)
        self.assertIsNone(web.read_info(base))
        os.chmod(base / "web.json", 0o600)
        self.assertIsNotNone(web.read_info(base))
        self.assertIsNone(web.running(self.env))                # nobody holds the lock: a stale record is not a server

    def test_disabled_refuses(self):
        self.configure(web_enabled=False)
        with self.assertRaises(WiError) as caught:
            web.serve(self.env, port=0, root=self.root)
        self.assertEqual((caught.exception.code, caught.exception.exit), ("disabled", UNAVAILABLE))
        self.assertFalse((self.dir / "wi" / "web.json").exists())

    def test_stop_signals_only_a_verified_process(self):
        thread, server, _ = self.run_server()
        with mock.patch.object(web, "unit_exists", return_value=False), mock.patch.object(asks, "alive", return_value=False), \
             mock.patch.object(os, "kill") as kill:
            with self.assertRaises(WiError):
                web.stop(self.env)
            kill.assert_not_called()
        with mock.patch.object(web, "unit_exists", return_value=False), mock.patch.object(asks, "alive", return_value=True), \
             mock.patch.object(os, "kill", side_effect=lambda pid, sig: server.shutdown()) as kill:
            self.assertTrue(web.stop(self.env))
            kill.assert_called_once()
        thread.join(5)
        with mock.patch.object(web, "unit_exists", return_value=False):
            self.assertFalse(web.stop(self.env))


class Commands(Case):
    def wi(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["web", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_every_command_refuses_while_disabled(self):
        self.configure(web_enabled=False)
        for argv in (["serve"], ["serve", "--demo"], ["open"], ["url"], ["status"]):
            code, out, err = self.wi(*argv)
            self.assertEqual(code, UNAVAILABLE, argv)
            self.assertIn("not enabled", err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(self.wi("stop")[0], 0)                  # switching it off must still let it be stopped

    def test_status_and_url(self):
        code, out, _ = self.wi("status")
        self.assertEqual((code, json.loads(out)), (0, {"running": False, "port": None, "pid": None}))
        code, _, err = self.wi("url")
        self.assertEqual(code, UNAVAILABLE)
        self.assertIn("not running", err)
        with mock.patch.object(web, "running", return_value={"port": 7760, "token": "sekrit", "pid": 99, "start": 1}):
            code, out, _ = self.wi("status")
            self.assertEqual(json.loads(out), {"running": True, "port": 7760, "pid": 99})
            self.assertNotIn("sekrit", out)
            code, out, _ = self.wi("url")
            self.assertEqual(out.strip(), "http://127.0.0.1:7760/#token=sekrit")

    def test_open_substitutes_the_address_without_a_shell(self):
        self.configure(web_enabled=True, web_open=["brave", "--app={url}", "--start-fullscreen"])
        info = {"port": 7760, "token": "sekrit", "pid": 99, "start": 1}
        with mock.patch.object(web, "start", return_value=info), mock.patch("subprocess.Popen") as popen:
            code, out, _ = self.wi("open")
        self.assertEqual(code, 0)
        argv = popen.call_args.args[0]
        self.assertEqual(argv, ["brave", "--app=http://127.0.0.1:7760/#token=sekrit", "--start-fullscreen"])
        self.assertNotIn("shell", popen.call_args.kwargs)
        self.assertNotIn("sekrit", out)
        self.configure(web_enabled=True)
        with mock.patch.object(web, "start", return_value=info), mock.patch("subprocess.Popen") as popen:
            self.wi("open")
        self.assertEqual(popen.call_args.args[0], ["xdg-open", "http://127.0.0.1:7760/#token=sekrit"])
        with mock.patch.object(web, "start", return_value=info), mock.patch("subprocess.Popen", side_effect=FileNotFoundError(2, "No such file")):
            code, _, err = self.wi("open")
        self.assertEqual(code, UNAVAILABLE)
        self.assertIn("web_open", err)

    def test_start_uses_the_user_service_when_there_is_one(self):
        record = {"port": 7760, "token": "t", "pid": 99, "start": 1}
        answers = iter([None, None, record])
        with mock.patch.object(web, "running", side_effect=lambda env=None: next(answers)), mock.patch.object(web, "unit_exists", return_value=True), \
             mock.patch.object(web, "systemctl") as systemctl, mock.patch("subprocess.Popen") as popen:
            self.assertEqual(web.start(self.env), record)
        systemctl.assert_called_once_with("start")
        popen.assert_not_called()

    def test_start_spawns_a_detached_server_without_one(self):
        record = {"port": 7760, "token": "t", "pid": 99, "start": 1}
        answers = iter([None, None, record])
        with mock.patch.object(web, "running", side_effect=lambda env=None: next(answers)), mock.patch.object(web, "unit_exists", return_value=False), \
             mock.patch("subprocess.Popen") as popen:
            self.assertEqual(web.start(self.env), record)
        argv, kwargs = popen.call_args.args[0], popen.call_args.kwargs
        self.assertEqual(argv[-3:], ["wi", "web", "serve"])
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("shell", kwargs)

    def test_start_gives_up_after_waiting(self):
        with mock.patch.object(web, "running", return_value=None), mock.patch.object(web, "unit_exists", return_value=False), \
             mock.patch("subprocess.Popen"), mock.patch.object(web, "START_WAIT", 0.2):
            with self.assertRaises(WiError) as caught:
                web.start(self.env)
        self.assertEqual(caught.exception.code, "start_failed")


class Demo(Case):
    def test_the_demo_backend_serves_made_up_conversations(self):
        try:
            backend = web.DemoBackend()
        except WiError:
            self.skipTest("not a source checkout")
        self.addCleanup(backend.close)
        self.server = web.Server(0, "demo-token", backend, self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(lambda: (self.server.stop_streams(), self.server.shutdown(), self.server.server_close()))
        code, body, _ = self.request("GET", "/api/sessions")
        self.assertEqual(code, 200)
        self.assertTrue(body["sessions"])
        self.assertEqual(self.request("GET", "/api/status")[1]["engine"]["state"], "running")
        p = self.request("GET", "/api/permissions")[1]["permissions"][0]
        self.assertEqual(self.request("POST", f"/api/permissions/{p['id']}", body={"session": p["session"], "allow": True, "digest": p["digest"]})[0], 200)


if __name__ == "__main__":
    unittest.main()
