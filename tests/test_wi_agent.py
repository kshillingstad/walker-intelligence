"""wi agent, wi release, wi image open and the pause switch, against fake opencode, Ollama and ComfyUI processes."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from wi import agent, ask, asks, assistant, config, image, registry
from wi.cli import main
from wi.commands import release
from wi.result import UNAVAILABLE, WiError

FIXTURES = Path(__file__).parent / "fixtures" / "agent"
FAKE = """#!{python}
import json, os, sys, time
open(os.environ["FAKE_ARGV"], "w").write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "config": os.environ.get("OPENCODE_CONFIG"),
    "ask": os.environ.get("WI_ASK_ID"), "leader": os.getpid() == os.getpgid(0) == os.getsid(0),
    "switches": sorted(k for k, v in os.environ.items() if "PROJECT" in k and k.startswith("OPENCODE_") and v == "1")}}))
open(os.environ["FAKE_ARGV"] + ".pid", "w").write(str(os.getpid()))
if os.environ.get("FAKE_SLEEP"):
    time.sleep(float(os.environ["FAKE_SLEEP"]))
sys.stdout.write(open(os.environ["FAKE_FIXTURE"]).read())
"""


class Ollama:
    """Canned Ollama answers for GET /api/tags, POST /api/create and the unload calls."""

    def __init__(self, models=("base:9b", "base:9b-32k"), loaded=()):
        self.models, self.loaded, self.calls = list(models), list(loaded), []

    def __call__(self, method, url, body=None, timeout=10):
        self.calls.append((method, url.rsplit("/api/", 1)[-1], body))
        if url.endswith("/api/tags"):
            return 200, {"models": [{"name": m} for m in self.models]}
        if url.endswith("/api/create"):
            self.models.append(body["model"])
            return 200, {"status": "success"}
        if url.endswith("/api/ps"):
            return 200, {"models": [{"name": m} for m in self.loaded]}
        return 200, {}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "bin").mkdir()
        (self.dir / "run").mkdir(mode=0o700)
        self.fake_path = self.dir / "bin" / "opencode"
        self.fake_path.write_text(FAKE.format(python=sys.executable))
        self.fake_path.chmod(0o755)
        self.cfgfile = self.dir / "config.json"
        self.env = {"WI_CONFIG": str(self.cfgfile), "WI_OLLAMA_PORT": "11435", "WI_OLLAMA_MODEL": "base:9b",
                    "XDG_RUNTIME_DIR": str(self.dir / "run"), "PATH": f"{self.dir / 'bin'}:/usr/bin:/bin",
                    "FAKE_ARGV": str(self.dir / "argv.json"), "FAKE_FIXTURE": str(FIXTURES / "run.jsonl"), "HOME": str(self.dir)}
        self.write({})
        self.ollama = Ollama()
        for module in (agent, image):
            p = mock.patch.object(module, "call", self.ollama)
            p.start()
            self.addCleanup(p.stop)

    def write(self, data):
        self.cfgfile.write_text(json.dumps(data))

    def invoked(self):
        return json.loads((self.dir / "argv.json").read_text())


class Config(Case):
    def test_generated_file_is_private_and_maps_the_allowlist(self):
        self.write({"agent_allow": ["uptime*", "ls /tmp"]})
        path = agent.write_config(config.load(self.env), self.env)
        self.assertEqual(path.parent, self.dir / "run" / "wi")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        data = json.loads(path.read_text())
        ask = data["agent"]["ask"]
        self.assertEqual(ask["permission"]["bash"], {"*": "deny", "uptime*": "allow", "ls /tmp": "allow", **dict.fromkeys(agent.NEVER, "deny")})
        self.assertEqual(data["enabled_providers"], ["ollama-local"])       # or the user's cloud providers stay loaded
        self.assertEqual((ask["mode"], ask["model"]), ("primary", "ollama-local/base:9b-32k"))
        for tool in ("edit", "webfetch", "websearch", "task", "execute"):
            self.assertEqual(ask["permission"][tool], "deny")
        self.assertEqual(ask["permission"]["read"], "deny")
        provider = data["provider"]["ollama-local"]
        self.assertEqual((provider["npm"], provider["options"]["baseURL"]), ("@ai-sdk/openai-compatible", "http://127.0.0.1:11435/v1"))
        self.assertIn("base:9b-32k", provider["models"])

    def test_limits_and_caps_keep_one_command_from_filling_the_window(self):
        data = agent.opencode_config(dict(config.load(self.env), agent_context=16384))
        model = data["provider"]["ollama-local"]["models"]["base:9b-16k"]
        self.assertEqual(model["limit"], {"context": 16384, "output": agent.OUTPUT_TOKENS})
        self.assertEqual(data["tool_output"], {"max_lines": agent.TOOL_LINES, "max_bytes": agent.TOOL_BYTES})
        self.assertLessEqual(agent.TOOL_BYTES, 10000)
        perm = data["agent"]["ask"]["permission"]
        for tool in ("skill", "question", "glob", "grep", "automation_*", "opencode_*", "generate_*"):
            self.assertEqual(perm[tool], "deny")
        self.assertEqual((perm["read"], perm["bash"]["*"]), ("deny", "deny"))
        self.assertEqual(data["agent"]["title"], {"disable": True})

    def test_default_allowlist_and_hostile_patterns(self):
        self.assertEqual(config.load(self.env)["agent_allow"], config.AGENT_ALLOW)
        self.write({"agent_allow": ["uptime*", "rm -rf /; x", "$(id)", "a`b`", "ls\nrm", 7, "df*"]})
        self.assertEqual(config.load(self.env)["agent_allow"], ["uptime*", "df*"])
        cfg = dict(config.load(self.env), agent_allow=["ok*", "x; rm y"])
        with self.assertRaises(WiError) as c:
            agent.opencode_config(cfg)
        self.assertEqual(c.exception.code, "invalid_config")

    def test_github_reads_are_allowed_and_nothing_that_writes(self):
        """opencode decides: it checks each part of a compound command and the last matching rule wins (measured on 2.5.1
        with these exact strings). This mirrors that over the generated map so a change to the map is noticed."""
        import re
        from fnmatch import fnmatchcase
        rules = list(agent.opencode_config(config.load(self.env))["agent"]["ask"]["permission"]["bash"].items())
        self.assertEqual((rules[0], rules[-len(agent.NEVER):]), (("*", "deny"), [(p, "deny") for p in agent.NEVER]))   # no allow after the bans
        self.assertEqual(agent.NEVER[0], "*>*")
        verdict = lambda part: [effect for pattern, effect in rules if fnmatchcase(part, pattern)][-1]
        allowed = lambda command: all(verdict(part.strip()) == "allow" for part in re.split(r"&&|\|\||[;|&\n]", command))
        for command in ("gh pr list --json number,title,url", "gh pr view 12 --json files", "gh pr status", "gh pr checks 3",
                        "gh pr diff 3", "gh issue list", "gh issue view 4", "gh repo view acme/acme-api", "gh run list", "gh run view 9",
                        "wi projects find acme api --json", "wi projects"):
            self.assertTrue(allowed(command), command)
        for command in ("gh pr list; rm -rf x", "gh pr list && gh pr merge 1", "gh pr list | sh", "gh pr list > out.txt",
                        "gh pr merge 1", "gh pr review 1 --approve", "gh pr comment 1 -b x", "gh pr create", "gh api repos/acme/x",
                        "gh issue create", "gh repo delete x", "gh run rerun 1", "gh auth token", "ls > x", "gh pr list || gh pr close 1"):
            self.assertFalse(allowed(command), command)
        self.assertFalse([p for p in config.AGENT_ALLOW if re.search(r"gh (api|auth)|review|merge|comment|create|close|edit|delete|rerun", p)])
        for hint in ("wi projects find", "gh pr list", "wi desk open"):
            self.assertIn(hint, agent.PROMPT)
        self.assertLess(len(agent.PROMPT), 1500)

    def test_allowed_readers_cannot_write_or_run_anything(self):
        """Same mirror of opencode's matching. `git diff --output=`, `sort -o`, `uniq IN OUT` and `git branch NAME` ran on 2.5.1 before these rules."""
        from fnmatch import fnmatchcase
        rules = list(agent.opencode_config(config.load(self.env))["agent"]["ask"]["permission"]["bash"].items())
        verdict = lambda part: [effect for pattern, effect in rules if fnmatchcase(part, pattern)][-1]
        for part in ("git diff --output=o.txt", "git log --output o.txt", "sort -o o.txt /etc/hostname", "sort /etc/hostname -o o.txt",
                     "sort --output=o.txt x", "awk 'BEGIN{system(\"id\")}'", "awk 'BEGIN{print 1 | \"sh\"}'", "awk 'BEGIN{\"id\" | getline x}'",
                     "git branch topic", "git branch -D topic", "git branch -m old new", "git branch -v topic", "git branch -a topic",
                     "git branch --show-current topic", "ls 2>/dev/null", "uniq in.txt out.txt", "uniq -c in.txt out.txt"):
            self.assertEqual(verdict(part), "deny", part)
        for part in ("git diff --stat", "git log --oneline -5", "sort -k2 -n", "sort -rn /proc/loadavg", "awk '{print $1}'", "git branch",
                     "git branch -a", "git branch -vv", "git branch --show-current", "git branch --list 'topic*'",
                     "uniq", "uniq -c", "journalctl --output=cat -n 20", "lsblk --output NAME,SIZE", "findmnt --output TARGET"):
            self.assertEqual(verdict(part), "allow", part)

    def test_no_runtime_dir_uses_a_temp_dir(self):
        env = dict(self.env, XDG_RUNTIME_DIR="")
        path = agent.write_config(config.load(env), env)
        self.addCleanup(path.unlink)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_derived_model_names(self):
        cases = {("qwen3.5:9b", 32768): "qwen3.5:9b-32k", ("base", 16384): "base-16k", ("a:b", 65536): "a:b-64k"}
        for (base, ctx), want in cases.items():
            self.assertEqual(agent.model_name({"agent_base_model": base, "ollama_model": "", "agent_context": ctx}), want)
        cfg = {"agent_base_model": "base:9b", "ollama_model": "", "agent_context": 32768}
        self.assertEqual(agent.model_name(cfg, "lab_x/some-model.v2:9b"), "lab_x/some-model.v2:9b-32k")     # a namespace is kept: Ollama takes this name
        self.assertEqual((agent.model_name(cfg, "plain"), agent.model_name(cfg)), ("plain-32k", "base:9b-32k"))

    def test_available(self):
        self.assertEqual(agent.available(self.env)["state"], "ready")
        self.assertEqual(agent.available(dict(self.env, PATH="/nonexistent"))["state"], "missing")
        self.assertEqual(agent.available(dict(self.env, WI_OLLAMA_PORT=""))["state"], "unconfigured")
        self.write({"agent_enabled": False})
        state = agent.available(self.env)
        self.assertEqual(state["state"], "unconfigured")
        self.assertIn("terminal.agent.enable", state["detail"])
        self.write({"agent_enabled": True, "agent_base_model": "other:1b", "agent_context": 8192})
        self.assertIn("other:1b-8k", agent.available(self.env)["detail"])


