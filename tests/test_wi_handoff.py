"""wi open: the hand-off to the OpenCode app, against a fake opencode service and fake executables. No model is contacted."""
import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.parse

from wi import agent, asks, handoff
from wi.cli import main
from wi.result import UNAVAILABLE, USAGE, WiError

HOSTILE = "review $(touch pwned) `id` \"q\" 'q' ; rm -rf x && curl x | sh\nsecond line\x1b]0;title\x07\x1b[31mred --flag"
MODEL, PASSWORD = "base:9b-32k", "s3cret"
RECORD = """#!{python}
import json, os, shutil, sys
with open({log!r}, "a") as f:
    f.write(json.dumps([os.path.basename(sys.argv[0]), sys.argv[1:], sys.stdin.read() if {stdin} else ""]) + "\\n")
if sys.argv[1:] == ["service", "start"] and os.path.exists({ready!r}):
    os.makedirs(os.path.dirname({target!r}), exist_ok=True)
    shutil.copy({ready!r}, {target!r})
"""


class Service:
    """A tiny stand-in for the opencode background service. Knobs are plain attributes."""

    def __init__(self):
        self.requests, self.sessions = [], {}
        self.models = [{"id": MODEL, "providerID": "ollama-local"}, {"id": "cloud-large", "providerID": "cloudco"}]
        self.agents = [{"id": "build"}, {"id": "title", "hidden": True}]
        self.providers = [{"id": "ollama-local", "settings": {"baseURL": "http://127.0.0.1:11435/v1"}},
                          {"id": "cloudco", "settings": {"baseURL": "https://api.cloudco.invalid/v1"}}]
        self.new_id, self.kept_model, self.keep_title, self.agent_status, self.delay = "ses_abc123", None, True, 200, 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, data=None):
                raw = b"" if data is None else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def handle_one(self):
                time.sleep(outer.delay)
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                url = urllib.parse.urlsplit(self.path)
                outer.requests.append({"method": self.command, "path": url.path, "query": dict(urllib.parse.parse_qsl(url.query)),
                                       "body": body, "auth": self.headers.get("Authorization")})
                if self.headers.get("Authorization") != "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode():
                    return self.reply(401, {"_tag": "UnauthorizedError", "message": "no"})
                parts = url.path.strip("/").split("/")
                if (self.command, url.path) == ("GET", "/api/model"):
                    return self.reply(200, {"data": outer.models})
                if (self.command, url.path) == ("GET", "/api/provider"):
                    return self.reply(200, {"data": outer.providers})
                if (self.command, url.path) == ("GET", "/api/agent"):
                    return self.reply(outer.agent_status, {"data": outer.agents})
                if (self.command, url.path) == ("POST", "/api/session"):
                    info = {"id": outer.new_id, "agent": body["agent"], "model": outer.kept_model or body["model"],
                            "location": body["location"], **({"title": body["title"]} if outer.keep_title else {})}
                    outer.sessions[outer.new_id] = info
                    return self.reply(200, {"data": info})
                if parts[:2] == ["api", "session"] and len(parts) >= 3 and parts[2] in outer.sessions:
                    if self.command == "GET" and len(parts) == 3:
                        return self.reply(200, {"data": outer.sessions[parts[2]]})
                    if self.command == "DELETE" and len(parts) == 3:
                        del outer.sessions[parts[2]]
                        return self.reply(204)
                    if self.command == "POST" and parts[3:] == ["prompt"]:
                        return self.reply(200, {"data": {"id": "msg_1"}})
                self.reply(404, {"_tag": "SessionNotFoundError", "message": "no"})

            do_GET = do_POST = do_DELETE = handle_one

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *a: None          # a client that gave up waiting is expected
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def seen(self):
        return [(r["method"], r["path"]) for r in self.requests]

    def prompt(self):
        return next(r["body"] for r in self.requests if r["path"].endswith("/prompt"))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("bin", "run", "home/code/acme-api/.git", "home/code/falcon/.git"):
            (self.dir / name).mkdir(parents=True, mode=0o700)
        self.home, self.log = self.dir / "home", self.dir / "argv.jsonl"
        self.service_file = self.home / ".local" / "state" / "opencode" / "service.json"
        for name in ("opencode", "opencode-desktop", "wl-copy"):
            exe = self.dir / "bin" / name
            exe.write_text(RECORD.format(python=sys.executable, log=str(self.log), stdin=name == "wl-copy",
                                         ready=str(self.dir / "ready.json"), target=str(self.service_file)))
            exe.chmod(0o755)
        self.cfgfile = self.dir / "config.json"
        self.cfgfile.write_text("{}")
        self.env = {"WI_CONFIG": str(self.cfgfile), "WI_OLLAMA_PORT": "11435", "WI_OLLAMA_MODEL": "base:9b", "HOME": str(self.home),
                    "XDG_RUNTIME_DIR": str(self.dir / "run"), "PATH": f"{self.dir / 'bin'}:/usr/bin:/bin"}
        self.service = Service()
        self.addCleanup(self.service.close)
        self.write_service(self.service_file)
        tags = lambda method, url, body=None, timeout=10: (200, {"models": [{"name": "base:9b"}, {"name": MODEL}]})
        for p in (mock.patch.object(agent, "call", tags), mock.patch.object(handoff, "START_WAIT", 2), mock.patch.object(handoff, "LOAD_WAIT", 0)):
            p.start()
            self.addCleanup(p.stop)

    def write_service(self, path, url=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"url": url or self.service.url, "password": PASSWORD, "pid": 1}))

    def config(self, **keys):
        self.cfgfile.write_text(json.dumps(keys))

    def argv(self, name=None, wait=True):
        """What the fake executables were started with. The app is started detached, so give it a moment."""
        deadline = time.monotonic() + (2 if wait else 0)
        while wait and not (self.log.exists() and self.log.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.02)
        lines = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [(n, a) for n, a, _ in lines if name in (None, n)]

    def run_open(self, text="tidy the readme", **kw):
        return handoff.run(text, self.env, **kw)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        # stdin is replaced: `wi open` with no words reads it, and a test must not wait on the developer's terminal or pipe.
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(sys, "stdin", io.StringIO("")):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()


