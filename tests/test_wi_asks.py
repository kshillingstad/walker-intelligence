import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from wi import asks, cli, launcher
from wi.result import USAGE

POPEN = subprocess.Popen        # Base replaces subprocess.Popen; the stand-in agents below are real processes
HOSTILE = "$(touch pwned) `id` \"q\" 'q'\nsecond\x1b]0;title\x07\x1b[31mred"
RESULT = {"kind": "result", "heading": "Docker · local · 1 running", "body": "NAME\nweb", "summary": "One is up.", "result": {}}
MESSAGE = {"kind": "message", "title": "Nope", "detail": "Because", "code": ""}


def load(path):
    with open(path) as handle:
        return json.load(handle)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.env = {"XDG_RUNTIME_DIR": tmp.name, "WI_CONFIG": tmp.name + "/none.json", "HOME": tmp.name, "PATH": "/nonexistent"}
        self.now, self.spawned = [1000.0], []
        for p in (mock.patch.object(asks, "clock", lambda: self.now[0]),
                  mock.patch.object(asks.subprocess, "Popen", lambda argv, *a, **k: self.spawned.append(argv))):
            p.start()
            self.addCleanup(p.stop)
        self.menu = []

    def hook(self, argv=("bar-refresh", "now")):
        path = self.dir + "/hook.json"
        with open(path, "w") as f:
            json.dump({"asks_changed": list(argv)}, f)
        self.env["WI_CONFIG"] = path

    def cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(launcher, "detach", lambda a, env=None: self.menu.append(a)):
            code = cli.main(["asks", *argv])
        return code, out.getvalue()