class EnsureModel(Case):
    def cfg(self):
        return config.load(self.env)

    def test_existing_derived_model_is_left_alone(self):
        self.assertEqual(agent.ensure_model(self.cfg()), "base:9b-32k")
        self.assertEqual([c[1] for c in self.ollama.calls], ["tags"])

    def test_remote_base_or_context_alias_is_never_used_or_copied(self):
        for name in ("base:9b", "base:9b-32k"):
            for key in ("remote_host", "remote_model"):
                with self.subTest(tag=name, alias=key):
                    rows = [{"name": "base:9b"}, {"name": name, key: "example.invalid"}, {"name": "base:9b-32k"}]
                    with mock.patch.object(agent, "call", return_value=(200, {"models": rows})) as call:
                        with self.assertRaises(WiError) as c:
                            agent.ensure_model(self.cfg())
                        self.assertEqual(c.exception.code, "agent_unavailable")
                        self.assertEqual([args.args[0] for args in call.call_args_list], ["GET"])

    def test_unverifiable_or_non_chat_tags_do_not_trigger_creation(self):
        for response in ((500, {"models": [{"name": "base:9b"}]}), (200, None), (200, {"models": "bad"}),
                         (200, {"models": [{"name": "base:9b", "capabilities": ["embedding"]}]})):
            with mock.patch.object(agent, "call", return_value=response) as call:
                with self.assertRaises(WiError):
                    agent.ensure_model(self.cfg())
                call.assert_called_once()

    def test_missing_derived_model_is_created_from_the_base(self):
        self.ollama.models = ["base:9b"]
        agent.ensure_model(self.cfg())
        self.assertEqual(self.ollama.calls[-1][1:], ("create", {"model": "base:9b-32k", "from": "base:9b", "stream": False,
                                                              "parameters": {"num_ctx": 32768}}))

    def test_any_installed_model_gets_its_own_copy_and_is_never_pulled(self):
        self.ollama.models = ["base:9b", "base:9b-32k", "lab/other:9b"]
        self.assertEqual(agent.ensure_model(self.cfg(), "lab/other:9b"), "lab/other:9b-32k")
        self.assertEqual(self.ollama.calls[-1][1:], ("create", {"model": "lab/other:9b-32k", "from": "lab/other:9b", "stream": False,
                                                              "parameters": {"num_ctx": 32768}}))
        with self.assertRaises(WiError) as c:
            agent.ensure_model(self.cfg(), "absent:1b")
        self.assertEqual((c.exception.code, c.exception.hint), ("agent_unavailable", "Run: ollama pull absent:1b"))
        self.assertEqual([call[1] for call in self.ollama.calls], ["tags", "create", "tags"])           # only ever tags and create

    def test_missing_base_names_the_pull_command(self):
        self.ollama.models = ["other:1b"]
        with self.assertRaises(WiError) as c:
            agent.ensure_model(self.cfg())
        self.assertEqual((c.exception.code, c.exception.exit), ("agent_unavailable", UNAVAILABLE))
        self.assertIn("ollama pull base:9b", c.exception.hint)

    def test_unreachable_ollama_and_failed_create(self):
        with mock.patch.object(agent, "call", side_effect=OSError("refused")):
            with self.assertRaises(WiError) as c:
                agent.ensure_model(self.cfg())
        self.assertEqual(c.exception.code, "agent_unavailable")
        self.ollama.models = ["base:9b"]
        with mock.patch.object(agent, "call", side_effect=[(200, {"models": [{"name": "base:9b"}]}), (500, {"error": "no space"})]):
            with self.assertRaises(WiError) as c:
                agent.ensure_model(self.cfg())
        self.assertEqual(c.exception.code, "agent_failed")