class Create(Case):
    def test_session_is_created_read_back_and_opened(self):
        result = self.run_open("tidy the readme in acme-api")
        self.assertEqual(self.service.seen(), [("GET", "/api/model"), ("GET", "/api/provider"), ("POST", "/api/session"),
                                               ("GET", "/api/session/ses_abc123"), ("GET", "/api/agent"),
                                               ("POST", "/api/session/ses_abc123/prompt")])
        self.assertEqual(self.service.requests[1]["query"], {"location[directory]": str(self.home / "code" / "acme-api")})
        created = self.service.requests[2]["body"]
        project = str(self.home / "code" / "acme-api")
        self.assertEqual(created, {"agent": "build", "model": {"id": MODEL, "providerID": "ollama-local"},
                                   "location": {"directory": project}, "title": "tidy the readme in acme-api", "metadata": {"source": "wi"}})
        self.assertEqual(self.service.requests[0]["query"], {"location[directory]": project})
        self.assertEqual(self.argv("opencode-desktop"), [("opencode-desktop", ["opencode://session/ses_abc123"])])
        self.assertEqual({k: result[k] for k in ("session", "directory", "project", "model", "provider", "agent", "opened")},
                         {"session": "ses_abc123", "directory": project, "project": "acme-api", "model": MODEL,
                          "provider": "ollama-local", "agent": "build", "opened": True})
        self.assertFalse(self.argv("opencode"))                                     # the service was up: nothing was started

    def test_a_session_that_is_not_local_is_deleted_and_nothing_is_sent(self):
        for kept in ({"id": "cloud-large", "providerID": "cloudco"}, {"id": "other", "providerID": "ollama-local"}, "junk", None):
            self.service.requests.clear()
            self.service.kept_model = kept or {"providerID": "ollama-local"}
            with self.assertRaises(WiError) as c:
                self.run_open()
            self.assertEqual(c.exception.code, "handoff_not_local")
            self.assertEqual(self.service.seen()[-1], ("DELETE", "/api/session/ses_abc123"))
            self.assertNotIn("/api/session/ses_abc123/prompt", [p for _, p in self.service.seen()])
            self.assertEqual(self.service.sessions, {})
        self.assertFalse(self.argv(wait=False))

    def test_missing_local_model_fails_before_creating(self):
        for listed in ([{"id": "cloud-large", "providerID": "cloudco"}], [{"id": MODEL, "providerID": "cloudco"}],
                       [{"id": "base:9b", "providerID": "ollama-local"}], ["junk", 7]):
            self.service.requests.clear()
            self.service.models = listed
            with self.assertRaises(WiError) as c:
                self.run_open()
            self.assertEqual((c.exception.code, c.exception.exit), ("handoff_no_local_model", UNAVAILABLE))
            self.assertEqual(self.service.seen(), [("GET", "/api/model")])

    def test_a_folder_whose_local_provider_points_elsewhere_gets_nothing(self):
        """A project's own opencode.json can repoint the provider while its id and the session's model still read as local."""
        other = lambda url: [{"id": "ollama-local", "settings": {"baseURL": url}}]
        for providers in (other("http://127.0.0.1:49701/v1"), other("http://models.example.invalid:11435/v1"), other("https://127.0.0.1:11435/v1"),
                          other("http://127.0.0.1/v1"), other("http://[bad/v1"), other(7), other("http://127.0.0.1:11435/v1") * 2,
                          [{"id": "ollama-local"}], [{"id": "ollama-local", "settings": "x"}], [], ["junk"], {"id": "ollama-local"}, None):
            self.service.requests.clear()
            self.service.providers = providers
            with self.assertRaises(WiError) as c:
                self.run_open("tidy the readme in acme-api")
            self.assertEqual((c.exception.code, c.exception.exit), ("handoff_not_local", UNAVAILABLE), providers)
            self.assertEqual(self.service.seen(), [("GET", "/api/model"), ("GET", "/api/provider")])
        self.assertFalse(self.argv(wait=False))

    def test_a_folder_the_service_is_still_loading_is_waited_for(self):
        ready, self.service.providers, self.service.models = (self.service.providers, self.service.models), [], []
        threading.Timer(0.4, lambda: (setattr(self.service, "providers", ready[0]), setattr(self.service, "models", ready[1]))).start()
        with mock.patch.object(handoff, "LOAD_WAIT", 3):
            self.assertEqual(self.run_open(show=False)["session"], "ses_abc123")

    def test_hostile_session_ids_never_reach_a_command_line(self):
        for bad in ("ses_a; rm -rf ~", "ses_a b", "ses/../../x", "ses_$(id)", "--help", "", "x" * 20, "ses_" + "a" * 200, 7, None,
                    "ses_a\nb", "ses_ok\x1b[31m"):
            self.service.new_id = bad
            with self.assertRaises(WiError) as c:
                self.run_open()
            self.assertEqual(c.exception.code, "handoff_failed")
            with self.assertRaises(WiError):
                handoff.reopen({"session": bad}, self.env)
        self.assertFalse(self.argv(wait=False))
        self.assertFalse([p for _, p in self.service.seen() if p.endswith("/prompt")])

    def test_text_travels_as_json_only(self):
        self.run_open(HOSTILE, show=True)
        sent = self.service.prompt()["text"]
        self.assertEqual(sent, "review $(touch pwned) `id` \"q\" 'q' ; rm -rf x && curl x | sh\nsecond linered --flag")
        self.assertNotIn("\x1b", json.dumps(self.service.requests[1]["body"]))
        self.assertEqual(self.argv(), [("opencode-desktop", ["opencode://session/ses_abc123"])])      # and no wl-copy
        self.assertFalse((self.home / "pwned").exists() or Path("pwned").exists())

    def test_empty_long_and_no_folder(self):
        for text in ("", " \n\x1b[0m", "x" * (handoff.TEXT_LIMIT + 1)):
            with self.assertRaises(WiError) as c:
                self.run_open(text)
            self.assertEqual((c.exception.code, c.exception.exit), ("invalid_argument", USAGE))
        self.assertEqual(self.service.requests, [])

    def test_directory_falls_back_to_the_configured_folder_then_home(self):
        self.assertEqual(self.run_open(show=False)["directory"], str(self.home))
        self.config(handoff_directory="~/code", handoff_agent="plan")
        result = self.run_open(show=False)
        self.assertEqual((result["directory"], result["agent"]), (str(self.home / "code"), "plan"))
        self.config(handoff_agent="x; rm")
        self.assertEqual(self.run_open(show=False)["agent"], "build")

    def test_a_weak_project_match_is_only_suggested(self):
        result = self.run_open("a falcon flew over the lake today", show=False)
        self.assertEqual((result["project"], result["suggestion"], result["directory"]), (None, "falcon", str(self.home)))
        result = self.run_open("review the falcon repo", show=False)
        self.assertEqual((result["project"], result["suggestion"]), ("falcon", None))

    def test_paused_blocks(self):
        marker = self.dir / "paused"
        marker.touch()
        self.config(pause_file=str(marker))
        with self.assertRaises(WiError) as c:
            self.run_open()
        self.assertEqual((c.exception.code, c.exception.exit), ("paused", UNAVAILABLE))
        self.assertEqual(self.service.requests, [])
        self.assertFalse(self.argv(wait=False))

    def test_no_local_model_configured(self):
        env = {k: v for k, v in self.env.items() if not k.startswith("WI_OLLAMA")}
        with self.assertRaises(WiError) as c:
            handoff.run("x", env)
        self.assertEqual(c.exception.code, "handoff_unavailable")
        self.assertEqual(self.service.requests, [])