class History(Base):
    def test_lifecycle(self):
        ident = asks.begin("what is up", "launcher", self.env)
        self.assertRegex(ident, r"^[0-9a-f]{8}$")
        a = asks.listing(self.env)[0]
        self.assertEqual((a["state"], a["kind"], a["title"], a["finished"], a["seen"], a["source"], a["preview"]),
                         ("running", "", "", None, False, "launcher", ""))
        self.assertEqual((asks.running(self.env), asks.unseen(self.env)), (1, 0))
        self.now[0] += 5
        asks.finish(ident, RESULT, self.env)
        a = asks.listing(self.env)[0]
        self.assertEqual((a["state"], a["kind"], a["title"], a["finished"], a["age"]), ("done", "result", "One is up.", 1005.0, 5))
        self.assertIn("Docker · local", a["preview"])
        self.assertEqual((asks.running(self.env), asks.unseen(self.env)), (0, 1))
        asks.mark_seen(None, self.env)
        self.assertEqual(asks.unseen(self.env), 0)
        asks.clear(self.env)
        self.assertEqual(asks.listing(self.env), [])
        self.assertEqual(os.listdir(self.dir + "/wi").count("ask-" + ident + ".json"), 0)

    def test_failed_vs_done_and_kinds(self):
        for outcome, state, title in ((MESSAGE, "done", "Nope"), (dict(MESSAGE, code="no_match"), "done", "Nope"),
                                      (dict(MESSAGE, code="agent_unavailable"), "failed", "Nope"),
                                      ({"kind": "draft", "command": "ls", "explanation": "Lists"}, "done", "ls"),
                                      ({"kind": "agent", "answer": "Two.", "steps": [{"text": "docker ps", "status": "completed"}]}, "done", "Two.")):
            ident = asks.begin("q", "agent", self.env)
            asks.finish(ident, outcome, self.env)
            a = asks.listing(self.env)[0]
            self.assertEqual((a["state"], a["title"]), (state, title))
            self.now[0] += 1
        self.assertEqual(a["preview"], "Two.\n\n$ docker ps  (completed)")
        self.assertEqual(asks.listing(self.env)[1]["preview"], "$ ls\n\nLists")

    def test_cap_and_expiry_remove_files(self):
        ids = []
        for n in range(14):
            ids.append(asks.begin(f"q{n}", "cli", self.env))
            asks.finish(ids[-1], RESULT, self.env)
            self.now[0] += 1
        listed = asks.listing(self.env)
        self.assertEqual([a["id"] for a in listed], ids[:1:-1])
        names = os.listdir(self.dir + "/wi")
        self.assertEqual(sorted(n for n in names if n.startswith("ask-")), sorted(f"ask-{i}.json" for i in ids[2:]))
        self.now[0] += 7200 - 5
        self.assertEqual(len(asks.listing(self.env)), 5)
        self.now[0] += 100
        self.assertEqual(asks.listing(self.env), [])
        asks.begin("fresh", "cli", self.env)
        self.assertEqual([n for n in os.listdir(self.dir + "/wi") if n.startswith("ask-")], [])

    def test_modes(self):
        ident = asks.begin("q", "cli", self.env)
        asks.finish(ident, RESULT, self.env)
        for name in ("asks.json", f"ask-{ident}.json"):
            self.assertEqual(stat.S_IMODE(os.stat(f"{self.dir}/wi/{name}").st_mode), 0o600)
        self.assertFalse([n for n in os.listdir(self.dir + "/wi") if n.endswith(".tmp")])

    def test_threads(self):
        def work(n):
            for k in range(5):
                ident = asks.begin(f"t{n}-{k}", "cli", self.env)
                asks.finish(ident, RESULT, self.env)
        threads = [threading.Thread(target=work, args=(n,)) for n in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        data = load(self.dir + "/wi/asks.json")
        self.assertEqual(len(data), 10)
        self.assertTrue(all(a["state"] == "done" for a in data))

    def test_hook_runs_once_per_change_without_text(self):
        self.hook()
        ident = asks.begin(HOSTILE, "cli", self.env)
        self.assertEqual(len(self.spawned), 1)
        asks.finish(ident, dict(RESULT, summary=HOSTILE), self.env)
        asks.mark_seen([ident], self.env)
        asks.clear(self.env)
        self.assertEqual(self.spawned, [["bar-refresh", "now"]] * 4)
        ident = asks.begin(HOSTILE, "cli", self.env)
        asks.finish(ident, dict(RESULT, summary=HOSTILE, heading=HOSTILE, body=HOSTILE), self.env)
        a = asks.listing(self.env)[0]
        for text in (a["question"], a["title"], a["preview"].replace("\n", "")):
            self.assertNotRegex(text, "[\x1b\x07\n]")
        self.assertNotIn("\n", a["question"])
        self.assertIn("$(touch pwned)", a["question"])
        self.assertFalse([s for s in self.spawned if "touch" in " ".join(s)])

    def test_long_text_limits(self):
        ident = asks.begin("x" * 500, "cli", self.env)
        asks.finish(ident, dict(RESULT, summary="y" * 500, body="z" * 9000), self.env)
        a = asks.listing(self.env)[0]
        self.assertEqual((len(a["question"]), len(a["title"]), len(a["preview"])), (300, 200, 4000))

    def test_off_without_runtime_dir(self):
        env = {"WI_CONFIG": self.dir + "/none.json", "HOME": self.dir}
        with mock.patch("tempfile.gettempdir", return_value=self.dir):
            self.assertEqual(asks.begin("q", "cli", env), "")
            asks.finish("", RESULT, env)
            asks.mark_seen(None, env)
            asks.clear(env)
        self.assertEqual((asks.listing(env), asks.running(env), asks.unseen(env)), ([], 0, 0))
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(self.spawned, [])


class Cli(Base):
    def test_empty(self):
        self.assertEqual(self.cli("--bar"), (0, '{"running": 0, "unseen": 0, "tooltip": ""}\n'))
        self.assertIn("No recent asks.", self.cli()[1])
        code, out = self.cli("--json")
        self.assertEqual(json.loads(out)["result"], {"running": 0, "unseen": 0, "asks": []})

    def test_bar_and_table(self):
        done = asks.begin("what is up " + "w" * 100, "launcher", self.env)
        asks.finish(done, RESULT, self.env)
        asks.finish(asks.begin("bad", "agent", self.env), dict(MESSAGE, code="failure"), self.env)
        asks.begin("busy", "cli", self.env)
        for n in range(5):
            asks.begin(f"extra {n}", "cli", self.env)
        bar = json.loads(self.cli("--bar")[1])
        self.assertEqual(set(bar), {"running", "unseen", "tooltip"})
        self.assertEqual((bar["running"], bar["unseen"]), (6, 2))
        lines = bar["tooltip"].split("\n")
        self.assertEqual(len(lines), 6)
        self.assertTrue(all(len(l) <= 90 for l in lines))
        self.assertTrue(all(l.startswith("… ") for l in lines))
        self.assertEqual(json.loads(self.cli("--bar")[1]), bar)
        code, text = self.cli()
        self.assertTrue(text.startswith("Asks · 6 running · 2 new\n"))
        self.assertIn("STATE", text)
        self.assertIn("failed", text)
        asks.clear(self.env)
        asks.finish(asks.begin("q" * 100, "cli", self.env), RESULT, self.env)
        self.assertRegex(json.loads(self.cli("--bar")[1])["tooltip"], r"^● q+… |^● q+")
        asks.clear(self.env)
        asks.finish(asks.begin("what", "cli", self.env), RESULT, self.env)
        self.assertEqual(json.loads(self.cli("--bar")[1])["tooltip"], "● what — One is up.")
        asks.begin("w", "cli", self.env)
        self.assertEqual(json.loads(self.cli("--bar")[1])["tooltip"], "… w\n● what — One is up.")

    def test_show_marks_seen(self):
        ident = asks.begin("q", "cli", self.env)
        asks.finish(ident, RESULT, self.env)
        code, out = self.cli("show", ident)
        self.assertIn("Docker · local", out)
        self.assertEqual(asks.unseen(self.env), 0)
        self.assertEqual(json.loads(self.cli("show", ident, "--json")[1])["result"]["id"], ident)

    def test_open_copies_outcome_and_launches_menu(self):
        first = asks.begin("first q", "cli", self.env)
        asks.finish(first, dict(MESSAGE, title="First"), self.env)
        second = asks.begin("second q", "cli", self.env)
        asks.finish(second, dict(MESSAGE, title="Second"), self.env)
        self.assertEqual(self.cli("open", first)[0], 0)
        with mock.patch.dict(os.environ, self.env, clear=True):
            question, outcome = launcher.load(self.env)
        self.assertEqual((question, outcome["title"]), ("first q", "First"))
        self.assertEqual(load(self.dir + "/wi/answer.json")["id"], first)
        self.assertEqual(self.menu, [["walker", "-m", "menus:answer"]])
        self.assertEqual([a["seen"] for a in asks.listing(self.env) if a["id"] == first], [True])

    def test_open_on_a_session_shows_the_app_not_the_menu(self):
        from wi import handoff
        ident = asks.begin("tidy the readme", "launcher", self.env)
        asks.finish(ident, {"kind": "session", "title": "Opened in OpenCode · acme-api", "detail": "On the local model.",
                            "session": "ses_abc", "directory": "/srv/acme-api"}, self.env, seen=True)
        a = asks.listing(self.env)[0]
        self.assertEqual((a["state"], a["kind"], a["title"], a["preview"]),
                         ("done", "session", "Opened in OpenCode · acme-api", "Opened in OpenCode · acme-api\n\nOn the local model."))
        shown = []
        with mock.patch.object(handoff, "open_app", lambda session, env: shown.append(session)):
            self.assertEqual(self.cli("open", ident), (0, ""))
        self.assertEqual((shown, self.menu), (["ses_abc"], []))
        self.assertFalse(os.path.exists(self.dir + "/wi/answer.json"))
        self.assertIn("● tidy the readme — Opened in OpenCode · acme-api", json.loads(self.cli("--bar")[1])["tooltip"])

    def test_ids(self):
        for bad in ("../../etc", "ABCDEF12", "abc", "zzzzzzzz"):
            self.assertEqual(self.cli("open", bad)[0], USAGE)
            self.assertEqual(self.cli("show", bad)[0], USAGE)
        self.assertEqual(self.cli("open", "deadbeef")[0], USAGE)
        running = asks.begin("q", "cli", self.env)
        self.assertEqual(self.cli("open", running)[0], USAGE)
        self.assertEqual(self.menu, [])

    def test_remove(self):
        self.hook()
        keep = asks.begin("keep", "cli", self.env)
        gone = asks.begin("gone", "cli", self.env)
        asks.finish(gone, RESULT, self.env)
        self.spawned.clear()
        code, out = self.cli("--json", "remove", gone)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["result"]["removed"], gone)
        self.assertEqual([a["id"] for a in asks.listing(self.env)], [keep])
        self.assertFalse(os.path.exists(f"{self.dir}/wi/ask-{gone}.json"))
        self.assertEqual(self.spawned, [["bar-refresh", "now"]])

    def test_remove_bad_ids(self):
        self.hook()
        self.spawned.clear()
        for bad in ("../../etc", "ABCDEF12", "deadbeef"):
            self.assertEqual(self.cli("remove", bad)[0], USAGE)
        self.assertEqual(self.spawned, [])

    def test_remove_running_then_finish_does_nothing(self):
        ident = asks.begin(HOSTILE, "cli", self.env)
        self.assertEqual(self.cli("remove", ident)[0], 0)
        self.assertEqual(asks.listing(self.env), [])
        asks.finish(ident, RESULT, self.env)
        self.assertEqual(asks.listing(self.env), [])
        self.assertFalse(os.path.exists(f"{self.dir}/wi/ask-{ident}.json"))

    def test_remove_hook_has_no_ask_text(self):
        self.hook()
        ident = asks.begin(HOSTILE, "cli", self.env)
        self.spawned.clear()
        asks.remove(ident, self.env)
        self.assertEqual(self.spawned, [["bar-refresh", "now"]])

    def test_seen_and_clear(self):
        asks.finish(asks.begin("q", "cli", self.env), RESULT, self.env)
        self.cli("seen")
        self.assertEqual(asks.unseen(self.env), 0)
        self.cli("clear")
        self.assertEqual(asks.listing(self.env), [])


