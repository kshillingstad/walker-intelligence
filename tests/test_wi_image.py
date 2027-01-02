"""wi image against a fake ComfyUI and a fake image program: no network, no docker, no GPU."""
import io
import json
import os
from pathlib import Path
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from wi import config, image
from wi.commands import image as command, release
from wi.result import UNAVAILABLE, USAGE, WiError

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
HOSTILE = 'a "fox" {x}\n}, "class_type": "X"'


class Fake:
    """Routes request(method, url, body, timeout) to canned ComfyUI and Ollama answers."""

    def __init__(self, up=True, history=None, loaded=(), accept=None):
        self.up, self.calls, self.loaded, self.accept = up, [], list(loaded), accept
        self.history = history if history is not None else {"outputs": {"9": {"images": [
            {"filename": "wi_00001_.png", "subfolder": "", "type": "output"}]}}, "status": {"status_str": "success"}}
        self.polls = 0

    def __call__(self, method, url, body=None, timeout=10):
        self.calls.append((method, url, body))
        reply = lambda value, code=200: (code, json.dumps(value).encode())
        if ":11435" in url:
            if url.endswith("/api/ps"):
                return reply({"models": [{"name": n} for n in self.loaded]})
            if "fail" in str(body):
                raise OSError("gone")
            return reply({})
        if not self.up:
            raise OSError("refused")
        if url.endswith("/system_stats"):
            return reply({})
        if url.endswith("/prompt"):
            return self.accept or reply({"prompt_id": "abc-123"})
        if "/history/" in url:
            self.polls += 1
            return reply({"abc-123": self.history} if self.polls > 1 else {})
        if url.endswith("/queue"):
            return reply({"queue_running": [1], "queue_pending": []})
        if "/view?" in url:
            return 200, PNG
        if url.endswith("/free"):
            return reply({})
        return reply({}, 404)

    def graph(self):
        return next(b for m, u, b in self.calls if u.endswith("/prompt"))["prompt"]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "pics"
        self.cfg = Path(self.tmp.name) / "config.json"
        self.env = {"WI_CONFIG": str(self.cfg), "WI_IMAGE_DIR": str(self.dir), "WI_OLLAMA_PORT": "11435",
                    "XDG_CONFIG_HOME": str(self.cfg.parent / "config")}
        self.write({})
        self.now = 0.0
        self.sleeps = []
        for target, value in (("request", None), ("sleep", self.nap), ("clock", lambda: self.now), ("spawn", None)):
            p = mock.patch.object(image, target, *( [value] if value else []))
            p.start()
            self.addCleanup(p.stop)

    def nap(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def write(self, data):
        self.cfg.write_text(json.dumps(data))

    def fake(self, **kw):
        fake = Fake(**kw)
        image.request = fake
        return fake


class Status(Case):
    def test_states(self):
        self.fake()
        self.assertEqual(image.status(self.env)["state"], "ready")
        self.fake(up=False)
        self.assertEqual(image.status(self.env)["state"], "unconfigured")
        self.write({"comfyui_start": ["docker", "compose", "up", "-d"]})
        self.assertEqual(image.status(self.env)["state"], "stopped")

    def test_remote_refused_unless_allowed(self):
        self.fake()
        self.env["WI_COMFYUI_URL"] = "http://gpu.example.net:8188"
        with self.assertRaises(WiError) as c:
            image.status(self.env)
        self.assertEqual(c.exception.code, "remote_refused")
        self.write({"comfyui_allow_remote": True})
        self.assertEqual(image.status(self.env)["url"], "http://gpu.example.net:8188")
        self.env["WI_COMFYUI_URL"] = "file:///etc/passwd"
        with self.assertRaises(WiError):
            image.status(self.env)

    def test_ipv6_loopback_is_local(self):
        self.fake()
        self.env["WI_COMFYUI_URL"] = "http://[::1]:8188"
        self.assertEqual(image.status(self.env)["state"], "ready")


class Server(Case):
    def test_unconfigured_is_typed(self):
        self.fake(up=False)
        with self.assertRaises(WiError) as c:
            image.ensure_server(self.env)
        self.assertEqual((c.exception.code, c.exception.exit), ("image_unavailable", UNAVAILABLE))
        self.assertIn("comfyui_start", c.exception.hint)

    def test_start_runs_argv_once_then_waits(self):
        fake = self.fake(up=False)
        argv = ["docker", "compose", "up", "-d"]
        self.write({"comfyui_start": argv})
        def start(a):
            self.started = getattr(self, "started", []) + [a]
            self.now_up = self.now + 6
        image.spawn = start
        orig = fake.__call__
        def up_later(method, url, body=None, timeout=10):
            fake.up = hasattr(self, "now_up") and self.now >= self.now_up
            return orig(method, url, body, timeout)
        image.request = up_later
        messages = []
        image.ensure_server(self.env, progress=messages.append)
        self.assertEqual(self.started, [argv])
        self.assertTrue(self.sleeps)
        self.assertEqual(messages, ["Starting ComfyUI…"])

    def test_start_times_out(self):
        self.fake(up=False)
        self.write({"comfyui_start": ["true"]})
        image.spawn = lambda argv: None
        with self.assertRaises(WiError) as c:
            image.ensure_server(self.env, wait=10)
        self.assertEqual(c.exception.code, "image_unavailable")

    def test_stop_and_free(self):
        fake = self.fake()
        self.assertIn("No stop command", image.stop(self.env))
        self.write({"comfyui_stop": ["docker", "compose", "stop"]})
        ran = []
        image.spawn = ran.append
        image.stop(self.env)
        self.assertEqual(ran, [["docker", "compose", "stop"]])
        image.free(self.env)
        self.assertEqual(fake.calls[-1][2], {"unload_models": True, "free_memory": True})


class Generate(Case):
    def test_fast_graph_and_files(self):
        fake = self.fake(loaded=["qwen:8b", "other:1b"])
        template = json.loads((Path(image.__file__).parent / "workflows" / "fast.json").read_text())
        steps = []
        out = image.generate(HOSTILE, "fast", "wide", seed=42, env=self.env, progress=steps.append)
        graph = fake.graph()
        self.assertEqual(graph["6"]["inputs"]["text"], HOSTILE)
        self.assertEqual({k: v["class_type"] for k, v in graph.items()}, {k: v["class_type"] for k, v in template.items()})
        self.assertEqual(len(graph), len(template))
        self.assertEqual(graph["31"]["inputs"]["seed"], 42)
        self.assertEqual((graph["27"]["inputs"]["width"], graph["27"]["inputs"]["height"]), (1344, 768))
        self.assertEqual(graph["30"]["inputs"]["ckpt_name"], "flux1-schnell-fp8.safetensors")
        self.assertEqual(graph["31"]["inputs"]["steps"], 4)
        self.assertEqual(self.unloads(fake), [])
        self.assertEqual(steps[0], "Queued")
        self.assertIn("Generating…", steps)
        self.assertEqual(steps[-1], "Saving")
        self.assertEqual((out["width"], out["height"], out["seed"], out["preset"]), (1344, 768, 42, "fast"))
        self.assertTrue(out["path"].startswith(str(self.dir)) and out["path"].endswith("-42.png"))
        self.assertEqual(Path(out["path"]).read_bytes(), PNG)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        side = json.loads(Path(out["path"]).with_suffix(".json").read_text())
        self.assertEqual((side["prompt"], side["seed"], side["size"]), (HOSTILE, 42, "wide"))
        self.assertEqual(side["models"], {"fast": "flux1-schnell-fp8.safetensors"})
        self.assertFalse(list(self.dir.glob("*.part")))

    def test_quality_graph_uses_config_models(self):
        fake = self.fake()
        self.write({"image_models": {"t5": "t5xxl_fp8_e4m3fn_scaled.safetensors"}})
        image.generate("x", "quality", env=self.env)
        g = fake.graph()
        self.assertEqual(g["40"]["inputs"]["unet_name"], "flux1-dev.safetensors")
        self.assertEqual(g["41"]["inputs"]["clip_name2"], "t5xxl_fp8_e4m3fn_scaled.safetensors")
        self.assertEqual(g["42"]["inputs"]["vae_name"], "ae.safetensors")
        self.assertEqual(g["31"]["inputs"]["steps"], 20)

    def test_bad_model_name_and_inputs(self):
        self.fake()
        self.write({"image_models": {"fast": "../../x.safetensors"}})
        with self.assertRaises(WiError):
            image.generate("x", env=self.env)
        self.write({})
        for args in (("",), ("  ",), ("x" * 6001,), ("x", "huge"), ("x", "fast", "round")):
            with self.assertRaises(WiError) as c:
                image.generate(*args, env=self.env)
            self.assertEqual(c.exception.exit, 2)

    def unloads(self, fake):
        return [b for m, u, b in fake.calls if u.endswith("/api/generate")]

    def test_quality_unloads(self):
        fake = self.fake(loaded=["qwen:8b", "other:1b"])
        image.generate("x", "quality", env=self.env)
        self.assertEqual(self.unloads(fake), [{"model": "qwen:8b", "keep_alive": 0}, {"model": "other:1b", "keep_alive": 0}])

    def test_keep_llm_false_unloads_fast(self):
        fake = self.fake(loaded=["qwen:8b"])
        self.write({"image_keep_llm": False})
        image.generate("x", "fast", env=self.env)
        self.assertEqual(self.unloads(fake), [{"model": "qwen:8b", "keep_alive": 0}])

    def oom(self, fake, **kw):
        fake.history = {"status": {"status_str": "error", "messages": [["execution_error", {
            "node_type": "KSampler", "exception_message": "torch.OutOfMemoryError: Allocation on device"}]]}, "outputs": {}}

    def test_oom_retries_once_after_freeing(self):
        fake = self.fake(loaded=["qwen:8b"])
        good, bad = fake.history, None
        self.oom(fake)
        bad = fake.history
        orig = fake.__call__
        def flip(method, url, body=None, timeout=10):
            if url.endswith("/free"):
                fake.history = good
            return orig(method, url, body, timeout)
        image.request = flip
        out = image.generate("x", env=self.env)
        self.assertTrue(out["retried"])
        self.assertEqual(self.unloads(fake), [{"model": "qwen:8b", "keep_alive": 0}])
        self.assertEqual([b for m, u, b in fake.calls if u.endswith("/free")], [{"unload_models": True, "free_memory": True}])
        self.assertEqual(len([1 for m, u, b in fake.calls if u.endswith("/prompt")]), 2)

    def test_second_oom_fails_plainly(self):
        fake = self.fake()
        self.oom(fake)
        with self.assertRaises(WiError) as c:
            image.generate("x", env=self.env)
        self.assertEqual(c.exception.code, "image_failed")
        self.assertIn("ran out of memory", c.exception.message)
        self.assertEqual(len([1 for m, u, b in fake.calls if u.endswith("/prompt")]), 2)

    def test_other_failure_does_not_retry(self):
        fake = self.fake(history={"status": {"status_str": "error", "messages": [["execution_error", {
            "node_type": "KSampler", "exception_message": "bad value"}]]}, "outputs": {}})
        with self.assertRaises(WiError):
            image.generate("x", env=self.env)
        self.assertEqual(len([1 for m, u, b in fake.calls if u.endswith("/prompt")]), 1)
        self.assertFalse([1 for m, u, b in fake.calls if u.endswith("/free")])

    def test_ollama_failures_ignored(self):
        self.fake(loaded=["fail:1b", "ok:1b"])
        self.assertTrue(image.generate("x", "quality", env=self.env)["path"])

    def test_node_error_is_clean(self):
        self.fake(accept=(400, json.dumps({"error": {"message": "Prompt outputs failed validation"}, "node_errors": {
            "30": {"errors": [{"message": "Value not in list", "details": "ckpt_name: \x1b[31mmissing\x1b[0m"}]}}}).encode()))
        with self.assertRaises(WiError) as c:
            image.generate("x", env=self.env)
        self.assertIn("Value not in list", c.exception.message)
        self.assertNotIn("\x1b", c.exception.message)

    def test_execution_error_in_history(self):
        self.fake(history={"status": {"status_str": "error", "messages": [["execution_error", {
            "node_type": "KSampler", "exception_message": "Sampler exploded"}]]}, "outputs": {}})
        with self.assertRaises(WiError) as c:
            image.generate("x", env=self.env)
        self.assertIn("Sampler exploded", c.exception.message)

    def test_timeout(self):
        self.fake(history={"outputs": {}})
        self.write({"image_timeout": 10})
        with self.assertRaises(WiError) as c:
            image.generate("x", env=self.env)
        self.assertEqual(c.exception.code, "image_timeout")

    def test_malicious_filenames_rejected(self):
        for name, sub in (("../../etc/passwd", ""), ("a/b.png", ""), ("ok.png", "../x"), ("ok.png", "a/b"), ("..", "")):
            fake = self.fake(history={"outputs": {"9": {"images": [{"filename": name, "subfolder": sub, "type": "output"}]}}})
            with self.assertRaises(WiError, msg=(name, sub)):
                image.generate("x", env=self.env)
            self.assertFalse([u for m, u, b in fake.calls if "/view" in u])
        self.assertFalse(self.dir.exists() and list(self.dir.iterdir()))

    def test_non_png_rejected(self):
        fake = self.fake()
        orig = fake.__call__
        image.request = lambda m, u, b=None, timeout=10: (200, b"<html>") if "/view?" in u else orig(m, u, b, timeout)
        with self.assertRaises(WiError):
            image.generate("x", env=self.env)

    def test_remote_refused_before_any_request(self):
        fake = self.fake()
        self.env["WI_COMFYUI_URL"] = "http://10.1.2.3:8188"
        with self.assertRaises(WiError):
            image.generate("secret prompt", env=self.env)
        self.assertEqual(fake.calls, [])


class Cli(Case):
    def run_cli(self, argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            if stdin is not None:
                with mock.patch("sys.stdin", io.StringIO(stdin)):
                    return command.run(argv), out.getvalue(), err.getvalue()
            return command.run(argv), out.getvalue(), err.getvalue()

    def test_text_output(self):
        self.fake()
        code, out, err = self.run_cli(["--quality", "--tall", "--seed", "7", "a fox"])
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertRegex(lines[0], r"^Image · quality · 768×1344 · [\d.]+ s$")
        self.assertTrue(lines[1].endswith("-7.png") and os.path.isfile(lines[1]))
        self.assertEqual(lines[2], "seed 7")
        self.assertEqual(err, "")

    def test_json_output(self):
        self.fake()
        code, out, _ = self.run_cli(["--json", "--seed", "5", "a fox"])
        doc = json.loads(out)
        self.assertEqual((code, doc["operation"], doc["error"]), (0, "image", None))
        self.assertEqual({"path", "prompt", "preset", "size", "width", "height", "seed", "seconds", "retried"}, set(doc["result"]))

    def test_prompt_from_stdin(self):
        fake = self.fake()
        stdin = io.StringIO("from a pipe\n")
        stdin.isatty = lambda: False
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err), \
                mock.patch("sys.stdin", stdin):
            self.assertEqual(command.run([]), 0)
        self.assertEqual(fake.graph()["6"]["inputs"]["text"], "from a pipe")

    def test_errors_and_exit_codes(self):
        self.fake(up=False)
        code, out, err = self.run_cli(["a fox"])
        self.assertEqual(code, UNAVAILABLE)
        self.assertIn("ComfyUI is not running", err)
        code, out, _ = self.run_cli(["--json", "a fox"])
        self.assertEqual(json.loads(out)["error"]["code"], "image_unavailable")
        self.assertEqual(self.run_cli(["  "])[0], 2)

    def test_status_command(self):
        self.fake()
        code, out, _ = self.run_cli(["status"])
        self.assertEqual(code, 0)
        self.assertIn("ComfyUI · ready", out)
        code, out, _ = self.run_cli(["status", "--json"])
        self.assertEqual(json.loads(out)["result"]["state"], "ready")

    def test_registered(self):
        from wi.cli import COMMANDS
        self.assertEqual(COMMANDS["image"][0], "wi.commands.image")


# Stands in for sd-cli. Each run appends its arguments to calls.jsonl and acts out the next step of plan.json.
PROGRAM = """#!{python} -I
import json, os, re, resource, signal, sys, time
here = os.path.dirname(os.path.abspath(__file__))
name = ""
given = [sys.argv[n + 1] for n, a in enumerate(sys.argv[:-1]) if a in ("-i", "-r")]
if "--lora-model-dir" in sys.argv:
    folder = sys.argv[sys.argv.index("--lora-model-dir") + 1]
    prompt = sys.argv[sys.argv.index("-p") + 1]
    name = re.match(r"<lora:([0-9]+):[0-9.]+>", prompt)[1]
    assert folder == "/proc/self/fd" and prompt.count("<lora:") == 1
    with open(os.path.join(folder, name), "rb") as adapter:
        assert os.fstat(adapter.fileno()).st_nlink == 0
        header = json.loads(adapter.read(int.from_bytes(adapter.read(8), "little")))
        assert len(header) == 3 and adapter.read() == bytes(32)
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "pid": os.getpid(), "group": os.getpgid(0), "cwd": os.getcwd(),
                        "core": resource.getrlimit(resource.RLIMIT_CORE)[0],
                        "ref": [[open(g, "rb").read().decode("latin-1"), oct(os.stat(g).st_mode & 0o777)] for g in given]}}) + "\\n")
plan = json.load(open(os.path.join(here, "plan.json")))
step = plan[min(sum(1 for _ in open(os.path.join(here, "calls.jsonl"))), len(plan)) - 1]
if step.get("deaf"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdout.write(step.get("out", "").replace("@FD@", name))
sys.stdout.flush()
sys.stderr.write(step.get("err", "").replace("@FD@", name))
sys.stderr.flush()
if step.get("partial"):
    open(sys.argv[-1], "wb").write(b"\\x89PN")
time.sleep(step.get("sleep", 0))
if step.get("signal"):
    os.kill(os.getpid(), step["signal"])
if not step.get("rc") and step.get("write", True):
    open(sys.argv[-1], "wb").write(step.get("data", "\\x89PNG\\r\\n\\x1a\\n" + "0" * 20).encode("latin-1"))
sys.exit(step.get("rc", 0))
"""
SD_OUT = ("[INFO ] model.cpp:810  - model files processing completed in 0.00s\n"
          "\r  |>      | 23/1438 - 70.80MB/s\x1b[K\r  |======| 1438/1438 - 13.55GB/s\x1b[K\n"
          "[INFO ] stable-diffusion.cpp:3223 - sampling using Euler method\n"
          "\r  |==>   | 1/4 - 1.19s/it\x1b[K\r  |===>  | 2/4 - 1.07it/s\x1b[K\r  |====> | 3/4 - 1.17it/s\x1b[K\r  |======| 4/4 - 1.2it/s\x1b[K\n"
          "[INFO ] stable-diffusion.cpp:3811 - decoding 1 latents\n[INFO ] main.cpp:534  - 1/1 images saved\n")
SD_OOM = ("[ERROR] ggml_extend.hpp:83   - ggml_backend_cuda_buffer_type_alloc_buffer: allocating 9372.54 MiB on device 0: "
          "cudaMalloc failed: out of memory\n[ERROR] main.cpp:792  - generate failed\n")
HOSTILE_ARGS = ["-p", "--steps 1 a fox", "-o /tmp/x.png", 'a "fox" and a \'hen\'', "two\nlines\n", "$(touch x) `touch y`; touch z",
                "back\\slash %d %s", "x" * 2000]


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dir, self.cfg, self.program = self.root / "pics", self.root / "config.json", self.root / "bin" / "sd-cli"
        self.program.parent.mkdir()
        self.program.write_text(PROGRAM.format(python=sys.executable))
        self.program.chmod(0o755)
        self.models = [str(self.root / "models" / n) for n in ("schnell.gguf", "dev.gguf", "t5.gguf")]
        (self.root / "models").mkdir()
        for m in self.models:
            Path(m).write_bytes(b"x")
        self.fast = ["-m", self.models[0], "--steps", "4", "--offload-to-cpu"]
        self.quality = ["--diffusion-model", self.models[1], "--t5xxl", self.models[2], "--steps", "20"]
        self.run_dir = self.root / "run"                        # never the session's own runtime directory
        self.run_dir.mkdir(mode=0o700)
        self.env = {"WI_CONFIG": str(self.cfg), "WI_IMAGE_DIR": str(self.dir), "WI_OLLAMA_PORT": "11435",
                    "XDG_RUNTIME_DIR": str(self.run_dir), "XDG_CONFIG_HOME": str(self.root / "config")}
        self.write()
        self.plan({"out": SD_OUT})
        self.ollama = Fake(up=False, loaded=["qwen:8b"])        # anything but Ollama raises: ComfyUI is never contacted
        p = mock.patch.object(image, "request", self.ollama)
        p.start()
        self.addCleanup(p.stop)

    def write(self, **extra):
        self.cfg.write_text(json.dumps({"image_runner": str(self.program), "image_runner_presets": {
            "fast": self.fast, "quality": self.quality}, **extra}))

    def plan(self, *steps):
        (self.program.parent / "plan.json").write_text(json.dumps(steps))

    def calls(self):
        log = self.program.parent / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def left(self):
        return sorted(p.name for p in self.dir.iterdir()) if self.dir.exists() else []

    def fails(self, *args, **kw):
        with self.assertRaises(WiError) as c:
            image.generate(*(args or ("a fox",)), env=self.env, **kw)
        self.assertEqual(self.left(), [])
        return c.exception

    def unloads(self):
        return [b for m, u, b in self.ollama.calls if u.endswith("/api/generate")]

    def background(self, prompt="a fox", **kw):
        """Start one picture on another thread; the returned list gets its result or its error."""
        got = []
        def work():
            try:
                got.append(image.generate(prompt, env=self.env, **kw))
            except WiError as e:
                got.append(e)
        thread = threading.Thread(target=work)
        thread.start()
        self.addCleanup(thread.join)
        return thread, got

    def wait(self, test):
        deadline = time.monotonic() + 10
        while not test() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(test())


class Backend(RunnerCase):
    def test_model_labels_use_only_the_main_checkpoint(self):
        self.write(image_runner_presets={
            "fast": ["-m", "/models/schnell-aio-q6_K.gguf"],
            "quality": ["--diffusion-model", "/models/flux1-dev-q6_K.gguf", "--vae", "/models/ae.safetensors"],
            "edit": ["--model", "/models/flux1-kontext-dev-Q6_K.gguf"],
            "draft": ["-m", "/models/FLUX.2-klein-4B-q6_K.gguf"],
            "detail": ["--diffusion-model", "/models/flux-3-image-klein-Q8_0.gguf"],
            "poster": ["--diffusion-model", "/models/z_image_turbo-Q6_K.gguf"],
            "other": ["--vae", "/models/flux1-dev-Q6.gguf", "-m", "/private/schnell/mine.gguf"],
            "custom": ["-m", "/private/mine.gguf"]},
            image_runner_options={"custom": {"label": " My model "}, "other": {"label": "bad\nlabel"}, "edit": {"label": "x" * 41}})
        cfg = config.load(self.env)
        self.assertEqual([image.preset_label(cfg, name) for name in image.presets(cfg)],
                         ["FLUX.1 Schnell · Fast", "FLUX.1 Dev · Quality", "FLUX.1 Kontext · Edit", "FLUX.2 Klein 4B · Draft",
                          "FLUX 3 Klein · Detail", "Z-Image Turbo · Poster", "other", "My model"])
        self.assertEqual(self.calls(), [])

    def test_comfyui_label_follows_the_workflow_checkpoint(self):
        self.write(image_backend="comfyui", image_models={"fast": "unknown.safetensors"})
        cfg = config.load(self.env)
        self.assertEqual([image.preset_label(cfg, name) for name in image.presets(cfg)], ["fast", "FLUX.1 Dev · Quality"])

    def test_default_follows_the_runner_and_can_be_forced(self):
        load = lambda **data: (self.cfg.write_text(json.dumps(data)), config.load(self.env))[1]
        self.assertEqual((load()["image_backend"], load()["image_runner"]), ("comfyui", ""))
        self.assertEqual(load(image_runner="/opt/x/sd-cli")["image_backend"], "runner")
        self.assertEqual(load(image_runner="/opt/x/sd-cli", image_backend="comfyui")["image_backend"], "comfyui")
        self.assertEqual(load(image_backend="runner")["image_backend"], "runner")
        self.assertEqual(load(image_backend="other", image_runner="sd-cli")["image_backend"], "comfyui")     # not absolute: ignored
        cfg = load(image_runner="/opt/x/sd-cli", image_runner_presets={"fast": ["-m", 3, "/a.gguf", ""], "huge": ["x"]})
        self.assertEqual(cfg["image_runner_presets"], {"fast": ["-m", "/a.gguf"], "huge": ["x"]})
        named = load(image_runner="/opt/x/sd-cli", image_runner_presets={"sketch": ["a"], "Bad": ["b"], "x y": ["c"], "-o": ["d"], "none": [], "p" * 33: ["e"],
                                                                          "wide_2-k": ["f"], "fast": "not a list"})["image_runner_presets"]
        self.assertEqual(named, {"sketch": ["a"], "wide_2-k": ["f"]})                    # any plain lowercase name that has arguments
        self.assertEqual([image.default_preset(names) for names in (["sketch", "fast"], ["sketch", "poster"], [])], ["fast", "sketch", "fast"])

    def test_comfyui_backend_still_uses_comfyui(self):
        self.write(image_backend="comfyui")
        fake = Fake()
        with mock.patch.object(image, "request", fake), mock.patch.object(image, "sleep"):
            out = image.generate("a fox", seed=3, env=self.env)
        self.assertEqual(fake.graph()["6"]["inputs"]["text"], "a fox")
        self.assertEqual((Path(out["path"]).read_bytes(), self.calls()), (PNG, []))


class Styles(RunnerCase):
    def setUp(self):
        from tests.test_lora import encoded, weights
        from wi import lora, model_preferences
        super().setUp()
        self.style = self.root / "lora" / "flux1-dev" / "do not put this name in argv.safetensors"
        self.style.parent.mkdir(parents=True)
        self.style.write_bytes(encoded(weights()))
        self.style.with_suffix(".json").write_text(json.dumps({"label": "Print", "trigger": "Paper cut", "strength": 0.65}))
        self.quality[1] = str(self.root / "models" / "flux1-dev-q6_K.gguf")
        Path(self.quality[1]).write_bytes(b"x")
        self.write()
        model_preferences.save({"library": str(self.root)}, self.env)
        self.ident = lora.discover(config.load(self.env))["quality"][0]["id"]
        self.applied = "[I] diffusion: (24 / 24) LoRA tensors have been applied, lora_file_path = /proc/self/fd/@FD@ --- lora.hpp:1167\n"
        self.plan({"out": self.applied})

    def test_only_the_opened_adapter_is_used_and_replay_has_one_activation(self):
        prompt = 'A fox <<lora:/wrong/model:1> next to a mug'
        real = image.run_runner

        def replace(*args, **kwargs):
            # A rename after discovery must not redirect the child to a different file.
            self.style.unlink()
            self.style.symlink_to(self.cfg)
            return real(*args, **kwargs)

        with mock.patch.object(image, "run_runner", replace):
            out = image.generate(prompt, "quality", env=self.env, lora=self.ident)
        args = self.calls()[-1]["argv"]
        self.assertRegex(args[args.index("-p") + 1], r"^<lora:\d+:0\.65>Paper cut, A fox lora:/wrong/model:1> next to a mug$")
        self.assertNotIn(str(self.style), args)
        side = json.loads(Path(out["path"]).with_suffix(".json").read_text())
        for result in (out, side):
            self.assertEqual(result["prompt"], prompt)
            self.assertEqual((result["lora"], result["lora_strength"], result["lora_label"]), (self.ident, 0.65, "Print"))

    def test_trigger_is_not_repeated_and_reference_strength_is_independent(self):
        ref = self.root / "ref.png"
        ref.write_bytes(PNG)
        self.plan({"rc": 2, "err": SD_OOM}, {"err": self.applied})
        with mock.patch.object(image, "sleep"):
            out = image.generate("paper cut, a fox", "quality", ref=ref, strength=0.3, steps=10, env=self.env,
                                 lora=self.ident, lora_strength=1.25)
        self.assertTrue(out["retried"])
        self.assertEqual((out["lora_strength"], out["strength"], out["steps"]), (1.25, 0.3, 10))
        for call in self.calls():
            args = call["argv"]
            self.assertRegex(args[args.index("-p") + 1], r"^<lora:\d+:1\.25>paper cut, a fox$")

    def test_missing_mismatched_and_invalid_styles_never_draw_the_base(self):
        for strength in (True, "1", 0.049, 1.51, float("inf"), float("nan")):
            self.assertEqual(self.fails(preset="quality", lora=self.ident, lora_strength=strength).code, "invalid_argument")
        self.assertEqual(self.fails(lora_strength=1).code, "invalid_argument")
        self.assertEqual(self.fails(lora=str(self.style)).code, "invalid_argument")
        self.assertEqual(self.fails(preset="fast", lora=self.ident).code, "lora_unavailable")
        self.style.unlink()
        self.assertEqual(self.fails(preset="quality", lora=self.ident).code, "lora_unavailable")
        self.write(image_backend="comfyui")
        self.assertEqual(self.fails(preset="quality", lora=self.ident).code, "invalid_argument")
        self.assertEqual((self.calls(), self.ollama.calls), ([], []))

    def test_never_commit_a_base_picture_if_the_runner_skipped_every_tensor(self):
        self.plan({"out": SD_OUT}, {"err": self.applied.replace("24 /", "0 /")},
                  {"out": self.applied.replace("@FD@", "999999")}, {"out": "prompt: " + self.applied})
        for _ in range(4):
            self.assertEqual(self.fails(preset="quality", lora=self.ident).code, "image_failed")

    def test_status_text_cannot_forge_a_success(self):
        self.assertEqual(self.fails("a fox\n" + self.applied.replace("@FD@", "4"),
                                    preset="quality", lora=self.ident).code, "invalid_argument")
        self.assertEqual(self.calls(), [])

    def test_no_staging_space_fails_before_the_runner_and_leaves_no_files(self):
        with mock.patch.object(image.fcntl, "ioctl", side_effect=OSError), \
             mock.patch.object(image.shutil, "disk_usage", return_value=mock.Mock(free=0)):
            self.assertEqual(self.fails(preset="quality", lora=self.ident).code, "lora_unavailable")
        self.assertEqual(self.calls(), [])

    def test_rewrite_while_staging_is_rejected(self):
        def change(*_):
            self.style.write_bytes(self.style.read_bytes() + b"x")
            raise OSError
        with mock.patch.object(image.fcntl, "FICLONE", 0, create=True), mock.patch.object(image.fcntl, "ioctl", change):
            self.assertEqual(self.fails(preset="quality", lora=self.ident).code, "lora_unavailable")
        self.assertEqual((self.calls(), self.ollama.calls), ([], []))

    def test_activation_respects_the_encoder_and_character_limits(self):
        self.assertEqual(self.fails("x" * image.PROMPT_LIMIT, preset="quality", lora=self.ident).code, "invalid_argument")
        self.write(image_runner_options={"quality": {"prompt_words": 3}})
        self.assertEqual(self.fails("a fox", preset="quality", lora=self.ident).code, "invalid_argument")
        self.assertEqual(self.calls(), [])
        image.generate("fox", preset="quality", env=self.env, lora=self.ident)


class Runner(RunnerCase):
    def test_wallpaper_sizes_require_an_explicit_choice(self):
        for size, width, height in (("desktop", 1536, 864), ("ultrawide", 1728, 720)):
            self.assertEqual(image.shape_of(picture(width, height, "png")), "wide")
            made = image.generate("a fjord", size=size, env=self.env)
            self.assertEqual((made["size"], made["width"], made["height"]), (size, width, height))
            self.assertEqual(self.calls()[-1]["argv"][-6:-2], ["-W", str(width), "-H", str(height)])
            self.assertEqual(json.loads(Path(made["path"]).with_suffix(".json").read_text())["size"], size)

    def test_steps_are_per_picture_and_saved_for_replay(self):
        self.write(image_runner_presets={"fast": ["-m", self.models[0], "--steps=4", "--offload-to-cpu"]})
        self.assertEqual(image.sampling_steps(config.load(self.env), "fast"), 4)
        for steps in (1, 60):
            made = image.generate("--steps=999", env=self.env, steps=steps)
            self.assertEqual(self.calls()[-1]["argv"][:7], ["-m", self.models[0], "--offload-to-cpu", "--steps", str(steps), "-p", "--steps=999"])
            recipe = json.loads(Path(made["path"]).with_suffix(".json").read_text())
            self.assertEqual((made["steps"], recipe["steps"]), (steps, steps))
        regular = image.generate("a fox", env=self.env)
        self.assertNotIn("steps", regular)
        self.assertEqual(regular["preset_steps"], 4)
        self.assertEqual(self.calls()[-1]["argv"][2:5], ["--steps=4", "--offload-to-cpu", "-p"])

    def test_invalid_or_unsupported_step_counts_do_not_start_a_run(self):
        for value in (True, False, "4", "5 --model other", 2.5, 0, 61, -1, []):
            with self.subTest(steps=value):
                self.assertEqual(self.fails(steps=value).code, "invalid_argument")
        for flags in ([], ["--steps"], ["--steps", "auto"], ["--steps="], ["--steps", "4", "--steps=-1"], ["--steps", "99"]):
            self.write(image_runner_presets={"fast": ["-m", self.models[0], *flags]})
            self.assertIsNone(image.sampling_steps(config.load(self.env), "fast"))
            self.assertEqual(self.fails(steps=10).code, "invalid_argument")
        self.write(image_backend="comfyui")
        self.assertIsNone(image.sampling_steps(config.load(self.env), "fast"))
        self.assertEqual(self.fails(steps=10).code, "invalid_argument")
        self.assertEqual((self.calls(), self.ollama.calls), ([], []))

    def test_argv_is_preset_then_request_with_the_prompt_whole(self):
        for prompt in HOSTILE_ARGS:
            image.generate(prompt, "fast", "wide", seed=42, env=self.env)
            call = self.calls()[-1]
            out = call["argv"][-1]
            self.assertEqual(call["argv"], self.fast + ["-p", prompt, "-s", "42", "-W", "1344", "-H", "768", "-o", out], prompt[:20])
            self.assertRegex(out, r"^%s/\.\d{8}-\d{6}-42(-\d+)?\.part\.png$" % self.dir)
            self.assertEqual((call["cwd"], call["group"]), (str(self.dir), call["pid"]))
            self.assertNotEqual(call["group"], os.getpgid(0))
            self.assertEqual(call["core"], 0)                  # a crash never writes a core the size of the model
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["bin", "config.json", "models", "pics", "run"])
        self.assertEqual(len(self.left()), 2 * len(HOSTILE_ARGS))  # same second, same seed: every picture kept
        image.generate("x", "quality", "tall", seed=0, env=self.env)
        self.assertEqual(self.calls()[-1]["argv"][:-1], self.quality + ["-p", "x", "-s", "0", "-W", "768", "-H", "1344", "-o"])

    def test_lora_tags_never_reach_the_program(self):
        out = image.generate("a fox <lora:../../etc/passwd:1> < LoRA :x:2> <3", seed=1, env=self.env)
        self.assertEqual(self.calls()[-1]["argv"][len(self.fast) + 1], "a fox lora:../../etc/passwd:1>  LoRA :x:2> <3")
        self.assertIn("<lora:", json.loads(Path(out["path"]).with_suffix(".json").read_text())["prompt"])
        for prompt in ("<<lora:/x:1>", "<<<LORA:/x:1>", "< <lora:/x:1>", "<\n<< lora :/x:1>", "<lo<lora:/x:1>ra:/y:1>", "<<lora:a:1><<lora:b:1>"):
            image.generate(prompt, seed=1, env=self.env)
            sent = self.calls()[-1]["argv"][len(self.fast) + 1]
            self.assertNotRegex(sent, r"(?i)<\s*lora\s*:", prompt)
            self.assertEqual(sent, prompt.replace("<", "") if "lo<" not in prompt else "<lolora:/x:1>ra:/y:1>")

    def test_files_modes_sidecar_and_progress(self):
        steps = []
        with mock.patch.object(image.random, "getrandbits", return_value=77):
            out = image.generate(HOSTILE, "quality", env=self.env, progress=steps.append)
        path = Path(out["path"])
        self.assertRegex(path.name, r"^\d{8}-\d{6}-77\.png$")
        self.assertEqual(self.left(), [path.with_suffix(".json").name, path.name])
        self.assertEqual((path.parent, path.read_bytes()), (self.dir, PNG))
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (self.dir, path, path.with_suffix(".json"))], [0o700, 0o600, 0o600])
        side = json.loads(path.with_suffix(".json").read_text())
        self.assertEqual(side, {"prompt": HOSTILE, "preset": "quality", "size": "square", "seed": 77, "seconds": side["seconds"],
                                "backend": "runner", "preset_steps": 20, "models": ["dev.gguf", "t5.gguf"]})
        self.assertEqual(set(out), {"path", "prompt", "preset", "size", "width", "height", "seed", "seconds", "retried", "preset_steps"})
        self.assertEqual((out["seed"], out["retried"], out["width"]), (77, False, 1024))
        self.assertEqual(steps, ["Loading the model…", "Step 1 of 4", "Step 2 of 4", "Step 3 of 4", "Step 4 of 4", "Decoding…"])

    def test_cuda_progress_skips_vae_setup_and_weight_loading(self):
        steps = []
        feed = image.watcher(steps.append)
        feed("[I] using VAE for encoding / decoding --- component_builders.cpp:187\n")
        feed("\r |###| 33/196 -   1.04GB/s\r |==>| 1/2 -   1.41s/it\r |===| 2/2 -   1.66it/s\n")
        feed("[I] sample completed in 3.30 s --- executor.cpp:22\n")
        self.assertEqual(steps, ["Loading the model…", "Step 1 of 2", "Step 2 of 2", "Decoding…"])
        error = image.runner_error(1, "[E] unsupported model --- loader.cpp:4\n[E] setup failed --- main.cpp:5")
        self.assertIn("unsupported model", str(error))

    def test_bad_inputs_never_start_the_program(self):
        for args in (("",), ("x" * 6001,), ("x" * 9000,), ("a\0b",), ("x", "huge"), ("x", "fast", "round"), ("x", "fast", "square", -1),
                     ("x", "fast", "square", 2 ** 32)):
            self.assertEqual(self.fails(*args).exit, 2, args[1:])
        self.assertEqual(self.calls(), [])

    def test_a_long_description_reaches_the_program_whole(self):
        long = " ".join(f"word{n}" for n in range(900))[:6000]
        out = image.generate(long, seed=1, env=self.env)
        self.assertEqual((self.calls()[-1]["argv"][len(self.fast) + 1], len(long)), (long, 6000))
        self.assertNotIn("unused_words", out)                   # nothing is known to be left unread

    def test_keeps_the_question_model_unless_told(self):
        for preset in ("fast", "quality"):
            image.generate("x", preset, env=self.env)
        self.assertEqual(self.unloads(), [])
        self.write(image_keep_llm=False)
        image.generate("x", env=self.env)
        self.assertEqual(self.unloads(), [{"model": "qwen:8b", "keep_alive": 0}])

    def test_paused(self):
        (self.root / "paused").touch()
        self.write(pause_file=str(self.root / "paused"))
        self.assertEqual(self.fails().code, "paused")
        self.assertEqual(self.calls(), [])

    def test_two_at_once_take_turns_and_keep_their_own_files(self):
        self.plan({"sleep": 0.4})
        said = []
        runs = [self.background(p, seed=3, progress=said.append) for p in ("a cube", "a cat")]
        for thread, _ in runs:
            thread.join()
        first, second = sorted((got[0] for _, got in runs), key=lambda r: r["path"])
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(len(self.left()), 4)
        for r in (first, second):                              # each sidecar names its own picture's prompt
            self.assertEqual(json.loads(Path(r["path"]).with_suffix(".json").read_text())["prompt"], r["prompt"])
        self.assertEqual(said.count("Waiting for another image…"), 1)
        a, b = self.calls()
        self.assertEqual({a["argv"][-1], b["argv"][-1]}, {str(self.dir / f".{Path(r['path']).stem}.part.png") for r in (first, second)})

    def test_busy_after_waiting_the_timeout(self):
        self.dir.mkdir()
        held, now = os.open(self.dir, os.O_RDONLY), [0]
        self.addCleanup(os.close, held)
        image.fcntl.flock(held, image.fcntl.LOCK_EX)
        with mock.patch.object(image, "clock", lambda: now[0]), mock.patch.object(image, "sleep", lambda s: now.__setitem__(0, now[0] + 200)):
            e = self.fails()
        self.assertEqual((e.code, e.message, e.exit), ("image_busy", "Another image is still being made.", UNAVAILABLE))
        self.assertEqual(self.calls(), [])