class Delivery(Case):
    QUEUED = {"text": "tidy the readme", "delivery": "queue", "resume": False}
    SENT = {"text": "tidy the readme"}

    def outcome(self, **knobs):
        self.service.requests.clear()
        for key, value in knobs.items():
            setattr(self.service, key, value)
        result = self.run_open(show=False)
        return self.service.prompt(), result["delivery"]

    def test_prefill_queues_without_resuming_and_never_reads_the_agents(self):
        self.config(handoff_send="prefill")
        self.assertEqual(self.outcome(), (self.QUEUED, "waiting"))
        self.assertNotIn(("GET", "/api/agent"), self.service.seen())

    def test_send_is_the_owners_override(self):
        self.config(handoff_send="send")
        self.assertEqual(self.outcome(agents=[{"id": "title", "model": {"id": "x", "providerID": "cloudco"}}]), (self.SENT, "sent"))
        self.assertEqual(self.outcome(keep_title=False), (self.QUEUED, "waiting"))         # no title: the naming call is back

    def test_a_folder_with_its_own_opencode_configuration_is_never_sent_to(self):
        project = self.home / "code" / "acme-api"
        for mode in ("send", "auto"):
            self.config(handoff_send=mode)
            for name in ("opencode.json", "opencode.jsonc", ".opencode"):
                (project / name).mkdir()
                self.service.requests.clear()
                result = self.run_open("tidy the readme in acme-api", show=False)
                self.assertEqual((self.service.prompt()["delivery"], result["delivery"]), ("queue", "waiting"), (mode, name))
                self.assertIn("its own opencode configuration", result["reason"])
                (project / name).rmdir()
        self.config(handoff_send="send")
        self.assertEqual(self.run_open("tidy the readme in acme-api", show=False)["delivery"], "sent")

    def test_auto_sends_only_when_title_summary_and_compaction_are_proven_local(self):
        local = lambda name: {"id": name, "model": {"id": MODEL, "providerID": "ollama-local"}}
        cloud = lambda name: {"id": name, "model": {"id": "x", "providerID": "cloudco"}}
        every = [local("title"), local("summary"), local("compaction")]
        self.assertEqual(self.outcome(agents=[{"id": "build"}] + every), (self.SENT, "sent"))
        for agents in ([{"id": "build"}], [], every[:2], every[1:], [local("title")],          # not listed proves nothing
                       every[:2] + [{"id": "compaction"}], every[:2] + [cloud("compaction")], every[1:] + [cloud("title")],
                       [every[0], cloud("summary"), every[2]], every + [{"id": "title"}], every + [cloud("summary")],
                       every[1:] + [{"id": "title", "model": "ollama-local"}], every + ["junk"], {"id": "title"}, None):
            self.assertEqual(self.outcome(agents=agents), (self.QUEUED, "waiting"), agents)
        self.assertEqual(self.outcome(agents=every, agent_status=500), (self.QUEUED, "waiting"))
        self.assertEqual(self.outcome(agents=every, agent_status=200, keep_title=False), (self.QUEUED, "waiting"))

    def test_environment_override_and_unknown_values(self):
        self.config(handoff_send="always")                                             # not a mode: auto
        self.assertEqual(self.outcome()[1], "waiting")
        self.env["WI_HANDOFF_SEND"] = "send"
        self.assertEqual(self.outcome()[1], "sent")


