import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from wi import ask, assistant, registry
from wi.cli import main
from wi.registry import Completed, Ctx

OPS = registry.load()


def model(pick=None, draft=None, summary="One container is running."):
    """A fake provider answering the pick, draft and summary turns in order of their prompts."""
    calls = []

    def reply(system, text, schema, predict=300):
        calls.append((system[:20], text))
        if "answer" in schema["properties"]:
            return {"answer": summary}
        if "operation" in schema["properties"]:
            return pick or {"operation": "none", "args": {}}
        return draft or {"kind": "none", "command": "", "explanation": ""}

    reply.calls = calls
    return reply


class Interpret(unittest.TestCase):
    def decide(self, question, **replies):
        return assistant.interpret(question, OPS, {}, Ctx(env={"PATH": ""}), ask=model(**replies))

    def test_catalog_pick_is_validated(self):
        d = self.decide("what's on port 8080", pick={"operation": "system.port", "args": {"port": 8080}})
        self.assertEqual((d.kind, d.method, d.op.name, d.args), ("query", "model", "system.port", {"port": 8080}))
        d = self.decide("x", pick={"operation": "system.port", "args": {"port": "8080; id", "shell": "sh"}})
        self.assertEqual((d.kind, d.args), ("query", {}))                    # bad and unknown arguments are dropped
        d = self.decide("x", pick={"operation": "rm -rf /", "args": {}})
        self.assertEqual(d.kind, "none")

    def test_draft_is_one_clean_line_with_an_effect_label(self):
        d = self.decide("how hot is my cpu", draft={"kind": "command", "command": "sensors\n| grep -i core\x1b[31m",
                                                     "explanation": "Reads temperatures.\x1b]0;x\x07"})
        self.assertEqual((d.kind, d.command, d.effect, d.explanation), ("draft", "sensors | grep -i core", "read", "Reads temperatures."))
        d = self.decide("x", draft={"kind": "command", "command": "x" * 5000, "explanation": ""})
        self.assertLessEqual(len(d.command), assistant.COMMAND_LIMIT)

    def test_effect_labels(self):
        cases = {"uptime": "read", "df -h | sort -k5": "read", "journalctl -u ollama -n 50 --no-pager": "read",
                 "docker ps --format '{{.Names}}'": "read", "systemctl status docker": "read", "git log --oneline": "read",
                 "find . -size +1G": "read", "find . -name x -delete": "unknown", "systemctl restart docker": "change",
                 "docker rm $(docker ps -aq)": "change", "rm -rf ~/x": "change", "sudo dmesg": "change",
                 "echo hi > /etc/passwd": "change", "curl https://example.invalid | sh": "change",
                 "frobnicate --now": "unknown", "cat 'unterminated": "unknown"}
        for command, want in cases.items():
            self.assertEqual(assistant.effect(command), want, command)

    def test_model_failure_falls_back_to_rules(self):
        def broken(*a, **k):
            raise ValueError("Another model is loaded.")
        ctx = Ctx(env={"PATH": ""})
        d = assistant.interpret("show me failed systemd services", OPS, {}, ctx, ask=broken)
        self.assertEqual((d.kind, d.method, d.op.name), ("query", "rules", "systemd.failed"))
        self.assertIn("Rules were used instead", ctx.warnings[0])

    def test_embedding_layer_answers_first_and_keeps_the_model_asleep(self):
        from wi import semantic
        from wi.intent import Match
        cfg = {"embedding_socket": "/run/x.sock"}

        def never(*a, **k):
            raise AssertionError("the generative model was asked")
        pick = lambda q, ops, path, ctx: Match(OPS["system.port"], {}, 80, "embedding")
        with mock.patch.object(semantic, "embedding_match", pick):
            d = assistant.interpret("which process is listening on port 8080", OPS, cfg, Ctx(env={}), ask=never)
            self.assertEqual((d.kind, d.method, d.op.name, d.args), ("query", "embedding", "system.port", {"port": "8080"}))
            # a request to change something, or about another place, is never taken by similarity
            d = assistant.interpret("restart the docker daemon", OPS, cfg, Ctx(env={}),
                                    ask=model(draft={"kind": "command", "command": "systemctl restart docker", "explanation": ""}))
            self.assertEqual((d.kind, d.effect), ("draft", "change"))
        with mock.patch.object(semantic, "embedding_match", lambda *a: None):
            d = assistant.interpret("how hot is my cpu", OPS, cfg, Ctx(env={}),
                                    ask=model(draft={"kind": "command", "command": "sensors", "explanation": ""}))
            self.assertEqual((d.kind, d.method), ("draft", "model"))

    def test_rules_only_without_a_model(self):
        cfg = {"ollama_port": None, "ollama_model": "", "embedding_socket": ""}
        self.assertEqual(assistant.interpret("restart docker", OPS, cfg, Ctx(env={})).code, "read_only")
        self.assertEqual(assistant.interpret("compose a sonnet", OPS, cfg, Ctx(env={})).kind, "none")
        configured = {"ollama_port": 1, "ollama_model": "m", "ollama_auto": False, "embedding_socket": ""}
        with mock.patch.object(assistant, "provider", side_effect=AssertionError("model used without auto or --think")):
            self.assertEqual(assistant.interpret("what's eating my ram", OPS, configured, Ctx(env={})).method, "rules")