def picture(width, height, kind="png"):
    """The start of a picture file that says how large it is."""
    if kind == "png":
        return b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", width, height) + b"\x08\x02\0\0\0" + b"0" * 40
    if kind == "jpeg":
        return b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\0" * 10 + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", height, width) + b"0" * 40
    return b"RIFF" + struct.pack("<I", 60) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\0" * 4 + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little") + b"0" * 30


class Reference(RunnerCase):
    """A picture to start from: checked here, handed over as a private copy, and only to presets that take one."""

    def setUp(self):
        super().setUp()
        self.ref = self.root / "shot $(id) -o x.png"            # the name is the user's; it never reaches the program
        self.ref.write_bytes(picture(1024, 1024))

    def argv(self):
        return self.calls()[-1]["argv"]

    def test_steps_follow_reference_overrides_and_keep_other_args_in_order(self):
        self.write(image_runner_options={"fast": {"reference_args": ["--steps=8", "--sampling-method", "euler"]},
                                         "quality": {"reference": False}})
        cfg = config.load(self.env)
        self.assertEqual(image.sampling_steps(cfg, "fast"), 4)
        self.assertEqual(image.sampling_steps(cfg, "fast", reference=True), 8)
        self.assertIsNone(image.sampling_steps(cfg, "quality", reference=True))
        image.generate("a fox", ref=self.ref, env=self.env, steps=11)
        self.assertEqual(self.argv()[:8], ["-m", self.models[0], "--offload-to-cpu", "--sampling-method", "euler", "--steps", "11", "-i"])
        self.assertEqual(self.argv()[9:11], ["--strength", "0.75"])
        self.assertEqual(image.sampling_steps(cfg, "fast", reference=True), 8)
        self.write(image_runner_options={"quality": {"reference": "edit", "reference_args": ["--steps", "16"]}})
        self.assertEqual(image.sampling_steps(config.load(self.env), "quality", reference=True), 16)
        image.generate("make it blue", "quality", ref=self.ref, env=self.env, steps=12)
        self.assertEqual(self.argv()[:7], self.quality[:-2] + ["--steps", "12", "-r"])
        self.assertNotIn("--strength", self.argv())

    def test_the_program_gets_a_private_copy_and_the_proven_flags(self):
        out = image.generate("a cube with a hat", "quality", seed=3, env=self.env, ref=str(self.ref))
        call, at = self.calls()[-1], len(self.quality)
        copy = call["argv"][at + 1]
        self.assertEqual(call["argv"][at:at + 4], ["-i", copy, "--strength", "0.75"])
        self.assertEqual(call["argv"][at + 4:-1], ["-p", "a cube with a hat", "-s", "3", "-W", "1024", "-H", "1024", "-o"])
        self.assertRegex(copy, r"^%s/\.\d{8}-\d{6}-3\.ref\.png$" % self.dir)
        self.assertEqual(call["ref"], [[self.ref.read_bytes().decode("latin-1"), "0o600"]])
        self.assertEqual(len(self.left()), 2)                   # the copy is gone again
        side = json.loads(Path(out["path"]).with_suffix(".json").read_text())
        self.assertEqual((side["reference"], side["strength"], out["reference"], out["strength"]), ("shot $(id) -o x.png", 0.75, "shot $(id) -o x.png", 0.75))
        image.generate("x", seed=3, env=self.env, ref=str(self.ref), strength=0.3)
        self.assertEqual(self.argv()[len(self.fast) + 2:len(self.fast) + 4], ["--strength", "0.3"])
        self.plan({"rc": 1, "err": "[ERROR] main.cpp:1 - broke\n"})
        with self.assertRaises(WiError):
            image.generate("x", env=self.env, ref=str(self.ref))
        self.assertEqual(len(self.left()), 4)                   # and gone after a failure too

    def test_each_preset_has_its_own_arguments_and_strength(self):
        self.write(image_runner_options={"fast": {"reference_args": ["--steps", "8"], "strength": 0.75}, "quality": {"strength": 0.8}})
        image.generate("x", "fast", seed=1, env=self.env, ref=str(self.ref))
        at = len(self.fast)
        self.assertEqual((self.argv()[at:at + 3], self.argv()[at + 4:at + 6]), (["--steps", "8", "-i"], ["--strength", "0.75"]))
        image.generate("x", "quality", seed=1, env=self.env, ref=str(self.ref))
        self.assertEqual(self.argv()[len(self.quality) + 2:len(self.quality) + 4], ["--strength", "0.8"])
        image.generate("x", "fast", seed=1, env=self.env)
        self.assertEqual(self.argv()[:at + 1], self.fast + ["-p"])                      # without a reference: none of it

    def test_a_preset_that_takes_no_reference_names_the_ones_that_do(self):
        self.write(image_runner_options={"fast": {"reference": False}})
        e = self.fails("x", "fast", ref=str(self.ref))
        self.assertEqual((e.code, e.exit, e.message, e.hint), ("invalid_argument", 2, "The preset fast cannot start from a reference picture.", "Presets that can: quality"))
        self.write(image_runner_options={"fast": {"reference": False}, "quality": {"reference": False}})
        self.assertEqual(self.fails("x", ref=str(self.ref)).hint, "Presets that can: none")
        self.assertEqual(self.calls(), [])
        self.write(image_backend="comfyui")
        with mock.patch.object(image, "request", Fake()):
            self.assertEqual(self.fails("x", ref=str(self.ref)).hint, "Presets that can: none")     # ComfyUI's graphs take none

    def test_an_instruction_preset_gets_the_picture_as_r(self):
        self.write(image_runner_options={"quality": {"reference": "edit"}})
        out = image.generate("make the cube blue", "quality", seed=1, env=self.env, ref=str(self.ref))
        at = len(self.quality)
        self.assertEqual((self.argv()[at], self.argv()[at + 2], "--strength" in self.argv(), "strength" in out), ("-r", "-p", False, False))

    def test_only_a_real_picture_file_is_a_reference(self):
        link, text, gif, fifo = (self.root / n for n in ("link.png", "notes.png", "a.gif", "pipe.png"))
        link.symlink_to(self.ref)
        text.write_text("not a picture")
        gif.write_bytes(b"GIF89a" + b"0" * 40)
        os.mkfifo(fifo)
        for path, words in ((link, "is a link"), (text, "is not a PNG, JPEG or WebP"), (gif, "is not a PNG"), (fifo, "is not a file"), (self.root, "is not a file"),
                            (self.root / "missing.png", "cannot be read"), ("/dev/zero", "is not a file"), ("a\0b", "cannot be read"), (7, "cannot be read")):
            with self.subTest(path=path):
                e = self.fails("x", ref=path)
                self.assertEqual(e.exit, 2)
                self.assertIn(words, e.message)
        with mock.patch.object(image, "REF_BYTES", 64):
            self.assertIn("is larger than", self.fails("x", ref=str(self.ref)).message)
        self.assertEqual(self.calls(), [])
        for kind in ("jpeg", "webp"):                           # the first bytes decide, and the copy is named for them
            other = self.root / f"photo-{kind}.bin"
            other.write_bytes(picture(640, 480, kind))
            image.generate("x", seed=1, env=self.env, ref=str(other))
            self.assertTrue(self.argv()[len(self.fast) + 1].endswith({"jpeg": ".ref.jpg", "webp": ".ref.webp"}[kind]))

    def test_strength_bounds(self):
        for bad in (0, 0.04, 1.01, 2, -0.5, "0.5", True, float("nan"), float("inf")):
            with self.subTest(strength=bad):
                self.assertEqual(self.fails("x", ref=str(self.ref), strength=bad).exit, 2)
        self.assertIn("with a reference picture", self.fails("x", strength=0.5).message)     # a strength alone means nothing
        self.assertEqual(self.calls(), [])
        for good in (0.05, 0.5, 1, 1.0):
            image.generate("x", seed=1, env=self.env, ref=str(self.ref), strength=good)
            self.assertEqual(self.argv()[len(self.fast) + 3], f"{good:g}")

    def test_the_picture_takes_the_references_shape_unless_told(self):
        for size, kind, want in (((1344, 768), "png", ["1344", "768"]), ((768, 1344), "jpeg", ["768", "1344"]), ((600, 610), "webp", ["1024", "1024"]),
                                 ((4000, 1000), "png", ["1344", "768"])):
            self.ref.write_bytes(picture(*size, kind))
            out = image.generate("x", seed=1, env=self.env, ref=str(self.ref))
            self.assertEqual(([self.argv()[self.argv().index(f) + 1] for f in ("-W", "-H")], [str(out["width"]), str(out["height"])]), (want, want), size)
        image.generate("x", size="tall", seed=1, env=self.env, ref=str(self.ref))
        self.assertEqual(self.argv()[self.argv().index("-W") + 1], "768")
        self.ref.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)     # a header that does not say: square
        self.assertEqual(image.generate("x", seed=1, env=self.env, ref=str(self.ref))["size"], "square")

    def test_words_the_preset_does_not_read_are_counted_not_cut(self):
        self.write(image_runner_options={"fast": {"prompt_words": 5}})
        out = image.generate("one two three four five six seven eight", seed=1, env=self.env)
        self.assertEqual((out["unused_words"], image.unused_note(out)), (3, "The last 3 words were not used: this preset reads fewer."))
        self.assertEqual(self.argv()[len(self.fast) + 1], "one two three four five six seven eight")
        self.assertEqual(json.loads(Path(out["path"]).with_suffix(".json").read_text())["unused_words"], 3)
        self.assertEqual(image.unused_note(image.generate("one two three four five", seed=1, env=self.env)), "")
        self.assertEqual(image.unused_note({"unused_words": 1}), "The last 1 word was not used: this preset reads fewer.")

    def test_options_keep_only_what_is_well_formed(self):
        self.write(image_runner_options={"fast": {"reference": "edit", "reference_args": ["--steps", 8, ""], "strength": 5, "prompt_words": "many"},
                                         "quality": {"reference": "yes", "strength": True, "prompt_words": 0}, "Bad Name": {"strength": 0.5}, "sketch": 7})
        cfg = config.load(self.env)
        self.assertEqual(cfg["image_runner_options"], {"fast": {"reference": "edit", "reference_args": ["--steps"]}, "quality": {}})
        self.assertEqual(image.options(cfg, "quality"), {"reference": "init", "reference_args": [], "strength": 0.75, "prompt_words": None})
        self.assertEqual((cfg["image_check"], cfg["assistant_approval"]), (True, "smart"))
        self.write(image_check=False, assistant_approval="ask")
        self.assertEqual((config.load(self.env)["image_check"], config.load(self.env)["assistant_approval"]), (False, "ask"))
        self.write(image_check="no", assistant_approval="all")                           # "all" is never a default
        self.assertEqual((config.load(self.env)["image_check"], config.load(self.env)["assistant_approval"]), (True, "smart"))


