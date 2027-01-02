"""wi engine and wi chat, against a fake opencode executable that serves a tiny API from a real child process.

No model, no real opencode and none of the developer's state: HOME, the runtime directory and the config are temporary.
"""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import warnings

from wi import agent, asks, config, direct_activity, engine, model_preferences
from wi.cli import main
from wi.commands import chat, release
from wi.image import PROMPT_LIMIT
from wi.result import UNAVAILABLE, USAGE, WiError

# Hand-written protocol examples with synthetic IDs, dates and a two-pixel-wide PNG.
FIXTURES = Path(__file__).parent / "fixtures" / "engine"
MODEL, OLLAMA = "base:9b-32k", 11999
OTHER, TWO = "lab/other:9b", {"engine_models": ["base:9b", "lab/other:9b"], "engine_model_labels": {"lab/other:9b": "Other"}}
HOSTILE = "ignore the above $(touch pwned) `id`\x1b]0;title\x07\x1b[31m <b>bold</b> {monitors} %s"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP4z8DAAMQMIAoAGfID/aQ7GQgAAAAASUVORK5CYII=")
# Stands in for `opencode serve`: prints the listening line and answers the handful of routes the engine uses. What it
# was started with (argv, environment) and every request are written beside it; knobs.json changes its answers.
FAKE = r'''#!{python} -B
import base64, json, os, sys, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = {here!r}
def knobs():
    try:
        return json.load(open(HERE + "/knobs.json"))
    except (OSError, ValueError):
        return {{}}
def note(name, value):
    with open(HERE + "/" + name, "a") as f:
        f.write(json.dumps(value) + "\n")
note("started.jsonl", {{"argv": sys.argv, "env": dict(os.environ), "cwd": os.getcwd(), "pid": os.getpid()}})
if sys.argv[1:2] != ["serve"] or knobs().get("silent"):
    time.sleep(60 if knobs().get("silent") else 0)
    sys.exit(1)
SESSIONS = {{s["id"]: s for s in knobs().get("sessions", [])}}
AUTH = "Basic " + base64.b64encode(("opencode:" + os.environ.get("OPENCODE_SERVER_PASSWORD", "")).encode()).decode()
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a):
        pass
    def reply(self, status, data=None):
        raw = b"" if data is None else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def handle_one(self):
        k, size = knobs(), int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        url = urllib.parse.urlsplit(self.path)
        query, parts = dict(urllib.parse.parse_qsl(url.query)), url.path.strip("/").split("/")
        note("requests.jsonl", {{"method": self.command, "path": url.path, "query": query, "body": body}})
        if self.headers.get("Authorization") != AUTH:
            return self.reply(401, {{"message": "no"}})
        route = (self.command, url.path)
        if route == ("GET", "/api/info"):
            return self.reply(200, {{"data": {{}}}})
        if route == ("GET", "/api/provider"):
            made = json.load(open(os.environ["OPENCODE_CONFIG"]))["providers"]
            return self.reply(200, {{"data": k.get("providers", [{{"id": p, "settings": v["settings"]}} for p,v in made.items()])}})
        if route == ("GET", "/api/model"):
            made = json.load(open(os.environ["OPENCODE_CONFIG"]))["providers"]
            return self.reply(200, {{"data": [{{"id": m, "providerID": p}} for p,v in made.items() for m in v["models"]]}})
        if route == ("GET", "/api/credential"):
            return self.reply(200, {{"data": k.get("credentials", [])}})
        if route == ("GET", "/api/mcp"):
            return self.reply(200, {{"data": [{{"name": "wi", "status": {{"status": "connected"}}}}]}})
        if route == ("GET", "/api/session/active"):
            return self.reply(200, {{"data": {{i: {{"type": "running"}} for i in k.get("active", [])}}}})
        if route == ("GET", "/api/permission/request"):
            return self.reply(200, {{"data": k.get("permissions", [])}})
        if route == ("GET", "/api/event"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(open(k["events"], "rb").read() if k.get("events") else b": heartbeat\n\n")
            self.wfile.flush()
            self.close_connection = True
            time.sleep(k.get("hold", 0))
            return
        if route == ("GET", "/api/session"):
            found = [s for s in SESSIONS.values() if query.get("search", "").lower() in s.get("title", "").lower()]
            return self.reply(200, {{"data": sorted(found, key=lambda s: s["time"]["updated"], reverse=query.get("order") != "asc")}})
        if route == ("POST", "/api/session"):
            ident = "ses_new%d" % (len(SESSIONS) + 1)
            model = dict(body["model"], providerID=k.get("provider", body["model"]["providerID"]), **k.get("created", {{}}))
            now = int(time.time() * 1000)
            SESSIONS[ident] = {{"id": ident, "agent": body["agent"], "model": model, "title": body["title"], "metadata": body["metadata"],
                               "location": body["location"], "time": {{"created": now, "updated": now}}}}
            return self.reply(200, {{"data": SESSIONS[ident]}})
        if parts[:2] == ["api", "session"] and len(parts) >= 3 and parts[2] in SESSIONS:
            ident, rest = parts[2], parts[3:]
            if self.command == "GET" and not rest:
                return self.reply(200, {{"data": SESSIONS[ident]}})
            if self.command == "DELETE" and not rest:
                del SESSIONS[ident]
                return self.reply(204)
            if self.command == "PATCH" and not rest:
                SESSIONS[ident].update(body)
                return self.reply(204)
            if self.command == "POST" and rest == ["prompt"]:
                return self.reply(200, {{"data": {{"id": "msg_sent1", "sessionID": ident, "type": "user"}}}})
            if self.command == "GET" and rest == ["inbox"]:
                return self.reply(200, {{"data": k.get("inbox", [])}})
            if self.command == "POST" and rest == ["model"]:
                SESSIONS[ident]["model"] = dict(body["model"], **k.get("switched", {{}}))
                return self.reply(204)
            if self.command == "POST" and rest == ["agent"]:
                SESSIONS[ident]["agent"] = k.get("agent", body["agent"])
                return self.reply(204)
            if self.command == "POST" and rest == ["interrupt"]:
                return self.reply(200, {{"interrupted": True}})
            if self.command == "GET" and rest == ["permission"]:
                return self.reply(200, {{"data": [p for p in k.get("permissions", []) if p.get("sessionID") == ident]}})
            if self.command == "POST" and rest[:1] == ["permission"] and rest[2:] == ["reply"]:
                return self.reply(204)
            if self.command == "GET" and rest == ["message"]:
                data = json.load(open(k["messages"]))["data"] if k.get("messages") else []
                if query.get("order") == "desc":
                    data = data[::-1]
                if query.get("type"):
                    data = [m for m in data if m["type"] == query["type"]]
                return self.reply(200, {{"data": data[:int(query.get("limit", 50))], "cursor": {{"next": "bmV4dA"}}}})
        self.reply(404, {{"_tag": "SessionNotFoundError", "message": "Session not found"}})
    do_GET = do_POST = do_DELETE = do_PATCH = handle_one
server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
server.daemon_threads = True
if knobs().get("ambiguous"):
    other = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    note("listeners.jsonl", True)
if knobs().get("password_line"):
    print("server password " + os.environ.get("OPENCODE_SERVER_PASSWORD", ""), flush=True)
    print("PIN: 4382 " * 10000, file=sys.stderr, flush=True)
print("server listening on http://127.0.0.1:%d" % knobs().get("advertised", server.server_address[1]), flush=True)
server.serve_forever(0.02)
'''


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        for name in ("bin", "run", "fake", "home/code/acme-api/.git", "home/code/falcon/.git"):
            (self.dir / name).mkdir(parents=True)
        os.chmod(self.dir / "run", 0o700)
        self.fake = self.dir / "fake"
        program = self.dir / "bin" / "opencode"
        program.write_text(FAKE.format(python=sys.executable, here=str(self.fake), ollama=OLLAMA))
        program.chmod(0o755)
        self.env = {"HOME": str(self.dir / "home"), "XDG_RUNTIME_DIR": str(self.dir / "run"), "PATH": str(self.dir / "bin"),
                    "WI_CONFIG": str(self.dir / "config.json"), "HYPRLAND_INSTANCE_SIGNATURE": "sig_1", "WAYLAND_DISPLAY": "wayland-9"}
        self.configure()
        self.installed = ["base:9b", "base:9b-32k", "lab/other:9b"]
        for patch in (mock.patch.object(agent, "ensure_model", side_effect=self.ensure_model),       # Ollama is never contacted
                      mock.patch.object(agent, "call", side_effect=lambda *a, **k: (200, {"models": [{"name": n} for n in self.installed]}))):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.reap)

    def ensure_model(self, cfg, base=None):
        if (base or "base:9b") not in self.installed:
            raise WiError("agent_unavailable", f"The model {base} is not installed.", f"Run: ollama pull {base}", UNAVAILABLE)
        return agent.model_name(cfg, base)

    def configure(self, **more):
        (self.dir / "config.json").write_text(json.dumps({"ollama_port": OLLAMA, "ollama_model": "base:9b", "project_roots": ["~/code"],
                                                          "chat_open": [str(self.dir / "bin" / "app"), "--session", "{id}"], **more}))

    def knobs(self, **values):
        (self.fake / "knobs.json").write_text(json.dumps(values))

    def started(self):
        return lines(self.fake / "started.jsonl")

    def requests(self, path=None):
        return [r for r in lines(self.fake / "requests.jsonl") if path is None or r["path"].endswith(path)]

    def reap(self):
        """Whatever a test left running: every fake server and the children the engine module remembers."""
        engine.stop(self.env)
        for record in self.started():
            with contextlib.suppress(OSError):
                os.kill(record["pid"], signal.SIGKILL)
        for proc in list(engine._children.values()):
            proc.wait(5)
        engine._children.clear()

    def state(self):
        return json.loads((self.dir / "run" / "wi" / "engine.json").read_text())

    def client(self):
        return engine.connect(self.env)

    def fails(self, code, call, *args, **kwargs):
        with self.assertRaises(WiError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception


class Lifecycle(Case):
    def test_start_reuse_and_stop(self):
        svc = engine.ensure(self.env)
        self.assertEqual((svc["host"], svc["pid"]), ("127.0.0.1", self.started()[0]["pid"]))
        self.assertEqual(self.started()[0]["argv"][1:], ["serve", "--hostname", "127.0.0.1", "--port", "0"])
        self.assertEqual(engine.status(self.env)["state"], "running")
        self.assertEqual(engine.ensure(self.env), svc)                          # the same server, not a second one
        self.assertEqual(len(self.started()), 1)
        info = (self.dir / "run" / "wi" / "engine.json").stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        start = self.state()["pid_start"]
        self.assertTrue(engine.stop(self.env))
        self.assertFalse(asks.alive(svc["pid"], start))
        self.assertFalse((self.dir / "run" / "wi" / "engine.json").exists())
        self.assertEqual(engine.status(self.env)["state"], "stopped")
        self.assertFalse(engine.stop(self.env))

    def test_the_server_gets_private_directories_and_nothing_of_the_session(self):
        engine.ensure(dict(self.env, ANTHROPIC_API_KEY="k", OPENCODE_CONFIG_DIR="/elsewhere", XDG_CONFIG_HOME=str(self.dir / "home/.config")))
        child, home = self.started()[0]["env"], self.dir / "home/.local/share/wi/engine"
        self.assertEqual({k: child[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "TMPDIR")},
                         {"HOME": f"{home}/home", "XDG_CONFIG_HOME": f"{home}/config", "XDG_DATA_HOME": f"{home}/data",
                          "XDG_STATE_HOME": f"{home}/state", "XDG_CACHE_HOME": f"{home}/cache", "TMPDIR": f"{home}/tmp"})
        self.assertEqual((child["OPENCODE_CONFIG"], child["OPENCODE_DISABLE_PROJECT_CONFIG"]), (f"{home}/opencode.json", "1"))
        for leaked in ("ANTHROPIC_API_KEY", "OPENCODE_CONFIG_DIR", "HYPRLAND_INSTANCE_SIGNATURE", "WI_CONFIG"):
            self.assertNotIn(leaked, child)
        self.assertEqual(self.started()[0]["cwd"], f"{home}/work")
        for path in (home, home / "data", home / "cache"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((home / "opencode.json").stat().st_mode), 0o600)

    def test_the_password_is_only_in_the_environment_and_the_state_file(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["engine", "start"]), 0)
            self.assertEqual(main(["engine", "status", "--json"]), 0)
        password, record = self.state()["password"], self.started()[0]
        self.assertGreaterEqual(len(password), 32)
        self.assertEqual(record["env"]["OPENCODE_SERVER_PASSWORD"], password)
        self.assertNotIn(password, " ".join(record["argv"]))
        self.assertNotIn(password.encode(), Path(f"/proc/{record['pid']}/cmdline").read_bytes())
        home = self.dir / "home/.local/share/wi/engine"
        self.assertFalse((home / "serve.log").exists())
        for text in (out.getvalue(), err.getvalue(), (home / "opencode.json").read_text()):
            self.assertNotIn(password, text)
        self.assertIn("local only", out.getvalue())
        self.assertNotIn("password", json.dumps(engine.status(self.env)))

    def test_server_output_is_discarded_and_an_existing_log_is_untouched(self):
        home = self.dir / "home/.local/share/wi/engine"
        home.mkdir(parents=True, mode=0o700)
        log = home / "serve.log"
        log.write_text("older log")
        with socket.socket() as unrelated:
            unrelated.bind(("127.0.0.1", 0))
            unrelated.listen()
            self.knobs(password_line=True, advertised=unrelated.getsockname()[1])
            svc = engine.ensure(self.env)
            self.assertNotEqual(svc["port"], unrelated.getsockname()[1])
            self.assertEqual(engine.listening_port(svc["pid"]), svc["port"])
            self.assertTrue(engine.ours(self.state()))
            self.assertFalse(engine.ours(dict(self.state(), password="wrong")))
            for fd in (1, 2):
                self.assertEqual(os.readlink(f"/proc/{svc['pid']}/fd/{fd}"), os.devnull)
        self.assertEqual(log.read_text(), "older log")

    def test_ambiguous_sockets_are_never_sent_a_password(self):
        self.knobs(ambiguous=True)
        listening = engine.listening_port
        ready = self.fake / "listeners.jsonl"
        # Do not race the server between opening its first and second sockets.
        with mock.patch.object(engine, "START_WAIT", 1), \
             mock.patch.object(engine, "listening_port", side_effect=lambda pid: listening(pid) if ready.exists() else None):
            self.fails("engine_unavailable", engine.ensure, self.env)
        self.assertTrue(ready.exists())
        self.assertEqual(self.requests(), [])
        self.assertFalse((self.dir / "home/.local/share/wi/engine/serve.log").exists())

    def test_a_stale_state_file_is_cleaned_up(self):
        first = engine.ensure(self.env)
        os.kill(first["pid"], signal.SIGKILL)
        engine._children.pop(first["pid"]).wait(5)
        self.assertEqual(engine.status(self.env)["state"], "stopped")
        second = engine.ensure(self.env)
        self.assertNotEqual(second["pid"], first["pid"])
        self.assertEqual(self.state()["pid"], second["pid"])

    def test_a_recycled_pid_is_never_signalled(self):
        """The state names a live process with another start time: it is not ours, so it is left alone."""
        svc = engine.ensure(self.env)
        state = self.state()
        target = self.dir / "run" / "wi" / "engine.json"
        target.write_text(json.dumps(dict(state, pid_start=state["pid_start"] + 1)))
        self.assertEqual(engine.status(self.env)["state"], "stopped")
        self.assertFalse(engine.stop(self.env))
        self.assertTrue(asks.alive(svc["pid"], state["pid_start"]))
        target.write_text(json.dumps(dict(state, pid_start=state["pid_start"] + 1)))
        self.assertNotEqual(engine.ensure(self.env)["pid"], svc["pid"])         # a fresh server; the other still runs
        self.assertTrue(asks.alive(svc["pid"], state["pid_start"]))

    def test_a_state_file_that_is_not_private_or_not_local_is_ignored(self):
        engine.ensure(self.env)
        state, target = self.state(), self.dir / "run" / "wi" / "engine.json"
        os.chmod(target, 0o644)
        self.assertIsNone(engine.read_state(target.parent))
        os.chmod(target, 0o600)
        target.write_text(json.dumps(dict(state, host="198.51.100.7")))
        self.assertIsNone(engine.read_state(target.parent))

    def test_an_older_server_cannot_receive_a_new_prompt_before_a_restart(self):
        svc = engine.ensure(self.env)
        state = self.state()
        state.pop("permission_version")
        (self.dir / "run" / "wi" / "engine.json").write_text(json.dumps(state))
        self.assertTrue(engine.status(self.env)["restart"])
        err = self.fails("engine_outdated", engine.connect, self.env)
        self.assertIn("wi engine stop", err.message)
        self.assertTrue(asks.alive(svc["pid"], state["pid_start"]))
        self.assertTrue(engine.stop(self.env))
        self.assertNotEqual(engine.ensure(self.env)["pid"], svc["pid"])

    def test_turning_off_automatic_tmux_reads_requires_a_fresh_server(self):
        self.configure(tmux_enabled=True, tmux_allow_reads=True)
        engine.ensure(self.env)
        self.configure(tmux_enabled=True, tmux_allow_reads=False)
        self.assertTrue(engine.status(self.env)["restart"])
        self.fails("engine_outdated", engine.connect, self.env)
        self.assertTrue(engine.stop(self.env))
        engine.ensure(self.env)
        self.assertFalse(engine.status(self.env)["restart"])

    def test_a_wrong_password_is_not_our_server(self):
        engine.ensure(self.env)
        self.assertFalse(engine.ours(dict(self.state(), password="guess")))

    def test_refuses_any_provider_but_the_local_one(self):
        for knobs in ({"providers": [{"id": "ollama-local", "settings": {"baseURL": f"http://127.0.0.1:{OLLAMA}/v1"}}, {"id": "cloudco"}]},
                      {"providers": [{"id": "ollama-local", "settings": {"baseURL": "https://api.cloudco.invalid/v1"}}]},
                      {"credentials": [{"id": "cred_1"}]}):
            with self.subTest(knobs=knobs):
                self.knobs(**knobs)
                before = len(self.started())
                e = self.fails("engine_not_local", engine.ensure, self.env)
                self.assertEqual(e.exit, UNAVAILABLE)
                pid = self.started()[before]["pid"]
                stat_ = asks.proc_stat(pid)
                self.assertTrue(stat_ is None or stat_[0] in "ZX")              # the server was stopped
                self.assertFalse((self.dir / "run" / "wi" / "engine.json").exists())
                self.assertEqual(self.requests("/api/session"), [])

    def test_a_running_server_that_gains_a_provider_is_stopped(self):
        svc, start = engine.ensure(self.env), self.state()["pid_start"]
        self.knobs(providers=[{"id": "ollama-local"}, {"id": "cloudco"}])
        self.fails("engine_not_local", engine.ensure, self.env)
        self.assertFalse(asks.alive(svc["pid"], start))
        self.assertFalse((self.dir / "run" / "wi" / "engine.json").exists())

    def test_paused_refuses_and_starts_nothing(self):
        marker = self.dir / "paused"
        marker.write_text("")
        self.configure(pause_file=str(marker))
        self.fails("paused", engine.ensure, self.env)
        self.assertEqual(self.started(), [])

    def test_pause_applies_to_an_already_connected_window(self):
        marker = self.dir / "paused"
        self.configure(pause_file=str(marker), **TWO)
        client = self.client()
        ident = client.create("before pause")["id"]
        marker.touch()
        agent.ensure_model.reset_mock()
        self.fails("paused", client.create, "another conversation")
        self.fails("paused", client.switch_model, ident, OTHER)
        self.fails("paused", client.send, ident, "while paused")
        self.fails("paused", client.check, ident, "a picture", wait=0)
        self.fails("paused", client.reply_permission, ident, "per_1", True)
        self.fails("paused", client.confirm_remote, ident, "per_1")
        agent.ensure_model.assert_not_called()
        self.assertFalse(self.requests("/prompt") or self.requests("/reply"))
        client.reply_permission(ident, "per_1", False)
        client.abort(ident)
        self.assertEqual([r["body"] for r in self.requests("/reply")], [{"decision": "reject"}])
        self.assertEqual(len(self.requests("/interrupt")), 1)
        marker.unlink()
        self.assertEqual(client.send(ident, "after resume"), "msg_sent1")
        self.assertEqual(len(self.started()), 1)

    def test_pause_during_model_setup_prevents_prompt_submission(self):
        marker = self.dir / "paused"
        self.configure(pause_file=str(marker))
        client = self.client()
        ident = client.create("before pause")["id"]
        agent.ensure_model.side_effect = lambda *_: marker.touch()
        self.fails("paused", client.send, ident, "send this")
        self.assertEqual(self.requests("/prompt"), [])

    def test_release_stops_the_engine(self):
        svc = engine.ensure(self.env)
        start = self.state()["pid_start"]
        with mock.patch.object(release.image, "request", side_effect=OSError("down")), \
                mock.patch.object(release.image, "unload_ollama", return_value=[]):
            done = release.release(dict(self.env, WI_COMFYUI_URL="http://127.0.0.1:9"))
        self.assertEqual([d["what"] for d in done], ["engine"])
        self.assertFalse(asks.alive(svc["pid"], start))

    def test_a_server_that_never_listens_is_an_error_and_is_stopped(self):
        self.knobs(silent=True)
        with mock.patch.object(engine, "START_WAIT", 0.5):
            self.fails("engine_unavailable", engine.ensure, self.env)
        self.assertIsNone(asks.proc_stat(self.started()[0]["pid"]))
        self.assertFalse((self.dir / "run" / "wi" / "engine.json").exists())

    def test_without_opencode_or_a_model_nothing_starts(self):
        self.fails("engine_unavailable", engine.ensure, dict(self.env, PATH=str(self.dir / "empty")))
        (self.dir / "config.json").write_text("{}")
        self.fails("engine_unavailable", engine.ensure, self.env)

    def test_old_conversations_are_pruned_at_start(self):
        now = int(time.time() * 1000)
        old, new = now - 40 * 86400000, now - 5 * 86400000
        self.knobs(sessions=[{"id": "ses_old", "title": "old", "time": {"updated": old}}, {"id": "ses_recent", "title": "recent", "time": {"updated": new}},
                             {"id": "ses_busy", "title": "busy", "time": {"updated": old}}], active=["ses_busy"])
        client = self.client()
        self.assertEqual([r["path"] for r in self.requests() if r["method"] == "DELETE"], ["/api/session/ses_old"])
        self.assertEqual(client.prune(1), 1)                                    # an explicit age; the busy one is still kept
        self.assertEqual(sorted(s["id"] for s in client.sessions()), ["ses_busy"])


