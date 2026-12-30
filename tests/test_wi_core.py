import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from wi import config, intent, registry, render, semantic
from wi.cli import main
from wi.commands import query
from wi.registry import Arg, Completed, Ctx, Operation
from wi.result import WiError
from wi.session import TTL, Session

COLUMNS = [{"key": "name", "label": "NAME"}, {"key": "port", "label": "PORT", "align": "right"}]


def demo_run(args, ctx):
    ctx.run(["demo-tool", "list"])
    rows = [{"name": "alpha", "port": 80}, {"name": "beta", "port": 8080}]
    if args["port"]:
        rows = [r for r in rows if r["port"] == args["port"]]
    return {"heading": ["Demo", "local", f"{len(rows)} rows"], "columns": COLUMNS, "rows": rows, "empty": "Nothing."}


def demo_refine(question, result):
    if question != "only alpha":
        return None
    rows = [r for r in result["rows"] if r["name"] == "alpha"]
    return dict(result, rows=rows, heading=["Demo", "local", "1 of 2 rows"])


DEMO = Operation(
    name="demo.rows", purpose="List demo rows", source="Demo", run=demo_run,
    args=(Arg("port", "int", minimum=1, maximum=65535),),
    patterns=(r"\bdemo rows?\b(?: on port (?P<port>\d+))?",), examples=("show demo rows",),
    command=lambda args: [["demo-tool", "list"]], target=lambda args, ctx: ctx.env.get("DEMO_TARGET", "local"),
    refine=demo_refine)
OTHER = Operation(name="demo.other", purpose="Another", source="Demo", run=lambda a, c: {"heading": "x"},
                  patterns=(r"\bother thing\b",), examples=("show the other thing",))
OPS = {DEMO.name: DEMO, OTHER.name: OTHER}


