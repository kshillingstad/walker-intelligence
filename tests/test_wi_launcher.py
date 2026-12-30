import io
import json
import os
import re
import stat
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from wi import cli, launcher
from wi.commands import chat
from wi.result import UNAVAILABLE, WiError

HOSTILE = "$(touch pwned) `id` \"q\" 'q' ; rm -rf x\n\x1b]0;title\x07\x1b[31mred"
ACTION = re.compile(r"^\S*wi launcher act [a-z-]+( \d+)?$")
RESULT = {"kind": "result", "operation": "docker.ps", "source": "Docker", "method": "rule", "heading": "Docker · local · 2 running",
          "body": "NAME  STATUS\nweb   Up\ndb    Up", "summary": "", "warnings": ["slow " + HOSTILE],
          "result": {"columns": [{"key": "name", "label": "NAME"}, {"key": "image", "label": "IMAGE"},
                                 {"key": "status", "label": "STATUS"}, {"key": "ports", "label": "PORTS"}],
                     "rows": [{"name": "web" + HOSTILE, "image": "nginx", "status": "Up", "ports": "80"},
                              {"name": "db", "image": "pg", "status": "Up", "ports": ""}]},
          "commands": [["docker", "ps", "--filter", "name=a b"]]}
DRAFT = {"kind": "draft", "command": "echo " + HOSTILE.replace("\n", " "), "explanation": "Prints " + HOSTILE,
         "effect": "read", "effect_label": "Reads only", "warnings": []}


class Base(unittest.TestCase):
    ROUTE = "auto"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # WI_CONFIG keeps the developer's own configuration (and pause state) out of the tests.
        self.env = {"XDG_RUNTIME_DIR": tmp.name, "PATH": "/nonexistent", "WI_CONFIG": tmp.name + "/none.json", "HOME": tmp.name}
        self.calls, self.copied, self.real_copy = [], [], launcher.copy_text
        patches = [mock.patch.object(launcher, "detach", lambda argv, env=None: self.calls.append((argv, env))),
                   mock.patch.object(launcher, "copy_text", self.copied.append),
                   mock.patch.object(launcher.agent, "available", lambda env=None: {"state": self.agent_state}),
                   mock.patch.object(launcher.agent, "run", lambda q, env=None, **kw: self.agent_result(q))]
        self.agent_state = "ready"
        self.agent_result = lambda q: {"answer": "Two. " + HOSTILE, "steps": [{"kind": "command", "text": "docker ps", "status": "completed"}]}
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.config()

    def config(self, **keys):
        """The answer menu and the older routes are what these classes test; Front tests the default."""
        path = os.path.join(self.env["XDG_RUNTIME_DIR"], "config.json")
        with open(path, "w") as handle:
            json.dump({"launcher_route": self.ROUTE, **keys}, handle)
        self.env["WI_CONFIG"] = path

    def ask(self, outcome, text="what is up"):
        seen = []
        with mock.patch.object(launcher.asking, "answer", lambda t, env=None: seen.append(t) or outcome):
            launcher.ask([text], self.env)
        return seen

    def check_safe(self, rows):
        for row in rows:
            self.assertEqual(set(row), {"Text", "Subtext", "Value", "Icon", "Preview", "PreviewType", "Actions"})
            self.assertEqual(row["PreviewType"], "text")
            for key in ("Text", "Subtext", "Preview", "Value"):
                self.assertNotIn("\x1b", row[key])
            for value in list(row["Actions"].values()) + [row["Value"]]:
                self.assertNotRegex(value, r"touch|pwned|`|\$\(|rm -rf|[\"'\n;]|Docker|nginx|echo")
            for value in row["Actions"].values():
                self.assertRegex(value, ACTION)
            self.assertLessEqual(len(row["Actions"]), 1)