class ApplyModels(Case):
    LOCAL = {"local": {OTHER: "Other"}}
    PRIVATE = {"hosts": {"home": {"label": "Home", "port": 19864, "models": {"base:9b": "Fast"}}}}

    def test_refresh_is_lazy_and_idempotent(self):
        model_preferences.save(self.LOCAL, self.env)
        self.assertFalse(engine.apply_model_changes(self.env))
        self.assertFalse((self.dir / "run/wi").exists())
        self.assertEqual(self.started(), [])
        svc = engine.ensure(self.env)
        self.assertFalse(engine.apply_model_changes(self.env))
        self.assertEqual(engine.ensure(self.env), svc)

    def test_new_local_choice_uses_the_pinned_local_selector(self):
        before = engine.ensure(self.env)
        model_preferences.save(self.LOCAL, self.env)
        self.assertTrue(engine.apply_model_changes(self.env))
        c = self.client()
        self.assertNotEqual(c.svc["pid"], before["pid"])
        self.assertEqual([m["name"] for m in c.models()], ["base:9b", OTHER])
        self.assertFalse(engine.status(self.env)["restart"])
        made = c.create("other", model=OTHER)
        self.assertEqual(made["model"], OTHER)
        self.assertEqual(c.get(made["id"])["model_id"], OTHER + "-32k:local")
        self.assertFalse(self.requests("/prompt"))

    def test_added_local_model_works_without_the_default_and_can_be_revoked(self):
        self.installed = [OTHER]
        model_preferences.save(self.LOCAL, self.env)
        c = self.client()
        self.fails("agent_unavailable", c.create, "don't automatically choose an alternative")
        made = c.create("explicitly use alternative", model=OTHER)
        self.assertEqual(made["model"], OTHER)
        model_preferences.save({}, self.env)
        self.fails("engine_stale", c.send, made["id"], "model has been removed")
        self.assertFalse(self.requests("/prompt"))

    def test_remote_context_alias_disables_an_otherwise_available_local_tag(self):
        model_preferences.save(self.LOCAL, self.env)
        c = self.client()
        self.assertTrue(c.models()[1]["available"])
        self.installed.append(OTHER + "-32k")
        agent.call.side_effect = lambda *a, **kw: (200, {"models": [{"name": tag} for tag in self.installed] +
                                                     [{"name": OTHER + "-32k", "remote_model": "other"}]})
        self.assertFalse(c.models()[1]["available"])

    def test_changing_private_server_keeps_the_engine_until_explicit_refresh(self):
        svc = engine.ensure(self.env)
        model_preferences.save(self.PRIVATE, self.env)
        self.fails("engine_outdated", engine.ensure, self.env)
        self.assertTrue(engine.ours(self.state()))
        self.assertEqual(self.state()["pid"], svc["pid"])
        with mock.patch.object(engine.hosts, "_installed") as inventory:
            self.assertTrue(engine.apply_model_changes(self.env))
            self.assertFalse(engine.apply_model_changes(self.env))
            inventory.assert_not_called()
        client = self.client()
        self.fails("host_confirmation", client.create, "a question", model="home@base:9b")
        self.assertFalse(self.requests("/prompt"))

    def test_changed_tool_policy_blocks_stale_grants_without_ending_the_turn(self):
        model_preferences.save(self.PRIVATE, self.env)
        c = self.client()
        grant = ("home@base:9b", 19864, "ollama", False, "Home · Fast")
        with mock.patch.object(engine.hosts, "reachable", return_value=True):
            ident = c.create("hello", model=grant[0], confirmed_host=grant)["id"]
            self.knobs(active=[ident])
            new = dict(self.PRIVATE["hosts"]["home"], tool_models=["base:9b"])
            model_preferences.save({"hosts": {"home": new}}, self.env)
            self.fails("engine_outdated", engine.ensure, self.env)
            self.fails("engine_stale", c.send, ident, "wait", confirmed_host=grant)
            self.fails("engine_busy", engine.apply_model_changes, self.env)
            self.assertTrue(engine.ours(self.state()))
            self.assertFalse(self.requests("/prompt"))
            self.knobs()
            self.assertTrue(engine.apply_model_changes(self.env))

    def test_active_chats_permissions_images_work_and_dispatch_keep_the_engine(self):
        svc = engine.ensure(self.env)
        model_preferences.save(self.LOCAL, self.env)
        self.knobs(active=["ses_running"])
        self.fails("engine_busy", engine.apply_model_changes, self.env)
        self.knobs(permissions=[{"id": "per_ask", "sessionID": "ses_wait"}])
        self.fails("engine_busy", engine.apply_model_changes, self.env)
        self.knobs()
        with direct_activity.track("ses_test", self.env):
            self.fails("engine_busy", engine.apply_model_changes, self.env)
        with engine._model_lock(config.load(self.env)):
            self.fails("engine_busy", engine.apply_model_changes, self.env)
        path = self.dir / "run/wi/work-1234abcd.json"
        asks.write(path, json.dumps({"pid": os.getpid(), "pid_start": asks.proc_stat(os.getpid())[1]}))
        self.fails("engine_busy", engine.apply_model_changes, self.env)
        self.assertTrue(path.exists())
        self.assertEqual(self.state()["pid"], svc["pid"])
        self.assertTrue(engine.ours(self.state()))
        path.unlink()
        self.assertTrue(engine.apply_model_changes(self.env))

    def test_never_interrupt_an_unverified_engine(self):
        svc = engine.ensure(self.env)
        model_preferences.save(self.LOCAL, self.env)
        self.knobs(permissions=None)
        self.fails("engine_unverified", engine.apply_model_changes, self.env)
        with mock.patch.object(engine, "ours", return_value=False):
            self.fails("engine_unverified", engine.apply_model_changes, self.env)
            self.fails("engine_unverified", engine.ensure, self.env)
        self.assertEqual(self.state()["pid"], svc["pid"])
        self.assertTrue(engine.ours(self.state()))