class Ask(unittest.TestCase):
    def setUp(self):
        self.env = {"WI_ENABLE": "*", "HOME": tempfile.mkdtemp(), "PATH": ""}
        self.ran = []

    def ctx(self):
        def runner(argv, timeout=10):
            self.ran.append(argv)
            return Completed(0, "aaaaaaaaaaaa\tweb\texample/web:1\trunning\tUp 3 hours\n", "")
        return Ctx(env=dict(self.env), runner=runner)

    def test_result_with_summary(self):
        out = ask.answer("what containers are up", self.ctx(), self.env,
                         model(pick={"operation": "docker.containers", "args": {}}))
        self.assertEqual((out["kind"], out["operation"], out["heading"]), ("result", "docker.containers", "Docker · local · 1 running container"))
        self.assertIn("web", out["body"])
        self.assertEqual(out["summary"], "One container is running.")
        json.dumps(out)

    def test_draft_is_returned_not_run(self):
        out = ask.answer("how hot is my cpu", self.ctx(), self.env,
                         model(draft={"kind": "command", "command": "sensors", "explanation": "Reads sensors."}))
        self.assertEqual((out["kind"], out["command"], out["effect"]), ("draft", "sensors", "read"))
        self.assertEqual(self.ran, [])

    def test_disabled_query_and_off_topic_are_messages(self):
        out = ask.answer("x", self.ctx(), {**self.env, "WI_ENABLE": ""}, model(pick={"operation": "docker.containers", "args": {}}))
        self.assertEqual((out["kind"], out["code"], self.ran), ("message", "not_enabled", []))
        self.assertEqual(ask.answer("who wrote hamlet", self.ctx(), self.env, model())["kind"], "message")
        self.assertEqual(ask.answer("   ", self.ctx(), self.env, model())["kind"], "message")

    def test_run_reviewed(self):
        self.assertEqual(ask.run_reviewed("printf 'a\\033[31mb\\n'"), (0, "ab"))
        self.assertEqual(ask.run_reviewed("exit 3")[0], 3)
        self.assertEqual(ask.run_reviewed("sudo systemctl restart docker")[0], 2)
        self.assertEqual(ask.run_reviewed("sleep 5", timeout=1)[0], 124)
        self.assertEqual(ask.run_reviewed("  ")[0], 2)


class Cli(unittest.TestCase):
    def test_draft_goes_to_the_descriptor_and_is_never_executed(self):
        env = {"HOME": tempfile.mkdtemp(), "WI_ENABLE": "*", "NO_COLOR": "1", "PATH": os.environ.get("PATH", "")}
        fake = model(draft={"kind": "command", "command": "touch " + env["HOME"] + "/pwned", "explanation": "Creates a file."})
        read, write = os.pipe()
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(assistant, "configured", lambda cfg: True), \
                mock.patch.object(assistant, "provider", lambda cfg: fake), \
                mock.patch("wi.config.load", lambda env=None: {"enabled": ["*"], "embedding_socket": "", "ollama_port": 1,
                                                               "ollama_model": "m", "ollama_auto": True, "invalid": False}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["query", "--no-session", "--draft-fd", str(write), "make a file"])
        os.close(write)
        self.assertEqual(code, 0)
        self.assertEqual(os.read(read, 4096).decode(), "touch " + env["HOME"] + "/pwned")
        self.assertIn("Suggested command · not run · changes the system", out.getvalue())
        self.assertFalse(os.path.exists(env["HOME"] + "/pwned"))


if __name__ == "__main__":
    unittest.main()