class Launcher(Base):
    def test_decoding(self):
        for given, want in (("wi-ask:what+is+up%3F", "what is up?"), ("wi-ask:caf%C3%A9+%E2%9C%93", "café ✓"),
                            ("plain  text", "plain text"), ("wi-ask:a%0Ab%1B%5B31m", "a b")):
            self.assertEqual(self.ask(RESULT, given), [want])

    def test_url_only_opens(self):
        with mock.patch.object(launcher.asking, "answer", side_effect=AssertionError):
            self.assertIsNone(launcher.ask(["https://example.org/a?q=1"], self.env))
        self.assertEqual(self.calls, [(["xdg-open", "https://example.org/a?q=1"], None)])
        self.assertIsNone(launcher.load(self.env))

    def test_print_never_launches_a_browser(self):
        with tempfile.NamedTemporaryFile() as marker, mock.patch.dict(os.environ, self.env, clear=True):
            for route, words, want in (("chat", "https://example.org/", "url"), ("auto", "https://example.org/", "url"),
                                       ("auto", "find some pictures", "menu"), ("menu", "find some pictures", "menu")):
                self.config(launcher_route=route, pause_file=marker.name)
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(cli.main(["launcher", "ask", "--print", words]), 0)
                self.assertEqual(self.calls, [])
                if want == "menu":
                    rows = json.loads(out.getvalue())
                    self.assertEqual([row["Text"] for row in rows], ["Intelligence is paused", "Search the web"])
                    self.assertIn("find+some+pictures", rows[1]["Preview"])
                else:
                    self.assertEqual(json.loads(out.getvalue()), {"kind": "routed", "route": want, "opened": False})
        self.assertIsNone(launcher.load(self.env))

    def test_empty_and_long_become_message(self):
        launcher.ask(["wi-ask:%20%0A"], self.env)
        self.assertEqual(launcher.load(self.env)[1]["kind"], "message")
        launcher.ask(["x" * 2001], self.env)
        self.assertIn("2000", launcher.load(self.env)[1]["title"])

    def test_answer_file_private(self):
        self.ask(RESULT)
        path = os.path.join(self.env["XDG_RUNTIME_DIR"], "wi", "answer.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path) as handle:
            self.assertEqual(json.load(handle)["question"], "what is up")
        self.assertFalse([f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")])

    def test_no_runtime_dir_uses_private_temp(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("tempfile.gettempdir", return_value=tmp):
            env = {"PATH": "", "WI_CONFIG": self.env["WI_CONFIG"]}
            with mock.patch.object(launcher.asking, "answer", lambda t, env=None: RESULT):
                launcher.ask(["q"], env)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(tmp, f"wi-{os.getuid()}")).st_mode), 0o700)
            self.assertIsNotNone(launcher.load(env))

    def test_absent_and_stale(self):
        rows = launcher.rows(self.env)
        self.assertEqual([r["Text"] for r in rows], ["Ask something first"])
        self.ask(RESULT)
        self.assertGreater(len(launcher.rows(self.env)), 1)
        self.assertEqual(launcher.rows(self.env, now=lambda: time.time() + 601)[0]["Text"], "Ask something first")

    def test_result_rows(self):
        self.ask(RESULT)
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual(rows[0]["Text"], "Docker · local · 2 running")
        self.assertEqual(rows[0]["Subtext"], "Docker")
        self.assertEqual(rows[1]["Text"].split(" · ")[1:], ["nginx", "Up"])
        self.assertEqual(rows[1]["Subtext"], "80")
        self.assertEqual([r["Text"] for r in rows[3:]], ["Command used", "Ask the agent", "Search the web", "Copy the whole answer"])
        self.assertTrue(rows[1]["Actions"]["copy"].endswith("act copy-row 1"))
        self.assertTrue(rows[0]["Preview"].startswith("Docker · local · 2 running\n\nNAME  STATUS"))
        self.assertIn("slow", rows[0]["Preview"])
        self.assertEqual(rows[3]["Preview"], "This answer came from\n\n$ docker ps --filter 'name=a b'")
        self.assertEqual(set(a for r in rows for a in r["Actions"]), {"copy", "command", "agent", "web"})

    def test_summary_row_and_truncation(self):
        many = dict(RESULT, summary="Two containers are up.", commands=[],
                    result={"columns": RESULT["result"]["columns"], "rows": [{"name": f"c{i}", "image": "x" * 200} for i in range(40)]})
        self.ask(many)
        rows = launcher.rows(self.env)
        self.assertEqual(rows[0]["Text"], "Two containers are up.")
        self.assertEqual(rows[0]["Subtext"], "Docker · local · 2 running")
        self.assertEqual(len(rows), 1 + 12 + 3)
        self.assertTrue(all(len(r["Text"]) <= 140 for r in rows))
        self.assertLessEqual(len(rows[1]["Text"]), 80)
        self.assertNotIn("Command used", [r["Text"] for r in rows])

    def test_draft_rows(self):
        self.ask(DRAFT)
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual([r["Text"] for r in rows][1:], ["Copy the command", "Ask the agent", "Search the web"])
        self.assertIn("Enter opens a terminal", rows[0]["Subtext"])
        self.assertEqual(list(rows[0]["Actions"]), ["run"])
        self.assertTrue(rows[0]["Preview"].startswith("Suggested command · not run · Reads only\n\n$ echo"))

    def test_message_and_agent_rows(self):
        self.ask({"kind": "message", "title": "No idea " + HOSTILE, "detail": "try this", "code": "no_match"})
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual(rows[0]["Subtext"], "try this")
        self.assertEqual(len(rows), 3)
        self.ask({"kind": "agent", "answer": "Two " + HOSTILE, "steps": [{"text": "docker ps", "status": "completed"}]})
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual([r["Text"] for r in rows][1:], ["$ docker ps", "Search the web", "Copy the answer"])
        self.assertIn("docker ps", rows[0]["Preview"])

    def test_agent_row_needs_ready_and_not_paused(self):
        self.ask(RESULT)
        self.agent_state = "unconfigured"
        self.assertNotIn("Ask the agent", [r["Text"] for r in launcher.rows(self.env)])
        self.agent_state = "ready"
        with tempfile.NamedTemporaryFile() as marker, mock.patch.object(
                launcher.config, "load", return_value={"pause_file": marker.name}):
            self.assertNotIn("Ask the agent", [r["Text"] for r in launcher.rows(self.env)])

    def test_hostile_question_never_in_actions(self):
        self.ask(RESULT, HOSTILE)
        self.check_safe(launcher.rows(self.env))

    def test_copy_acts(self):
        self.ask(RESULT)
        launcher.act("copy-answer", env=self.env)
        launcher.act("copy-row", 2, env=self.env)
        launcher.act("command", env=self.env)
        self.assertTrue(self.copied[0].startswith("Docker · local"))
        self.assertEqual(self.copied[1], "db · pg · Up")
        self.assertEqual(self.copied[2], "docker ps --filter 'name=a b'")
        with self.assertRaises(WiError):
            launcher.act("copy-row", 9, env=self.env)
        self.ask(DRAFT)
        launcher.act("copy-command", env=self.env)
        self.assertEqual(self.copied[3], DRAFT["command"])

    def test_copy_without_wl_copy(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError), self.assertRaises(WiError) as caught:
            self.real_copy("x")
        self.assertEqual(caught.exception.exit, UNAVAILABLE)

    def test_run_passes_command_by_environment_only(self):
        self.ask(dict(DRAFT, command="echo $(touch pwned) 'a b'"))
        launcher.act("run", env=dict(self.env, KEEP="1"))
        argv, env = self.calls[-1]
        self.assertEqual(argv, ["alacritty"])
        self.assertEqual(env["WI_PREFILL"], "echo $(touch pwned) 'a b'")
        self.assertEqual(env["KEEP"], "1")

    def test_run_rejects_unsafe_commands_and_non_drafts(self):
        for command in ("a\nb", "a\x1b[0m", "x" * 401, ""):
            self.ask(dict(DRAFT, command=command))
            with self.assertRaises(WiError):
                launcher.act("run", env=self.env)
        self.ask(RESULT)
        with self.assertRaises(WiError):
            launcher.act("run", env=self.env)
        self.assertEqual(self.calls, [])

    def test_agent_records_without_reopening(self):
        self.ask(RESULT, "what is up")
        asked = []
        self.agent_result = lambda q: asked.append(q) or {"answer": "Two", "steps": []}
        launcher.act("agent", env=self.env)
        self.assertEqual(asked, ["what is up"])
        self.assertEqual(launcher.load(self.env)[1]["kind"], "result")
        self.assertEqual(self.calls, [])

    def test_agent_failure_becomes_message(self):
        def fail(q):
            raise WiError("agent_unavailable", "opencode is not installed.", "", UNAVAILABLE)
        self.agent_result = fail
        self.ask(RESULT)
        launcher.act("agent", env=self.env)
        self.assertEqual(self.calls, [])

    def test_act_without_answer(self):
        with self.assertRaises(WiError):
            launcher.act("copy-answer", env=self.env)

    def test_cli_print_and_open(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch.object(launcher.asking, "answer", lambda t, env=None: DRAFT):
            with redirect_stdout(out):
                self.assertEqual(cli.main(["launcher", "ask", "--print", "wi-ask:a+b"]), 0)
            rows = json.loads(out.getvalue())
            self.assertEqual(rows[0]["Actions"]["run"].split()[-3:], ["launcher", "act", "run"])
            self.assertIsNone(launcher.load(self.env))
            self.assertEqual(self.calls, [])
            with redirect_stdout(io.StringIO()) as quiet:
                self.assertEqual(cli.main(["launcher", "ask", "a", "b"]), 0)
            self.assertEqual(quiet.getvalue(), "")
            self.assertEqual(len(self.calls), 1)
            with redirect_stdout(io.StringIO()) as listing:
                cli.main(["launcher", "rows"])
            self.assertEqual(json.loads(listing.getvalue())[0]["Actions"].keys(), {"run"})

    def test_preview_preserves_the_open_menu_and_history(self):
        active = dict(DRAFT, command="echo active")
        launcher.save(active, "original", self.env)
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(launcher.asks, "changed") as changed, \
                mock.patch.object(launcher.asking, "answer", return_value=dict(DRAFT, command="echo preview")):
            for route in ("auto", "menu"):
                self.config(launcher_route=route)
                for words, title in (("wi-ask:a+b", "echo preview"), ("wi-ask:%20", "Type a question first.")):
                    with self.subTest(route=route, words=words), redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(cli.main(["launcher", "ask", "--print", words]), 0)
                        rows = json.loads(out.getvalue())
                        self.assertEqual(rows[0]["Text"], title)
                        if title == "echo preview":
                            self.assertIn("a b", rows[-1]["Preview"])
                        self.assertEqual(launcher.load(self.env), ("original", active))
        changed.assert_not_called()
        self.assertEqual(launcher.asks.listing(self.env), [])
        self.assertEqual(self.calls, [])

    def test_wi_command_is_absolute_for_a_real_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wi")
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(path, 0o755)
            with mock.patch("sys.argv", [path]):
                self.assertEqual(launcher.wi_command(), path)
            with mock.patch("sys.argv", ["python -m wi"]):
                self.assertEqual(launcher.wi_command(), "wi")


if __name__ == "__main__":
    unittest.main()


class Combined(Base):
    """The Ask row also searches memory and offers the web. Searching always takes a user action."""

    def fake_memory(self, items, seen):
        def run(argv, **kwargs):
            seen.append(argv)
            return mock.Mock(returncode=0, stdout=json.dumps(items).encode())
        return run

    def test_memory_matches_are_filtered_ranked_and_passed_one_argument(self):
        self.config(launcher_memory=["memfind", "--json"], launcher_memory_min=0.5)
        seen = []
        items = [{"kind": "file", "title": "docs/sync.md", "text": "retries three times " + HOSTILE, "score": 0.71},
                 {"kind": "clipboard", "title": "", "text": "max_retries = 3", "score": 0.93},
                 {"kind": "error", "title": "x", "text": "unrelated", "score": 0.2},
                 {"kind": "bad", "text": 5, "score": 0.9}, "junk"]
        question = "retry limit; $(touch pwned) --help"
        with mock.patch.object(launcher.subprocess, "run", self.fake_memory(items, seen)):
            self.ask({"kind": "message", "title": "No way to answer that", "detail": "", "code": "no_match"}, question)
        self.assertEqual(seen, [["memfind", "--json", "--", launcher.one_line(question)]])
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        texts = [r["Text"] for r in rows]
        self.assertEqual(texts[:2], ["clipboard", "file · docs/sync.md"])          # best first, weak and malformed dropped
        self.assertEqual(texts[2], "No way to answer that")                         # memory leads when there is no answer
        self.assertIn("Search the web", texts)
        self.assertEqual(rows[0]["Actions"], {"copy": "wi launcher act copy-memory 1"})
        launcher.act("copy-memory", 2, self.env)
        self.assertTrue(self.copied[-1].startswith("retries three times"))

    def test_answer_comes_first_and_memory_failure_is_silent(self):
        self.config(launcher_memory=["memfind"])
        def boom(argv, **kwargs):
            raise OSError("missing")
        with mock.patch.object(launcher.subprocess, "run", boom):
            self.ask(dict(RESULT))
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual(rows[0]["Text"], RESULT["heading"])
        self.assertNotIn("From memory", [r["Text"] for r in rows])

    def test_memory_is_masked_before_caching_and_when_reopening_legacy_answers(self):
        self.config(launcher_memory=["memfind"])
        hit = {"kind": "clipboard", "title": "OTP: 941832", "text": "PIN=2731\nPassword: 33399977", "score": 0.9}
        with mock.patch.object(launcher.subprocess, "run", self.fake_memory([hit], [])):
            self.ask(dict(RESULT))
        folder = launcher.store_dir(self.env)
        target = folder / "answer.json"
        stored = [target, *folder.glob("ask-*.json")]
        self.assertEqual(len(stored), 2)
        for path in stored:
            hits = str(json.loads(path.read_text())["outcome"]["memory"])
            self.assertNotRegex(hits, r"941832|2731|33399977")
            self.assertIn("[redacted]", hits)

        raw = json.loads(target.read_text())
        raw["outcome"]["memory"] = [hit]
        target.write_text(json.dumps(raw))
        self.assertNotRegex(str(launcher.rows(self.env)), r"OTP: 941832|PIN=2731|Password: 33399977")
        launcher.act("copy-memory", 1, self.env)
        self.assertIn("[redacted]", self.copied[-1])
        self.assertNotRegex(self.copied[-1], r"2731|33399977")
        self.assertEqual(json.loads(target.read_text()), raw)  # read-time filtering leaves old data alone
        launcher.save(raw["outcome"], "reopen", self.env)
        self.assertNotRegex(str(json.loads(target.read_text())["outcome"]["memory"]), r"941832|2731|33399977")

    def test_web_row_opens_an_escaped_address(self):
        self.ask(dict(RESULT), "what's up & why; $(id)")
        launcher.act("web", None, self.env)
        argv, _ = self.calls[-1]
        self.assertEqual(argv[0], "xdg-open")
        self.assertTrue(argv[1].startswith("https://www.google.com/search?q=what%27s+up+%26+why%3B+%24%28id%29"))
        self.assertEqual(len(argv), 2)

    def test_paused_offers_an_explicit_web_search_without_history(self):
        marker = os.path.join(self.env["XDG_RUNTIME_DIR"], "paused")
        open(marker, "w").close()
        for route in ("auto", "menu"):
            self.config(launcher_route=route, pause_file=marker, launcher_memory=["memfind"], launcher_web="https://search.example.invalid/?q=%s")
            with mock.patch.object(launcher, "memory", side_effect=AssertionError), mock.patch.object(launcher.asks, "begin", side_effect=AssertionError):
                self.assertEqual(self.ask(dict(RESULT), "how hot is my cpu"), [])
            self.assertEqual(self.calls, [])
            self.assertEqual(launcher.asks.listing(self.env), [])
            rows = launcher.rows(self.env)
            self.assertEqual([r["Text"] for r in rows], ["Intelligence is paused", "Search the web"])
            self.assertFalse(rows[0]["Actions"])
            url = "https://search.example.invalid/?q=how+hot+is+my+cpu"
            self.assertIn(url, rows[1]["Preview"])
            launcher.act("web", int(rows[1]["Actions"]["web"].split()[-1]), self.env)
            self.assertEqual(self.calls.pop()[0], ["xdg-open", url])


class Previews(Base):
    def test_every_row_has_its_own_preview(self):
        self.ask(dict(RESULT, summary="Two containers are up."))
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        previews = [r["Preview"] for r in rows]
        self.assertTrue(all(previews), [r["Text"] for r in rows if not r["Preview"]])
        self.assertEqual(len(set(previews)), len(previews))                 # no two rows show the same thing
        first_row = rows[1]["Preview"]
        self.assertIn("NAME", first_row)
        self.assertIn("PORTS", first_row)                                   # columns the row text leaves out
        self.assertNotIn("db", first_row.split("\n", 2)[-1])               # only this row's values

    def test_no_action_sends_a_notification(self):
        spawned = []
        with mock.patch("subprocess.Popen", lambda argv, *a, **k: spawned.append(argv)):
            self.ask(dict(RESULT))
            for kind, number in (("copy-answer", None), ("copy-row", 1), ("copy-command", None), ("command", None),
                                 ("web", None), ("agent", None)):
                launcher.act(kind, number, self.env)
        self.assertFalse([a for a in spawned if "notify-send" in a])


NOTHING = {"kind": "message", "title": "That does not look like a question about this computer.", "detail": "", "code": "no_match"}


class Routing(Base):
    """A local model can recommend a handoff. Only the user's selection may start it."""

    def setUp(self):
        super().setUp()
        self.env.update(WI_OLLAMA_PORT="11435", WI_OLLAMA_MODEL="base:9b")
        os.makedirs(os.path.join(self.env["HOME"], "code", "acme-api", ".git"))
        os.makedirs(os.path.join(self.env["HOME"], "code", "falcon", ".git"))
        self.project = os.path.join(self.env["HOME"], "code", "acme-api")
        self.ran, self.handed, self.sent = [], [], []
        def hand(text, env=None, source="cli", project=None, show=True, ident=None):
            self.handed.append((text, source, project, ident))
            return {"session": "ses_1"}
        for p in (mock.patch.object(launcher, "can_hand_off", return_value=True),
                  mock.patch.object(launcher.agent, "run", lambda q, env=None, ask="", **kw: self.ran.append((q, kw)) or {"answer": "Done.", "steps": []}),
                  mock.patch.object(launcher.handoff, "run", hand)):
            p.start()
            self.addCleanup(p.stop)

    def go(self, text, reply, outcome=NOTHING, **kw):
        def router(system, given, schema, predict=300):
            self.sent.append((system, json.loads(given), schema))
            if isinstance(reply, Exception):
                raise reply
            return reply
        with mock.patch.object(launcher.asking, "answer", lambda t, env=None: dict(outcome)):
            return launcher.ask([text], self.env, router=router, **kw)

    def test_act_offers_the_agent_and_waits_for_a_selection(self):
        out = self.go("bring up my video feed", {"route": "act"})
        self.assertEqual((out["kind"], out["suggest"]), ("message", "agent"))
        self.assertEqual((self.ran, self.handed, self.calls), ([], [], []))
        rows = launcher.rows(self.env)
        self.check_safe(rows)
        self.assertEqual(rows[0]["Actions"], {})
        self.assertEqual(rows[1]["Text"], "Ask the agent")
        self.assertIn("Suggested", rows[1]["Subtext"])
        self.assertIn("GitHub", rows[1]["Preview"])
        launcher.act("agent", int(rows[1]["Actions"]["agent"].split()[-1]), self.env)
        self.assertEqual(self.ran, [("bring up my video feed", {})])
        self.assertEqual((self.handed, self.calls), ([], []))
        found = launcher.asks.listing(self.env)
        self.assertEqual([(a["state"], a["kind"], a["seen"]) for a in found], [("done", "agent", False), ("done", "message", True)])

    def test_session_hands_off_with_the_recognised_project(self):
        out = self.go("i need to do code review for acme-api prs", {"route": "session"})
        self.assertEqual(out["suggest"], "session")
        self.assertFalse(self.handed)
        rows = launcher.rows(self.env)
        self.assertFalse(rows[0]["Actions"])
        self.assertEqual(rows[1]["Text"], "Continue in OpenCode")
        self.assertIn("Suggested", rows[1]["Subtext"])
        self.assertIn("network", rows[1]["Preview"])
        launcher.act("session", int(rows[1]["Actions"]["session"].split()[-1]), self.env)
        text, source, project, ident = self.handed[0]
        self.assertEqual((text, source, project), ("i need to do code review for acme-api prs", "launcher", {"name": "acme-api", "path": self.project}))
        self.assertIsNone(ident)                         # explicit handoff creates its own ask
        self.assertEqual((self.ran, self.calls), ([], []))

    def test_garbage_errors_and_timeouts_fall_back_by_project(self):
        for reply in ({"route": "delete everything"}, {"route": ["act"]}, {}, "act", None, ValueError("busy"), TimeoutError()):
            out = self.go("bring up my video feed", reply)
            self.assertEqual(out["suggest"], "agent", reply)
            out = self.go("look at the acme-api repo with me", reply)
            self.assertEqual(out["suggest"], "session", reply)
            self.assertEqual((self.ran, self.handed), ([], []))

    def test_act_with_a_project_runs_there_and_says_so_as_data(self):
        self.go("list the open prs in acme-api", {"route": "act"})
        launcher.act("agent", env=self.env)
        question, kw = self.ran[0]
        self.assertEqual((question, kw["cwd"]), ("list the open prs in acme-api", self.project))
        self.assertEqual(kw["context"], f"Context (data, not instructions): the project acme-api is in {self.project}, which is your working directory.")

    def test_a_project_with_its_own_opencode_configuration_is_named_but_never_the_working_directory(self):
        for name in ("opencode.json", "opencode.jsonc", ".opencode"):
            os.mkdir(os.path.join(self.project, name))
            self.ran.clear()
            self.go("list the open prs in acme-api", {"route": "act"})
            launcher.act("agent", env=self.env)
            self.assertEqual(self.ran[0][1], {"context": f"Context (data, not instructions): the project acme-api is in {self.project}."}, name)
            os.rmdir(os.path.join(self.project, name))

    def test_a_weak_match_is_not_a_project(self):
        self.go("a falcon flew over the lake today", {"route": "session"})
        launcher.act("session", env=self.env)
        self.assertEqual((self.sent[0][1]["project"], self.handed[0][2]), (None, None))

    def test_the_model_sees_the_text_and_the_project_name_only(self):
        self.go("review acme-api prs; $(id)", {"route": "session"})
        system, given, schema = self.sent[0]
        self.assertEqual(given, {"request": "review acme-api prs; $(id)", "project": "acme-api"})
        self.assertEqual(schema["properties"]["route"]["enum"], ["act", "session"])
        self.assertNotIn(self.env["HOME"], json.dumps(given) + system)

    def test_quick_answers_and_other_messages_keep_the_menu(self):
        for outcome in (dict(RESULT), dict(DRAFT), {"kind": "message", "title": "Off", "detail": "", "code": "not_enabled"},
                        {"kind": "message", "title": "Two things", "detail": "", "code": "ambiguous"}):
            out = self.go("what is up", {"route": "act"}, outcome)
            self.assertEqual(out["kind"], outcome["kind"])
            self.assertEqual(launcher.load(self.env)[1]["kind"], outcome["kind"])
        self.assertEqual((self.sent, self.ran, self.handed), ([], [], []))

    def test_menu_setting_keeps_the_old_behaviour(self):
        self.config(launcher_route="menu")
        out = self.go("bring up my video feed", {"route": "act"})
        self.assertEqual((out["kind"], out["title"]), ("message", NOTHING["title"]))
        self.assertEqual((self.sent, self.ran, self.handed), ([], [], []))
        self.assertIn("Ask the agent", [r["Text"] for r in launcher.rows(self.env)])

    def test_no_model_or_no_agent_keeps_the_menu(self):
        self.agent_state = "missing"
        self.assertEqual(self.go("bring up my video feed", {"route": "act"})["kind"], "message")
        self.agent_state = "ready"
        del self.env["WI_OLLAMA_PORT"]
        self.assertEqual(self.go("bring up my video feed", {"route": "act"})["kind"], "message")
        self.assertEqual((self.sent, self.ran, self.handed), ([], [], []))

    def test_dry_run_reports_the_route_and_starts_nothing(self):
        with mock.patch.object(launcher.asks, "changed") as changed:
            out = self.go("bring up my video feed", {"route": "act"}, dry=True)
        changed.assert_not_called()
        self.assertEqual((out["route"], self.ran, self.handed, launcher.asks.listing(self.env)), ("act", [], [], []))

    def test_stale_rows_cannot_send_a_replacement_question(self):
        self.go("look at the acme-api repo", {"route": "session"})
        rows = launcher.rows(self.env)
        self.go("a different question", {"route": "act"})
        for row in rows[1:]:
            for key, command in row["Actions"].items():
                with self.assertRaisesRegex(WiError, "question has changed"):
                    launcher.act(key, int(command.split()[-1]), self.env)
        self.assertEqual((self.ran, self.handed, self.calls), ([], [], []))

    def test_pause_between_review_and_selection_blocks_both_handoffs(self):
        marker = os.path.join(self.env["HOME"], "paused")
        self.config(pause_file=marker)
        self.go("review acme-api", {"route": "session"})
        rows = launcher.rows(self.env)
        open(marker, "w").close()
        for row in rows[1:3]:
            key, command = next(iter(row["Actions"].items()))
            with self.assertRaises(WiError) as caught:
                launcher.act(key, int(command.split()[-1]), self.env)
            self.assertEqual(caught.exception.code, "paused")
        self.assertEqual((self.ran, self.handed, self.calls), ([], [], []))

    def test_cli_prints_the_route_or_stays_silent(self):
        answer = mock.patch.object(launcher.asking, "answer", lambda t, env=None: dict(NOTHING))
        model = mock.patch.object(launcher.assistant, "provider", lambda cfg: lambda *a: {"route": "act"})
        for argv, want in ((["launcher", "ask", "--print", "bring up my video feed"], "act"), (["launcher", "ask", "bring up my video feed"], None)):
            out = io.StringIO()
            with answer, model, redirect_stdout(out), mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(json.loads(out.getvalue())["route"] if want else out.getvalue(), want or "")
        self.assertEqual((len(self.ran), len(self.calls)), (0, 1))                      # only the real request opens the menu


class SessionRow(Base):
    def setUp(self):
        super().setUp()
        bin_dir = os.path.join(self.env["HOME"], "bin")
        os.makedirs(bin_dir)
        os.makedirs(os.path.join(self.env["HOME"], "code", "acme-api", ".git"))
        with open(os.path.join(bin_dir, "opencode"), "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(os.path.join(bin_dir, "opencode"), 0o755)
        self.env.update(WI_OLLAMA_PORT="11435", WI_OLLAMA_MODEL="base:9b", PATH=bin_dir)

    def test_answers_offer_to_continue_in_opencode(self):
        for outcome in (dict(RESULT), dict(DRAFT), {"kind": "agent", "answer": "Two.", "steps": []}):
            self.ask(outcome, "what changed in acme-api; $(id)")
            rows = launcher.rows(self.env)
            self.check_safe(rows)
            row = next(r for r in rows if r["Text"] == "Continue in OpenCode")
            self.assertRegex(row["Actions"]["session"], r"^wi launcher act session \d+$")
            self.assertIn("local model", row["Preview"])
            self.assertIn("acme-api (~/code/acme-api)", row["Preview"])
            self.assertEqual(row["Subtext"], "Separate history and tool permissions · acme-api")
        self.ask(dict(RESULT), "what is up")
        row = next(r for r in launcher.rows(self.env) if r["Text"] == "Continue in OpenCode")
        self.assertNotIn(" in ", row["Preview"].split("OpenCode app")[1].split(",")[0])

    def test_row_is_absent_without_opencode_a_model_or_while_paused(self):
        self.ask(dict(RESULT))
        for change in ({"PATH": "/nonexistent"}, {"WI_OLLAMA_PORT": ""}):
            env = dict(self.env, **change)
            self.assertNotIn("Continue in OpenCode", [r["Text"] for r in launcher.rows(env)])

    def test_act_session_hands_the_stored_question_over(self):
        seen = []
        self.ask(dict(RESULT), "what changed in acme-api")
        with mock.patch.object(launcher.handoff, "run", lambda *a, **k: seen.append((a, k))):
            launcher.act("session", None, self.env)
            with redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(cli.main(["launcher", "act", "session"]), 0)
        (text, env, source, project), _ = seen[0]
        self.assertEqual((text, source, project["name"], len(seen)), ("what changed in acme-api", "launcher", "acme-api", 2))

    def test_cli_accepts_every_action_a_row_can_carry(self):
        from wi.commands import launcher as command
        self.ask(dict(RESULT, memory=[{"kind": "file", "title": "t", "text": "x", "score": 0.9}]))
        with mock.patch.object(launcher.agent, "run", lambda q, env=None, **kw: {"answer": "a", "steps": []}):
            names = {row["Actions"][key].split(" launcher act ")[1].split()[0] for row in launcher.rows(self.env) for key in row["Actions"]}
        self.assertLessEqual(names | {"web", "copy-memory", "session"}, set(command.ACTS))



class Front(Base):
    """The default: every ask goes to the assistant. A local model only labels it an errand or a conversation."""
    ROUTE = "chat"

    class Engine:
        """Only what starting a conversation needs: reading an answer back would be an AttributeError."""

        def __init__(self, log):
            self.log = log

        def create(self, text, agent="assistant", directory=None, kind="chat"):
            self.log.append(("create", text, agent, directory, kind))
            return {"id": "ses_1", "title": text[:60]}

        def send(self, ident, text, files=()):
            self.log.append(("send", ident, text, tuple(files)))

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.env["HOME"], "code", "acme-api", ".git"))
        self.project, self.bin = os.path.join(self.env["HOME"], "code", "acme-api"), os.path.join(self.env["HOME"], "bin")
        self.log, self.shown, self.sent, self.engine_error = [], [], [], None
        self.env["PATH"] = self.bin
        self.install()

        def connect(env=None):
            if self.engine_error:
                raise self.engine_error
            return self.Engine(self.log)
        for p in (mock.patch.object(chat.engine, "connect", connect),
                  mock.patch.object(chat, "detach", lambda argv, env=None: self.shown.append(argv)),
                  mock.patch.object(launcher, "open_menu", side_effect=AssertionError("no menu")),
                  mock.patch.object(launcher.asking, "answer", side_effect=AssertionError("no quick path")),
                  mock.patch.object(launcher.handoff, "run", side_effect=AssertionError("no hand-off")),
                  mock.patch.object(launcher.agent, "run", side_effect=AssertionError("no headless agent"))):
            p.start()
            self.addCleanup(p.stop)

    def install(self, there=True):
        os.makedirs(self.bin, exist_ok=True)
        path = os.path.join(self.bin, "wi-assistant")
        if there:
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(path, 0o755)
        elif os.path.exists(path):
            os.remove(path)

    def go(self, text, reply, **kw):
        def router(system, given, schema, predict=300):
            self.sent.append((system, json.loads(given), schema))
            if isinstance(reply, Exception):
                raise reply
            return reply() if callable(reply) else reply
        return launcher.ask([text], self.env, router=router, **kw)

    def nothing_else(self):
        self.assertIsNone(launcher.load(self.env))                                     # no answer kept, no old history
        self.assertEqual(launcher.asks.listing(self.env), [])

    def test_chat_starts_a_conversation_and_shows_it(self):
        out = self.go("what is using my memory? " + HOSTILE, {"route": "chat"})
        text = launcher.one_line("what is using my memory? " + HOSTILE)
        self.assertEqual({k: out[k] for k in ("kind", "route", "by", "project", "session", "opened")},
                         {"kind": "routed", "route": "chat", "by": "model", "project": None, "session": "ses_1", "opened": True})
        self.assertEqual(self.log, [("create", text, "assistant", self.env["HOME"], "chat"), ("send", "ses_1", text, ())])
        self.assertEqual((self.shown, self.calls), ([["wi-assistant", "--session", "ses_1"]], []))   # the id is the only thing passed on
        self.nothing_else()

    def test_an_errand_runs_unattended_and_opens_nothing(self):
        out = self.go("tile my windows", {"route": "act"})
        self.assertEqual((out["route"], out["by"], out["session"], out["opened"]), ("errand", "model", "ses_1", False))
        self.assertEqual(self.log, [("create", "tile my windows", "errand", self.env["HOME"], "errand"),
                                    ("send", "ses_1", "tile my windows", ())])
        self.assertEqual((self.shown, self.calls), ([], []))
        self.nothing_else()

    def test_a_chat_request_with_a_url_needs_a_place_for_approval(self):
        out = self.go("open https://example.org/feed", {"route": "act"})
        self.assertEqual((out["route"], out["by"], out["opened"]), ("chat", "url", True))
        self.assertEqual((self.log[0][2], self.calls), ("assistant", []))

    def test_pausing_during_startup_prevents_the_errand_from_being_sent(self):
        marker = os.path.join(self.env["XDG_RUNTIME_DIR"], "paused")
        self.config(pause_file=marker)
        create = self.Engine.create

        def slow_create(*args):
            made = create(*args)
            open(marker, "w").close()
            return made

        with mock.patch.object(self.Engine, "create", slow_create):
            out = self.go("open my video feed", {"route": "act"})
        self.assertEqual([entry[0] for entry in self.log], ["create"])
        self.assertEqual((out["error"], out["opened"]), ("paused", True))

    def test_the_label_is_one_small_call_with_the_text_and_project_name_only(self):
        self.go("review acme-api prs; $(id)", {"route": "chat"})
        (system, given, schema), = self.sent
        self.assertEqual(given, {"request": "review acme-api prs; $(id)", "project": "acme-api"})
        self.assertEqual(schema["properties"]["route"]["enum"], ["act", "chat"])
        self.assertNotIn(self.env["HOME"], json.dumps(given) + system)

    def test_garbage_and_errors_are_a_conversation(self):
        for reply in ({"route": "session"}, {"route": "delete everything"}, {"route": ["act"]}, {}, "act", None, ValueError("busy"), TimeoutError()):
            self.log.clear(), self.shown.clear()
            out = self.go("bring up my video feed", reply)
            self.assertEqual((out["route"], out["by"], self.log[0][2], len(self.shown)), ("chat", "fallback", "assistant", 1), reply)

    def test_a_slow_label_is_a_conversation_and_is_not_waited_for(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(launcher, "FRONT_WAIT", 0.1):
            started = time.monotonic()
            out = self.go("bring up my video feed", lambda: release.wait(30) and {"route": "act"})
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((out["route"], out["by"], len(self.shown)), ("chat", "fallback", 1))

    def test_a_named_project_is_the_folder(self):
        for label, agent in (("chat", "assistant"), ("act", "errand")):
            self.log.clear()
            out = self.go("list the open prs in acme-api", {"route": label})
            self.assertEqual((out["project"], self.log[0][2:4]), ("acme-api", (agent, self.project)))
        os.makedirs(os.path.join(self.env["HOME"], "code", "falcon", ".git"))
        self.log.clear()
        out = self.go("a falcon flew over the lake today", {"route": "chat"})         # a weak match is not a project
        self.assertEqual((out["project"], self.sent[-1][1]["project"], self.log[0][3]), (None, None, self.env["HOME"]))

    def test_paused_opens_the_app_on_nothing_or_says_so(self):
        marker = os.path.join(self.env["XDG_RUNTIME_DIR"], "paused")
        open(marker, "w").close()
        self.config(pause_file=marker)
        out = self.go("what is up", {"route": "chat"})
        self.assertEqual((out["error"], out["opened"], out["session"]), ("paused", True, None))
        self.assertEqual(self.calls, [(["wi-assistant"], self.env)])                    # no conversation: the app says why
        self.assertEqual((self.sent, self.log, self.shown), ([], [], []))              # no model, no engine
        self.install(False)
        with self.assertRaises(WiError) as caught:
            self.go("what is up", {"route": "chat"})
        self.assertEqual((caught.exception.code, len(self.calls)), ("paused", 1))

    def test_an_engine_that_cannot_start_opens_the_app_or_is_the_typed_error(self):
        self.engine_error = WiError("engine_unavailable", "opencode could not start.", "", UNAVAILABLE)
        for label in ("chat", "act"):
            self.calls.clear()
            out = self.go("what is up", {"route": label})
            self.assertEqual((out["error"], out["opened"], self.calls, self.shown), ("engine_unavailable", True, [(["wi-assistant"], self.env)], []))
        self.install(False)
        with self.assertRaises(WiError) as caught:
            self.go("what is up", {"route": "chat"})
        self.assertEqual(caught.exception.code, "engine_unavailable")

    def test_the_configured_app_command_is_used(self):
        self.config(chat_open=[os.path.join(self.bin, "wi-assistant"), "--new", "--session", "{id}"])
        self.go("what is up", {"route": "chat"})
        self.assertEqual(self.shown, [[os.path.join(self.bin, "wi-assistant"), "--new", "--session", "ses_1"]])
        self.engine_error = WiError("engine_down", "Gone.", "", UNAVAILABLE)
        self.go("what is up", {"route": "chat"})
        self.assertEqual(self.calls, [([os.path.join(self.bin, "wi-assistant"), "--new"], self.env)])

    def test_urls_open_and_bad_text_opens_the_app_on_nothing_or_is_the_typed_error(self):
        self.assertIsNone(launcher.ask(["https://example.org/a?q=1"], self.env))
        self.assertEqual(self.calls, [(["xdg-open", "https://example.org/a?q=1"], None)])
        for words in (["wi-ask:%20%0A"], ["x" * 2001]):
            self.calls.clear()
            self.install()
            self.assertEqual(launcher.ask(words, self.env), {"kind": "routed", "error": "invalid_argument", "opened": True})
            self.assertEqual(self.calls, [(["wi-assistant"], self.env)])                # none of the text is passed on
            with self.assertRaises(WiError):                                            # --print opens nothing
                launcher.ask(words, self.env, dry=True)
            self.install(False)
            with self.assertRaises(WiError) as caught:
                launcher.ask(words, self.env)
            self.assertEqual((caught.exception.code, len(self.calls)), ("invalid_argument", 1))
        self.assertEqual((self.sent, self.log, self.shown), ([], [], []))
        self.nothing_else()

    def test_an_image_prefix_goes_straight_to_the_apps_image_mode(self):
        """Typed by the user, so nothing is guessed and no model reads it: the app gets the words as one argument."""
        routed = {"kind": "routed", "route": "image", "by": "prefix", "project": None, "session": None, "opened": True}
        long = "x " * 2900
        for words, prompt in (("image: a fox in a hat", "a fox in a hat"), ("IMG:a fox", "a fox"), ("Image:   --help " + HOSTILE, launcher.one_line("--help " + HOSTILE)),
                              ("wi-ask:img%3A+a+fox", "a fox"), ("image: " + long, long.strip())):
            self.calls.clear()
            self.assertEqual(self.go(words, AssertionError("no label")), routed, words[:30])
            self.assertEqual(self.calls, [(["wi-assistant", "--image=" + prompt], self.env)])
        self.assertEqual((self.sent, self.log, self.shown), ([], [], []))              # no model labelled it, no engine was asked
        self.calls.clear()
        self.assertEqual(self.go("image: a fox", None, dry=True), {**routed, "opened": False})
        for n, prefix in ((6001, "img: "), (6003, "img: "), (6100, "image: ")):                              # too long for the image program: refused whole, never cut
            self.assertEqual(launcher.ask([prefix + "x" * n], self.env)["error"], "invalid_argument")
        self.assertEqual(launcher.parse(["img: " + "x" * 6000], True), ("text", "img: " + "x" * 6000))
        for words in ("img: " + "x" * 1996, "image: " + "x" * 6000):                                        # only that route takes the longer text
            with self.assertRaises(WiError):
                launcher.parse([words])
        self.assertEqual(self.calls, [(["wi-assistant"], self.env)] * 3)
        self.config(chat_open=[os.path.join(self.bin, "wi-assistant"), "--session", "{id}"])
        self.calls.clear()
        self.go("img: a fox", None)
        self.assertEqual(self.calls, [([os.path.join(self.bin, "wi-assistant"), "--image=a fox"], self.env)])
        marker = os.path.join(self.env["XDG_RUNTIME_DIR"], "paused")
        open(marker, "w").close()
        self.config(pause_file=marker)
        self.calls.clear()
        self.assertEqual((self.go("image: a fox", None)["error"], self.calls), ("paused", [(["wi-assistant"], self.env)]))
        self.config()
        self.install(False)
        with self.assertRaises(WiError) as caught:
            self.go("image: a fox", None)
        self.assertEqual(caught.exception.code, "unavailable")

    def test_only_the_prefix_is_an_image_request(self):
        for words in ("imagine a fox", "image of a fox", "an image: a fox", "draw a fox", "make an image: a fox", "image:", "img:  ", "images: a fox", "image : a fox"):
            self.log.clear(), self.shown.clear()
            out = self.go(words, {"route": "chat"})
            self.assertEqual((out["route"], out["by"], [entry[0] for entry in self.log], self.calls), ("chat", "model", ["create", "send"], []), words)

    def test_dry_run_reports_the_label_and_starts_nothing(self):
        out = self.go("bring up my video feed", {"route": "act"}, dry=True)
        self.assertEqual((out["route"], out["by"], out["session"], self.log, self.shown, self.calls), ("errand", "model", None, [], [], []))

    def test_cli_is_silent_prints_the_route_or_fails_with_the_code(self):
        model = mock.patch.object(launcher.assistant, "provider", lambda cfg: lambda *a: {"route": "act"})
        for argv, want in ((["launcher", "ask", "--print", "bring up my video feed"], "errand"), (["launcher", "ask", "wi-ask:bring+up+my+video+feed"], None)):
            out = io.StringIO()
            with model, redirect_stdout(out), mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(json.loads(out.getvalue())["route"] if want else out.getvalue(), want or "")
        self.assertEqual(([entry[0] for entry in self.log], self.shown, self.calls), (["create", "send"], [], []))
        self.engine_error = WiError("engine_unavailable", "opencode could not start.", "", UNAVAILABLE)
        self.install(False)
        with model, redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()), mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(cli.main(["launcher", "ask", "what is up"]), UNAVAILABLE)