class Reaching(Case):
    def test_service_down_is_started_then_retried(self):
        self.service_file.rename(self.dir / "ready.json")              # the fake `opencode service start` puts it back
        result = self.run_open(show=False)
        self.assertEqual(result["session"], "ses_abc123")
        self.assertEqual(self.argv("opencode"), [("opencode", ["service", "start"])])

    def test_stale_service_file_is_replaced_by_starting(self):
        self.write_service(self.dir / "ready.json")
        dead = Service()
        dead.close()
        self.write_service(self.service_file, dead.url)
        self.assertEqual(self.run_open(show=False)["session"], "ses_abc123")
        self.assertEqual(self.argv("opencode"), [("opencode", ["service", "start"])])

    def test_missing_opencode_is_a_typed_error_with_a_hint(self):
        self.service_file.unlink()
        with self.assertRaises(WiError) as c:
            handoff.run("x", dict(self.env, PATH="/nonexistent"))
        self.assertEqual((c.exception.code, c.exception.exit), ("handoff_unavailable", UNAVAILABLE))
        self.assertIn("not installed", c.exception.message)
        self.assertTrue(c.exception.hint)

    def test_a_service_that_never_answers_fails_soon_and_shows_as_a_failed_ask(self):
        self.service.delay = 1.5
        started = time.monotonic()
        with mock.patch.object(handoff, "TIMEOUT", 0.2), mock.patch.object(handoff, "START_WAIT", 0.3), self.assertRaises(WiError) as c:
            self.run_open(source="launcher")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((c.exception.code, c.exception.message), ("handoff_unavailable", "OpenCode did not answer."))
        ask = asks.listing(self.env)[0]
        self.assertEqual((ask["state"], ask["seen"], ask["title"]), ("failed", False, "OpenCode did not answer."))

    def test_a_remote_address_is_never_contacted(self):
        for url in ("http://example.invalid:4096", "https://127.0.0.1:1", "http://127.0.0.1", "file:///x", 7):
            self.service_file.write_text(json.dumps({"url": url, "password": PASSWORD}))
            self.assertIsNone(handoff.service(self.env))
        self.service_file.write_text("not json")
        self.assertIsNone(handoff.service(self.env))

    def test_app_missing_keeps_the_session_and_says_how_to_reopen(self):
        (self.dir / "bin" / "opencode-desktop").unlink()
        with self.assertRaises(WiError) as c:
            self.run_open()
        ask = asks.listing(self.env)[0]
        self.assertEqual((c.exception.code, ask["kind"], ask["state"], ask["seen"]), ("handoff_unavailable", "session", "done", True))
        self.service.new_id = "ses_def456"
        with self.assertRaises(WiError):
            self.run_open(source="launcher")                    # nothing appeared, so the bar has to show it
        self.assertEqual([(a["source"], a["seen"]) for a in asks.listing(self.env)][0], ("launcher", False))
        self.assertIn("wi asks open " + ask["id"], c.exception.hint)
        self.assertIn("ses_abc123", self.service.sessions)