class Run(Case):
    def test_events_become_steps_progress_and_an_answer(self):
        seen = []
        result = agent.run("how much swap", self.env, cwd=str(self.dir), progress=seen.append)
        self.assertEqual(result["answer"], "512 MiB of swap is in use out of 4096 MiB.")
        self.assertEqual(result["steps"], [
            {"kind": "command", "text": "free -h && swapon --show", "status": "denied"},
            {"kind": "command", "text": "free -m", "status": "completed"},
            {"kind": "command", "text": "read /proc/meminfo", "status": "completed"},
            {"kind": "command", "text": "glob **/*.zzz", "status": "error"}])
        self.assertEqual(result["session"], "ses_testsession0001")
        self.assertEqual(result["model"], "base:9b-32k")
        self.assertEqual([e["kind"] for e in seen], ["command", "text", "command", "command", "command", "text"])
        self.assertEqual(seen[-1]["text"], "512 MiB of swap is in use out of 4096 MiB.")
        self.assertEqual(seen[0]["status"], "denied")

    def test_invocation_is_a_fixed_argv_with_the_generated_config(self):
        agent.run("how much swap", self.env, cwd=str(self.dir))
        call = self.invoked()
        self.assertEqual(call["argv"], ["run", "--standalone", "--archived", "--agent", "ask", "-m", "ollama-local/base:9b-32k",
                                        "--format", "json", "--", "how much swap"])
        self.assertEqual(call["config"], str(self.dir / "run" / "wi" / "opencode.json"))
        self.assertEqual(call["cwd"], str(self.dir.resolve()))
        self.assertNotIn("--auto", call["argv"])
        self.assertEqual(call["switches"], ["OPENCODE_CONFIG_PROJECT_DISABLE", "OPENCODE_DISABLE_PROJECT_CONFIG"])

    def test_never_started_in_a_folder_with_its_own_opencode_configuration(self):
        """opencode merges a folder's opencode.json over the generated file, which can point ollama-local at another host."""
        repo = self.dir / "code" / "acme-api"
        (repo / "src").mkdir(parents=True)
        for name in ("opencode.json", "opencode.jsonc", ".opencode"):
            (repo / name).write_text("{}")
            for cwd in (repo, repo / "src"):
                agent.run("what changed", self.env, cwd=str(cwd), context="Context.")
                call = self.invoked()
                self.assertEqual(call["cwd"], str(self.dir.resolve()), (name, cwd))
                self.assertEqual(call["argv"][-1], f"what changed\n\nContext.\nYour commands run in {self.dir}, not in the folder the question came from.")
            with mock.patch.object(agent.os, "getcwd", lambda: str(repo)):
                agent.run("what changed", self.env)
            self.assertEqual(self.invoked()["cwd"], str(self.dir.resolve()))
            (repo / name).unlink()
        agent.run("what changed", self.env, cwd=str(repo / "src"))
        self.assertEqual(self.invoked()["cwd"], str((repo / "src").resolve()))
        (self.dir / ".opencode").mkdir()                                   # home itself is no refuge then
        (repo / "opencode.json").write_text("{}")
        agent.run("what changed", self.env, cwd=str(repo))
        self.assertEqual(self.invoked()["cwd"], "/")

    def test_context_follows_the_question_in_the_same_argument(self):
        agent.run("list prs", self.env, cwd=str(self.dir), context="Context (data): the project acme-api is in /srv/acme-api.")
        call = self.invoked()
        self.assertEqual(call["argv"][-2:], ["--", "list prs\n\nContext (data): the project acme-api is in /srv/acme-api."])
        self.assertEqual(call["cwd"], str(self.dir.resolve()))

    def test_hostile_question_is_one_argv_element_after_the_separator(self):
        for question in ("--auto --agent build", "-m x", 'say "hi" $(touch /tmp/wi-pwned) `id`; rm -rf ~\nsecond line\'s'):
            agent.run(question, self.env)
            argv = self.invoked()["argv"]
            self.assertEqual(argv[-2:], ["--", question])
            self.assertEqual(argv.count(question), 1)
            self.assertEqual(argv[:-2], ["run", "--standalone", "--archived", "--agent", "ask", "-m", "ollama-local/base:9b-32k",
                                         "--format", "json"])
        self.assertFalse(os.path.exists("/tmp/wi-pwned"))

    def test_question_limits(self):
        for bad in ("", "  \n ", "x" * 2001, None):
            with self.assertRaises(WiError) as c:
                agent.run(bad, self.env)
            self.assertEqual(c.exception.code, "invalid_argument")

    def test_timeout_kills_the_process(self):
        self.write({"agent_timeout": 1})
        started = time.monotonic()
        with self.assertRaises(WiError) as c:
            agent.run("slow", dict(self.env, FAKE_SLEEP="30"))
        self.assertEqual((c.exception.code, c.exception.exit), ("agent_timeout", 4))
        self.assertLess(time.monotonic() - started, 10)
        pid = int((self.dir / "argv.json.pid").read_text())
        with self.assertRaises(ProcessLookupError):
            for _ in range(50):
                os.kill(pid, 0)
                time.sleep(0.1)
            os.kill(pid, 0)

    def test_error_event_and_empty_answer_fail(self):
        with self.assertRaises(WiError) as c:
            agent.run("q", dict(self.env, FAKE_FIXTURE=str(FIXTURES / "error.jsonl")))
        self.assertEqual(c.exception.code, "agent_failed")
        self.assertIn("Model unavailable", c.exception.message)
        over = self.dir / "over.jsonl"
        over.write_text(json.dumps({"type": "error", "error": {"message": "the prompt is longer than the context length currently available to the model"}}) + "\n")
        with self.assertRaises(WiError) as c:
            agent.run("q", dict(self.env, FAKE_FIXTURE=str(over)))
        self.assertIn("ran out of room", c.exception.message)
        self.assertNotIn("context length", c.exception.message)
        empty = self.dir / "empty.jsonl"
        empty.write_text("not json\n[1]\n")
        with self.assertRaises(WiError) as c:
            agent.run("q", dict(self.env, FAKE_FIXTURE=str(empty)))
        self.assertEqual(c.exception.code, "agent_failed")

    def test_answer_text_is_cleaned_and_capped(self):
        big = self.dir / "big.jsonl"
        big.write_text(json.dumps({"type": "text", "part": {"id": "p", "messageID": "m", "text": "a\x1b]0;t\x07b" * 5000}}) + "\n")
        result = agent.run("q", dict(self.env, FAKE_FIXTURE=str(big)))
        self.assertEqual(len(result["answer"]), 4000)
        self.assertNotIn("\x1b", result["answer"])

    def test_missing_opencode_and_missing_model(self):
        with self.assertRaises(WiError) as c:
            agent.run("q", dict(self.env, PATH="/nonexistent"))
        self.assertEqual((c.exception.code, c.exception.exit), ("agent_unavailable", UNAVAILABLE))
        self.ollama.models = []
        with self.assertRaises(WiError) as c:
            agent.run("q", self.env)
        self.assertIn("ollama pull", c.exception.hint)