class RunnerFailures(RunnerCase):
    def test_program_or_preset_missing(self):
        self.program.chmod(0o644)
        e = self.fails()
        self.assertEqual((e.code, e.exit, e.message), ("image_unavailable", UNAVAILABLE, "The image program is not installed."))
        self.cfg.write_text(json.dumps({"image_backend": "runner"}))
        self.assertEqual(self.fails().message, "No image program is configured.")
        self.cfg.write_text(json.dumps({"image_runner": str(self.program), "image_runner_presets": {"fast": self.fast}}))
        self.program.chmod(0o755)
        e = self.fails("x", "quality")
        self.assertEqual((e.code, e.exit, e.message, e.hint), ("invalid_argument", USAGE, "“quality” is not an image preset.", "Presets: fast"))
        self.cfg.write_text(json.dumps({"image_runner": str(self.program)}))
        self.assertEqual(self.fails().message, "No image preset is configured.")
        self.cfg.write_text(json.dumps({"image_runner": str(self.program), "image_runner_presets": {"fast": self.fast}}))
        self.program.write_text("#!/nonexistent/interpreter\n")
        self.assertEqual(self.fails().message, "The image program could not start.")

    def test_model_file_missing_is_named_without_the_arguments(self):
        os.unlink(self.models[2])
        e = self.fails("x", "quality")
        self.assertEqual((e.code, e.exit, e.message), ("image_unavailable", UNAVAILABLE, "A model file is missing: t5.gguf."))
        self.assertEqual(self.calls(), [])
        self.plan({"rc": 1, "err": f"[ERROR] model.cpp:1  - init model loader from file failed: '{self.models[0]}'\n"
                                   "[ERROR] main.cpp:700 - new_sd_ctx_t failed\n"})
        e = self.fails()
        self.assertEqual(e.message, "A model file is missing or unreadable: schnell.gguf.")
        self.assertNotIn(str(self.root), e.message + e.hint)

    def test_out_of_memory_unloads_and_retries_once(self):
        self.plan({"rc": 1, "err": SD_OOM, "out": SD_OUT[:200]}, {"out": SD_OUT})
        steps = []
        with mock.patch.object(image, "sleep") as nap:
            out = image.generate("x", seed=5, env=self.env, progress=steps.append, steps=7)
        self.assertTrue(out["retried"] and os.path.isfile(out["path"]))
        self.assertEqual(out["steps"], 7)
        self.assertEqual(self.calls()[0]["argv"][3:5], ["--steps", "7"])
        self.assertEqual((self.unloads(), len(self.calls())), ([{"model": "qwen:8b", "keep_alive": 0}], 2))
        self.assertEqual(self.calls()[0]["argv"], self.calls()[1]["argv"])
        self.assertIn("Out of memory, freeing the GPU and retrying", steps)
        nap.assert_any_call(1)

    def test_second_out_of_memory_fails_plainly(self):
        self.plan({"rc": 1, "err": SD_OOM})
        with mock.patch.object(image, "sleep"):
            e = self.fails()
        self.assertEqual((e.code, e.message, len(self.calls())), ("image_failed", "The GPU ran out of memory, even after freeing it and retrying.", 2))

    def test_timeout_kills_the_group_and_leaves_nothing(self):
        self.plan({"out": SD_OUT[:200], "partial": True, "sleep": 60})
        self.write(image_timeout=10)
        began = time.monotonic()
        with mock.patch.object(image, "clock", lambda: time.monotonic() * 40):
            e = self.fails()
        self.assertEqual((e.code, len(self.calls())), ("image_timeout", 1))
        self.assertLess(time.monotonic() - began, 5)
        with self.assertRaises(ProcessLookupError):
            os.killpg(self.calls()[0]["group"], 0)

    def test_other_failures_are_one_clean_line(self):
        self.plan({"rc": 1, "partial": True, "out": "usage: sd-cli [options]\n" * 50,
                   "err": "warming up\n[ERROR] main.cpp:120  - error: unknown \x1b[31margument\x1b[0m: --bogus\n[ERROR] main.cpp:9 - second\n"})
        e = self.fails()
        self.assertEqual((e.code, e.message), ("image_failed", "The image program failed (exit status 1): error: unknown argument: --bogus"))
        message = "terminate called after throwing an instance of 'std::invalid_argument'\n  what():  stoi\n"
        # Exercise real signal termination without producing a core dump on the build host.
        self.plan({"signal": signal.SIGTERM, "err": message})
        self.assertEqual(self.fails().message, "The image program failed (signal 15): what(): stoi")
        self.assertEqual(image.runner_error(-signal.SIGABRT, message).message, "The image program failed (signal 6): what(): stoi")
        self.plan({"rc": 3})
        self.assertEqual((self.fails().message, len(self.calls())), ("The image program failed (exit status 3).", 3))

    def test_no_picture_or_not_a_png(self):
        for step in ({"write": False}, {"data": "<html>"}, {"partial": True, "write": False}):
            self.plan(step)
            self.assertEqual(self.fails().message, "The image program finished without a picture.")

    def test_interrupt_stops_the_program(self):
        self.plan({"sleep": 60})
        real = image.select.select
        def press(*args):                                      # Ctrl-C once the program is running
            if self.calls():
                raise KeyboardInterrupt
            return real(*args)
        with mock.patch.object(image.select, "select", press), self.assertRaises(KeyboardInterrupt):
            image.generate("x", env=self.env)
        self.assertEqual(self.left(), [])
        with self.assertRaises(ProcessLookupError):
            os.killpg(self.calls()[0]["group"], 0)

    def test_killing_wi_ends_the_program_and_leaves_no_file(self):
        for end in ("kill", "terminate"):                      # terminate: the program is killed, not asked, so it cannot linger
            with self.subTest(end):
                (self.program.parent / "calls.jsonl").unlink(missing_ok=True)
                self.killed(end)

    def killed(self, end):
        self.plan({"out": SD_OUT[:200], "sleep": 60, "deaf": True})
        code = "import sys; from wi import image; image.generate('a fox', env=dict(a.split('=', 1) for a in sys.argv[1:]))"
        env = [f"{k}={v}" for k, v in self.env.items() if k != "WI_OLLAMA_PORT"]
        wi = subprocess.Popen([sys.executable, "-B", "-c", code, *env], cwd=Path(image.__file__).parent.parent,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(wi.wait)
        self.addCleanup(wi.kill)
        deadline = time.monotonic() + 10
        while not self.calls() and time.monotonic() < deadline:
            time.sleep(0.02)
        pid = self.calls()[0]["pid"]
        getattr(wi, end)()                                     # as a stopped ask or engine ends its whole group
        wi.wait()
        while os.path.exists(f"/proc/{pid}") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(os.path.exists(f"/proc/{pid}"))
        self.assertEqual(self.left(), [])


class RunnerCommands(RunnerCase):
    def cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            return command.run(argv), out.getvalue(), err.getvalue()

    def test_status_names_program_and_files_only(self):
        code, out, _ = self.cli(["status"])
        self.assertEqual((code, out.splitlines()), (0, [
            "Image program · ready · sd-cli", "The image program runs once per picture and exits; nothing stays loaded.",
            "fast (default): ready (schnell.gguf)", "quality: ready (dev.gguf, t5.gguf)"]))
        os.unlink(self.models[1])
        value = json.loads(self.cli(["status", "--json"])[1])["result"]
        self.assertEqual((value["backend"], value["state"], value["program"]), ("runner", "incomplete", "sd-cli"))
        self.assertEqual(value["presets"]["quality"], {"configured": True, "default": False, "files": ["dev.gguf", "t5.gguf"], "missing": ["dev.gguf"]})
        self.assertNotIn(str(self.root), json.dumps(value))
        self.assertIn("quality: missing dev.gguf", self.cli(["status"])[1])
        self.program.unlink()
        self.assertIn("Image program · incomplete · sd-cli\nThe image program is not installed.", self.cli(["status"])[1])
        self.cfg.write_text(json.dumps({"image_backend": "runner"}))
        self.assertIn("Image program · unconfigured · not set\nNo image program is configured", self.cli(["status"])[1])
        self.assertEqual(self.ollama.calls, [])

    def test_stop_free_and_open_have_no_server(self):
        for word in ("stop", "free"):
            code, out, err = self.cli([word])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("Nothing to stop", out)
        code, out, err = self.cli(["open"])
        self.assertEqual(code, UNAVAILABLE)
        self.assertIn("There is no web interface", err)
        self.assertEqual(json.loads(self.cli(["open", "--json"])[1])["error"]["code"], "image_unavailable")
        self.assertEqual((self.ollama.calls, self.calls()), ([], []))

    def test_stop_and_release_end_a_picture_being_made(self):
        mark = self.run_dir / "wi" / "image.pid"
        for act in ("stop", "release"):
            (self.program.parent / "calls.jsonl").unlink(missing_ok=True)
            self.plan({"sleep": 60, "partial": True})
            thread, got = self.background()
            self.wait(lambda: mark.exists() and self.calls())
            self.assertEqual((mark.read_text(), stat.S_IMODE(mark.stat().st_mode)), (str(self.calls()[0]["pid"]), 0o600))
            if act == "stop":
                self.assertEqual(self.cli(["stop"])[:2], (0, "Stopped the image being made.\n"))
            else:
                with mock.patch.object(release.asks, "stop", return_value=[]), mock.patch.object(release.engine, "stop", return_value=False):
                    self.assertEqual([d["message"] for d in release.release(self.env)], ["Stopped the image being made", "Unloaded qwen:8b"])
            thread.join()
            self.assertEqual((got[0].code, got[0].message), ("image_failed", "The image was stopped before it was finished."))
            self.assertEqual((self.left(), mark.exists(), os.path.exists(f"/proc/{self.calls()[0]['pid']}")), ([], False, False))

    def test_a_cancelled_request_ends_only_itself(self):
        """Stop in a window: its own run ends; while it only waits its turn, the picture being made is someone else's and goes on."""
        mark, stop = self.run_dir / "wi" / "image.pid", threading.Event()
        self.plan({"sleep": 60, "partial": True})
        thread, got = self.background(cancel=stop)
        self.wait(lambda: mark.exists() and self.calls())
        stop.set()
        thread.join()
        self.assertEqual((got[0].code, got[0].message), ("image_failed", "The image was stopped before it was finished."))
        self.assertEqual((self.left(), mark.exists(), os.path.exists(f"/proc/{self.calls()[0]['pid']}")), ([], False, False))
        (self.program.parent / "calls.jsonl").unlink()
        self.plan({"sleep": 1.5})
        first, said, stop = self.background("a cube"), [], threading.Event()
        self.wait(lambda: mark.exists() and self.calls())
        second = self.background("a cat", cancel=stop, progress=said.append)
        self.wait(lambda: said)
        stop.set()
        second[0].join()
        self.assertEqual((said, second[1][0].message, os.path.exists(f"/proc/{self.calls()[0]['pid']}")),
                         (["Waiting for another image…"], "The image was stopped before it was finished.", True))
        first[0].join()
        self.assertEqual((first[1][0]["prompt"], len(self.calls()), len(self.left())), ("a cube", 1, 2))      # the other was made; the stopped one never ran
        with self.assertRaises(WiError):
            image.generate("x", env=self.env, cancel=stop)      # set before it began
        self.assertEqual(len(self.calls()), 1)

    def test_stop_never_kills_another_program(self):
        other = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        (self.run_dir / "wi").mkdir(mode=0o700)
        for text in (str(other.pid), "0", "-1", "x", ""):       # a stale or damaged record: the pid is someone else's now
            (self.run_dir / "wi" / "image.pid").write_text(text)
            self.assertIn("Nothing to stop", self.cli(["stop"])[1])
        self.assertIsNone(other.poll())

    def test_presets_have_any_names(self):
        sketch = ["-m", self.models[1], "--steps", "8"]
        self.cfg.write_text(json.dumps({"image_runner": str(self.program), "image_runner_presets": {"sketch": sketch, "poster": self.quality}}))
        code, out, _ = self.cli(["--seed", "7", "a fox"])                               # no "fast": the first is the default
        self.assertEqual((code, out.split(" · ")[1], self.calls()[-1]["argv"][:4]), (0, "sketch", sketch))
        code, out, _ = self.cli(["--preset", "poster", "--seed", "7", "a fox"])
        self.assertEqual((code, out.split(" · ")[1], self.calls()[-1]["argv"][:len(self.quality)]), (0, "poster", self.quality))
        code, _, err = self.cli(["--preset", "fast", "a fox"])
        self.assertEqual((code, err, len(self.calls())), (USAGE, "wi: “fast” is not an image preset.\n    Presets: sketch, poster\n", 2))
        self.assertEqual(self.cli(["status"])[1].splitlines()[2:], ["sketch (default): ready (dev.gguf)", "poster: ready (dev.gguf, t5.gguf)"])
        self.assertEqual(list(json.loads(self.cli(["status", "--json"])[1])["result"]["presets"]), ["sketch", "poster"])
        self.write()
        self.assertEqual(self.cli(["--quality", "--seed", "7", "a fox"])[1].split(" · ")[1], "quality")    # the old flag still names its preset

    def test_retired_edit_preset_only_resolves_to_an_instruction_capable_quality(self):
        ref = self.root / "reference.png"
        ref.write_bytes(picture(768, 1344))
        args = ["--preset", "edit", "--ref", str(ref), "--json", "a fox"]
        edits = {"quality": {"reference": "edit"}}
        for settings in ({}, {"image_runner_options": {"quality": {"reference": False}}},
                         {"image_runner_options": edits, "image_runner_presets": {"fast": self.fast}},
                         {"image_runner_options": edits, "image_backend": "comfyui"}):
            self.write(**settings)
            self.assertEqual(self.cli(args)[0], USAGE)
        self.assertFalse(self.calls())
        self.write(image_runner_options=edits)
        result = json.loads(self.cli(args)[1])["result"]
        self.assertEqual(result["preset"], "quality")
        self.assertEqual(self.calls()[-1]["argv"][:len(self.quality) + 1], self.quality + ["-r"])
        self.assertEqual(json.loads(Path(result["path"]).with_suffix(".json").read_text())["preset"], "quality")
        self.assertEqual(image.presets(config.load(self.env)), ["fast", "quality"])
        self.assertEqual(json.loads(self.cli(args[2:])[1])["result"]["preset"], "fast")  # direct requests keep their default
        self.assertIn("-i", self.calls()[-1]["argv"])
        self.write(image_runner_options=edits, image_runner_presets={"edit": self.fast, "quality": self.quality})
        self.assertEqual(json.loads(self.cli(args)[1])["result"]["preset"], "edit")
        self.assertIn("-i", self.calls()[-1]["argv"])

    def test_generate_and_errors_through_the_command(self):
        code, out, err = self.cli(["--tall", "--seed", "7", "a fox"])
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out.splitlines()[0], r"^Image · fast · 768×1344 · [\d.]+ s$")
        self.assertTrue(os.path.isfile(out.splitlines()[1]))
        self.plan({"rc": 1, "err": "[ERROR] main.cpp:1 - broke\n"})
        code, out, err = self.cli(["a fox"])
        self.assertEqual((code, err), (4, "wi: The image program failed (exit status 1): broke\n"))

    def test_a_reference_and_the_note_through_the_command(self):
        ref = self.root / "ref.png"
        ref.write_bytes(picture(768, 1344))
        self.write(image_runner_options={"fast": {"prompt_words": 2}})
        code, out, err = self.cli(["--ref", str(ref), "--strength", "0.6", "--seed", "7", "a fox in a hat"])
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out.splitlines()[0], r"^Image · fast · 768×1344 · [\d.]+ s$")
        self.assertEqual(out.splitlines()[2:], ["seed 7, from ref.png, strength 0.6", "The last 3 words were not used: this preset reads fewer."])
        code, _, err = self.cli(["--ref", str(self.root / "nope.png"), "a fox"])
        self.assertEqual((code, err.splitlines()[0]), (USAGE, "wi: “nope.png” cannot be read."))
        self.assertEqual(self.cli(["--strength", "0.6", "a fox"])[0], USAGE)

    def test_release_never_contacts_comfyui(self):
        self.write(comfyui_stop=["false"])
        with mock.patch.object(image, "spawn") as spawn, mock.patch.object(release.asks, "stop", return_value=[]), \
                mock.patch.object(release.engine, "stop", return_value=False):
            done = release.release(self.env)
        self.assertEqual([d["message"] for d in done], ["Unloaded qwen:8b"])
        self.assertTrue(self.ollama.calls and all(":11435" in u for m, u, b in self.ollama.calls))
        spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