class RenderTest(unittest.TestCase):
    def test_color_policy(self):
        tty = mock.Mock(isatty=lambda: True, fileno=lambda: -1)
        self.assertTrue(render.style_for(tty, {"TERM": "xterm"}).color)
        self.assertFalse(render.style_for(tty, {"TERM": "xterm", "NO_COLOR": "1"}).color)
        self.assertFalse(render.style_for(tty, {"TERM": "dumb"}).color)
        self.assertFalse(render.style_for(io.StringIO(), {"TERM": "xterm"}).color)
        self.assertEqual(render.Style(False).bold("x"), "x")

    def test_untrusted_text_cannot_control_the_terminal(self):
        hostile = "web\x1b]0;owned\x07\x1b[2J\x1b[31m\r\nnext\x9b1m\x00"
        self.assertEqual(render.clean(hostile, True), "web next1m")
        result = {"heading": ["Demo", hostile], "columns": COLUMNS, "rows": [{"name": hostile, "port": 1}],
                  "notes": [hostile]}
        text = render.render_result(result, render.Style(False))
        self.assertNotRegex(text, r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")

    def test_reordering_and_invisible_characters_are_removed(self):
        self.assertEqual(render.clean("a\u202eb\u200bc\u2066d\ufeff"), "abcd")
        self.assertEqual(render.clean("a\u061cb\u00adc\u034fd\u180ee\u115ff\u3164g\U000e0041\U000e007fh"), "abcdefgh")
        out = io.StringIO()
        from wi.result import emit, envelope
        emit(envelope("x", {"name": "a\u202eb\x9bc"}, ["w\x85"]), True, stdout=out)
        self.assertNotRegex(out.getvalue(), "[\x7f-\x9f\u202e]")
        self.assertEqual(json.loads(out.getvalue())["result"]["name"], "a\u202eb\x9bc")

    def test_table_alignment(self):
        rows = [{"name": "a", "port": 80}, {"name": "long-name", "port": 8080}]
        lines = render.table(COLUMNS, rows, render.Style(False))
        self.assertEqual(lines, ["NAME        PORT", "a             80", "long-name   8080"])


class RegistryTest(unittest.TestCase):
    def test_validation_rejects_unknown_and_out_of_range(self):
        self.assertEqual(DEMO.validate({"port": "8080"}), {"port": 8080})
        self.assertEqual(DEMO.validate({}), {"port": None})
        for bad in ({"port": "0"}, {"port": "99999"}, {"port": "80; rm -rf /"}, {"port": True}, {"shell": "id"}):
            with self.assertRaises(WiError):
                DEMO.validate(bad)

    def test_string_arguments_are_data(self):
        arg = Arg("name")
        self.assertEqual(arg.coerce("web-1"), "web-1")
        for bad in ("$(id)", "a`b`", "a;b", "a|b", "x" * 300, "a\nb"):
            with self.assertRaises(WiError):
                arg.coerce(bad)

    def test_catalog_loads_with_unique_read_only_operations(self):
        ops = registry.load()
        for op in ops.values():
            self.assertEqual(op.permission, "read", op.name)
            self.assertTrue(op.examples and op.patterns and op.purpose, op.name)
            for example in op.examples:
                found, tied = intent.match(intent.normalize(example), ops)
                self.assertFalse(tied, example)
                if found:
                    self.assertEqual(found.op.name, op.name, example)

    def test_missing_tool_is_a_typed_error(self):
        with self.assertRaises(WiError) as caught:
            Ctx(env={"PATH": "/nonexistent"}).run(["wi-no-such-tool"])
        self.assertEqual((caught.exception.code, caught.exception.exit), ("missing_tool", 3))


class IntentTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(intent.normalize("  Could you please SHOW   demo rows?? "), "show demo rows")
        self.assertEqual(intent.normalize("what\x1b[31m's\tup\n"), "what [31m's up")
        self.assertLessEqual(len(intent.normalize("x" * 5000)), intent.LIMIT)

    def test_state_changes_are_refused(self):
        for text in ("stop the nginx service", "please restart docker", "kill 1234", "rm -rf /", "delete old logs"):
            self.assertTrue(intent.changes_state(intent.normalize(text)), text)
        for text in ("what containers are restarting", "which service failed to start", "show demo rows"):
            self.assertFalse(intent.changes_state(intent.normalize(text)), text)

    def test_scope_wi_cannot_honour_is_refused(self):
        for text in ("failed services on host prod", "disk space on my server", "biggest directories in /var/log",
                     "show demo rows over ssh", "list failed units and restart them", "demo rows for root@example"):
            self.assertTrue(intent.unsupported(intent.normalize(text)), text)
        for text in ("show demo rows", "how much disk space is left on this machine", "what's on port 8080",
                     "what changed in git since yesterday", "find the biggest directories here"):
            self.assertEqual(intent.unsupported(intent.normalize(text)), "", text)

    def test_generic_followups(self):
        cases = {"show me the underlying command": "command", "what command did you run": "command",
                 "export that as json": "json", "refresh": "refresh", "run it again": "refresh",
                 "forget that": "clear", "show demo rows": None}
        for text, kind in cases.items():
            self.assertEqual(intent.generic_followup(intent.normalize(text)), kind, text)

    def test_match_and_arguments(self):
        found, tied = intent.match("show demo rows on port 8080", OPS)
        self.assertEqual((found.op.name, found.args, tied), ("demo.rows", {"port": "8080"}, []))
        self.assertEqual(intent.match("unrelated words", OPS), (None, []))


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = [1000.0]
        self.env = {"XDG_RUNTIME_DIR": self.dir.name, "WI_SESSION": "pane-1"}

    def session(self, **env):
        return Session({**self.env, **env}, now=lambda: self.clock[0])

    def test_round_trip_is_private_and_expires(self):
        s = self.session()
        self.assertTrue(s.save("demo.rows", {}, "local", {"rows": []}, [["demo-tool"]]))
        self.assertEqual(stat.S_IMODE(s.file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(s.dir.stat().st_mode), 0o700)
        self.assertEqual(s.load()["operation"], "demo.rows")
        self.assertIsNone(self.session(WI_SESSION="pane-2").load())
        self.clock[0] += TTL + 1
        self.assertIsNone(s.load())
        self.assertFalse(s.file.exists())

    def test_unavailable_without_runtime_dir(self):
        s = Session({"WI_SESSION": "x"})
        self.assertFalse(s.available)
        self.assertFalse(s.save("demo.rows", {}, "", {}, []))
        self.assertIsNone(s.load())

    def test_expiry_only_removes_old_shell_snapshots(self):
        current, expired = self.session(), self.session(WI_SESSION="pane-2")
        self.assertTrue(expired.save("demo.rows", {}, "local", {}, []))
        siblings = ("engine.json", "asks.json", "ask-1234abcd.json", "tmux-index.json", "voice.json", "a" * 21 + ".json")
        for name in siblings:
            (current.dir / name).write_text("untouched")
        for path in current.dir.iterdir():
            os.utime(path, (1, 1))
        self.assertTrue(current.save("demo.rows", {}, "local", {}, []))
        self.assertFalse(expired.file.exists())
        self.assertEqual(current.load()["operation"], "demo.rows")
        for name in siblings:
            self.assertEqual((current.dir / name).read_text(), "untouched")

    def test_oversized_and_damaged_snapshots_are_dropped(self):
        s = self.session()
        self.assertFalse(s.save("demo.rows", {}, "", {"rows": ["x" * 400000]}, []))
        s.dir.mkdir(exist_ok=True)
        s.file.write_text("{not json")
        self.assertIsNone(s.load())

    def test_symlinked_snapshot_is_ignored(self):
        s = self.session()
        s.dir.mkdir()
        outside = Path(self.dir.name) / "outside.json"
        outside.write_text(json.dumps({"created": self.clock[0], "operation": "demo.rows"}))
        s.file.symlink_to(outside)
        self.assertIsNone(s.load())


class ConfigTest(unittest.TestCase):
    def test_nothing_enabled_by_default_and_patterns(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home}
            self.assertFalse(config.enabled(config.load(env), "demo.rows"))
            self.assertEqual(config.change(["demo.*"], True, env), ["demo.*"])
            cfg = config.load(env)
            self.assertTrue(config.enabled(cfg, "demo.rows"))
            self.assertFalse(config.enabled(cfg, "docker.ports"))
            self.assertEqual(config.change(["demo.*"], False, env), [])
            self.assertTrue(config.enabled(config.load({**env, "WI_ENABLE": "*"}), "docker.ports"))
            with self.assertRaises(WiError):
                config.change(["$(id)"], True, env)

    def test_disable_overrides_a_wildcard_in_the_cli_and_running_tool_server(self):
        from wi.mcp import Server

        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}, clear=True):
            server = Server(names=["query"])

            def change(*args):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main([*args, "--json"]), 0)

            change("enable", "docker.*", "system.disk")
            self.assertIn("docker.memory", server.listing()[0]["description"])
            change("disable", "docker.memory")
            self.assertNotIn("docker.memory", server.listing()[0]["description"])
            self.assertTrue(config.enabled(config.load(), "docker.future"))
            with mock.patch.object(registry, "Ctx", side_effect=AssertionError("query ran")) as ctx:
                result = server.call("query", {"operation": "docker.memory"})
                ctx.assert_not_called()
                self.assertIn("not an enabled query", result["content"][0]["text"])
            change("enable", "docker.memory")
            self.assertIn("docker.memory", server.listing()[0]["description"])
            change("disable", "*")
            self.assertEqual(config.load()["enabled"], [])

    def test_nested_pattern_overrides_are_reversible(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home}
            config.change(["*"], True, env)
            config.change(["docker.*"], False, env)
            config.change(["docker.memory"], True, env)
            cfg = config.load(env)
            self.assertTrue(config.enabled(cfg, "docker.memory"))
            self.assertFalse(config.enabled(cfg, "docker.ports"))
            self.assertTrue(config.enabled(cfg, "system.disk"))
            config.change(["docker.*"], True, env)
            self.assertTrue(config.enabled(config.load(env), "docker.ports"))
            config.change(["*.memory"], False, env)
            self.assertFalse(config.enabled(config.load(env), "docker.memory"))
            self.assertFalse(config.enabled(config.load(env), "system.memory"))
            self.assertTrue(config.enabled(config.load({**env, "WI_ENABLE": "*"}), "docker.memory"))

    def test_toggling_warns_about_an_environment_override(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "WI_ENABLE": "*"}, clear=True):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["disable", "docker.*", "--json"]), 0)
            self.assertIn("WI_ENABLE", json.loads(out.getvalue())["warnings"][0])

    def test_invalid_query_rules_do_not_grant_access_or_damage_config(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / "config.json"
            env = {"WI_CONFIG": str(target)}
            target.write_text(json.dumps({"enabled": ["!", "!!*", "x?", None, 42, {}, "  system.* ", " !system.disk "]}))
            self.assertEqual(config.load(env)["enabled"], ["system.*", "!system.disk"])
            for raw in ("[]", '{"enabled": "*"}'):
                target.write_text(raw)
                with self.assertRaises(WiError) as caught:
                    config.change(["docker.*"], False, env)
                self.assertEqual(caught.exception.code, "invalid_config")
                self.assertEqual(target.read_text(), raw)

    def test_managed_config_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / ".config/wi/config.json"
            target.parent.mkdir(parents=True)
            store = Path(home) / "store.json"
            store.write_text('{"enabled": ["demo.rows"]}')
            target.symlink_to(store)
            with self.assertRaises(WiError) as caught:
                config.change(["docker.ports"], True, {"HOME": home})
            self.assertEqual(caught.exception.code, "managed_config")
            self.assertEqual(store.read_text(), '{"enabled": ["demo.rows"]}')

    def test_toggle_writes_a_private_file_and_leaves_siblings_untouched(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / "config.json"
            sibling = target.with_suffix(".tmp")
            sibling.write_text("in use")
            config.change(["docker.*"], True, {"WI_CONFIG": str(target)})
            self.assertEqual(sibling.read_text(), "in use")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_invalid_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / ".config/wi/config.json"
            target.parent.mkdir(parents=True)
            target.write_text("[1,")
            cfg = config.load({"HOME": home})
            self.assertTrue(cfg["invalid"])
            self.assertEqual(cfg["enabled"], [])


class QueryFlowTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.env = {"HOME": self.dir.name, "XDG_RUNTIME_DIR": self.dir.name, "WI_SESSION": "t",
                    "WI_ENABLE": "demo.rows", "NO_COLOR": "1", "PATH": "/nonexistent"}
        self.calls = []

    def ask(self, *argv, env=None, stdin=None):
        env = {**self.env, **(env or {})}

        def runner(args, timeout=10):
            self.calls.append(args)
            return Completed(0, "", "")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(registry, "load", lambda: OPS), \
                mock.patch.object(registry, "Ctx", lambda: Ctx(env=dict(env), runner=runner)), \
                mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO((stdin or "").encode()))), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["query", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_enabled_read_runs_and_renders(self):
        code, out, err = self.ask("show", "demo", "rows")
        self.assertEqual((code, err, self.calls), (0, "", [["demo-tool", "list"]]))
        self.assertEqual(out.splitlines()[0], "Demo · local · 2 rows")
        self.assertNotIn("\x1b", out)

    def test_no_ai_and_pause_skip_embeddings_even_for_unmatched_questions(self):
        pause = Path(self.dir.name) / "paused"
        cfg = Path(self.dir.name) / "config.json"
        cfg.write_text(json.dumps({"embedding_socket": "embeddings.sock", "pause_file": str(pause)}))
        env = {"WI_CONFIG": str(cfg)}
        with mock.patch.object(semantic, "embedding_match", return_value=None) as match:
            self.assertEqual(self.ask("something entirely unrelated", env=env)[0], 1)
            match.assert_called_once()
            match.reset_mock()
            self.assertEqual(self.ask("--no-ai", "something entirely unrelated", env=env)[0], 1)
            pause.touch()
            self.assertEqual(self.ask("something entirely unrelated", env=env)[0], 1)
            self.assertEqual(self.ask("demo rows", env=env)[0], 0)
            match.assert_not_called()

    def test_json_is_one_versioned_value(self):
        code, out, err = self.ask("--json", "demo rows on port 8080")
        value = json.loads(out)
        self.assertEqual((code, err, value["version"], value["operation"], value["error"]), (0, "", 1, "demo.rows", None))
        self.assertEqual(value["result"]["rows"], [{"name": "beta", "port": 8080}])
        self.assertEqual(value["meta"]["args"], {"port": 8080})
        self.assertEqual(self.ask("demo rows as json")[1], self.ask("--json", "demo rows")[1])

    def test_question_from_stdin_is_never_executed(self):
        hostile = "show demo rows; touch pwned $(touch pwned) `touch pwned` > pwned | sh *"
        code, out, err = self.ask("-", stdin=hostile)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [["demo-tool", "list"]])
        self.assertFalse((Path(self.dir.name) / "pwned").exists())
        self.assertFalse(Path("pwned").exists())

    def test_not_enabled_runs_nothing(self):
        code, out, err = self.ask("demo rows", env={"WI_ENABLE": ""})
        self.assertEqual((code, out, self.calls), (3, "", []))
        self.assertIn("wi enable demo.rows", err)
        self.assertIn("It would run: demo-tool list", err)
        value = json.loads(self.ask("--json", "demo rows", env={"WI_ENABLE": ""})[1])
        self.assertEqual(value["error"]["code"], "not_enabled")

    def test_refusals_and_misses(self):
        self.assertEqual(self.ask("stop the demo service")[0], 2)
        self.assertEqual(self.ask("something entirely unrelated")[0], 1)
        self.assertEqual(self.ask("demo rows on port 99999")[0], 2)
        self.assertEqual(self.ask("-", stdin="  ")[0], 2)
        self.assertEqual(self.calls, [])

    def test_followups_use_the_snapshot_without_rerunning(self):
        self.ask("demo rows")
        code, out, _ = self.ask("only alpha")
        self.assertEqual(code, 0)
        self.assertIn("1 of 2 rows", out)
        self.assertIn("Filtered snapshot from", out)
        self.assertNotIn("beta", out)
        self.assertEqual(len(self.calls), 1)
        code, out, _ = self.ask("export that as json")
        self.assertEqual([r["name"] for r in json.loads(out)["result"]["rows"]], ["alpha"])
        code, out, _ = self.ask("show me the underlying command")
        self.assertIn("$ demo-tool list", out)
        self.assertEqual(len(self.calls), 1)
        self.ask("refresh")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.ask("forget that")[0], 0)
        self.assertEqual(self.ask("show me the underlying command")[0], 1)

    def test_refresh_respects_a_query_disabled_since(self):
        self.ask("demo rows")
        code, _, err = self.ask("refresh", env={"WI_ENABLE": ""})
        self.assertEqual((code, len(self.calls)), (3, 1))
        self.assertIn("no longer enabled", err)

    def test_other_machines_and_paths_run_nothing(self):
        for text in ("demo rows on the prod server", "demo rows in /var/log", "demo rows and delete them"):
            self.assertEqual(self.ask(text)[0], 2, text)
        self.assertEqual(self.calls, [])

    def test_copy_sends_the_plain_result_to_the_clipboard(self):
        tool = Path(self.dir.name) / "bin"
        tool.mkdir()
        (tool / "wl-copy").write_text(f"#!/bin/sh\ncat > {self.dir.name}/copied\n")
        (tool / "wl-copy").chmod(0o755)
        env = {"WAYLAND_DISPLAY": "wayland-test", "PATH": f"{tool}:/usr/bin:/bin:" + os.environ.get("PATH", "")}
        self.ask("demo rows", env=env)
        code, out, _ = self.ask("copy that", env=env)
        self.assertEqual((code, len(self.calls)), (0, 1))
        self.assertIn("Copied the last result", out)
        copied = (Path(self.dir.name) / "copied").read_text()
        self.assertTrue(copied.startswith("Demo · local · 2 rows"))
        self.assertNotIn("\x1b", copied)

    def test_snapshot_is_scoped_to_session_target_and_flag(self):
        self.ask("demo rows")
        self.assertEqual(self.ask("only alpha", env={"WI_SESSION": "other"})[0], 1)
        self.assertEqual(self.ask("only alpha", env={"DEMO_TARGET": "remote"})[0], 1)
        self.ask("--no-session", "demo rows")
        self.assertEqual(self.ask("only alpha")[0], 1)       # the changed target cleared it

    def test_show_command_previews_without_running(self):
        code, out, _ = self.ask("--show-command", "demo rows", env={"WI_ENABLE": ""})
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn("$ demo-tool list", out)