class Stopping(Case):
    """The agent's child is recorded in its ask and can be stopped through it."""

    def start(self, ident, **env):
        caught = []

        def work():
            try:
                caught.append(agent.run("slow", dict(self.env, FAKE_SLEEP="30", **env), ask=ident))
            except WiError as e:
                caught.append(e)
        thread = threading.Thread(target=work)
        thread.start()
        self.addCleanup(thread.join, 10)
        for _ in range(200):
            if (self.dir / "argv.json.pid").exists() and (self.dir / "argv.json.pid").read_text():
                return thread, caught, int((self.dir / "argv.json.pid").read_text())
            time.sleep(0.05)
        self.fail("the fake opencode did not start")

    def test_the_child_leads_its_group_is_recorded_and_stops(self):
        ident = asks.begin("slow", "cli", self.env)
        thread, caught, pid = self.start(ident)
        self.assertEqual((self.invoked()["ask"], self.invoked()["leader"]), (ident, True))
        raw = json.loads((self.dir / "run" / "wi" / "asks.json").read_text())[0]
        self.assertEqual((raw["pid"], raw["pid_start"]), (pid, asks.proc_stat(pid)[1]))
        started = time.monotonic()
        done = asks.stop([ident], self.env)
        thread.join(10)
        self.assertEqual(([d["title"] for d in done], caught[0].code, caught[0].exit), (["Stopped"], "stopped", 4))
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(asks.proc_stat(pid))
        asks.finish(ident, {"kind": "agent", "answer": "late", "steps": []}, self.env)      # what the caller does next
        a = asks.entries(self.env)[0]
        self.assertEqual((a["state"], a["title"]), ("failed", "Stopped"))

    def test_an_ask_stopped_before_the_agent_started_ends_the_child_at_once(self):
        ident = asks.begin("slow", "cli", self.env)
        asks.stop([ident], self.env)
        with self.assertRaises(WiError) as c:
            agent.run("slow", dict(self.env, FAKE_SLEEP="30"), ask=ident)
        self.assertEqual(c.exception.code, "stopped")

    def test_an_inherited_or_malformed_ask_id_never_reaches_the_child(self):
        for ask_id in ("", "../x", None):
            agent.run("how many", dict(self.env, WI_ASK_ID="0123abcd"), ask=ask_id)
            self.assertIsNone(self.invoked()["ask"], ask_id)
        self.assertEqual(asks.entries(self.env), [])

    def test_the_command_passes_its_ask(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out):
            self.assertEqual(main(["agent", "how", "many"]), 0)
        self.assertEqual(self.invoked()["ask"], asks.entries(self.env)[0]["id"])
        self.assertNotIn("pid", json.loads((self.dir / "run" / "wi" / "asks.json").read_text())[0])