class Wiring(Base):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.env["WI_CONFIG"] = self.dir + "/menu.json"                    # the old history is written by the older routes
        Path(self.env["WI_CONFIG"]).write_text('{"launcher_route": "auto"}')
        for p in (mock.patch.object(launcher, "detach", lambda argv, env=None: self.calls.append(argv)),
                  mock.patch.object(launcher.asking, "answer", lambda t, env=None: dict(RESULT)),
                  mock.patch.object(launcher.agent, "available", lambda env=None: {"state": "ready"}),
                  mock.patch.object(launcher.agent, "run", lambda q, env=None, **kw: {"answer": "Two.", "steps": []})):
            p.start()
            self.addCleanup(p.stop)

    def test_launcher_ask_is_seen(self):
        launcher.ask(["what is up"], self.env)
        a = asks.listing(self.env)[0]
        self.assertEqual((a["source"], a["state"], a["seen"], a["question"]), ("launcher", "done", True, "what is up"))
        self.assertEqual(load(self.dir + "/wi/answer.json")["id"], a["id"])

    def test_agent_act_registers_before_running(self):
        launcher.ask(["what is up"], self.env)
        states = []
        real = launcher.agent.run
        launcher.agent.run = lambda q, env=None, **kw: states.append(asks.listing(self.env)[0]["state"]) or real(q, env)
        self.addCleanup(setattr, launcher.agent, "run", real)
        launcher.act("agent", None, self.env)
        self.assertEqual(states, ["running"])

    def test_agent_act_leaves_ask_unseen_and_menu_closed(self):
        launcher.ask(["what is up"], self.env)
        self.calls.clear()
        launcher.act("agent", None, self.env)
        a = asks.listing(self.env)[0]
        self.assertEqual((a["source"], a["state"], a["seen"]), ("agent", "done", False))
        self.assertEqual(asks.unseen(self.env), 1)
        self.assertEqual(self.calls, [])
        self.assertIn("Two.", a["preview"])

    def test_agent_failure_is_failed(self):
        from wi.result import UNAVAILABLE, WiError
        launcher.ask(["q"], self.env)
        def boom(q, env=None, **kw):
            raise WiError("agent_unavailable", "Not set up", "", UNAVAILABLE)
        with mock.patch.object(launcher.agent, "run", boom), mock.patch.object(launcher, "open_menu", lambda env=None: None):
            launcher.act("agent", None, self.env)
        self.assertEqual(asks.listing(self.env)[0]["state"], "failed")

    def test_cli_agent(self):
        from wi.commands import agent as command
        with mock.patch.object(command.agent, "run", lambda w, progress=None, **kw: {"answer": "Two.", "steps": []}), \
                mock.patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()):
            self.assertEqual(command.run(["how", "much"]), 0)
        a = asks.listing(self.env)[0]
        self.assertEqual((a["source"], a["state"], a["seen"], a["question"]), ("cli", "done", True, "how much"))

    def test_no_notification_spawned(self):
        launcher.ask(["q"], self.env)
        with mock.patch("subprocess.Popen", lambda argv, *a, **k: self.spawned.append(argv)), \
                mock.patch.object(launcher, "copy_text", lambda t: None):
            launcher.act("copy-answer", None, self.env)
            launcher.act("agent", None, self.env)
        self.assertFalse([a for a in self.spawned if "notify-send" in a])