class SemanticTest(unittest.TestCase):
    VECTORS = {"show demo rows": [1.0, 0.0], "show the other thing": [0.0, 1.0]}

    def match(self, question, vector):
        with tempfile.TemporaryDirectory() as runtime:
            import socket
            path = os.path.join(runtime, "model.sock")
            server = socket.socket(socket.AF_UNIX)
            server.bind(path)
            self.addCleanup(server.close)
            ctx = Ctx(env={"XDG_RUNTIME_DIR": runtime})
            encode = lambda text: self.VECTORS.get(text, vector)
            found = semantic.embedding_match(question, OPS, path, ctx, encode)
            again = semantic.embedding_match(question, OPS, path, ctx, lambda text: 1 / 0 if text in self.VECTORS else vector)
            self.assertEqual(bool(found), bool(again))      # example vectors came from the cache
            return found, ctx

    def test_close_paraphrase_matches_and_ambiguity_does_not(self):
        found, _ = self.match("list the demo entries", [0.98, 0.199])
        self.assertEqual((found.op.name, found.method), ("demo.rows", "embedding"))
        self.assertIsNone(self.match("vague", [0.7071, 0.7071])[0])
        self.assertIsNone(self.match("far", [0.5, -0.5])[0])

    def test_absent_server_is_silent(self):
        ctx = Ctx(env={})
        self.assertIsNone(semantic.embedding_match("x", OPS, "/nonexistent/model.sock", ctx))
        self.assertEqual(ctx.warnings, [])

    def test_model_choice_is_validated(self):
        cfg = {"ollama_port": 11434, "ollama_model": "local"}
        pick = lambda reply: semantic.ollama_match("q", OPS, cfg, Ctx(env={}), lambda *a: reply)
        self.assertEqual(pick({"operation": "demo.rows", "args": {"port": 80}}).args, {"port": 80})
        self.assertIsNone(pick({"operation": "demo.rows", "args": {"port": "80; id"}}))
        self.assertIsNone(pick({"operation": "rm -rf /", "args": {}}))
        self.assertIsNone(pick({"operation": "none", "args": {}}))
        self.assertIsNone(pick({"operation": "demo.rows", "args": {"command": "id"}}))
        with self.assertRaises(WiError) as caught:
            semantic.ollama_match("q", OPS, {"ollama_port": None, "ollama_model": ""}, Ctx(env={}))
        self.assertEqual(caught.exception.exit, 3)


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_help_version_and_unknown(self):
        self.assertEqual(self.run_cli("--help")[0], 0)
        self.assertRegex(self.run_cli("--version")[1], r"^wi \d+\.\d+\.\d+\n$")
        code, out, err = self.run_cli("frobnicate")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("unknown command", err)

    def test_status_text_and_json_agree_and_write_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": os.environ.get("PATH", "")}
            with mock.patch.dict(os.environ, env, clear=True):
                code, out, _ = self.run_cli("status", "--json")
                value = json.loads(out)
                text = self.run_cli("status")[1]
            self.assertEqual((code, value["operation"], value["error"]), (0, "status", None))
            for key in ("runtime", "queries", "source_index", "embedding", "desktop", "generation"):
                self.assertIn(key, value["result"])
            self.assertEqual(value["result"]["desktop"]["state"], "not_available")
            self.assertEqual(value["result"]["embedding"]["state"], "not_configured")
            self.assertIn("Desktop       not available", text)
            self.assertEqual(os.listdir(home), [])


if __name__ == "__main__":
    unittest.main()