class History(Case):
    def test_recorded_as_a_session_ask_and_reopened(self):
        self.run_open("tidy the readme in acme-api", source="launcher")
        ask = asks.listing(self.env)[0]
        self.assertEqual({k: ask[k] for k in ("state", "kind", "source", "seen", "title", "question")},
                         {"state": "done", "kind": "session", "source": "launcher", "seen": True,
                          "title": "Opened in OpenCode · acme-api", "question": "tidy the readme in acme-api"})
        stored = asks.stored(ask["id"], self.env)["outcome"]
        self.assertEqual((stored["session"], stored["directory"]), ("ses_abc123", str(self.home / "code" / "acme-api")))
        self.assertIn("local", ask["preview"])
        self.assertEqual(len(self.argv()), 1)
        self.log.unlink()
        code, out, _ = self.cli("asks", "open", ask["id"])
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(self.argv(), [("opencode-desktop", ["opencode://session/ses_abc123"])])      # the app, not the Walker menu

    def test_asks_json_contract_is_unchanged(self):
        self.run_open(show=False)
        _, out, _ = self.cli("asks", "--json")
        result = json.loads(out)["result"]
        self.assertEqual(set(result), {"running", "unseen", "asks"})
        self.assertEqual(set(result["asks"][0]), {"id", "state", "started", "finished", "source", "kind", "question", "title", "seen", "age", "preview"})
        self.assertEqual((result["asks"][0]["kind"], result["asks"][0]["title"]), ("session", "Ready in OpenCode · ~"))
        _, bar, _ = self.cli("asks", "--bar")
        self.assertEqual(set(json.loads(bar)), {"running", "unseen", "tooltip"})

    def test_a_tampered_stored_session_cannot_start_anything(self):
        self.run_open(show=False)
        ask = asks.listing(self.env)[0]
        path = self.dir / "run" / "wi" / f"ask-{ask['id']}.json"
        data = json.loads(path.read_text())
        data["outcome"]["session"] = "ses_x --evil; rm -rf ~"
        path.write_text(json.dumps(data))
        code, _, err = self.cli("asks", "open", ask["id"])
        self.assertNotEqual(code, 0)
        self.assertFalse(self.argv(wait=False))