class Hardening(Base):
    def plant(self, entries):
        base = asks.folder(self.env, True)
        (base / "asks.json").write_text(json.dumps(entries) if not isinstance(entries, str) else entries)

    def test_hostile_store_never_crashes(self):
        good = {"id": "0123abcd", "state": "done", "started": 990.0}
        self.plant('[{"id": "0123abcd", "state": "done", "started": NaN, "question": "q"}, '
                   '{"id": "0123abce", "state": "done", "started": 1e999}, {"id": "0123abcf", "state": "done", "started": true}, '
                   '{"id": "0123abc0", "state": "done", "started": 990, "source": "\\u001b]0;x\\u0007", "kind": 5, "seen": "yes", '
                   '"finished": "soon", "question": "q\\u001b[2Jx", "title": ["t"]}]')
        (a,) = asks.read(asks.folder(self.env))
        self.assertEqual((a["source"], a["kind"], a["seen"], a["finished"], a["question"], a["title"]), ("", "", True, None, "qx", ""))
        self.assertEqual(self.cli("--bar")[0], 0)
        self.assertEqual(self.cli()[0], 0)
        self.assertEqual(self.cli("show", "0123abc0")[0], 0)
        self.assertNotIn("\x1b", self.cli()[1])
        self.plant([good, {"id": "0123abcd", "state": "done", "started": 990.0}])
        with mock.patch.object(asks, "entries", side_effect=OverflowError):
            self.assertEqual(self.cli("--bar"), (0, '{"running": 0, "unseen": 0, "tooltip": ""}\n'))

    def test_table_cleans_every_column(self):
        from wi.commands import asks as command
        rows = [{"state": "done", "age": 5, "source": "a\x1b[2Jb", "question": "q"}]
        self.assertNotIn("\x1b", command.table(rows, 0, 1))

    def test_stale_running_can_be_cleared_by_seen(self):
        ident = asks.begin("q", "cli", self.env)
        self.now[0] += asks.STALE + 1
        self.assertEqual((asks.running(self.env), asks.unseen(self.env)), (0, 1))
        asks.mark_seen(env=self.env)
        self.assertEqual(asks.unseen(self.env), 0)
        a = asks.entries(self.env)[0]
        self.assertEqual((a["id"], a["state"], a["title"], a["seen"]), (ident, "failed", "Did not finish", True))
        self.assertIsNotNone(a["finished"])

    def test_clock_stepping_back_keeps_new_ask(self):
        for _ in range(asks.MAX_ASKS):
            asks.begin("old", "cli", self.env)
        self.now[0] -= 600
        ident = asks.begin("new", "cli", self.env)
        self.assertEqual(asks.entries(self.env)[0]["id"], ident)
        self.assertEqual(len(asks.entries(self.env)), asks.MAX_ASKS)

    def test_cli_agent_interrupt_and_crash_finish_the_ask(self):
        from wi.commands import agent as command
        for exc, title in ((KeyboardInterrupt, "Cancelled"), (RuntimeError, "Did not finish")):
            def boom(w, progress=None, exc=exc, **kw):
                raise exc()
            with mock.patch.object(command.agent, "run", boom), mock.patch.dict(os.environ, self.env, clear=True), \
                    redirect_stdout(io.StringIO()), self.assertRaises(exc):
                command.run(["q"])
            a = asks.entries(self.env)[0]
            self.assertEqual((a["state"], a["title"], a["seen"]), ("failed", title, True))