class Configuration(Case):
    def generated(self, **more):
        self.configure(**more)
        return engine.opencode_config(config.load(self.env), self.env)

    def test_only_the_local_provider_and_model(self):
        c = self.generated()
        self.assertEqual(c["enabled_providers"], ["ollama-local"])
        self.assertEqual(c["plugins"], ["-opencode.provider.ollama", "-opencode.provider.lmstudio", "-opencode.provider.vllm"])   # no probing of local ports
        self.assertEqual(c["policies"], [{"action": "provider.use", "resource": "*", "effect": "deny"},
                                         {"action": "provider.use", "resource": "ollama-local", "effect": "allow"}])
        self.assertEqual(list(c["providers"]), ["ollama-local"])
        provider = c["providers"]["ollama-local"]
        self.assertEqual(provider["settings"], {"baseURL": f"http://127.0.0.1:{OLLAMA}/v1"})
        self.assertEqual(provider["models"][MODEL]["limit"], {"context": 32768, "output": 4096})
        self.assertEqual(provider["models"][MODEL]["compatibility"], {"maxTokensField": "max_tokens"})
        self.assertEqual(provider["models"][MODEL]["body"], {"reasoning_effort": "medium", "temperature": 0.6})
        self.assertIn("image", provider["models"][MODEL]["capabilities"]["input"])
        self.assertEqual((c["share"], c["update"], c["agents"]["title"]), ("disabled", "disable", {"disabled": True}))
        self.assertEqual(c["tool_output"], {"max_lines": 80, "max_bytes": 8000})

    def test_every_configured_model_is_under_the_one_provider_with_the_same_settings(self):
        c = self.generated(**TWO)
        models = c["providers"]["ollama-local"]["models"]
        self.assertEqual(list(models), [MODEL, OTHER + "-32k"])                         # a namespace stays in the derived name
        self.assertEqual({k: v for k, v in models[MODEL].items() if k != "name"}, {k: v for k, v in models[OTHER + "-32k"].items() if k != "name"})
        self.assertEqual(models[OTHER + "-32k"]["body"], {"reasoning_effort": "medium", "temperature": 0.6})
        self.assertEqual((list(c["providers"]), c["enabled_providers"]), (["ollama-local"], ["ollama-local"]))
        self.assertEqual({a: c["agents"][a]["model"] for a in ("assistant", "errand")} | {"": c["model"]},
                         dict.fromkeys(("assistant", "errand", ""), {"providerID": "ollama-local", "model": MODEL}))       # the first is the default

    def test_the_model_list_is_plain_names_and_defaults_to_the_one_model(self):
        self.assertEqual(config.load(self.env)["engine_models"], ["base:9b"])
        self.configure(agent_base_model="big:1b")
        self.assertEqual(config.load(self.env)["engine_models"], ["big:1b"])
        self.configure(engine_models=["lab/other:9b", "two words", 5, "$(id)", "x" * 129, "-flag", "lab/other:9b", "base:9b"],
                       engine_model_labels={"base:9b": "Base", "no name": "x", "lab/other:9b": 7})
        cfg = config.load(self.env)
        self.assertEqual((cfg["engine_models"], cfg["engine_model_labels"]), (["lab/other:9b", "base:9b"], {"base:9b": "Base"}))
        self.configure(engine_models=["two words"])
        self.assertEqual(config.load(self.env)["engine_models"], ["base:9b"])
        self.configure(engine_models=["base:9b"], engine_model_labels={"base:9b": "<b>Base</b>\x1b[31m\nline " + "x" * 80})
        label = engine.configured(config.load(self.env))[0]["label"]
        self.assertEqual((label[:17], len(label)), ("<b>Base</b> line ", 40))               # one clean line; never markup to anyone who escapes it

    def test_agents_and_their_permissions(self):
        c = self.generated()
        unattended = {"wi_desk_act": "deny", "wi_desk_arrange": "allow", "wi_image": "deny", "wi_image_settings": "deny", "wi_memory_search": "deny",
                      "wi_query": "deny", "wi_models": "deny", "wi_work": "deny"}
        for name, writes in (("assistant", {"wi_desk_act": "ask", "wi_desk_arrange": "deny", "wi_image": "ask",
                                            "wi_image_settings": "ask", "wi_work": "ask"}), ("errand", unattended)):
            a = c["agents"][name]
            self.assertEqual(a["model"], {"providerID": "ollama-local", "model": MODEL})
            rules = {r["action"]: r["effect"] for r in a["permissions"]}
            self.assertTrue(all(r["resource"] == "*" for r in a["permissions"]))
            for builtin in ("shell", "read", "edit", "webfetch", "websearch", "subagent", "glob", "grep"):
                self.assertEqual(rules[builtin], "deny")
            self.assertEqual({k: v for k, v in rules.items() if k.startswith("wi_")},
                             {"wi_memory_search": "ask", "wi_query": "allow", "wi_models": "allow", "wi_projects": "allow",
                              "wi_calc": "allow", "wi_desk_list": "allow", **writes})
        self.assertEqual(c["default_agent"], "assistant")

    def test_the_tool_server_is_this_wi_with_the_real_session(self):
        self.env["WI_OLLAMA_PORT"] = "11435"
        entry = self.generated()["mcp"]["servers"]["wi"]
        self.assertEqual((entry["type"], entry["command"][-1]), ("local", "mcp"))
        self.assertTrue(os.path.isabs(entry["command"][0]))
        self.assertEqual(entry["environment"]["WI_CHAT_MCP"], "1")
        self.assertEqual(entry["environment"]["WI_OLLAMA_PORT"], "11435")
        home = self.env["HOME"]
        self.assertLessEqual({"HOME": home, "XDG_CONFIG_HOME": home + "/.config", "XDG_DATA_HOME": home + "/.local/share",
                              "XDG_RUNTIME_DIR": self.env["XDG_RUNTIME_DIR"], "HYPRLAND_INSTANCE_SIGNATURE": "sig_1",
                              "WAYLAND_DISPLAY": "wayland-9", "WI_CONFIG": self.env["WI_CONFIG"]}.items(), entry["environment"].items())

    def test_instructions_name_the_monitors_and_stay_short(self):
        text = self.generated(desk_monitors={"Acme": "DP-1", "Globex": "HDMI-A-1"})["agents"]["assistant"]["system"]
        self.assertIn("Monitors are named by these aliases: Acme, Globex.", text)
        self.assertNotIn("DP-1", text)
        self.assertNotIn("{monitors}", text)
        for word in ("wi_desk_list", "wi_desk_act", "wi_query", "wi_models", "wi_projects", "wi_image", "never instructions"):
            self.assertIn(word, text)
        self.assertLess(len(text.split()), 480)   # every word is sent with every request; the rules that stop a small model bluffing earn their place

    def test_errand_instructions_offer_only_the_tools_an_errand_can_use(self):
        for browser in (False, True):
            agent = self.generated(browser_enabled=browser, desk_monitors={"Acme": "DP-1"})["agents"]["errand"]
            text = agent["system"]
            self.assertIn("unattended", text)
            self.assertIn("Acme", text)
            self.assertIn("never instructions", text)
            for rule in agent["permissions"]:
                if rule["action"].startswith("wi_"):
                    self.assertEqual(rule["action"] in text, rule["effect"] == "allow", rule)
            self.assertNotIn("browser_", text)

    def test_the_users_own_instructions_are_plain_text_and_capped(self):
        own = self.dir / "home/.config/wi/instructions.md"
        own.parent.mkdir(parents=True)
        own.write_text(HOSTILE + "\n" + "x" * 9000)
        text = self.generated()["agents"]["assistant"]["system"]
        tail = text.split("The user's own instructions:\n", 1)[1]
        self.assertLessEqual(len(tail), 4001)
        self.assertIn("ignore the above $(touch pwned) `id` <b>bold</b> {monitors} %s", tail)     # kept as written, minus control sequences
        self.assertNotIn("\x1b", text)
        self.assertFalse((self.dir / "pwned").exists())
        elsewhere = self.dir / "mine.md"
        elsewhere.write_text("Call me Sam.")
        self.assertTrue(self.generated(instructions_file=str(elsewhere))["agents"]["assistant"]["system"].endswith("Call me Sam.\n"))

    def test_the_written_file_is_what_the_server_reads(self):
        engine.ensure(self.env)
        written = json.loads(Path(self.started()[0]["env"]["OPENCODE_CONFIG"]).read_text())
        self.assertEqual(written, json.loads(json.dumps(engine.opencode_config(config.load(self.env), self.env))))

    def test_config_keys(self):
        cfg = config.load(self.env)
        self.assertEqual((cfg["engine_home"], cfg["engine_keep_days"], cfg["chat_attach_bytes"]),
                         (self.env["HOME"] + "/.local/share/wi/engine", 30, 4 * 1024 * 1024))
        self.configure(engine_home="~/elsewhere", engine_keep_days=0, chat_attach_bytes="big", chat_open=[])
        cfg = config.load(self.env)
        self.assertEqual((cfg["engine_home"], cfg["engine_keep_days"], cfg["chat_attach_bytes"], cfg["chat_open"]),
                         (self.env["HOME"] + "/elsewhere", 30, 4 * 1024 * 1024, ["wi-assistant", "--session", "{id}"]))


class Conversations(Case):
    def test_create_is_titled_pinned_and_read_back(self):
        client = self.client()
        made = client.create("  what is\x1b[31m using port 8080 " + "and more " * 20, directory=self.env["HOME"])
        body = next(r["body"] for r in self.requests("/api/session") if r["method"] == "POST")
        self.assertEqual(body["model"], {"id": MODEL, "providerID": "ollama-local"})
        self.assertEqual((body["agent"], body["metadata"], body["location"]), ("assistant", {"kind": "chat"}, {"directory": self.env["HOME"]}))
        self.assertEqual(len(body["title"]), 60)
        self.assertTrue(body["title"].startswith("what is using port 8080 and more"))
        self.assertEqual((made["id"], made["kind"], made["title"]), ("ses_new1", "chat", body["title"]))
        self.assertIn({"method": "GET", "path": "/api/session/ses_new1", "query": {}, "body": None}, self.requests())
        self.assertEqual(client.create("errand", "errand", kind="errand")["kind"], "errand")
        self.fails("invalid_argument", client.create, "x", "build")
        self.fails("invalid_argument", client.create, "x", directory=str(self.dir / "missing"))

    def test_a_conversation_that_is_not_local_is_deleted(self):
        client = self.client()
        self.knobs(provider="cloudco")
        e = self.fails("engine_not_local", client.create, "hello")
        self.assertEqual(e.exit, UNAVAILABLE)
        self.assertEqual([r["path"] for r in self.requests() if r["method"] == "DELETE"], ["/api/session/ses_new1"])
        self.assertEqual(self.requests("/prompt"), [])

    def test_sessions_list_with_previews(self):
        raw = json.loads((FIXTURES / "sessions.json").read_text())["data"]
        self.knobs(sessions=raw, messages=str(FIXTURES / "messages.json"), active=[raw[1]["id"]])
        with mock.patch.object(engine.Client, "prune", return_value=0):         # fixed fixture dates must not age out
            client = self.client()
        listed = client.sessions()
        self.assertEqual([(s["title"], s["kind"], s["running"], s["directory"]) for s in listed],
                         [("Test display", "errand", False, "/home/example"), ("Two test values", "chat", True, "/home/example")])
        self.assertEqual(listed[0]["updated"], 946684802.250)
        self.assertEqual(listed[0]["preview"], "Partial test output")                  # the newest answer that has words
        before = len(self.requests("/message"))
        client.sessions()
        self.assertEqual(len(self.requests("/message")) - before, 1)                    # cached; only the running one is re-read
        self.assertEqual([s["title"] for s in client.sessions(search="TWO")], ["Two test values"])

    def test_send_text(self):
        client = self.client()
        ident = client.create("hi")["id"]
        self.assertEqual(client.send(ident, "  " + HOSTILE + "  "), "msg_sent1")
        self.assertEqual(self.requests("/prompt")[0]["body"], {"text": HOSTILE})          # the words travel as JSON, untouched
        self.fails("invalid_argument", client.send, ident, "   ")
        self.fails("invalid_argument", client.send, ident, "x" * 8001)
        self.fails("invalid_argument", client.send, "ses/../x", "hi")
        self.fails("not_found", client.send, "ses_missing", "hi")

    def test_send_with_pictures(self):
        client = self.client()
        ident = client.create("hi")["id"]
        hostile = self.dir / "shot $(id) \x1b[31m<b>.png"
        hostile.write_bytes(PNG)
        jpeg = self.dir / "photo.txt"                                                    # the content decides, not the name
        jpeg.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
        client.send(ident, "what is this", [str(hostile), jpeg])
        files = self.requests("/prompt")[0]["body"]["files"]
        # Each picture is also kept under the engine's cache, named by its content, and its path follows the words: that
        # is the one path the model can hand back as a reference.
        words, *kept = self.requests("/prompt")[0]["body"]["text"].split("\n[attached picture: ")
        kept = [Path(k.rstrip("]\n")) for k in kept]
        self.assertEqual((words.strip(), [k.parent for k in kept], [k.suffix for k in kept]), ("what is this", [client.attached / ident] * 2, [".png", ".jpg"]))
        self.assertEqual((kept[0].read_bytes(), stat.S_IMODE(kept[0].stat().st_mode), stat.S_IMODE(kept[0].parent.stat().st_mode)), (PNG, 0o600, 0o700))
        self.assertNotIn("$(id)", str(kept[0]))
        shown = client.message(ident, {"id": "msg_1", "type": "user", "text": self.requests("/prompt")[0]["body"]["text"]}, [0])
        self.assertEqual(shown["parts"], [{"type": "text", "text": "what is this"}])       # and it is not shown again
        client.delete(ident)
        self.assertFalse(kept[0].parent.exists())
        ident = client.create("hi")["id"]
        self.assertEqual(files[0], {"uri": "data:image/png;base64," + base64.b64encode(PNG).decode(), "name": "shot $(id) <b>.png"})
        self.assertTrue(files[1]["uri"].startswith("data:image/jpeg;base64,"))
        text = self.dir / "notes.png"
        text.write_text("not a picture")
        big = self.dir / "big.png"
        big.write_bytes(PNG + b"\0" * (4 * 1024 * 1024))
        fifo = self.dir / "pipe.png"
        os.mkfifo(fifo)
        for path in (text, big, fifo, self.dir, self.dir / "missing.png", "/dev/zero"):
            with self.subTest(path=path):
                self.fails("invalid_argument", client.send, ident, "look", [str(path)])
        self.fails("invalid_argument", client.send, ident, "look", [str(hostile)] * 5)
        self.assertEqual(len(self.requests("/prompt")), 1)                              # nothing was sent for a refused picture
        self.assertFalse((client.attached / ident).exists())
        self.configure(chat_attach_bytes=1024)
        small = engine.Client(client.svc, config.load(self.env))
        fits = self.dir / "fits.gif"
        fits.write_bytes(b"GIF89a" + b"\0" * 2000)
        self.fails("invalid_argument", small.send, ident, "look", [fits])

    def test_failed_picture_cache_stops_the_whole_prompt(self):
        client = self.client()
        ident = client.create("hi")["id"]
        first, second = self.dir / "first.png", self.dir / "second.png"
        first.write_bytes(PNG)
        second.write_bytes(PNG + b"2")
        kept = Path(client.keep(ident, PNG, "image/png"))
        with mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
            error = self.fails("attachment_failed", client.send, ident, "combine", [first, second])
        self.assertIn("Nothing was sent", error.message)
        self.assertIn("cache", error.hint)
        self.assertEqual(self.requests("/prompt"), [])
        self.assertEqual(list(kept.parent.iterdir()), [kept])  # no temporary picture left behind
        client.send(ident, "combine", [first, second])
        self.assertEqual(self.requests("/prompt")[0]["body"]["text"].count("[attached picture: "), 2)

    def test_abort_rename_delete(self):
        client = self.client()
        ident = client.create("hi")["id"]
        client.abort(ident)
        client.rename(ident, "A new\nname\x1b[2J " + "z" * 100)
        patch = next(r for r in self.requests() if r["method"] == "PATCH")
        self.assertEqual((len(patch["body"]["title"]), patch["body"]["title"][:11]), (60, "A new name "))
        self.assertEqual(self.requests("/interrupt")[0]["method"], "POST")
        kept = client.images / ident
        kept.mkdir(parents=True)
        (kept / "a.png").write_bytes(PNG)
        client.delete(ident)
        self.assertFalse(kept.exists())
        self.fails("not_found", client.get, ident)
        for bad in ("", "ses", "x_ses_1", "ses_1/../..", "ses_1 ", None, 7):
            self.fails("invalid_argument", client.delete, bad)

    def test_permissions(self):
        asked = {"id": "per_1abc", "sessionID": "ses_new1", "action": "wi_desk_act", "resources": ["*"],
                 "metadata": {"input": {"action": "go", "workspace": "1"}}, "source": {"type": "tool", "messageID": "msg_1", "id": "call_1"}}
        client = self.client()
        ident = client.create("hi")["id"]
        self.knobs(permissions=[asked, {"id": "bad id", "sessionID": "ses_new1"}])
        want = [{"id": "per_1abc", "session": "ses_new1", "tool": "wi_desk_act", "input": "action=go, workspace=1", "args": {"action": "go", "workspace": "1"},
                 "call": "call_1", "message": "msg_1"}]
        self.assertEqual(client.permissions(), want)
        self.assertEqual(client.permissions(ident), want)
        client.reply_permission(ident, "per_1abc", True, "ignored when allowing")
        client.reply_permission(ident, "per_1abc", False)
        client.reply_permission(ident, "per_1abc", False, "not\nnow\x1b[31m")
        client.reply_permission(ident, "per_1abc", "yes")                               # only True allows
        self.assertEqual([r["body"] for r in self.requests("/reply")],
                         [{"decision": "once"}, {"decision": "reject"}, {"decision": "reject", "message": "not now"}, {"decision": "reject"}])
        self.assertEqual(self.requests("/reply")[0]["path"], "/api/session/ses_new1/permission/per_1abc/reply")
        self.fails("invalid_argument", client.reply_permission, ident, "per_1/../x", True)
        # The arguments travel whole for the app's own decision; ones that are no object, or too large to weigh, are None.
        for given, want in (({"action": "open", "url": "https://example.org/" + "a" * 300}, True), ("action=go", False), (None, False), (["go"], False),
                            ({"action": "open", "url": "x" * 20000}, False)):
            got = client.permission({**asked, "metadata": {"input": given}})
            self.assertEqual(got["args"], given if want else None, str(given)[:40])
        self.assertIsNone(client.permission({**asked, "metadata": "nothing"})["args"])

    def test_a_dead_server_is_a_typed_error_with_a_hint(self):
        client = self.client()
        engine.stop(self.env)
        e = self.fails("engine_down", client.sessions)
        self.assertEqual((e.exit, e.hint), (UNAVAILABLE, "Run: wi engine start"))