class Cli(Case):
    def test_one_line_says_what_where_which_model_and_whether_sent(self):
        code, out, err = self.cli("open", "--no-open", "tidy", "the", "readme", "--project", "acme-api")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Prepared an OpenCode session in acme-api (~/code/acme-api) on base:9b-32k (local). "
                              "The text is waiting in the session's queue: send it from the app.\n")
        self.assertFalse(self.argv(wait=False))
        self.service.agents = [{"id": name, "model": {"id": MODEL, "providerID": "ollama-local"}} for name in handoff.AUXILIARY]
        code, out, _ = self.cli("open", "tidy the readme")
        self.assertEqual(out, "Opened an OpenCode session in ~ on base:9b-32k (local). The text was sent.\n")
        # Wait for the detached app to record its arguments before the fixture is removed.
        self.assertEqual(self.argv("opencode-desktop"), [("opencode-desktop", ["opencode://session/ses_abc123"])])

    def test_json_envelope_project_by_path_and_suggestion(self):
        code, out, _ = self.cli("open", "--json", "--no-open", "--project", str(self.home / "code" / "falcon"), "x")
        value = json.loads(out)
        self.assertEqual((code, value["operation"], value["error"], value["result"]["project"]), (0, "open", None, "falcon"))
        self.assertEqual(value["result"]["delivery"], "waiting")
        code, out, _ = self.cli("open", "--json", "--no-open", "fix the falcon thing")
        value = json.loads(out)
        self.assertEqual((value["result"]["suggestion"], len(value["warnings"])), ("falcon", 1))

    def test_failures_use_the_error_envelope(self):
        code, out, _ = self.cli("open", "--json", "--project", "no-such-thing", "x")
        self.assertEqual((code, json.loads(out)["error"]["code"]), (USAGE, "invalid_argument"))
        self.service.models = []
        code, out, _ = self.cli("open", "--json", "x")
        self.assertEqual((code, json.loads(out)["error"]["code"]), (UNAVAILABLE, "handoff_no_local_model"))
        code, _, err = self.cli("open")
        self.assertEqual(code, USAGE)


if __name__ == "__main__":
    unittest.main()