class Stop(Base):
    """Running asks are ended through their recorded process: a real sleeping child stands in for the agent."""

    def child(self, script="sleep 300 & echo $! > \"$0\"; wait"):
        """A shell leading its own session, as the agent's opencode does, with a grandchild whose pid it writes down."""
        note = f"{self.dir}/grandchild.{len(os.listdir(self.dir))}"
        proc = POPEN(["sh", "-c", script, note], start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.poll() is None and os.killpg(proc.pid, 9), proc.wait()))
        for _ in range(100):
            if os.path.exists(note) and (text := Path(note).read_text().strip()):
                return proc, int(text)
            time.sleep(0.02)
        self.fail("the stand-in agent did not start")

    def gone(self, pid):
        for _ in range(100):
            if (asks.proc_stat(pid) or ("Z",))[0] == "Z":
                return True
            time.sleep(0.02)
        return False

    def running(self, question="look around", **kw):
        proc, grandchild = self.child(**kw)
        ident = asks.begin(question, "launcher", self.env)
        self.assertTrue(asks.attach(ident, proc.pid, self.env))
        return ident, proc, grandchild

    def entry(self, ident):
        return next(a for a in asks.listing(self.env) if a["id"] == ident)

    def test_the_process_is_recorded_with_its_start_time_and_kept_out_of_the_bar(self):
        ident, proc, _ = self.running()
        raw = load(self.dir + "/wi/asks.json")[0]
        self.assertEqual((raw["pid"], raw["pid_start"]), (proc.pid, asks.proc_stat(proc.pid)[1]))
        code, out = self.cli("--bar")
        self.assertEqual((code, set(json.loads(out))), (0, {"running", "unseen", "tooltip"}))
        self.assertNotIn(str(proc.pid), out)

    def test_stop_by_id_ends_the_whole_tree_and_marks_it_stopped(self):
        ident, proc, grandchild = self.running()
        other, keep, _ = self.running("another")
        code, out = self.cli("stop", ident, "--json")
        result = json.loads(out)["result"]
        self.assertEqual((code, result["stopped"], result["running"], result["unseen"]), (0, 1, 1, 0))
        self.assertEqual(proc.wait(5), -15)
        self.assertTrue(self.gone(grandchild))
        a = self.entry(ident)
        self.assertEqual((a["state"], a["title"], a["seen"], a["preview"]), ("failed", "Stopped", True, "Stopped"))
        self.assertNotIn("pid", load(self.dir + "/wi/asks.json")[1])
        self.assertIsNone(keep.poll())                                  # only the ask that was named
        self.assertEqual(self.entry(other)["state"], "running")

    def test_stop_all_and_a_leader_that_ignores_sigterm_is_killed(self):
        first, a, ga = self.running()
        second, b, gb = self.running("stubborn", script="trap '' TERM; sleep 300 & echo $! > \"$0\"; wait")
        third = asks.begin("no process", "launcher", self.env)
        done = asks.stop(None, self.env, wait=0.3)
        self.assertEqual({d["id"]: d["title"] for d in done}, {first: "Stopped", second: "Stopped", third: "Did not finish"})
        self.assertEqual((a.wait(5), b.wait(5)), (-15, -9))
        self.assertTrue(self.gone(ga) and self.gone(gb))
        self.assertEqual(asks.running(self.env), 0)
        code, out = self.cli("stop", "--all")
        self.assertEqual((code, out), (0, "No asks are running.\n"))

    def test_a_recycled_pid_is_never_signalled(self):
        ident, proc, grandchild = self.running()
        data = load(self.dir + "/wi/asks.json")
        data[0]["pid_start"] += 1                                        # the pid now belongs to something started later
        with open(self.dir + "/wi/asks.json", "w") as f:
            json.dump(data, f)
        with mock.patch.object(asks.os, "kill") as kill, mock.patch.object(asks.os, "killpg") as killpg:
            done = asks.stop([ident], self.env, wait=0.1)
        self.assertEqual((kill.call_count, killpg.call_count), (0, 0))
        self.assertEqual((done[0]["title"], done[0]["stopped"]), ("Did not finish", False))
        self.assertIsNone(proc.poll())
        self.assertIsNotNone(asks.proc_stat(grandchild))

    def test_never_init_this_process_or_its_group(self):
        me = asks.proc_stat(os.getpid())[1]
        with mock.patch.object(asks.os, "kill") as kill, mock.patch.object(asks.os, "killpg") as killpg:
            asks.end([(0, 0), (1, asks.proc_stat(1)[1]), (os.getpid(), me), (os.getpgrp(), (asks.proc_stat(os.getpgrp()) or (0, 0))[1]),
                      (-5, 0), (2 ** 22 + 7, 1)], wait=0.1)
        self.assertEqual((kill.call_count, killpg.call_count), (0, 0))
        data = [{"id": "ab12cd34", "state": "running", "started": 1000, "pid": 1, "pid_start": asks.proc_stat(1)[1]},
                {"id": "ab12cd35", "state": "running", "started": 1000, "pid": True, "pid_start": 5},
                {"id": "ab12cd36", "state": "done", "started": 1000, "pid": os.getpid(), "pid_start": me}]
        os.makedirs(self.dir + "/wi", mode=0o700)
        with open(self.dir + "/wi/asks.json", "w") as f:
            json.dump(data, f)
        self.assertFalse([a for a in asks.entries(self.env) if "pid" in a])

    def test_a_late_finish_does_not_revive_a_stopped_ask(self):
        ident, proc, _ = self.running()
        asks.stop([ident], self.env)
        asks.finish(ident, RESULT, self.env)
        asks.finish(ident, MESSAGE, self.env)
        a = self.entry(ident)
        self.assertEqual((a["state"], a["title"], a["preview"]), ("failed", "Stopped", "Stopped"))
        self.assertTrue(asks.was_stopped(ident, self.env))
        early = asks.begin("stopped before its agent started", "launcher", self.env)
        asks.stop([early], self.env)
        proc, _ = self.child()
        self.assertFalse(asks.attach(early, proc.pid, self.env))        # the caller ends the child itself
        asks.finish(early, RESULT, self.env)
        self.assertEqual(self.entry(early)["title"], "Did not finish")

    def test_invalid_unknown_and_finished_ids(self):
        done = asks.begin("q", "cli", self.env)
        asks.finish(done, RESULT, self.env)
        for argv in (["stop"], ["stop", "zz"], ["stop", "../../etc"], ["stop", "0123abcd"], ["stop", done], ["stop", done, "--all"]):
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(self.cli(*argv)[0], USAGE, argv)
        self.assertEqual(self.entry(done)["state"], "done")

    def test_windows_are_kept_cleaned_and_capped(self):
        ident = asks.begin("q", "launcher", self.env)
        self.assertTrue(asks.add_window(ident, {"address": "0x5500cc000001", "class": "Browser", "title": HOSTILE * 9}, self.env))
        for bad in ({"address": "0x55; rm"}, {"address": 7}, {"title": "no address"}):
            self.assertFalse(asks.add_window(ident, bad, self.env))
        self.assertFalse(asks.add_window("nope", {"address": "0x1"}, self.env))
        self.assertFalse(asks.add_window("0123abcd", {"address": "0x1"}, self.env))
        for n in range(20):
            asks.add_window(ident, {"address": f"0x{n + 2:x}", "class": "Browser", "title": "t"}, self.env)
        found = self.entry(ident)["windows"]
        self.assertEqual(len(found), asks.MAX_WINDOWS)
        self.assertEqual((found[0]["address"], found[0]["opened"], len(found[0]["title"])), ("0x5500cc000001", 1000.0, 120))
        self.assertFalse(any(c in found[0]["title"] for c in "\n\x1b\x07"))
        asks.drop_windows([(ident, w["address"]) for w in found], self.env)
        self.assertNotIn("windows", self.entry(ident))