class Cli(Case):
    def invoke(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if stdin is not None:
                with mock.patch("sys.stdin", io.StringIO(stdin)):
                    code = main(list(argv))
            else:
                code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_text_output_is_the_answer_only(self):
        code, out, err = self.invoke("agent", "how much swap")
        self.assertEqual((code, out), (0, "512 MiB of swap is in use out of 4096 MiB.\n"))
        self.assertEqual(err, "")

    def test_json_envelope_and_stdin_question(self):
        code, out, _ = self.invoke("agent", "--json", stdin="how much swap\n")
        value = json.loads(out)
        self.assertEqual((code, value["operation"], value["error"]), (0, "agent", None))
        self.assertEqual(value["result"]["answer"], "512 MiB of swap is in use out of 4096 MiB.")
        self.assertEqual(len(value["result"]["steps"]), 4)
        self.assertEqual(self.invoked()["argv"][-1], "how much swap")

    def test_failures_use_the_error_envelope(self):
        self.env["PATH"] = "/nonexistent"
        code, out, _ = self.invoke("agent", "--json", "q")
        self.assertEqual((code, json.loads(out)["error"]["code"]), (UNAVAILABLE, "agent_unavailable"))
        code, _, _ = self.invoke("agent", stdin="")
        self.assertEqual(code, 2)

    def test_progress_goes_to_a_terminal_stderr_only(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True
        out, err = io.StringIO(), Tty()
        with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            main(["agent", "how much swap"])
        self.assertIn("$ (not permitted) free -h && swapon --show", err.getvalue())
        self.assertIn("$ free -m", err.getvalue())
        self.assertEqual(out.getvalue(), "512 MiB of swap is in use out of 4096 MiB.\n")


class Pause(Case):
    def pause(self):
        marker = self.dir / "paused"
        self.write({"pause_file": "~/paused"})
        return marker

    def test_paused_is_the_marker_file(self):
        marker = self.pause()
        cfg = config.load(self.env)
        self.assertEqual(cfg["pause_file"], str(marker))
        self.assertFalse(config.paused(cfg))
        marker.write_text("")
        self.assertTrue(config.paused(config.load(self.env)))
        self.write({})
        self.assertFalse(config.paused(config.load(self.env)))

    def test_agent_and_image_refuse_while_paused(self):
        self.pause().write_text("")
        with self.assertRaises(WiError) as c:
            agent.run("q", self.env)
        self.assertEqual((c.exception.code, c.exception.exit), ("paused", UNAVAILABLE))
        self.assertEqual(c.exception.message, "Intelligence is paused. Turn it back on to use this.")
        for call in (lambda: image.generate("a fox", env=self.env), lambda: image.open_ui(self.env)):
            with self.assertRaises(WiError) as c:
                call()
            self.assertEqual(c.exception.code, "paused")

    def test_image_status_and_stop_still_work_while_paused(self):
        self.pause().write_text("")
        with mock.patch.object(image, "request", side_effect=OSError("down")):
            self.assertEqual(image.status(self.env)["state"], "unconfigured")
        self.assertIn("No stop command", image.stop(self.env))

    def test_interpret_skips_the_model_and_warns_once(self):
        self.pause().write_text("")
        cfg = config.load(self.env)
        cfg["ollama_auto"] = True
        asked = []
        ctx = registry.Ctx(env={"PATH": ""})
        decision = assistant.interpret("what containers are up", registry.load(), cfg, ctx, ask=lambda *a: asked.append(a) or {})
        self.assertEqual((asked, decision.kind, decision.method), ([], "query", "rules"))
        self.assertEqual(ctx.warnings, ["Intelligence is paused, so the local model was not used."])
        ctx = registry.Ctx(env={"PATH": ""})
        assistant.interpret("what containers are up", registry.load(), cfg, ctx, think=True)
        self.assertEqual(len(ctx.warnings), 1)

    def test_ask_answer_skips_the_summary(self):
        marker = self.pause()
        runner = lambda argv, timeout=10: registry.Completed(0, "aaaaaaaaaaaa\tweb\texample/web:1\trunning\tUp 3 hours\n", "")
        env = dict(self.env, WI_ENABLE="*", WI_OLLAMA_AUTO="1")
        for paused in (False, True):
            if paused:
                marker.write_text("")
            ctx = registry.Ctx(runner=runner, env={"PATH": ""})
            reply = ask.answer("what containers are up", ctx, env, ask=lambda *a, **k: {"answer": "A summary."}
                               if "answer" in a[2]["properties"] else {"operation": "docker.containers", "args": {}})
            self.assertEqual(reply["kind"], "result")
            self.assertEqual(reply["summary"], "" if paused else "A summary.")
            self.assertEqual(reply["method"], "rules" if paused else "model")

    def test_status_reports_pause(self):
        from wi.commands import status
        self.assertFalse(status.collect(self.env)["paused"])
        self.pause().write_text("")
        self.assertTrue(status.collect(self.env)["paused"])
        self.assertIn("paused", status.text(status.collect(self.env), status.render.Style(False)))


class Release(Case):
    def setUp(self):
        super().setUp()
        self.env["WI_COMFYUI_URL"] = "http://127.0.0.1:9"      # a closed port: never the developer's live image server

    def run_release(self, **cfg):
        self.write(cfg)
        with mock.patch.object(image, "request", side_effect=OSError("down")) as r:
            return release.release(self.env), r

    def test_unloads_every_loaded_model(self):
        self.ollama.loaded = ["base:9b-32k", "gpt:20b"]
        done, _ = self.run_release()
        self.assertEqual([d["message"] for d in done], ["Unloaded base:9b-32k", "Unloaded gpt:20b"])
        self.assertEqual([c[2] for c in self.ollama.calls if c[1] == "generate"],
                         [{"model": "base:9b-32k", "keep_alive": 0}, {"model": "gpt:20b", "keep_alive": 0}])

    def test_nothing_loaded_and_services_absent(self):
        done, _ = self.run_release()
        self.assertEqual(done, [])
        with mock.patch.object(image, "call", side_effect=OSError("down")):
            self.assertEqual(release.release(dict(self.env, WI_OLLAMA_PORT="")), [])

    def test_comfyui_is_stopped_when_answering(self):
        stopped = []
        self.ollama.loaded = ["m:1"]
        self.write({"comfyui_stop": ["docker", "stop", "comfyui"]})
        with mock.patch.object(image, "request", return_value=(200, b"{}")), mock.patch.object(image, "spawn", stopped.append):
            done = release.release(self.env)
        self.assertEqual(stopped, [["docker", "stop", "comfyui"]])
        self.assertEqual([d["message"] for d in done], ["Stopped ComfyUI", "Unloaded m:1"])

    def test_stop_command_runs_quietly_when_comfyui_is_not_answering(self):
        stopped = []
        self.write({"comfyui_stop": ["docker", "stop", "comfyui"]})
        with mock.patch.object(image, "request", side_effect=OSError("down")), mock.patch.object(image, "spawn", stopped.append):
            self.assertEqual(release.release(self.env), [])
        self.assertEqual(len(stopped), 1)

    def test_failing_stop_is_reported_not_raised(self):
        self.write({"comfyui_stop": ["false"]})
        with mock.patch.object(image, "request", return_value=(200, b"{}")), mock.patch.object(image, "spawn", side_effect=OSError("x")):
            done = release.release(self.env)
        self.assertIn("Could not stop ComfyUI", done[0]["message"])

    def test_command_output(self):
        self.ollama.loaded = ["m:1"]
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(image, "request", side_effect=OSError), \
                contextlib.redirect_stdout(out):
            self.assertEqual(main(["release"]), 0)
            self.assertEqual(out.getvalue(), "Unloaded m:1\n")
            out.seek(0), out.truncate()
            self.ollama.loaded = []
            main(["release", "--json"])
        self.assertEqual(json.loads(out.getvalue())["result"], {"released": []})

    def test_running_asks_are_stopped_first(self):
        import subprocess
        proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
        ident, idle = asks.begin("long work", "launcher", self.env), asks.begin("no process", "launcher", self.env)
        asks.attach(ident, proc.pid, self.env)
        self.ollama.loaded = ["m:1"]
        done, _ = self.run_release()
        self.assertEqual([d["message"] for d in done], ["Stopped 2 asks", "Unloaded m:1"])
        self.assertEqual(done[0]["what"], "asks")
        self.assertEqual(proc.wait(5), -15)
        self.assertEqual({a["id"]: a["title"] for a in asks.entries(self.env)}, {ident: "Stopped", idle: "Did not finish"})
        self.assertEqual([d["what"] for d in self.run_release()[0]], ["ollama"])       # nothing left to stop


class Open(Case):
    def test_open_starts_the_server_then_xdg_open_with_the_url(self):
        launched = []
        with mock.patch.object(image, "request", return_value=(200, b"{}")), mock.patch.object(image, "launch", launched.append):
            message = image.open_ui(self.env)
        self.assertEqual(launched, [["xdg-open", "http://127.0.0.1:8188"]])
        self.assertIn("http://127.0.0.1:8188", message)

    def test_no_browser_only_starts_and_prints_the_address(self):
        with mock.patch.object(image, "request", return_value=(200, b"{}")), mock.patch.object(image, "launch") as launch:
            message = image.open_ui(self.env, browser=False)
        launch.assert_not_called()
        self.assertIn("http://127.0.0.1:8188", message)

    def test_server_is_started_first_and_a_remote_url_is_refused(self):
        self.write({"comfyui_start": ["start-it"]})
        order, up = [], []
        def request(method, url, body=None, timeout=10):
            if up:
                return 200, b"{}"
            raise OSError("down")
        with mock.patch.object(image, "request", request), mock.patch.object(image, "spawn", lambda a: (order.append("start"), up.append(1))), \
                mock.patch.object(image, "launch", lambda a: order.append("open")), mock.patch.object(image, "sleep"):
            image.open_ui(self.env)
        self.assertEqual(order, ["start", "open"])
        with self.assertRaises(WiError) as c:
            image.open_ui(dict(self.env, WI_COMFYUI_URL="http://gpu.example.net:8188"))
        self.assertEqual(c.exception.code, "remote_refused")

    def test_cli_open(self):
        launched = []
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(image, "request", return_value=(200, b"{}")), \
                mock.patch.object(image, "launch", launched.append), contextlib.redirect_stdout(out):
            self.assertEqual(main(["image", "open"]), 0)
            self.assertEqual(main(["image", "open", "--no-browser", "--json"]), 0)
        self.assertEqual(len(launched), 1)
        self.assertEqual(json.loads(out.getvalue().split("\n", 1)[1])["operation"], "image.open")


if __name__ == "__main__":
    unittest.main()


class Warm(unittest.TestCase):
    def run_warm(self, cfg, models=("base:1",)):
        from wi.commands import warm
        sent = []
        with mock.patch("wi.config.load", lambda env=None: cfg), \
                mock.patch("wi.ollama.models", lambda port: list(models)):
            message = warm.warm(call=lambda method, url, body=None, timeout=10: sent.append((url, body)) or (200, {}))
        return message, sent

    CFG = {"ollama_port": 11999, "ollama_model": "base:1", "agent_base_model": "", "agent_context": 32768, "pause_file": ""}

    def test_loads_the_shared_copy_when_it_exists(self):
        message, sent = self.run_warm(self.CFG, models=("base:1", "base:1-32k"))
        self.assertEqual(sent, [("http://127.0.0.1:11999/api/generate", {"model": "base:1-32k", "keep_alive": "5m"})])
        self.assertEqual(message, "Loaded base:1-32k.")
        self.assertEqual(self.run_warm(self.CFG)[1][0][1]["model"], "base:1")

    def test_paused_or_unconfigured_loads_nothing(self):
        with mock.patch("wi.config.paused", lambda cfg: True):
            self.assertEqual(self.run_warm(self.CFG)[1], [])
        self.assertEqual(self.run_warm(dict(self.CFG, ollama_model=""))[1], [])

    def test_a_pause_that_arrives_while_loading_unloads_again(self):
        """The toggle's release runs before the model is listed, so warm has to clean up after itself."""
        answers = iter([False, True])                 # not paused when it starts, paused when the load returns
        with mock.patch("wi.config.paused", lambda cfg: next(answers)), \
                mock.patch("wi.image.unload_ollama", lambda cfg: ["base:1"]) as _:
            message, sent = self.run_warm(self.CFG)
        self.assertEqual(len(sent), 1)
        self.assertIn("unloaded again", message)
