"""Per-conversation reasoning settings in WI's private OpenCode engine."""
from unittest import mock

from tests.test_wi_engine import Case
from wi import agent, config, engine


QWEN = "qwen4:35b-a3b-q4_K_M"
GEMMA = "gemma4:12b"


class Effort(Case):
    def setUp(self):
        super().setUp()
        self.installed.extend([QWEN, GEMMA])
        self.configure(ollama_model=QWEN, engine_models=[QWEN, GEMMA, "base:9b"], pause_file=str(self.dir / "paused"))

    def with_variants(self):
        # The ordinary fake's /api/model predates variants. OpenCode 2.5
        # advertises the configured variant IDs with their request bodies.
        client = self.client()
        providers = engine.opencode_config(client.cfg, self.env)["providers"]
        call = client.call

        def advertised(method, path, *args, **kwargs):
            reply = call(method, path, *args, **kwargs)
            if (method, path) == ("GET", "/api/model"):
                for item in reply["data"]:
                    spec = providers[item["providerID"]]["models"][item["id"]]
                    item["variants"] = spec.get("variants", [])
            return reply

        self.enterContext(mock.patch.object(client, "call", advertised))
        return client

    def test_model_specific_options_and_unchanged_default(self):
        for name in ("qwen3.5:9b", "qwen3.5-abliterated:9b", GEMMA):
            self.assertEqual(agent.reasoning_choices(name), ("none", "medium"))
        self.assertEqual(agent.reasoning_choices("library/gpt-oss:20b"), ("low", "medium", "high"))
        choices = ("none", "low", "high", "xhigh")
        self.assertEqual(agent.reasoning_choices("Qwen4-32k:local"), choices)
        for name in ("qwen40", "qwen4/other:9b", "qwen3-coder", "qwen3:4b-instruct", "qwen3:4b-thinking-32k", "gemma3:12b", "unknown"):
            self.assertEqual(agent.reasoning_choices(name), ())
        cfg = config.load(self.env)
        models = engine.opencode_config(cfg, self.env)["providers"][engine.PROVIDER]["models"]
        spec = models[QWEN + "-32k"]
        self.assertEqual(spec["body"]["reasoning_effort"], "low")
        self.assertEqual(spec["variants"], [{"id": e, "body": {"reasoning_effort": e}} for e in choices])
        self.assertNotIn("variants", models["base:9b-32k"])
        self.assertEqual([m["efforts"] for m in self.with_variants().models()], [list(choices), ["none", "medium"], []])

    def test_first_turn_and_later_selection_are_per_chat_and_reset_on_model_change(self):
        client = self.with_variants()
        made = client.create("first", effort="high")
        ident = made["id"]
        self.assertEqual(made["effort"], "high")
        self.assertEqual(client.sessions()[0]["effort"], "high")
        self.assertNotIn("effort", client.create("second"))
        self.assertEqual(client.set_effort(ident, "none"), {"effort": "none"})
        self.assertEqual(client.get(ident)["effort"], "none")
        self.assertEqual(client.set_effort(ident, ""), {"effort": ""})
        self.assertNotIn("effort", client.get(ident))
        self.assertNotIn("variant", self.requests(f"/{ident}/model")[-1]["body"]["model"])
        client.set_effort(ident, "xhigh")
        client.switch_model(ident, GEMMA)
        self.assertNotIn("effort", client.get(ident))
        self.fails("invalid_argument", client.set_effort, ident, "high")
        client.set_effort(ident, "medium")
        self.assertEqual(client.get(ident)["effort"], "medium")
        self.assertFalse(self.requests("/prompt"))

    def test_readback_checks_creation_change_and_reset(self):
        client = self.with_variants()
        self.knobs(created={"variant": "default"})
        self.fails("engine_not_local", client.create, "first", effort="high")
        self.assertFalse(client.sessions())
        self.knobs(switched={"variant": "low"})
        ident = client.create("second")["id"]
        for effort in ("high", ""):
            self.fails("engine_failed", client.set_effort, ident, effort)
        self.assertFalse(self.requests("/prompt"))

    def test_old_engine_keeps_running_without_advertising_unavailable_settings(self):
        client = self.client()
        self.assertTrue(engine.status(self.env)["restart"])
        self.assertFalse(client.models()[0]["efforts"])
        ident = client.create("works at the default")["id"]
        self.fails("engine_stale", client.set_effort, ident, "low")
        self.fails("engine_stale", client.create, "new", effort="low")
        self.assertEqual(len(self.started()), 1)
        self.knobs(active=[ident])
        self.fails("engine_busy", engine.apply_model_changes, self.env)
        self.knobs()
        self.assertTrue(engine.apply_model_changes(self.env))

    def test_catalog_rejects_a_mislabeled_effort(self):
        client = self.client()
        wrong = {"id": "high", "body": {"reasoning_effort": "low"}}
        row = {"id": QWEN + "-32k", "providerID": engine.PROVIDER, "variants": [wrong]}
        with mock.patch.object(client, "call", return_value={"data": [row]}):
            self.assertFalse(client.models()[0]["efforts"])
            self.fails("engine_stale", client.create, "first", effort="high")

    def test_busy_paused_unsupported_and_errand_changes_are_refused(self):
        client = self.with_variants()
        ident = client.create("first")["id"]
        for effort in ("medium", "default", False, None):
            self.fails("invalid_argument", client.set_effort, ident, effort)
        self.fails("invalid_argument", client.create, "unknown", model="base:9b", effort="low")
        self.fails("invalid_argument", client.create, "task", agent="errand", kind="errand", effort="low")
        task = client.create("task", agent="errand", kind="errand")
        self.fails("invalid_argument", client.set_effort, task["id"], "low")
        self.knobs(active=[ident])
        self.fails("invalid_argument", client.set_effort, ident, "low")
        (self.dir / "paused").touch()
        self.fails("paused", client.set_effort, ident, "low")
        self.assertFalse(self.requests(f"/{ident}/model"))

    def test_private_host_with_same_tag_never_inherits_local_effort(self):
        server = {"label": "Home", "port": 19864, "models": {QWEN: "Qwen"}, "tool_models": [QWEN]}
        self.configure(ollama_model=QWEN, engine_hosts={"home": server})
        self.enterContext(mock.patch.object(engine.hosts, "_installed", return_value={QWEN}))
        client = self.with_variants()
        host = client.models()[-1]
        self.assertFalse(host["efforts"])
        spec = engine.opencode_config(client.cfg, self.env)["providers"]["wi-home"]["models"][QWEN + ":local"]
        self.assertNotIn("variants", spec)
        self.assertNotIn("reasoning_effort", spec["body"])
        grant = engine.host_binding(host)
        self.fails("invalid_argument", client.create, "host", model=host["name"], confirmed_host=grant, effort="low")
        ident = client.create("local", effort="high")["id"]
        self.fails("host_confirmation", client.switch_model, ident, host["name"])
        client.switch_model(ident, host["name"], confirmed_host=grant)
        self.assertNotIn("effort", client.get(ident))
        self.fails("invalid_argument", client.set_effort, ident, "high")
        self.fails("invalid_argument", client.set_effort, ident, "")
        self.assertFalse(self.requests("/prompt"))