class Engine(Base):
    """The bar's count and tooltip include what the assistant's engine is working on, read briefly and never started."""

    def serve(self, answer, password="secret"):
        """A stand-in engine on a local port. `answer(path)` gives (status, bytes), after sleeping if it likes."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import base64
        test, auth = self, "Basic " + base64.b64encode(b"opencode:" + password.encode()).decode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                test.paths.append(self.path)
                status, raw = answer(self.path) if self.headers.get("Authorization") == auth else (401, b"{}")
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass
        self.paths = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def record(self, port, mode=0o600, **more):
        os.makedirs(self.dir + "/wi", mode=0o700, exist_ok=True)
        state = {"host": "127.0.0.1", "port": port, "password": "secret", "pid": os.getpid(), "pid_start": asks.proc_stat(os.getpid())[1], **more}
        path = self.dir + "/wi/engine.json"
        Path(path).write_text(json.dumps(state))
        os.chmod(path, mode)

    def sessions(self, titles, wait=0):
        def answer(path):
            time.sleep(wait)
            if path == "/api/session/active":
                return 200, json.dumps({"data": {i: {"type": "running"} for i in titles}}).encode()
            ident = path.rsplit("/", 1)[1]
            return (200, json.dumps({"data": {"id": ident, "title": titles[ident]}}).encode()) if ident in titles else (404, b"{}")
        return answer

    def bar(self):
        code, out = self.cli("--bar")
        self.assertEqual(code, 0)
        return json.loads(out)

    def activity(self):
        code, out = self.cli("--activity")
        self.assertEqual((code, out.count("\n")), (0, 1))
        return json.loads(out)

    def serve_activity(self, active, permissions, sessions):
        pages = {"/api/session/active": {i: {"type": "running"} for i in active},
                 "/api/permission/request": permissions, "/api/session?order=desc&limit=12": sessions}
        self.record(self.serve(lambda path: (200, json.dumps({"data": pages[path]}).encode())))

    def test_activity_prioritizes_approvals_and_exposes_only_session_links(self):
        self.serve_activity(["ses_run", "ses_wait", "../ses_bad"],
                            [{"id": "per_x", "sessionID": "ses_wait", "metadata": {"input": "secret"}},
                             {"id": "per_y", "sessionID": "ses_wait"}, {"id": "per_z", "sessionID": "ses_new"},
                             {"id": "per_x", "sessionID": "../ses_bad"}, {"id": "bad", "sessionID": "ses_run"}, None],
                            [{"id": "ses_run", "title": "Live", "time": {"updated": 99000}, "location": {"directory": "secret"}},
                             {"id": "ses_wait", "title": "Needs\napproval\x1b[31m", "time": {"updated": 1750}, "metadata": {"kind": "errand"}},
                             {"id": "ses_old", "title": "Previous\ud800", "time": {"updated": 50000}, "metadata": {"kind": "secret"}},
                             {"id": "ses_child", "parentID": "ses_old"}, {"id": "bad"}, None])
        asks.begin("busy", "cli", self.env)
        asks.finish(asks.begin("old", "cli", self.env), RESULT, self.env)
        self.assertEqual(self.activity(), {
            "running": 4, "waiting": 2, "unseen": 1,
            "tooltip": "Approval needed · Needs approval\nApproval needed · New conversation\n… Live\n● old — One is up.\n… busy",
            "items": [
                {"session": "ses_wait", "title": "Needs approval", "kind": "errand", "state": "waiting", "updated": 1.75},
                {"session": "ses_new", "title": "New conversation", "kind": "chat", "state": "waiting", "updated": 0},
                {"session": "ses_run", "title": "Live", "kind": "chat", "state": "running", "updated": 99},
                {"session": "ses_old", "title": "Previous?", "kind": "chat", "state": "recent", "updated": 50}]})
        self.assertEqual(self.paths, ["/api/session/active", "/api/permission/request", "/api/session?order=desc&limit=12"])

    def test_activity_bounds_recent_and_live_rows_but_not_counts(self):
        rows = [{"id": f"ses_{i}", "title": "x" * 150, "time": {"updated": i * 1000}} for i in range(8)]
        rows.extend([{"id": "ses_huge", "time": {"updated": 10 ** 500}}, {"id": "ses_nan", "time": {"updated": float("nan")}}])
        self.serve_activity([], [], rows)
        snapshot = self.activity()
        self.assertEqual([r["session"] for r in snapshot["items"]], ["ses_7", "ses_6", "ses_5", "ses_4"])
        self.assertEqual((snapshot["tooltip"], len(snapshot["items"][0]["title"])), ("", 80))
        self.serve_activity([f"ses_{i}" for i in range(20)], [{"id": "per_a", "sessionID": "ses_19"}], rows)
        snapshot = self.activity()
        self.assertEqual((snapshot["running"], snapshot["waiting"], len(snapshot["items"])), (20, 1, 12))
        self.assertEqual(snapshot["items"][0]["session"], "ses_19")
        self.assertEqual(len(snapshot["tooltip"].splitlines()), 4)

    def test_direct_picture_sessions_are_counted_once_on_both_bars(self):
        from wi import direct_activity
        self.serve_activity(["ses_live"], [], [{"id": "ses_photo", "title": "Drawing"}])
        with direct_activity.track("ses_photo", self.env), direct_activity.track("ses_live", self.env):
            snapshot = self.activity()
            self.assertEqual(snapshot["running"], 2)
            self.assertEqual({i["session"]: i["state"] for i in snapshot["items"]}, {"ses_live": "running", "ses_photo": "running"})
            self.record(self.serve(self.sessions({"ses_live": "Chat"})))
            self.assertEqual(self.bar()["running"], 2)
        self.assertEqual(self.bar()["running"], 1)

    def test_activity_requires_a_private_live_engine_even_for_direct_tasks(self):
        empty = {"running": 0, "waiting": 0, "unseen": 0, "tooltip": "", "items": []}
        self.assertEqual(self.activity(), empty)
        with mock.patch("wi.direct_activity.sessions", return_value={"ses_image"}) as direct:
            port = self.serve(self.sessions({"ses_a": "a"}))
            self.record(port, mode=0o644)
            self.assertEqual(self.activity(), empty)
            self.record(port, password="wrong")
            self.assertEqual(self.activity(), empty)
            direct.assert_not_called()
        self.assertEqual(self.paths, ["/api/session/active"])
        self.assertEqual(self.spawned, [])

    def test_activity_preserves_counts_when_the_session_page_times_out(self):
        def answer(path):
            if path.startswith("/api/session?"):
                time.sleep(3)
            data = {"ses_a": {}} if path.endswith("active") else [{"id": "per_1", "sessionID": "ses_a"}]
            return 200, json.dumps({"data": data}).encode()
        self.record(self.serve(answer))
        started = time.monotonic()
        snapshot = self.activity()
        self.assertLess(time.monotonic() - started, asks.ENGINE_WAIT + 0.4)
        self.assertEqual((snapshot["running"], snapshot["waiting"], snapshot["items"][0]["state"]), (1, 1, "waiting"))

    def test_running_conversations_are_counted_and_named(self):
        self.record(self.serve(self.sessions({"ses_b": "what is using my memory", "ses_a": "bring up " + HOSTILE})))
        self.assertEqual(self.bar(), {"running": 2, "unseen": 0, "tooltip": "… bring up $(touch pwned) `id` \"q\" 'q' secondred\n… what is using my memory"})
        asks.begin("busy", "cli", self.env)                                            # the old history still counts
        asks.finish(asks.begin("old", "cli", self.env), RESULT, self.env)
        bar = self.bar()
        self.assertEqual((bar["running"], bar["unseen"], bar["tooltip"].splitlines()[2:]), (3, 1, ["● old — One is up.", "… busy"]))
        code, out = self.cli("--json")
        self.assertEqual((json.loads(out)["result"]["running"], set(json.loads(out)["result"])), (3, {"running", "unseen", "asks"}))
        self.assertIn("… what is using my memory", self.cli()[1])

    def test_at_most_four_titles_and_only_real_ids(self):
        titles = {f"ses_{n}": f"conversation {n}" for n in range(6)}
        self.record(self.serve(self.sessions({**titles, "../etc": "x", "per_1": "y"})))
        bar = self.bar()
        self.assertEqual((bar["running"], bar["tooltip"].splitlines()), (6, [f"… conversation {n}" for n in range(4)]))
        self.assertEqual(sorted(self.paths), ["/api/session/active"] + [f"/api/session/ses_{n}" for n in range(4)])

    def test_an_engine_that_is_not_running_is_never_started_or_loaded(self):
        empty = {"running": 0, "unseen": 0, "tooltip": ""}
        with mock.patch.dict(sys.modules):
            for name in ("wi.engine", "wi.agent", "wi.mcp", "wi.registry"):
                sys.modules.pop(name, None)
            self.assertEqual(self.bar(), empty)                                        # no state file
            port = self.serve(self.sessions({"ses_a": "a"}))
            for change in ({"pid_start": 1}, {"pid": 2 ** 22 + 7}, {"host": "192.0.2.1"}, {"port": "80"}, {"password": 7}):
                self.record(change.pop("port", port), **change)
                self.assertEqual(self.bar(), empty, change)
            self.record(port, mode=0o644)                                              # not private: not ours
            self.assertEqual(self.bar(), empty)
            Path(self.dir + "/wi/engine.json").write_text("{not json")
            self.assertEqual(self.bar(), empty)
            self.assertEqual(self.paths, [])                                           # none of those was asked anything
            self.record(port, password="wrong")
            self.assertEqual(self.bar(), empty)
            self.assertEqual(self.paths, ["/api/session/active"])
            self.record(1)                                                             # nothing listens there
            self.assertEqual(self.bar(), empty)
            self.assertFalse({"wi.engine", "wi.agent", "wi.mcp", "wi.registry"} & set(sys.modules))
        self.assertEqual(self.spawned, [])

    def test_a_slow_engine_costs_the_bar_a_third_of_a_second_at_most(self):
        self.record(self.serve(self.sessions({"ses_a": "a"}, wait=3)))
        asks.begin("busy", "cli", self.env)
        started = time.monotonic()
        bar = self.bar()
        self.assertLess(time.monotonic() - started, asks.ENGINE_WAIT + 0.4)
        self.assertEqual((bar["running"], bar["tooltip"]), (1, "… busy"))

    def test_slow_titles_still_leave_the_count(self):
        answer = self.sessions({"ses_a": "a", "ses_b": "b"})
        self.record(self.serve(lambda path: (time.sleep(3 if path.endswith("ses_a") else 0), answer(path))[1]))
        started = time.monotonic()
        self.assertEqual(self.bar(), {"running": 2, "unseen": 0, "tooltip": ""})
        self.assertLess(time.monotonic() - started, asks.ENGINE_WAIT + 0.4)

    def test_junk_from_the_engine_is_nothing(self):
        junk = [(200, b"not json"), (200, b"[1, 2]"), (200, b'{"data": ["ses_a"]}'), (200, b'{"data": "ses_a"}'), (200, b"null"), (500, b"{}"),
                (200, b"\xff\xfe"), (204, b""), (200, b'{"data": {"../ses_a": {}, "msg_1": {}, "": {}}}')]
        reply = []
        self.record(self.serve(lambda path: reply[0]))
        for item in junk:
            reply[:] = [item]
            self.assertEqual(self.bar(), {"running": 0, "unseen": 0, "tooltip": ""}, item)
        for raw in (b'{"data": {"title": 7}}', b'{"data": {"title": "\\u001b]0;x\\u0007\\n\\n"}}', b'{"data": []}', b"junk"):
            reply[:] = [None]                                                          # a title that is not text is a plain name
            self.record(self.serve(lambda path, raw=raw: (200, b'{"data": {"ses_a": {}}}' if path.endswith("active") else raw)))
            bar = self.bar()
            self.assertEqual((bar["running"], bar["tooltip"]), (1, "… New conversation" if raw != b"junk" else ""), raw)


if __name__ == "__main__":
    unittest.main()