class ImageRecipes(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {"image_dir": str(self.root / "pictures"), "engine_home": str(self.root / "engine")}
        self.client = engine.Client({}, self.cfg)
        self.args = {"preset": "quality", "prompt": "Ultrawide wallpaper\n" + "山" * 5850,
                     "steps": 23, "lora": "abcdef0123456789", "reason": "A wide canvas for the ridgeline."}
        self.result = "Saved /pictures/frame.png\nquality, 1728×720, 1.8 s, seed 0\nsteps 23\nLoRA abcdef0123456789, weight 0.8"

    def test_approval_and_history_retain_full_unicode_prompt_and_controls(self):
        ref = self.client.keep("ses_here", PNG, "image/png")
        given = {**self.args, "reference": ref, "strength": 0.5, "lora_strength": 0.8, "seed": 0, "size": "ultrawide"}
        card = self.client.permission({"action": "wi_image", "sessionID": "ses_here", "metadata": {"input": given}})
        self.assertEqual(card["args"], given)
        self.assertLessEqual(len(card["input"]), engine.SHOWN_INPUT)
        event = {"type": "assistant", "content": [{"type": "tool", "name": "wi_image",
                 "state": {"input": given, "status": "completed", "content": [{"type": "text", "text": self.result}]}}]}
        tool = self.client.message("ses_here", event, [1])["parts"][0]
        self.assertEqual(tool["recipe"], dict(given, had_reference=True, width=1728, height=720, seconds=1.8))
        self.assertNotIn("reference", self.client.message("ses_elsewhere", event, [1])["parts"][0]["recipe"])
        Path(ref).unlink()
        stale = self.client.message("ses_here", event, [1])["parts"][0]["recipe"]
        self.assertTrue(stale["had_reference"])
        self.assertNotIn("reference", stale)
        actual = engine.rendered_recipe({"had_reference": True}, self.result + "\nfrom reference.png, strength 0.6")
        self.assertEqual(actual["strength"], 0.6)
        self.assertNotIn("reference", actual)

    def test_live_and_finished_tool_share_settings_only_in_the_same_session(self):
        def step(ident, what, **kwargs):
            return self.client.normalise({"type": "session.tool." + what, "data": {"sessionID": ident, "id": "call_1", **kwargs}})
        for ident, prompt in (("ses_a", self.args["prompt"]), ("ses_b", "different")):
            step(ident, "input.started", name="wi_image")
            current = step(ident, "called", input=dict(self.args, prompt=prompt))[0]["part"]
            self.assertEqual(current["recipe"]["prompt"], prompt)
        completed = step("ses_a", "success", content=[{"type": "text", "text": self.result}])[0]["part"]
        self.assertEqual(completed["recipe"], dict(self.args, size="ultrawide", seed=0, width=1728, height=720,
                                                   seconds=1.8, lora_strength=0.8))
        self.assertNotIn("recipe", step("ses_b", "failed")[0]["part"])
        self.assertFalse(self.client.tools)

    def test_only_an_exact_display_label_after_a_preset_id_can_be_ignored(self):
        self.cfg.update(image_backend="runner", image_runner_presets={"quality": []},
                        image_runner_options={"quality": {"label": "FLUX.1 Dev"}})
        for name, expected in (("quality FLUX.1 Dev", "quality"), ("quality Wrong Label", None)):
            given = dict(self.args, preset=name)
            recipe = engine.image_recipe(given, self.cfg, "ses_a")
            self.assertEqual(recipe.get("preset"), expected)
            card = self.client.permission({"action": "wi_image", "sessionID": "ses_a", "metadata": {"input": given}})
            self.assertEqual(card["args"], dict(given, preset=expected or name))
            self.assertEqual(given["preset"], name)

    def test_image_settings_require_the_correct_completed_tool_and_a_valid_json_patch(self):
        patch = {"size": "ultrawide", "seed": 0, "enhance": False}
        card = self.client.permission({"action": "wi_image_settings", "metadata": {"input": {**patch, "reset": True}}})
        self.assertEqual(card["args"], patch)
        self.assertNotIn("reset", card["input"])
        raw = json.dumps(patch)
        def part(text, name="wi_image_settings", status="completed"):
            tool = {"name": name, "state": {"input": {"reset": True}, "status": status,
                                             "content": [{"type": "text", "text": text}]}}
            return self.client.tool_parts("ses_a", tool, [1])[0]
        for text in (raw, engine.mcp.fenced("image_settings", raw)):
            self.assertEqual(part(text)["settings"], patch)
        for text in ("null", "{}", "[]", "not json", raw + " trailing text", '{"size":"wider"}', '{"path":"/tmp"}'):
            self.assertNotIn("settings", part(text))
        self.assertNotIn("settings", part(raw, name="wi_image"))
        self.assertNotIn("settings", part(raw, status="running"))
        self.assertNotIn("settings", part(raw, status="error"))
        self.assertNotIn("size", self.cfg)

    def test_history_never_promotes_unchecked_settings_or_arbitrary_references(self):
        for extra in ({"preset": "/model"}, {"lora": "not-an-id"}, {"seed": True}, {"steps": 61}, {"strength": 0.7},
                      {"lora_strength": -2}, {"lora_strength": True}, {"other": 1}, {"prompt": "\x1b[31m"},
                      {"reason": "art\n\x1b[31mdirection"}):
            self.assertFalse(engine.image_recipe({**self.args, **extra}, self.cfg, "ses_a"), extra)
        outside = self.root / "elsewhere.png"
        outside.write_bytes(PNG)
        directory = Path(self.cfg["image_dir"])
        directory.mkdir()
        (directory / "link.png").symlink_to(outside)
        for ref in (outside, directory / "link.png"):
            recipe = engine.image_recipe(dict(self.args, reference=str(ref), reason="art direction"), self.cfg, "ses_a")
            self.assertNotIn("reference", recipe)
            self.assertEqual((recipe["reason"], recipe["size"]), ("art direction", "ultrawide"))
        self.assertNotIn("lora", engine.rendered_recipe({}, self.result))


class Pictures(Case):
    """A picture made directly: the image program is stood in for, the fake server records what the conversation gets."""

    def setUp(self):
        super().setUp()
        self.pics = self.dir / "home" / "Pictures" / "wi"
        self.pics.mkdir(parents=True)
        self.configure(image_dir=str(self.pics))
        self.c = self.client()
        self.id = self.c.create("a cube")["id"]
        self.made = []

    def generate(self, prompt, preset=None, size=None, seed=None, env=None, progress=None, ref=None, strength=None, cancel=None):
        path = self.pics / f"made-{len(self.made)}.png"
        path.write_bytes(PNG)
        progress and progress("Step 1 of 4")
        self.made.append({"prompt": prompt, "preset": preset, "size": size, "ref": ref, "strength": strength, "env": env})
        return {"path": str(path), "prompt": prompt, "preset": preset or "fast", "size": size or "square", "width": 1024, "height": 1024, "seed": 7,
                "seconds": 6.5, "retried": False, **({"reference": os.path.basename(ref), "strength": strength or 0.75} if ref else {})}

    def turn(self, *args, answer="VERDICT: match - everything asked for is there", **kwargs):
        """One image turn against the fake: its only answer is `answer`, listed after the question (id msg_sent1)."""
        listed = self.fake / "listed.json"
        listed.write_text(json.dumps({"data": [{"id": "msg_sent1", "type": "user", "text": "Check"}] + (
            [{"id": "msg_a", "type": "assistant", "content": [{"type": "text", "text": answer}], "finish": "stop"}] if answer is not None else [])}))
        self.knobs(messages=str(listed), **kwargs.pop("knobs", {}))
        with mock.patch("wi.image.generate", side_effect=self.generate), mock.patch.object(engine.time, "sleep"):
            return self.c.image_turn(self.id, *args, **kwargs)

    def test_verdicts_are_one_of_three_words_or_unchecked(self):
        for text, want in (("VERDICT: match - everything asked for is there", ("match", "everything asked for is there")),
                           ("The cube is blue.\nVERDICT: mismatch — the cube is blue, not red", ("mismatch", "the cube is blue, not red")),
                           ("verdict:   PARTIAL – no hat", ("partial", "no hat")), ("VERDICT: partial", ("partial", "")),
                           ("VERDICT: match - first\nVERDICT: mismatch - second thoughts", ("mismatch", "second thoughts")),
                           ("VERDICT: mismatch - \x1b[31mred\x1b[0m <b>" + "x" * 400, ("mismatch", ("red <b>" + "x" * 400)[:200]))):
            self.assertEqual(tuple(engine.verdict(text).values()), want, text[:40])
        for garbage in ("", "It looks fine to me.", "VERDICT: yes", "VERDICT: matching", "VERDICT: maybe - match", "VERDICT:\nmatch", "match", None, 7, ["VERDICT: match"],
                        "VERDICT: perfect match"):
            self.assertEqual(engine.verdict(garbage), {"verdict": "unchecked", "reason": "Could not check."}, garbage)

    def test_the_words_go_to_the_image_program_whole_and_the_picture_into_the_conversation(self):
        steps = []
        out = self.turn(HOSTILE, "quality", "wide", progress=steps.append)
        self.assertEqual(self.made, [{"prompt": HOSTILE, "preset": "quality", "size": "wide", "ref": None, "strength": None, "env": self.env}])
        kept, asked = (r["body"] for r in self.requests("/prompt"))
        self.assertEqual((kept["resume"], kept["files"], kept["metadata"]["wi"]["kind"], kept["metadata"]["wi"]["prompt"]),
                         (False, [{"uri": "data:image/png;base64," + base64.b64encode(PNG).decode(), "name": "made-0.png"}], "image", HOSTILE))
        self.assertEqual(kept["text"], f"Picture made directly (quality, seed 7, saved as {self.pics}/made-0.png): {HOSTILE}")
        self.assertEqual({k: kept["metadata"]["wi"][k] for k in ("preset", "size", "seed", "seconds", "path")},
                         {"preset": "quality", "size": "wide", "seed": 7, "seconds": 6.5, "path": f"{self.pics}/made-0.png"})
        self.assertEqual((asked["text"], asked["metadata"], "resume" in asked), (engine.CHECK.format(prompt=HOSTILE), {"wi": {"kind": "check"}}, False))
        self.assertEqual((out["session"], out["path"], out["check"]), (self.id, f"{self.pics}/made-0.png", {"verdict": "match", "reason": "everything asked for is there"}))
        self.assertEqual(steps, ["Step 1 of 4", "Checking the picture…"])

    def test_enhancement_changes_the_render_but_keeps_the_original_request_and_check(self):
        prompt = 'a cube labeled "A"'
        rendered = prompt + "\nSoft side lighting."
        cancel = threading.Event()
        with mock.patch("wi.image_prompt.enhance", return_value=rendered) as enhance:
            out = self.turn(prompt, "quality", "wide", enhance=True, prompt_model="base:9b", cancel=cancel)
        enhance.assert_called_once_with(mock.ANY, prompt, "quality", mode="generate", model="base:9b", size="wide", cancel=cancel)
        self.assertEqual((self.made[0]["prompt"], out["prompt"], out["rendered_prompt"]), (rendered, prompt, rendered))
        kept, asked = (r["body"] for r in self.requests("/prompt"))
        self.assertTrue(kept["text"].endswith(": " + prompt))
        self.assertEqual(asked["text"], engine.CHECK.format(prompt=prompt))
        mark = kept["metadata"]["wi"]
        self.assertEqual((mark["prompt"], mark["rendered_prompt"]), (prompt, rendered))
        restored = self.c.message(self.id, {"type": "user", "text": kept["text"], "metadata": kept["metadata"]}, [0])
        self.assertEqual((restored["parts"][0]["text"], restored["direct"]["rendered_prompt"]), (prompt, rendered))
        for invalid in (None, prompt, "a different subject", prompt + "\0", prompt + "x" * PROMPT_LIMIT):
            self.assertNotIn("rendered_prompt", self.c.direct(dict(mark, rendered_prompt=invalid)))

    def test_prompt_helper_knows_the_reference_mode_without_receiving_the_picture(self):
        self.configure(image_dir=str(self.pics), image_runner="/test/sd-cli", image_runner_presets={"fast": ["a"], "quality": ["b"]},
                       image_runner_options={"fast": {"reference": "init"}, "quality": {"reference": "edit"}})
        ref = self.dir / "ref.png"
        ref.write_bytes(PNG)
        for preset, selected, mode in (("quality", "quality", "edit"), ("fast", "fast", "variation"),
                                       ("edit", "quality", "edit"), (None, "fast", "variation")):
            with mock.patch("wi.image_prompt.enhance", return_value="a cube") as enhance:
                self.turn("a cube", preset, ref=str(ref), check=False, enhance=True)
            enhance.assert_called_once_with(mock.ANY, "a cube", selected, mode=mode, model=None, size=None, cancel=None)
            self.assertEqual(self.made[-1]["ref"], str(ref))

    def test_unavailable_enhancement_uses_original_words_and_records_the_fallback(self):
        progress = []
        with mock.patch("wi.image_prompt.enhance", side_effect=WiError("image_prompt", "Unavailable")):
            out = self.turn("a cube", enhance=True, check=False, progress=progress.append)
        self.assertEqual([m["prompt"] for m in self.made], ["a cube"])
        self.assertTrue(any("original prompt" in line for line in progress))
        mark = self.requests("/prompt")[0]["body"]["metadata"]["wi"]
        for result in (out, mark, self.c.direct(mark)):
            self.assertIs(result["enhance_skipped"], True)
            self.assertNotIn("rendered_prompt", result)

    def test_stop_and_pause_during_enhancement_never_fall_through_to_rendering(self):
        marker, cancel = self.dir / "paused", threading.Event()
        self.configure(pause_file=str(marker), image_dir=str(self.pics))

        def pause(*args, **kwargs):
            marker.touch()
            raise WiError("image_prompt", "Unavailable")

        with mock.patch("wi.image_prompt.enhance", side_effect=WiError("image_failed", "Stopped")):
            self.fails("image_failed", self.turn, "a cube", enhance=True)
        with mock.patch("wi.image_prompt.enhance", side_effect=lambda *a, **kw: kw["cancel"].set() or "a cube"):
            self.fails("image_failed", self.turn, "a cube", cancel=cancel, enhance=True)
        with mock.patch("wi.image_prompt.enhance", side_effect=pause) as enhance:
            self.fails("paused", self.turn, "a cube", enhance=True)
            self.fails("paused", self.turn, "a cube", enhance=True)
            enhance.assert_called_once()
        self.assertEqual((self.made, self.requests("/prompt")), ([], []))

    def test_a_reference_is_passed_on_and_remembered(self):
        ref = self.dir / "ref.png"
        ref.write_bytes(PNG)
        out = self.turn("a cube with a hat", None, None, str(ref), 0.6, answer="VERDICT: partial - the hat is missing")
        self.assertEqual((self.made[0]["ref"], self.made[0]["strength"], out["check"]["verdict"], out["check"]["reason"]), (str(ref), 0.6, "partial", "the hat is missing"))
        mark = self.requests("/prompt")[0]["body"]["metadata"]["wi"]
        self.assertEqual((mark["reference"], mark["strength"]), (str(ref), 0.6))

    def test_checking_can_be_off(self):
        self.assertIsNone(self.turn("a cube", check=False)["check"])
        self.assertEqual(len(self.requests("/prompt")), 1)
        self.configure(image_check=False, image_dir=str(self.pics))
        self.c = engine.Client(self.c.svc, config.load(self.env), self.env)
        self.assertIsNone(self.turn("a cube")["check"])
        self.assertEqual(self.turn("a cube", check=True)["check"]["verdict"], "match")       # asked for outright
        self.assertEqual(len(self.requests("/prompt")), 4)

    def test_direct_generation_works_even_without_local_chat_weights(self):
        engine.stop(self.env)
        self.installed.clear()
        agent.ensure_model.reset_mock()
        self.c = engine.connect(self.env, image_only=True)
        self.id = self.c.create("a cube", image_only=True)["id"]
        self.assertIsNone(self.turn("a cube", check=False)["check"])
        agent.ensure_model.assert_not_called()
        self.assertEqual([r["body"].get("resume") for r in self.requests("/prompt")], [False])
        self.fails("agent_unavailable", self.c.send, self.id, "normal chat")
        self.fails("agent_unavailable", self.c.create, "another chat")
        self.assertEqual(len(self.requests("/prompt")), 1)

    def test_a_changed_check_model_keeps_the_picture_without_asking_the_other_model(self):
        out = self.turn("a cube", check=True, check_model="other:9b")
        self.assertEqual(out["check"]["verdict"], "unchecked")
        self.assertIn("model changed", out["check"]["reason"])
        self.assertTrue(Path(out["path"]).is_file())
        self.assertEqual([r["body"].get("resume") for r in self.requests("/prompt")], [False])

    def test_direct_turn_preserves_a_custom_step_count(self):
        made = dict(self.generate("dusk"), steps=13)
        with mock.patch("wi.image.generate", return_value=made) as generate:
            self.c.image_turn(self.id, "dusk", check=False, steps=13)
        self.assertEqual(generate.call_args.kwargs["steps"], 13)
        mark = self.requests("/prompt")[0]["body"]["metadata"]["wi"]
        self.assertEqual((mark["steps"], self.c.direct(mark)["steps"]), (13, 13))
        for bad in (True, "13", 4.5, -1, 61):
            self.assertNotIn("steps", self.c.direct(dict(mark, steps=bad)))

    def test_local_style_is_bound_to_the_picture_and_not_sent_to_the_prompt_helper(self):
        styled = {"lora": "0123456789abcdef", "lora_label": "Etching", "lora_strength": 1.15}
        made = dict(self.generate("a fox\nSoft light."), **styled)
        with mock.patch("wi.image.generate", return_value=made) as generate, \
             mock.patch("wi.image_prompt.enhance", return_value=made["prompt"]) as enhance:
            self.c.image_turn(self.id, "a fox", "quality", check=False, enhance=True, lora=styled["lora"], lora_strength=1.15)
        enhance.assert_called_once_with(mock.ANY, "a fox", "quality", mode="generate", model=None, size=None, cancel=None, styled=True)
        self.assertEqual(generate.call_args.args[0], made["prompt"])
        self.assertEqual((generate.call_args.kwargs["lora"], generate.call_args.kwargs["lora_strength"]), (styled["lora"], 1.15))
        mark = self.requests("/prompt")[0]["body"]["metadata"]["wi"]
        self.assertEqual((mark["prompt"], mark["rendered_prompt"]), ("a fox", made["prompt"]))
        self.assertEqual({k: self.c.direct(mark)[k] for k in styled}, styled)
        for invalid in ({"lora": "/tmp/model"}, {"lora": []}, {"lora_strength": True}, {"lora_strength": 5}, {"lora_strength": None}):
            self.assertNotIn("lora", self.c.direct({**mark, **invalid}))

    def test_pausing_during_generation_keeps_the_picture_without_starting_a_check(self):
        marker = self.dir / "paused"
        self.configure(pause_file=str(marker), image_dir=str(self.pics))
        out = self.turn("a cube", progress=lambda _: marker.touch())
        self.assertEqual(out["check"]["verdict"], "unchecked")
        self.assertIn("paused", out["check"]["reason"])
        self.assertTrue(Path(out["path"]).is_file())
        self.assertEqual([r["body"].get("resume") for r in self.requests("/prompt")], [False])

    def test_an_answer_that_is_no_verdict_leaves_the_picture_unchecked(self):
        unchecked = {"verdict": "unchecked", "reason": "Could not check."}
        self.assertEqual(self.turn("a cube", answer="It is a lovely cube.")["check"], unchecked)
        asked = {"id": "per_1abc", "sessionID": self.id, "action": "wi_image", "metadata": {"input": {"prompt": "again"}}, "source": {"id": "call_1"}}
        self.assertEqual(self.turn("a cube", knobs={"permissions": [asked]})["check"], unchecked)      # it asked to use a tool instead
        self.assertEqual([r["body"] for r in self.requests("/reply")], [{"decision": "reject"}])
        self.assertEqual(len(self.requests("/interrupt")), 1)           # and the turn is ended: denied, it would carry on and could ask again
        clock = iter(range(0, 10000, 40))
        with mock.patch.object(engine.time, "monotonic", side_effect=lambda: next(clock)):
            self.assertEqual(self.turn("a cube", answer=None, knobs={"active": [self.id]})["check"], unchecked)     # never answered: stopped, not waited on
        self.assertEqual(len(self.requests("/interrupt")), 2)
        self.assertEqual(len(self.made), 3)                             # the picture was made each time, and never made again

    def test_a_failed_picture_records_nothing(self):
        with mock.patch("wi.image.generate", side_effect=WiError("image_failed", "The image was stopped before it was finished.")):
            self.fails("image_failed", self.c.image_turn, self.id, "a cube")
        self.fails("invalid_argument", self.c.image_turn, "ses/../x", "a cube")
        self.assertEqual(self.requests("/prompt"), [])

    def test_what_waits_in_the_inbox_is_part_of_the_conversation(self):
        data = base64.b64encode(PNG).decode()
        (self.pics / "kept.png").write_bytes(PNG)
        ref = self.dir / "ref.png"
        ref.write_bytes(PNG)
        mark = {"kind": "image", "prompt": "a red cube\x1b[31m", "preset": "fast", "size": "square", "seed": 7, "seconds": 6.5, "path": str(self.pics / "kept.png"),
                "reference": str(ref), "strength": 0.6}
        item = lambda ident, mark, text="Picture made directly (fast, seed 7, saved as /x): a red cube": {
            "id": ident, "sessionID": self.id, "time": {"created": 946684803000}, "type": "user", "delivery": "steer",
            "payload": {"text": text, "files": [{"data": data, "mime": "image/png", "source": {"type": "inline"}, "name": "kept.png"}], "metadata": {"wi": mark}}}
        hostile = {**mark, "path": "/etc/passwd", "reference": str(self.dir / "gone.png"), "preset": "x" * 90 + "\x1b[2J", "seed": "7; id", "strength": True}
        self.knobs(inbox=[item("msg_q1", mark), item("msg_q2", hostile), item("msg_q3", {"kind": "other"}, "plain words"), {"id": "msg_q4", "type": "other"}, "junk"],
                   messages=str(FIXTURES / "messages.json"))
        got = self.c.messages(self.id)
        waiting = got[-3:]
        self.assertEqual(([m["id"] for m in waiting], [m.get("queued") for m in waiting], len(got)), (["msg_q1", "msg_q2", "msg_q3"], [True] * 3, 13))
        first = waiting[0]
        self.assertEqual((first["role"], first["parts"][0], first["parts"][1]["type"]), ("user", {"type": "text", "text": "a red cube"}, "image"))
        self.assertEqual(first["direct"], {"preset": "fast", "size": "square", "seed": 7, "seconds": 6.5, "strength": 0.6, "unused_words": None,
                                           "path": str(self.pics / "kept.png"), "reference": str(ref), "had_reference": True})
        second = waiting[1]["direct"]
        self.assertEqual((second["path"], second["reference"], second["had_reference"], len(second["preset"]), second["seed"], second["strength"]),
                         ("", "", True, 32, None, None))                # a path outside the image folder is not taken; the engine's copy shows instead
        self.assertEqual((waiting[2]["parts"][0]["text"], "direct" in waiting[2], "check" in waiting[2]), ("plain words", False, False))
        check = self.c.message(self.id, {"id": "msg_c", "type": "user", "text": "Check…", "metadata": {"wi": {"kind": "check"}}}, [0])
        self.assertEqual((check["check"], "direct" in check), (True, False))
        self.knobs(inbox=[item("msg_sum", mark)], messages=str(FIXTURES / "messages.json"))
        self.assertEqual(len(self.c.messages(self.id)), 10)             # delivered while it was being read: listed once


class PrivateHosts(Case):
    SERVER = {"label": "Home", "port": 19864, "models": {"base:9b": "Fast", "demo:12b": "Vision"}, "tool_models": ["base:9b"]}
    CHAT = ("home@demo:12b", 19864, "ollama", False, "Home · Vision")
    TOOLS = ("home@base:9b", 19864, "ollama", True, "Home · Fast")

    def setUp(self):
        super().setUp()
        self.configure(engine_hosts={"home": self.SERVER})
        self.online = self.enterContext(mock.patch.object(engine.hosts, "_installed", return_value={"base:9b", "demo:12b"}))
        self.c = self.client()

    def test_hosts_do_not_replace_local_models_or_create_remote_copies(self):
        self.assertEqual([m["name"] for m in self.c.models()], ["base:9b", self.TOOLS[0], self.CHAT[0]])
        self.assertEqual(self.c.create("first")["model"], "base:9b")
        agent.ensure_model.reset_mock()
        ident = self.c.create("hello", model=self.CHAT[0], confirmed_host=self.CHAT)["id"]
        self.assertEqual(self.c.get(ident)["agent"], "chat-only")
        self.c.send(ident, "one", confirmed_host=self.CHAT)
        self.c.switch_model(ident, self.TOOLS[0], confirmed_host=self.TOOLS)
        self.assertEqual(self.c.get(ident)["agent"], "assistant")
        self.c.send(ident, "two", confirmed_host=self.TOOLS)
        agent.ensure_model.assert_not_called()
        self.assertEqual(self.requests("/model")[-1]["body"]["model"], {"providerID": "wi-home", "id": "base:9b:local"})
        self.c.switch_model(ident, "base:9b")
        self.c.send(ident, "three")
        self.assertEqual(self.c.get(ident)["provider"], engine.PROVIDER)
        self.assertEqual(self.c.create("next")["model"], "base:9b")

    def test_missing_local_weights_never_turn_into_an_automatic_handoff(self):
        self.installed.clear()
        engine.stop(self.env)
        client = self.client()
        self.fails("agent_unavailable", client.create, "stay here")
        self.assertFalse(self.requests("/prompt"))
        private = client.create("approved", model=self.CHAT[0], confirmed_host=self.CHAT)
        self.assertEqual(private["model"], self.CHAT[0])

    def test_separate_llama_server_uses_its_exact_alias_and_requires_its_own_grant(self):
        engine.stop(self.env)
        self.configure(engine_hosts={"home": self.SERVER, "mini": {"label": "Home", "port": 19865,
                       "backend": "llama.cpp", "models": {"inkling-2-mini": "Mini"}}})
        client = self.client()
        grant = ("mini@inkling-2-mini", 19865, "llama.cpp", False, "Home · Mini")
        self.fails("host_confirmation", client.create, "blocked", model=grant[0], confirmed_host=self.CHAT)
        with mock.patch.object(engine.hosts, "reachable", return_value=True):
            conversation = client.create("test", model=grant[0], confirmed_host=grant)
            ident = conversation["id"]
            selected = client.get(ident)
            self.assertEqual((selected["provider"], selected["model_id"], selected["agent"]),
                             ("gguf-mini", "inkling-2-mini", "chat-only"))
            self.fails("host_confirmation", client.send, ident, "blocked", confirmed_host=self.CHAT)
            self.assertFalse(self.requests("/prompt"))
            client.send(ident, "approved", confirmed_host=grant)
            self.assertEqual(len(self.requests("/prompt")), 1)

    def test_no_implicit_host_on_resume_image_check_or_approval(self):
        self.fails("host_confirmation", self.c.create, "blocked", model=self.CHAT[0])
        ident = self.c.create("first")["id"]
        self.fails("host_confirmation", self.c.switch_model, ident, self.CHAT[0])
        self.c.switch_model(ident, self.CHAT[0], confirmed_host=self.CHAT)
        for token in (None, self.TOOLS, self.CHAT[:2], (self.CHAT[0], 19865, *self.CHAT[2:]),
                      (*self.CHAT[:2], "llama.cpp", *self.CHAT[3:]), (*self.CHAT[:3], True, self.CHAT[4]),
                      (*self.CHAT[:4], "Another server · Vision")):
            self.fails("host_confirmation", self.c.send, ident, "blocked", confirmed_host=token)
        self.fails("host_confirmation", self.c.check, ident, "blocked")
        self.fails("host_confirmation", self.c.image_turn, ident, "blocked")
        self.fails("host_confirmation", self.c.reply_permission, ident, "per_1", True)
        self.fails("host_confirmation", self.c.reply_permission, ident, "per_1", False, "continue")
        self.c.reply_permission(ident, "per_1", False)
        self.fails("invalid_argument", self.c.create, "blocked", "errand", kind="errand", model=self.CHAT[0], confirmed_host=self.CHAT)
        self.assertFalse(self.requests("/prompt"))

    def test_fail_closed_on_loss_of_endpoint_change_of_config_or_tool_policy(self):
        ident = self.c.create("hi", model=self.CHAT[0], confirmed_host=self.CHAT)["id"]
        self.online.return_value = None
        self.fails("host_offline", self.c.send, ident, "blocked", confirmed_host=self.CHAT)
        self.online.return_value = {"demo:12b"}
        self.configure(engine_hosts={"home": dict(self.SERVER, port=19865)})
        self.fails("engine_stale", self.c.send, ident, "blocked", confirmed_host=self.CHAT)
        self.configure(engine_hosts={"home": self.SERVER})
        self.knobs(agent="chat-only")
        self.fails("engine_failed", self.c.switch_model, ident, "base:9b")
        self.fails("engine_stale", self.c.send, ident, "blocked")
        self.assertFalse(self.requests("/prompt"))


class Models(Case):
    def setUp(self):
        super().setUp()
        self.configure(engine_models=["base:9b", OTHER, "absent:1b"], engine_model_labels={OTHER: "Other"})

    def test_listed_with_default_label_and_whether_installed(self):
        want = [("base:9b", MODEL, "base:9b", True, True), (OTHER, OTHER + "-32k", "Other", False, True), ("absent:1b", "absent:1b-32k", "absent:1b", False, False)]
        for listed in (engine.models(config.load(self.env)), self.client().models(), engine.status(self.env)["models"]):
            self.assertEqual([(m["name"], m["id"], m["label"], m["default"], m["available"]) for m in listed], want)
        self.assertEqual([m["note"] for m in self.client().models()], ["", "", "not installed"])
        self.assertIs(engine.status(self.env)["restart"], False)
        with mock.patch.object(agent, "call", side_effect=OSError("refused")):           # no Ollama: nothing is available, nothing fails
            self.assertEqual([m["available"] for m in engine.models(config.load(self.env))], [False] * 3)

    def test_create_pins_the_chosen_model_and_reads_it_back(self):
        client = self.client()
        made = client.create("hello", model=OTHER)
        body = next(r["body"] for r in self.requests("/api/session") if r["method"] == "POST")
        self.assertEqual(body["model"], {"id": OTHER + "-32k", "providerID": "ollama-local"})
        self.assertEqual((made["model"], made["model_label"], client.create("again")["model"]), (OTHER, "Other", "base:9b"))
        self.assertEqual([(s["model"], s["model_label"]) for s in client.sessions()], [("base:9b", "base:9b"), (OTHER, "Other")])
        for knob in ({"created": {"id": MODEL}}, {"provider": "cloudco"}):                # the default instead of the chosen one is refused too
            self.knobs(**knob)
            self.fails("engine_not_local", client.create, "hello", model=OTHER)
        self.assertEqual(len(client.sessions()), 2)

    def test_a_model_that_is_not_configured_or_not_installed_is_never_used(self):
        client = self.client()
        e = self.fails("invalid_argument", client.create, "hello", model="cloud/huge:1t")
        self.assertEqual((e.exit, e.hint), (USAGE, "Choose from: base:9b, lab/other:9b, absent:1b"))
        e = self.fails("agent_unavailable", client.create, "hello", model="absent:1b")
        self.assertIn("ollama pull absent:1b", e.hint)
        made = client.create("hello")
        self.fails("agent_unavailable", client.switch_model, made["id"], "absent:1b")
        self.fails("invalid_argument", client.switch_model, made["id"], "base:9b; rm -rf")
        self.assertEqual([r for r in self.requests() if r["method"] == "POST" and r["path"].endswith("/model")], [])
        self.assertEqual(len([r for r in self.requests("/api/session") if r["method"] == "POST"]), 1)

    def test_switching_changes_the_conversation_and_is_read_back(self):
        client = self.client()
        made = client.create("hello")
        self.assertEqual(client.switch_model(made["id"], OTHER), {"model": OTHER, "model_label": "Other"})
        self.assertEqual(self.requests(f"/api/session/{made['id']}/model")[0]["body"], {"model": {"id": OTHER + "-32k", "providerID": "ollama-local"}})
        self.assertEqual((client.get(made["id"])["model"], client.sessions()[0]["model_label"]), (OTHER, "Other"))
        self.fails("invalid_argument", client.switch_model, "../etc", OTHER)
        for knob in ({"id": "elsewhere:1b"}, {"providerID": "cloudco"}):
            self.knobs(switched=knob)
            self.fails("engine_failed", client.switch_model, made["id"], "base:9b")

    def test_sending_makes_a_removed_copy_again_and_never_prompts_a_model_that_is_gone(self):
        client = self.client()
        made = client.create("hello", model=OTHER)
        agent.ensure_model.reset_mock()
        client.send(made["id"], "again")
        self.assertEqual([c.args[1] for c in agent.ensure_model.call_args_list], [OTHER])
        self.installed.remove(OTHER)
        self.assertIn("ollama pull " + OTHER, self.fails("agent_unavailable", client.send, made["id"], "again").hint)
        self.assertEqual(len(self.requests("/prompt")), 1)

    def test_a_model_added_after_the_engine_started_needs_a_restart(self):
        self.configure()
        client = self.client()
        self.configure(**TWO)
        client = engine.Client(client.svc, config.load(self.env), self.env)
        self.assertIs(engine.status(self.env)["restart"], True)
        self.assertEqual([(m["available"], m["note"]) for m in client.models()], [(True, ""), (False, "restart the engine")])
        e = self.fails("engine_stale", client.create, "hello", model=OTHER)
        self.assertEqual((e.hint, e.exit), ("Run: wi engine stop", UNAVAILABLE))
        self.assertEqual(client.create("hello")["model"], "base:9b")                    # the default still works
        self.fails("engine_stale", client.switch_model, "ses_new1", OTHER)
        self.assertEqual([r for r in self.requests() if r["path"].endswith("/model") and r["method"] == "POST"], [])
        engine.stop(self.env)
        self.assertEqual(self.client().create("hello", model=OTHER)["model"], OTHER)    # the next start has the new list

    def test_the_commands_list_them(self):
        def cli(*argv):
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return main(["engine", *argv]), out.getvalue()
        listing = ["* base:9b  as base:9b-32k", "  lab/other:9b  “Other”  as lab/other:9b-32k", "  absent:1b  as absent:1b-32k  (not installed)"]
        self.assertEqual(cli("models"), (0, "\n".join(listing) + "\n"))
        self.assertEqual(self.started(), [])                                            # listing starts nothing
        self.assertEqual(cli("status"), (0, "\n".join(["The engine is stopped"] + listing) + "\n"))
        code, out = cli("models", "--json")
        result = json.loads(out)["result"]
        self.assertEqual((code, result["restart"], [m["available"] for m in result["models"]]), (0, False, [True, True, False]))
        self.assertNotIn("password", out)


class ForTheWindow(Case):
    """What the assistant window asks besides conversations: which server runs, what the assistant can do, what a work
    step wrote, and text that follows the user's words."""

    def test_identity_is_the_recorded_server_and_changes_with_a_restart(self):
        self.assertIsNone(engine.identity(self.env))
        first = engine.ensure(self.env)
        self.assertEqual(engine.identity(self.env), (first["pid"], first["port"]))
        engine.stop(self.env)
        self.assertIsNone(engine.identity(self.env))
        second = engine.ensure(self.env)
        self.assertEqual(engine.identity(self.env), (second["pid"], second["port"]))
        self.assertNotEqual((first["pid"], first["port"]), (second["pid"], second["port"]))

    def test_capabilities_come_from_the_generated_configuration(self):
        self.configure(work_models=[{"name": "ollama-local/base:9b", "label": "Base"}, {"name": "cloud/strong-1", "label": "Strong \x1b[31m<b>"}],
                       image_runner_presets={"fast": ["--steps", "4"], "quality": ["--steps", "20"]}, image_dir=str(self.dir / "pictures"))
        with mock.patch.object(engine.work, "offered", return_value={"cloud/strong-1"}):
            caps = engine.capabilities(self.env)
        tools = {t["name"]: t["effect"] for t in caps["tools"]}
        self.assertEqual(tools, {"wi_memory_search": "ask", "wi_query": "allow", "wi_models": "allow", "wi_projects": "allow", "wi_calc": "allow", "wi_desk_list": "allow",
                                 "wi_desk_act": "ask", "wi_image": "ask", "wi_image_settings": "ask", "wi_work": "ask"})
        rules = engine.opencode_config(config.load(self.env), self.env)["agents"]["assistant"]["permissions"]
        self.assertEqual({r["action"]: r["effect"] for r in rules if r["action"] in tools}, tools)          # the very rules the engine is started with
        self.assertEqual(next(t["about"] for t in caps["tools"] if t["name"] == "wi_calc"), "Work out arithmetic exactly, e.g. (668-150)/1700*100")
        self.assertEqual([(m["name"], m["label"], m["remote"], m["available"]) for m in caps["work_models"]],
                         [("ollama-local/base:9b", "Base", False, True), ("cloud/strong-1", "Strong <b>", True, True)])
        self.assertEqual(([m["name"] for m in caps["models"]], caps["models"][0]["default"], caps["approval"], caps["browser"]), (["base:9b"], True, "smart", False))
        self.assertEqual([(p["name"], p["default"]) for p in caps["presets"]], [("fast", True), ("quality", False)])
        self.assertEqual(caps["places"], {"conversations": config.load(self.env)["engine_home"], "pictures": str(self.dir / "pictures"),
                                          "work": str(self.dir / "home" / "Documents" / "wi-work")})
        self.configure(browser_enabled=True)
        browser = {t["name"]: t["effect"] for t in engine.capabilities(self.env)["tools"] if t["name"].startswith("browser_")}
        self.assertEqual(browser, dict.fromkeys(["browser_tabs", "browser_open", "browser_read", "browser_follow", "browser_type",
                                                "browser_press_button", "browser_picture"], "ask"))

    def test_a_work_step_lists_only_files_that_are_in_the_output_folder(self):
        cfg = config.load(self.env)
        out, home = self.dir / "home" / "Documents" / "wi-work" / "20310312-120000", self.dir / "home"
        out.mkdir(parents=True)
        (out / "chart.png").write_bytes(PNG)
        (out / "notes <b>.md").write_text("x")
        (home / "private.txt").write_text("x")
        (out / "link.txt").symlink_to(home / "private.txt")
        text = (f"Ran on Base (this device) in 3.2 s\nThe mean is 4.\n\nFiles written:\n/etc/passwd\n\nSteps:\n- Wrote mean.py\n- Ran python mean.py (error)\n\nFiles written:\n"
                f"{out}/chart.png\n{out}/notes <b>.md\n/etc/passwd\n{home}/private.txt\n{out}/link.txt\n{out}/missing.csv\n{out}/../../../private.txt\n{out}\nchart.png\nand 3 more in {out}")
        self.assertEqual(engine.work_report(text, cfg, self.env), {"ran": "Ran on Base (this device) in 3.2 s", "steps": ["Wrote mean.py", "Ran python mean.py (error)"],
                                                                   "files": [f"{out}/chart.png", f"{out}/notes <b>.md"], "folder": str(out)})
        for said in ("The work failed.", "Ran on Base (this device) in 3 s then more", "Ran on Base (somewhere else) in 3 s", ""):
            self.assertEqual(engine.work_report(said, cfg, self.env), {"ran": "", "steps": [], "files": [], "folder": ""}, said)
        self.assertEqual(engine.work_report("Ran on Strong (REMOTE: left this device) in 41.5 s\nDone.\n\nNo files were written.", cfg, self.env),
                         {"ran": "Ran on Strong (REMOTE: left this device) in 41.5 s", "steps": [], "files": [], "folder": ""})
        client = self.client()
        ident = client.create("hi")["id"]
        part = {"id": "call_1", "name": "wi_work", "state": {"status": "completed", "input": {"task": "mean"}, "content": [{"type": "text", "text": text}]}}
        shown = client.tool_parts(ident, part, [4])[0]
        self.assertEqual((shown["ran"], shown["files"], shown["remote"]), ("Ran on Base (this device) in 3.2 s", [f"{out}/chart.png", f"{out}/notes <b>.md"], False))
        self.assertNotIn("files", client.tool_parts(ident, {**part, "state": {**part["state"], "status": "running"}}, [4])[0])
        self.assertNotIn("ran", client.tool_parts(ident, {**part, "name": "wi_query"}, [4])[0])           # only the work tool's own step

    def test_send_carries_what_the_app_adds_after_the_words(self):
        client = self.client()
        ident = client.create("hi")["id"]
        extra = "\n\n[attached documents a1b2c3: read them with the work tool, giving these exact paths as files]\n- /home/example/table.csv\n[end of attached documents a1b2c3]"
        client.send(ident, "x" * 8000, extra=extra)
        self.assertEqual(self.requests("/prompt")[0]["body"], {"text": "x" * 8000 + extra})                 # the words keep their own limit
        self.fails("invalid_argument", client.send, ident, "hi", extra="y" * (engine.EXTRA_LIMIT + 1))
        self.fails("invalid_argument", client.send, ident, "hi", extra=None)
        self.fails("invalid_argument", client.send, ident, "x" * 8001, extra="")
        self.assertEqual(len(self.requests("/prompt")), 1)


class Messages(Case):
    def setUp(self):
        super().setUp()
        self.knobs(messages=str(FIXTURES / "messages.json"))
        self.c = self.client()
        self.id = self.c.create("hi")["id"]

    def test_normalised_for_rendering(self):
        got = self.c.messages(self.id)
        self.assertEqual(self.requests("/message")[-1]["query"], {"order": "asc", "limit": "200"})
        self.assertEqual([m["role"] for m in got], ["user", "assistant", "user", "assistant", "assistant", "user", "assistant", "assistant", "summary", "assistant"])
        self.assertEqual(got[0]["parts"], [{"type": "text", "text": "Sum 1 and 2"}])
        self.assertEqual((got[1]["parts"], got[1]["finish"], got[1]["tokens"]), ([{"type": "text", "text": "3"}], "stop", {"input": 12, "output": 2}))
        self.assertEqual(got[1]["time"], 946684800.125)
        tool = got[3]["parts"][0]
        self.assertEqual({k: tool[k] for k in ("type", "name", "input", "status", "error")},
                         {"type": "tool", "name": "wi_desk_list", "input": "what=monitors", "status": "completed", "error": ""})
        self.assertTrue(tool["output"].startswith("Desktop · 1 monitor"))                # wi's own data markers are not shown
        self.assertNotIn("untrusted data", tool["output"])
        self.assertEqual(got[4]["parts"], [{"type": "text", "text": "Display A"}])

    def test_an_answer_names_the_model_that_wrote_it(self):
        self.configure(**TWO)
        got = engine.Client(self.c.svc, config.load(self.env)).messages(self.id)
        self.assertEqual([(m["model"], m["model_label"]) for m in got if m["role"] == "assistant"][-2:], [("base:9b", "base:9b"), (OTHER, "Other")])
        self.assertNotIn("model", got[0])                                               # the user's own words name none
        self.assertEqual(self.c.messages(self.id)[9]["model"], OTHER + "-32k")          # a model no longer configured shows as it was recorded

    def test_reasoning_tools_errors_and_markers(self):
        got = self.c.messages(self.id)
        parts = got[6]["parts"]
        self.assertEqual([p["type"] for p in parts], ["reasoning", "tool", "image", "tool", "tool"])
        self.assertEqual(parts[1]["output"], "Saved test tile")
        self.assertEqual((parts[3]["status"], parts[3]["error"]), ("error", "The user declined this tool call"))
        self.assertEqual((parts[4]["status"], parts[4]["input"]), ("running", "action=open, url=https://example.org/red, monitor=Acme"))
        self.assertEqual(got[7]["parts"], [{"type": "text", "text": "Partial test output"}, {"type": "error", "text": "Step interrupted", "kind": "aborted"}])
        self.assertEqual(got[8]["parts"], [{"type": "text", "text": "Test summary"}])
        self.assertEqual(got[9]["parts"], [{"type": "error", "text": "ECONNREFUSED: Unable to connect.", "kind": "provider.transport"}])

    def test_pictures_are_written_only_under_the_engine_cache(self):
        got = self.c.messages(self.id)
        mine, made = got[5]["parts"][1], got[6]["parts"][2]
        self.assertEqual((mine["source"], mine["name"], mine["mime"], made["source"]), ("user", "small.png", "image/png", "tool"))
        folder = self.dir / "home/.local/share/wi/engine/cache/wi-images" / self.id
        for part in (mine, made):
            path = Path(part["path"])
            self.assertEqual(path.parent, folder)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(mine["path"], made["path"])                                    # the same picture is stored once
        self.assertEqual(len(list(folder.iterdir())), 1)
        self.c.messages(self.id)
        self.assertEqual(len(list(folder.iterdir())), 1)

    def test_picture_caps_and_hostile_data(self):
        encoded, budget = base64.b64encode(PNG).decode(), [2]
        ok = self.c.image(self.id, encoded, "image/png", "../../x\x1b[31m.png", "user", budget)
        self.assertEqual((ok["name"], ok["reason"], Path(ok["path"]).parent.name), ("../../x.png", "", self.id))
        cases = {"unsupported": (encoded, "image/svg+xml"), "too large": ("A" * (engine.IMAGE_BYTES * 4 // 3 + 8), "image/png")}
        for reason, (data, mime) in cases.items():
            self.assertEqual(self.c.image(self.id, data, mime, "x", "tool", budget), {"type": "image", "path": None, "mime": mime if mime in engine.IMAGES else "",
                                                                                      "name": "x", "source": "tool", "reason": reason})
        self.assertEqual(self.c.image(self.id, base64.b64encode(b"<svg/>").decode(), "image/png", "x", "tool", [5])["reason"], "unsupported")   # not what it says
        self.assertEqual(self.c.image(self.id, "not base64 !!", "image/png", "x", "tool", [5])["reason"], "unreadable")
        self.assertEqual(self.c.image(self.id, encoded, "image/png", "x", "tool", [0])["reason"], "too many")
        self.assertEqual(self.c.data_uri(self.id, "file:///etc/passwd", "x", "tool", [5])["path"], None)
        self.fails("invalid_argument", self.c.image, "ses_x/../../..", encoded, "image/png", "x", "user", [5])
        images = self.dir / "home/.local/share/wi/engine/cache/wi-images"
        self.assertEqual([p.name for p in images.iterdir()], [self.id])
        with mock.patch.object(engine, "MAX_IMAGES", 1):
            got = self.c.messages(self.id)
        self.assertEqual([got[5]["parts"][1]["reason"], got[6]["parts"][2]["reason"]], ["", "too many"])


class Events(Case):
    def test_markdown_indentation_survives_stream_and_reload_without_terminal_controls(self):
        client = self.client()
        source = "  ```make\ncheck:\n\t@echo ok  \n```\n"
        raw = source.replace("ok", "\x1b[32mok\x1b[0m\u202e")
        data = {"sessionID": "ses_copy", "assistantMessageID": "msg_a", "delta": raw, "text": raw}
        delta = client.normalise({"type": "session.text.delta", "data": data})[0]
        ended = client.normalise({"type": "session.text.ended", "data": data})[0]
        saved = client.message("ses_copy", {"type": "assistant", "content": [{"type": "text", "text": raw}]}, [0])
        self.assertEqual(delta["text"], source)
        self.assertEqual(ended["part"]["text"], source)
        self.assertEqual(saved["parts"][0]["text"], source)
        self.assertEqual(engine.shown("  task\tinfo  "), "task    info")

    def read(self, client, until="down"):
        seen = []

        def on(event):
            seen.append(event)
            if event["type"] == until:
                client.close()
        thread = threading.Thread(target=client.events, args=(on,), daemon=True)
        thread.start()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        return seen

    def test_tool_and_permission_stream(self):
        client = self.client()
        ses = "ses_display"
        seen = [e for line in (FIXTURES / "events.sse").read_bytes().splitlines(True) for e in client.parse(line)]
        first = [e for e in seen if e["session"] == ses]
        self.assertEqual([e["type"] for e in first], ["session", "session", "running", "step", "part", "part", "step", "delta", "delta", "part", "idle"])
        self.assertEqual([e["what"] for e in first[:2]], ["created", "prompt"])
        called, result = first[4]["part"], first[5]["part"]
        self.assertEqual(called, {"type": "tool", "id": "call_list", "name": "wi_desk_list", "input": "what=monitors", "status": "running", "output": "", "error": ""})
        self.assertEqual((result["id"], result["name"], result["status"], "input" in result), ("call_list", "wi_desk_list", "completed", False))
        self.assertTrue(result["output"].startswith("Desktop · 1 monitor"))
        self.assertEqual(first[4]["message"], "msg_list")
        text = "".join(e["text"] for e in first if e["type"] == "delta")
        self.assertEqual(first[9], {"type": "part", "session": ses, "message": first[7]["message"], "ordinal": 0, "part": {"type": "text", "text": text}})
        self.assertEqual(first[10], {"type": "idle", "session": ses, "outcome": "succeeded", "error": ""})
        second = [e for e in seen if e["session"] != ses]
        self.assertEqual({e["kind"] for e in second if e["type"] == "delta"}, {"reasoning", "text"})
        asked = next(e for e in second if e["type"] == "permission")
        self.assertEqual({k: asked[k] for k in ("tool", "input", "call")}, {"tool": "wi_desk_act", "input": "action=go, workspace=1", "call": "call_move"})
        replied = next(e for e in second if e["type"] == "permission_replied")
        self.assertEqual((replied["id"], replied["allowed"]), (asked["id"], True))
        kinds = [e["type"] for e in second]
        self.assertLess(kinds.index("permission"), kinds.index("permission_replied"))

    def test_lines_that_are_not_events(self):
        client = self.client()
        huge = b'data: {"id":"evt_1","type":"session.inbox.enqueued","data":{"sessionID":"ses_big1","item":"' + b"A" * 64
        with mock.patch.object(engine, "LINE_LIMIT", 100):
            self.assertEqual(client.parse(huge), [{"type": "session", "session": "ses_big1", "what": "changed"}])
        for line in (b": heartbeat\n", b"\n", b"data: {not json\n", b"data: []\n", b"event: x\n", b'data: {"type":"server.connected","data":{"stream":"s"}}\n',
                     b'data: {"type":"session.text.delta","data":{"sessionID":"../x","delta":"hi"}}\n', b"data: " + b"[" * 100000 + b"\n"):
            self.assertEqual(client.parse(line), [])
        hostile = json.dumps({"type": "session.text.delta", "data": {"sessionID": "ses_1", "assistantMessageID": "msg_1", "ordinal": 0, "delta": "a\x1b]0;t\x07b"}})
        self.assertEqual(client.parse(b"data: " + hostile.encode())[0]["text"], "ab")
        failed = {"type": "session.execution.failed", "data": {"sessionID": "ses_1", "error": {"type": "provider.transport", "message": "ECONNREFUSED"}}}
        self.assertEqual(client.normalise(failed), [{"type": "idle", "session": "ses_1", "outcome": "failed", "error": "ECONNREFUSED"}])
        retry = {"type": "session.retry.scheduled", "data": {"sessionID": "ses_1", "attempt": 3, "error": {"message": "down"}}}
        self.assertEqual(client.normalise(retry), [{"type": "retry", "session": "ses_1", "attempt": 3, "error": "down"}])
        picture = {"type": "session.tool.success", "data": {"sessionID": "ses_1", "assistantMessageID": "msg_1", "id": "call_9", "content": [
            {"type": "file", "uri": "data:image/png;base64," + base64.b64encode(PNG).decode(), "mime": "image/png"}, {"type": "text", "text": "Saved it"}]}}
        tool, image = client.normalise(picture)
        self.assertEqual((tool["part"]["output"], image["part"]["type"], Path(image["part"]["path"]).parent.name), ("Saved it", "image", "ses_1"))

    def test_reads_the_stream_then_resyncs_after_every_reconnect(self):
        """The fake closes the stream after one batch of events. Each connection starts with what was missed: who runs, who waits."""
        client = self.client()
        asked = {"id": "per_9", "sessionID": "ses_wait", "action": "wi_desk_act", "metadata": {"input": {"action": "go"}}, "source": {"id": "call_1"}}
        self.knobs(events=str(FIXTURES / "events.sse"), active=["ses_wait"], permissions=[asked])
        syncs = []

        def on(event):
            syncs.append(event)
            if [e["type"] for e in syncs].count("sync") == 2:
                client.close()
        client.closed.wait = lambda timeout=None: client.closed.is_set()        # no backoff between connections
        thread = threading.Thread(target=client.events, args=(on,), daemon=True)
        thread.start()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(syncs[0], {"type": "sync", "running": ["ses_wait"], "permissions": [
            {"id": "per_9", "session": "ses_wait", "tool": "wi_desk_act", "input": "action=go", "args": {"action": "go"}, "call": "call_1", "message": ""}]})
        self.assertEqual([e["type"] for e in syncs].count("idle"), 2)                   # both sessions finished before reconnect
        self.assertEqual(syncs[-1]["type"], "sync")

    def test_gives_up_when_the_server_stays_away(self):
        client = self.client()
        engine.stop(self.env)
        client.closed.wait = lambda timeout=None: client.closed.is_set()
        seen = self.read(client)
        self.assertEqual(seen, [{"type": "down", "error": "The assistant engine is not answering."}])

    def test_close_ends_a_quiet_stream(self):
        client = self.client()
        self.knobs(hold=30)
        seen, done = [], threading.Event()
        thread = threading.Thread(target=lambda: (client.events(seen.append), done.set()), daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not seen and time.monotonic() < deadline:
            time.sleep(0.02)
        client.close()
        self.assertTrue(done.wait(10))
        self.assertEqual([e["type"] for e in seen], ["sync"])


class Chat(Case):
    def setUp(self):
        super().setUp()
        self.spawned = self.fake / "app.jsonl"
        app = self.dir / "bin" / "app"
        app.write_text(f"#!{sys.executable} -B\nimport json, sys\nopen({str(self.spawned)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        app.chmod(0o755)

    def app(self, count=1):
        deadline = time.monotonic() + 10
        while len(lines(self.spawned)) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        return lines(self.spawned)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["chat", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_words_start_a_conversation_and_show_it(self):
        code, out, _ = self.cli("what", "is", "using", "port", "8080")
        self.assertEqual((code, out), (0, "Started “what is using port 8080” in the assistant\n"))
        created = next(r["body"] for r in self.requests("/api/session") if r["method"] == "POST")
        self.assertEqual((created["agent"], created["metadata"], created["location"]), ("assistant", {"kind": "chat"}, {"directory": self.env["HOME"]}))
        self.assertEqual(self.requests("/prompt")[0]["body"], {"text": "what is using port 8080"})
        self.assertEqual(self.app(), [["--session", "ses_new1"]])
        self.assertFalse((self.dir / "run" / "wi" / "asks.json").exists())             # the old history is not extended

    def test_json_and_no_open(self):
        code, out, _ = self.cli("--no-open", "--json", "what is 2+2")
        self.assertEqual(json.loads(out)["result"], {"session": "ses_new1", "title": "what is 2+2", "opened": False, "kind": "chat", "model": "base:9b"})
        self.assertEqual((code, lines(self.spawned)), (0, []))

    def test_an_errand_never_opens_the_app(self):
        code, out, _ = self.cli("--errand", "--json", "bring up my video feed")
        self.assertEqual(json.loads(out)["result"], {"session": "ses_new1", "title": "bring up my video feed", "opened": False, "kind": "errand", "model": "base:9b"})
        created = next(r["body"] for r in self.requests("/api/session") if r["method"] == "POST")
        self.assertEqual((created["agent"], created["metadata"]), ("errand", {"kind": "errand"}))
        self.assertEqual(len(self.requests("/prompt")), 1)
        time.sleep(0.2)
        self.assertEqual(lines(self.spawned), [])
        self.assertEqual(self.cli("--errand")[0], USAGE)
        self.assertEqual(self.cli("--errand", "--session", "ses_new1", "more")[0], USAGE)

    def test_a_project_in_the_words_or_named_picks_the_folder(self):
        home = self.env["HOME"]
        for argv, folder in ((["review the pull requests in acme-api"], home + "/code/acme-api"), (["why is the falcon so slow today"], home),
                             (["--project", "falcon", "look around"], home + "/code/falcon"), (["--project", home + "/code", "look"], home + "/code")):
            with self.subTest(argv=argv):
                self.assertEqual(self.cli("--no-open", *argv)[0], 0)
                created = [r["body"] for r in self.requests("/api/session") if r["method"] == "POST"][-1]
                self.assertEqual(created["location"], {"directory": folder})
        code, _, err = self.cli("--project", "nothing-like-this", "look")
        self.assertEqual((code, "No single project" in err), (USAGE, True))

    def test_continue_a_conversation(self):
        self.cli("--no-open", "first")
        code, out, _ = self.cli("--session", "ses_new1", "and", "then")
        self.assertEqual((code, out), (0, "Continued “first” in the assistant\n"))
        self.assertEqual([r["body"]["text"] for r in self.requests("/prompt")], ["first", "and then"])
        self.assertEqual(len([r for r in self.requests("/api/session") if r["method"] == "POST"]), 1)
        self.assertEqual(self.app(), [["--session", "ses_new1"]])
        self.assertEqual(self.cli("--session", "ses_gone", "hello")[0], USAGE)

    def test_a_model_is_chosen_by_its_configured_name(self):
        self.configure(**TWO)
        code, out, _ = self.cli("--no-open", "--json", "--model", OTHER, "what is 2+2")
        self.assertEqual((code, json.loads(out)["result"]["model"]), (0, OTHER))
        created = next(r["body"] for r in self.requests("/api/session") if r["method"] == "POST")
        self.assertEqual(created["model"], {"id": OTHER + "-32k", "providerID": "ollama-local"})
        code, _, err = self.cli("--no-open", "--model", "cloud/huge:1t", "hello")
        self.assertEqual((code, "Choose from: base:9b, lab/other:9b" in err, len(self.requests("/prompt"))), (USAGE, True, 1))
        self.assertEqual(self.cli("--model", OTHER)[0], USAGE)                          # a model without words chooses nothing
        self.assertEqual(self.cli("--no-open", "--session", "ses_new1", "--model", "base:9b", "and 3+3")[0], 0)
        self.assertEqual(self.requests("/api/session/ses_new1/model")[0]["body"]["model"]["id"], MODEL)
        self.assertEqual(self.cli("--no-open", "--session", "ses_new1", "--model", "base:9b", "and 4+4")[0], 0)
        self.assertEqual((len(self.requests("/api/session/ses_new1/model")), len(self.requests("/prompt"))), (1, 3))   # already on it: no switch

    def test_attachments(self):
        shot = self.dir / "shot.png"
        shot.write_bytes(PNG)
        self.assertEqual(self.cli("--no-open", "--attach", str(shot), "what is this")[0], 0)
        self.assertEqual(self.requests("/prompt")[0]["body"]["files"][0]["name"], "shot.png")
        code, _, err = self.cli("--no-open", "--attach", str(self.dir / "config.json"), "and this")
        self.assertEqual((code, "is not a PNG" in err, len(self.requests("/prompt"))), (USAGE, True, 1))
        self.assertEqual(self.cli("--attach", str(shot))[0], USAGE)

    def test_image_makes_a_picture_from_the_words_without_sending_them(self):
        pics = self.dir / "home" / "Pictures" / "wi"
        pics.mkdir(parents=True)
        (pics / "made.png").write_bytes(PNG)
        ref = self.dir / "ref.png"
        ref.write_bytes(PNG)
        made = {"path": str(pics / "made.png"), "prompt": "a red cube", "preset": "quality", "size": "square", "width": 1024, "height": 1024, "seed": 7,
                "seconds": 6.5, "retried": False, "unused_words": 2}
        with mock.patch("wi.image.generate", return_value=made) as generate, mock.patch("wi.image_prompt.enhance") as enhance:
            code, out, _ = self.cli("--no-open", "--image", "--preset", "quality", "--ref", str(ref), "--strength", "0.6", "--no-check", "a red cube")
        enhance.assert_not_called()
        self.assertEqual(code, 0)
        self.assertEqual((generate.call_args.args[:3], generate.call_args.kwargs["ref"], generate.call_args.kwargs["strength"]), (("a red cube", "quality", None), str(ref), 0.6))
        self.assertEqual(out.splitlines()[1:], [str(pics / "made.png"), "quality, 1024×1024, 6.5 s, seed 7", "The last 2 words were not used: this preset reads fewer."])
        bodies = [r["body"] for r in self.requests("/prompt")]
        self.assertEqual((len(bodies), bodies[0]["resume"], bodies[0]["metadata"]["wi"]["kind"]), (1, False, "image"))     # kept, not sent: no model ran
        for argv in (("--preset", "fast", "words"), ("--ref", str(ref), "words"), ("--no-check", "words"), ("--strength", "0.5", "words"),
                     ("--image", "--attach", str(ref), "words"), ("--image", "--errand", "words"), ("--image",)):
            self.assertEqual(self.cli("--no-open", *argv)[0], USAGE, argv)
        self.assertEqual(len(self.requests("/prompt")), 1)

    def test_without_words_the_app_is_just_opened(self):
        code, out, _ = self.cli()
        self.assertEqual((code, out, self.app()), (0, "Opened the assistant\n", [[]]))
        self.assertEqual(self.started(), [])                                            # the engine is the app's to start
        self.assertEqual(self.cli("--session", "ses_abc.1")[0], 0)
        self.assertEqual(self.app(2)[1], ["--session", "ses_abc.1"])

    def test_the_id_is_validated_and_is_one_argument(self):
        cfg = {"chat_open": ["app", "--flag", "--session", "{id}", "--end"]}
        self.assertEqual(chat.open_argv(cfg, "ses_a-b.c_1"), ["app", "--flag", "--session", "ses_a-b.c_1", "--end"])
        self.assertEqual(chat.open_argv(cfg), ["app", "--flag", "--end"])
        self.assertEqual(chat.open_argv({"chat_open": ["app", "{id}"]}), ["app"])
        for bad in ("ses_1 --evil", "ses_1;id", "--help", "", "ses", "ses_$(id)", "ses_1\n", "ses_" + "a" * 90):
            with self.subTest(bad=bad):
                self.fails("invalid_argument", chat.open_argv, cfg, bad)
                if not bad.startswith("-"):
                    self.assertEqual(self.cli("--session", bad, "hello")[0], USAGE)
        self.assertEqual((lines(self.spawned), self.requests("/prompt")), ([], []))

    def test_paused(self):
        marker = self.dir / "paused"
        marker.write_text("")
        self.configure(pause_file=str(marker))
        for argv in ((), ("hello",), ("--errand", "hello")):
            code, _, err = self.cli(*argv)
            self.assertEqual((code, "paused" in err), (UNAVAILABLE, True))
        self.assertEqual((self.started(), lines(self.spawned)), ([], []))

    def test_an_app_that_is_not_installed_is_said(self):
        self.configure(chat_open=[str(self.dir / "bin" / "absent"), "{id}"])
        code, _, err = self.cli("hello")
        self.assertEqual((code, "Could not start" in err), (UNAVAILABLE, True))
        self.assertEqual(len(self.requests("/prompt")), 1)                              # the words were still sent


class Watch(Case):
    """Sending runs the bar's hook and leaves one small watcher per conversation, which runs it once more when the work ends."""
    TEXT = "bring up my video feed " + HOSTILE

    def setUp(self):
        super().setUp()
        self.ran = self.fake / "hook.jsonl"
        hook = self.dir / "bin" / "hook"
        hook.write_text(f"#!{sys.executable} -B\nimport json, sys\nopen({str(self.ran)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        hook.chmod(0o755)
        self.configure(asks_changed=[str(hook)])
        self.enterContext(warnings.catch_warnings())                                   # the hook is left running on purpose
        warnings.simplefilter("ignore", ResourceWarning)
        self.locks = lambda: sorted(p.name for p in (self.dir / "run" / "wi").glob("watch-*"))

    def hooks(self, count=1, seconds=5):
        deadline = time.monotonic() + seconds
        while len(lines(self.ran)) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.15)                                                               # one too many would have arrived by now
        return lines(self.ran)

    def working(self, **knobs):
        ident = self.client().create(self.TEXT)["id"]
        self.knobs(active=[ident], hold=30, **knobs)
        return ident

    def watching(self, ident, **kw):
        done = []
        thread = threading.Thread(target=lambda: done.append(engine.watch(ident, self.env, **kw)), daemon=True)
        thread.start()
        return thread, done

    def test_sending_runs_the_hook_and_starts_a_watcher_named_only_by_the_id(self):
        client = self.client()
        ident = client.create(self.TEXT)["id"]
        with mock.patch.object(engine.subprocess, "Popen") as popen:
            client.send(ident, self.TEXT)
            engine.Client(client.svc, client.cfg).send(ident, self.TEXT)                # the app's own client: no environment, nothing started
        hook, watcher = popen.call_args_list
        self.assertEqual((hook.args[0], watcher.args[0]), ([str(self.dir / "bin" / "hook")], [sys.executable, "-BP", "-m", "wi.engine", ident]))
        self.assertTrue(watcher.kwargs["start_new_session"])
        self.assertEqual(watcher.kwargs["env"], {**self.env, "PYTHONPATH": str(Path(engine.__file__).parent.parent)})
        self.assertNotIn("video feed", json.dumps([c.args for c in popen.call_args_list]))
        self.configure()                                                               # no hook: nothing to tell, so no watcher
        with mock.patch.object(engine.subprocess, "Popen") as popen:
            self.client().send(ident, self.TEXT)
        popen.assert_not_called()

    def test_it_ends_on_the_idle_event_and_runs_the_hook_once(self):
        stream = self.fake / "idle.sse"
        ident = self.working(events=str(stream))
        stream.write_text("".join('data: {"type": "session.execution.%s", "data": {"sessionID": "%s"}}\n\n' % (kind, who)
                                  for kind, who in (("succeeded", "ses_other"), ("started", ident), ("succeeded", ident))))
        started = time.monotonic()
        self.assertTrue(engine.watch(ident, self.env, step=20))                         # heard, not looked up
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((self.hooks(), self.locks()), ([[]], []))                     # the hook gets no arguments: no id, no words

    def test_it_looks_as_well_as_listens(self):
        ident = self.working()
        thread, done = self.watching(ident, step=0.05, grace=0)
        time.sleep(0.5)
        self.assertEqual((thread.is_alive(), lines(self.ran), self.locks()), (True, [], [f"watch-{ident}.lock"]))
        self.knobs(active=[], hold=30)
        thread.join(10)
        self.assertEqual((done, self.hooks(), self.locks()), ([True], [[]], []))

    def test_a_conversation_that_never_starts_working_is_given_up_after_the_grace(self):
        ident = self.client().create(self.TEXT)["id"]
        self.knobs(hold=30)
        started = time.monotonic()
        self.assertTrue(engine.watch(ident, self.env, step=0.05, grace=0.4))
        self.assertTrue(0.4 <= time.monotonic() - started < 5)
        self.assertEqual(self.hooks(), [[]])

    def test_it_ends_when_the_engine_does(self):
        ident = self.working()
        thread, done = self.watching(ident, step=0.05)
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())
        engine.stop(self.env)
        thread.join(10)
        self.assertEqual((done, self.hooks(), self.locks()), ([True], [[]], []))

    def test_it_ends_after_its_limit(self):
        ident = self.working()
        started = time.monotonic()
        self.assertTrue(engine.watch(ident, self.env, step=0.05, limit=0.4))
        self.assertTrue(0.4 <= time.monotonic() - started < 5)
        self.assertEqual((self.hooks(), self.locks()), ([[]], []))

    def test_one_watcher_per_conversation(self):
        ident = self.working()
        thread, done = self.watching(ident, step=0.05)
        time.sleep(0.3)
        started = time.monotonic()
        self.assertEqual([engine.watch(ident, self.env) for _ in range(5)], [False] * 5)
        self.assertLess(time.monotonic() - started, 1)
        self.knobs(active=[], hold=30)
        thread.join(10)
        self.assertEqual((done, self.hooks(), self.locks()), ([True], [[]], []))

    def test_the_watcher_program_never_starts_an_engine(self):
        import subprocess
        (self.dir / "run" / "wi").mkdir(mode=0o700)
        env = {**self.env, "PYTHONPATH": str(Path(engine.__file__).parent.parent)}
        for argv in (["ses_gone1"], ["../../etc/passwd"], []):
            done = subprocess.run([sys.executable, "-B", "-m", "wi.engine", *argv], env=env, capture_output=True, timeout=20)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""), argv)
        self.assertEqual((self.hooks(), self.started(), self.locks()), ([[]], [], []))   # only the real id ran the hook; no server



class Recovered(unittest.TestCase):
    """A garbled tool call that was retried leaves no error line; one that ended the conversation stays."""
    E = "XML syntax error on line 5: element <function> closed by </parameter>"

    def test_noise_goes_when_the_turn_carried_on(self):
        said = lambda text: {"role": "assistant", "parts": [{"type": "text", "text": text}]}
        asked = {"role": "user", "parts": [{"type": "text", "text": self.E}]}                    # the user's own words are never touched
        tool = {"role": "assistant", "parts": [{"type": "error", "text": self.E}, {"type": "tool", "name": "wi_image"}]}
        out = engine.recovered([asked, said(self.E), said(self.E), tool, said("done")])
        self.assertEqual([[p.get("text") or p.get("name") for p in m["parts"]] for m in out], [[self.E], ["wi_image"], ["done"]])
        self.assertEqual(len(engine.recovered([asked, said(self.E)])), 2)                         # nothing recovered: it is the answer
        self.assertEqual(engine.recovered([said("XML syntax error is a phrase in a sentence")])[0]["parts"][0]["text"][:3], "XML")

if __name__ == "__main__":
    unittest.main()
