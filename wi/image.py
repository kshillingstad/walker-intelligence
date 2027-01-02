"""Local image generation: a one-shot program run per picture (the runner), or the user's own ComfyUI.

Prompts go to a local program as one argument, or to a loopback server unless a remote one is allowed."""
import copy
from contextlib import contextmanager, ExitStack
import ctypes
from datetime import datetime
import errno
import fcntl
import json
import os
from pathlib import Path
import random
import re
import resource
import select
import shutil
import signal
import stat
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from wi import asks, config
from wi.render import clean
from wi.result import UNAVAILABLE, USAGE, WiError

PRESETS = {"fast": "FLUX schnell, 4 steps, a few seconds once loaded",
           "quality": "FLUX dev, 20 steps, slower and more detailed"}
SIZES = config.IMAGE_SIZES
MODELS = {"fast": "flux1-schnell-fp8.safetensors", "unet": "flux1-dev.safetensors", "clip": "clip_l.safetensors",
          "t5": "t5xxl_fp16.safetensors", "vae": "ae.safetensors"}
# Where each filled value lives in a template: (node id, input name). Templates are data, never text-substituted.
PROMPT, SEED, WIDTH, HEIGHT = ("6", "text"), ("31", "seed"), ("27", "width"), ("27", "height")
MODEL_SLOTS = {"fast": {"fast": [("30", "ckpt_name")]},
               "quality": {"unet": [("40", "unet_name")], "clip": [("41", "clip_name1")], "t5": [("41", "clip_name2")],
                           "vae": [("42", "vae_name")]}}
OOM = re.compile(r"out ?of ?memory|OutOfMemoryError|Allocation on device", re.I)
FILE = re.compile(r"[A-Za-z0-9._/-]+")
LOCAL = ("localhost", "127.0.0.1", "::1")
# The runner is stable-diffusion.cpp's sd-cli. Sampling redraws "  |===>  | 3/4 - 1.28s/it"; loading counts tensors in MB/s.
STEP = re.compile(r"(\d+)/(\d+) -\s+[\d.]+(?:s/it|it/s)")
RUNNER_OOM = re.compile(r"out of memory", re.I)
RUNNER_MISSING = re.compile(r"init model loader from file failed: '([^']*)'")
# sd-cli reads "<lora:PATH:W>" in a prompt as a file to load, so the bracket is dropped: the words stay, the tag is gone.
# Every "<" in the run before the word goes, so that "<<lora:" cannot leave a tag behind.
LORA = re.compile(r"<(?=[\s<]*lora\s*:)", re.I)
LORA_ID = re.compile(r"[0-9a-f]{16}")
LORA_APPLIED = re.compile(rb"(?:^|[\r\n])\[I\] diffusion: \([1-9]\d* / [1-9]\d*\) LoRA tensors have been applied, "
                          rb"lora_file_path = /proc/self/fd/(\d+) --- lora\.hpp:\d+[\r\n]")
# What the program was measured to read whole (T5 encodes a long description in chunks); a longer one is refused, not cut.
PROMPT_LIMIT, REF_BYTES, STRENGTH, DEFAULT_STRENGTH = 6000, 32 * 1024 * 1024, (0.05, 1.0), 0.75
STEPS = (1, 60)
REF_KINDS = {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}
stopped = lambda: WiError("image_failed", "The image was stopped before it was finished.")
NO_SERVER = "Nothing to stop: images are made by a program that exits after each picture and holds no memory."
clock, sleep = time.monotonic, time.sleep
try:
    LIBC = ctypes.CDLL(None)
    LIBC.prctl
except (OSError, AttributeError):
    LIBC = None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(method, url, body=None, timeout=10):
    """Return (status, bytes). HTTP error statuses are returned; connection failures raise OSError."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, ValueError) as e:
        raise OSError(str(e)) from None


def call(method, url, body=None, timeout=10):
    status, data = request(method, url, body, timeout)
    try:
        return status, json.loads(data) if data else {}
    except ValueError:
        return status, {}


def base_url(cfg):
    url = cfg["comfyui_url"].rstrip("/")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WiError("invalid_config", "comfyui_url must be an http or https address.", "", USAGE)
    if parts.hostname not in LOCAL and not cfg["comfyui_allow_remote"]:
        raise WiError("remote_refused", "ComfyUI is configured on another host, so the prompt would leave this machine.",
                      "Set comfyui_allow_remote to true in the wi config to allow it.", USAGE)
    return url


def models(cfg):
    merged = dict(MODELS)
    for key, value in cfg["image_models"].items():
        if key in MODELS:
            if not isinstance(value, str) or not FILE.fullmatch(value) or ".." in value:
                raise WiError("invalid_config", f"image_models.{key} is not a plain file name.", "", USAGE)
            merged[key] = value
    return merged


def presets(cfg):
    """The preset names on offer: the ones configured for the program, or ComfyUI's two."""
    if cfg.get("model_library") and "library_notes" not in cfg:
        from wi import image_library
        cfg["library_notes"] = image_library.apply(cfg, Path(cfg["model_library"]))
    return list(cfg["image_runner_presets"]) if cfg["image_backend"] == "runner" else list(PRESETS)


def default_preset(names):
    return "fast" if "fast" in names or not names else names[0]


def preset_label(cfg, preset):
    """Name the main image model in the picker, keeping its path and any auxiliary encoders out of the UI."""
    if cfg["image_backend"] == "runner":
        if label := cfg["image_runner_options"].get(preset, {}).get("label"):
            return label
        args = cfg["image_runner_presets"].get(preset, [])
        main = next((path for flag, path in zip(args, args[1:]) if flag in ("-m", "--model", "--diffusion-model")), "")
    else:
        slot = "fast" if preset == "fast" else "unet"
        main = cfg["image_models"].get(slot, MODELS[slot])
    if not isinstance(main, str):
        return preset
    stem = re.sub(r"[._-]+", "-", Path(main).stem.lower())
    stem = re.sub(r"^flux-([123])-", r"flux\1-", stem)
    for prefix, model in (("schnell", "FLUX.1 Schnell"), ("flux1-schnell", "FLUX.1 Schnell"),
                          ("flux1-dev", "FLUX.1 Dev"), ("flux1-kontext-dev", "FLUX.1 Kontext"),
                          ("flux2-klein-4b", "FLUX.2 Klein 4B"), ("flux2-klein-9b", "FLUX.2 Klein 9B"),
                          ("flux3-image-klein-base", "FLUX 3 Klein Base"), ("flux3-image-klein", "FLUX 3 Klein"),
                          ("z-image-turbo", "Z-Image Turbo")):
        if stem == prefix or stem.startswith(prefix + "-"):
            return model + " · " + preset.replace("_", " ").replace("-", " ").capitalize()
    return preset


def options(cfg, preset):
    """A preset's options with their defaults: {"reference": "init" | "edit" | "", "reference_args", "strength", "prompt_words"}."""
    return {"reference": "init", "reference_args": [], "strength": DEFAULT_STRENGTH, "prompt_words": None,
            **cfg["image_runner_options"].get(preset, {})}


def _split_steps(cfg, preset, reference):
    """Return sd-cli's last configured step count and the remaining arguments in order."""
    if cfg["image_backend"] != "runner" or preset not in cfg["image_runner_presets"]:
        return None, []
    args = cfg["image_runner_presets"][preset]
    if reference:
        opts = options(cfg, preset)
        if not opts["reference"]:
            return None, []
        args = args + opts["reference_args"]
    steps, other = None, []
    args = iter(args)
    for flag in args:
        if flag == "--steps":
            value = next(args, "")
        elif flag.startswith("--steps="):
            value = flag.partition("=")[2]
        else:
            other.append(flag)
            continue
        if not re.fullmatch(r"[0-9]{1,2}", value) or not STEPS[0] <= int(value) <= STEPS[1]:
            return None, []
        steps = int(value)
    return steps, other


def sampling_steps(cfg, preset, reference=False):
    """Steps for this exact runner recipe, or None when the app cannot adjust them."""
    return _split_steps(cfg, preset, reference)[0]


def _with_steps(cfg, preset, reference, steps):
    if type(steps) is not int or not STEPS[0] <= steps <= STEPS[1]:
        raise WiError("invalid_argument", f"Choose a whole number of steps from {STEPS[0]} to {STEPS[1]}.", "", USAGE)
    count, args = _split_steps(cfg, preset, reference)
    if count is None:
        raise WiError("invalid_argument", "This preset does not support changing the number of steps.", "", USAGE)
    return [*args, "--steps", str(steps)]


def with_reference(cfg):
    """The presets that can start from a picture. Only the program takes one."""
    return [p for p in presets(cfg) if options(cfg, p)["reference"]] if cfg["image_backend"] == "runner" else []


def edit_presets(cfg):
    """Instruction edits use -r, unlike the ordinary image-to-image presets with a strength slider."""
    return [p for p in with_reference(cfg) if options(cfg, p)["reference"] == "edit"]


def resolve_preset(name, names, edits, *, reference=False, strength=None):
    """Keep explicit choices, including an installed 'edit'. Only a chat tool request sets reference here."""
    if name == "edit" and name not in names and "quality" in edits:
        return "quality"  # Older commands and saved recipes used separate generation and edit presets.
    if name is None and reference and strength is None and edits:
        return "edit" if "edit" in edits else default_preset(edits)
    return name


def kind_of(head):
    """png, jpeg or webp from a file's first bytes, else "": its name says nothing."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return "webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else ""


def dimensions(data):
    """(width, height) from the header of a PNG, JPEG or WebP held in memory, or None."""
    try:
        kind = kind_of(data[:16])
        if kind == "png" and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if kind == "webp" and data[12:16] == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        if kind == "webp" and data[12:16] == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return 1 + (bits & 0x3fff), 1 + (bits >> 14 & 0x3fff)
        if kind == "webp" and data[12:16] == b"VP8 ":
            return tuple(v & 0x3fff for v in struct.unpack("<HH", data[26:30]))
        at = 2
        for _ in range(400 if kind == "jpeg" else 0):          # segments up to the frame header, which has the size
            if data[at] != 0xff:
                return None
            if 0xc0 <= data[at + 1] <= 0xcf and data[at + 1] not in (0xc4, 0xc8, 0xcc):
                height, width = struct.unpack(">HH", data[at + 5:at + 9])
                return width, height
            at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    except (IndexError, struct.error):
        pass
    return None


def shape_of(data):
    """The size name nearest a picture's own shape, so a reference is not cropped more than it must be."""
    size = dimensions(data)
    if not size or min(size) < 1:
        return "square"
    # Larger wallpaper canvases are opt-in, even with a monitor screenshot as the reference.
    return min(("square", "wide", "tall"), key=lambda name: abs(SIZES[name][0] / SIZES[name][1] - size[0] / size[1]))


def read_reference(path):
    """(bytes, kind, name) of a picture to start from: an existing regular PNG, JPEG or WebP file under the size cap.
    Its last name is never followed as a link, and its type is read from its first bytes. The bytes checked here are
    the bytes the program gets."""
    label = name_of(str(path)) or "the reference"
    hint = "Give an existing PNG, JPEG or WebP file."
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
    except (OSError, ValueError, TypeError) as e:
        link = isinstance(e, OSError) and e.errno in (errno.ELOOP, errno.EMLINK)
        raise WiError("invalid_argument", f"“{label}” is a link, not a file." if link else f"“{label}” cannot be read.", hint, USAGE) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise WiError("invalid_argument", f"“{label}” is not a file.", hint, USAGE)
        if info.st_size > REF_BYTES:
            raise WiError("invalid_argument", f"“{label}” is larger than {REF_BYTES // (1024 * 1024)} MB.", "", USAGE)
        with os.fdopen(os.dup(fd), "rb") as f:
            data = f.read(REF_BYTES + 1)
    except OSError:
        raise WiError("invalid_argument", f"“{label}” cannot be read.", hint, USAGE) from None
    finally:
        os.close(fd)
    kind = kind_of(data[:16])
    if not kind or len(data) > REF_BYTES:
        raise WiError("invalid_argument", f"“{label}” is not a PNG, JPEG or WebP image.", hint, USAGE)
    return data, kind, label


def status(env=None):
    cfg = config.load(env)
    if cfg["image_backend"] == "runner":
        return runner_status(cfg)
    url = base_url(cfg)
    try:
        code, _ = request("GET", url + "/system_stats", timeout=3)
        if code == 200:
            return {"backend": "comfyui", "state": "ready", "url": url, "detail": "ComfyUI is answering."}
    except OSError:
        pass
    if cfg["comfyui_start"]:
        return {"backend": "comfyui", "state": "stopped", "url": url, "detail": "ComfyUI is not running. It starts when you make an image."}
    return {"backend": "comfyui", "state": "unconfigured", "url": url, "detail": "ComfyUI is not running and no start command is configured."}


def spawn(argv):
    subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)


def ensure_server(env=None, wait=180, progress=None):
    progress = progress or (lambda text: None)
    cfg, state = config.load(env), status(env)
    if state["state"] == "ready":
        return
    if state["state"] == "unconfigured":
        raise WiError("image_unavailable", "ComfyUI is not running.",
                      f"Start it, or set comfyui_start (a list of command words) in the wi config.\nExpected at {state['url']}.",
                      UNAVAILABLE)
    progress("Starting ComfyUI…")
    try:
        spawn(cfg["comfyui_start"])
    except (OSError, subprocess.SubprocessError):
        raise WiError("image_unavailable", "The configured ComfyUI start command failed.", "Check comfyui_start.", UNAVAILABLE) from None
    deadline = clock() + wait
    while clock() < deadline:
        if status(env)["state"] == "ready":
            return
        sleep(2)
    raise WiError("image_unavailable", f"ComfyUI did not answer within {wait} s.", "Its first start loads models and can be slow; try again.",
                  UNAVAILABLE)


def unload_ollama(cfg):
    """Flux wants most of the card, so ask a resident Ollama model to leave. Ollama may be absent. Returns the names."""
    names = []
    if not cfg["ollama_port"]:
        return names
    url = f"http://127.0.0.1:{cfg['ollama_port']}"
    try:
        _, loaded = call("GET", url + "/api/ps", timeout=3)
        for m in loaded.get("models", []):
            if isinstance(m, dict) and isinstance(m.get("name"), str):
                call("POST", url + "/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=10)
                names.append(m["name"])
    except (OSError, AttributeError):
        pass
    return names


def workflow(preset, prompt, seed, size, names):
    """Load the preset's template and set inputs by node id and key."""
    path = Path(__file__).parent / "workflows" / f"{preset}.json"
    graph = json.loads(path.read_text())
    def put(slot, value):
        graph[slot[0]]["inputs"][slot[1]] = value
    put(PROMPT, prompt)
    put(SEED, seed)
    put(WIDTH, SIZES[size][0])
    put(HEIGHT, SIZES[size][1])
    for key, slots in MODEL_SLOTS[preset].items():
        for slot in slots:
            put(slot, names[key])
    return graph


def summarize(reply):
    """One short, clean sentence from a ComfyUI error body or history status."""
    error = reply.get("error")
    parts = [error.get("message") if isinstance(error, dict) else error]
    for node in (reply.get("node_errors") or {}).values():
        for e in node.get("errors", []) if isinstance(node, dict) else []:
            parts.append(f"{e.get('message', '')} {e.get('details', '')}")
    for msg in (reply.get("status") or {}).get("messages", []):
        if isinstance(msg, list) and len(msg) == 2 and msg[0] == "execution_error" and isinstance(msg[1], dict):
            parts.append(f"{msg[1].get('node_type', '')}: {msg[1].get('exception_message', '')}")
    text = clean(" · ".join(str(p).strip() for p in parts if p), True)
    return text[:300] or "ComfyUI rejected the request."


def safe_name(value, allow_empty=False):
    if not isinstance(value, str) or (not value and not allow_empty) or any(c in value for c in "/\\\0") or ".." in value:
        raise WiError("image_failed", "ComfyUI returned an unexpected file name.", "", 4)
    return value


def wait_for(url, pid, timeout, progress):
    deadline, last = clock() + timeout, ""
    while clock() < deadline:
        try:
            _, hist = call("GET", f"{url}/history/{urllib.parse.quote(pid)}")
            entry = hist.get(pid) if isinstance(hist, dict) else None
            if isinstance(entry, dict):
                if (entry.get("status") or {}).get("status_str") == "error":
                    raise WiError("image_failed", "ComfyUI could not make the image: " + summarize(entry))
                images = [i for node in (entry.get("outputs") or {}).values() if isinstance(node, dict)
                          for i in node.get("images", []) if isinstance(i, dict)]
                if images:
                    return images[0]
                if (entry.get("status") or {}).get("completed"):
                    raise WiError("image_failed", "ComfyUI finished without an image.")
            _, queue = call("GET", url + "/queue")
            now = "Generating…" if queue.get("queue_running") else "Queued"
            if now != last:
                progress(now)
                last = now
        except OSError:
            raise WiError("image_unavailable", "Lost contact with ComfyUI.", "", UNAVAILABLE) from None
        sleep(1)
    raise WiError("image_timeout", f"The image took longer than {timeout} s.", "It may still finish inside ComfyUI.")


def render_once(url, graph, cfg, progress):
    """Queue one graph and fetch its first image: (status, bytes)."""
    code, reply = call("POST", url + "/prompt", {"prompt": graph})
    pid = reply.get("prompt_id") if code == 200 else None
    if not isinstance(pid, str) or not re.fullmatch(r"[0-9A-Za-z-]{1,64}", pid):
        raise WiError("image_failed", "ComfyUI rejected the request: " + summarize(reply))
    progress("Queued")
    image = wait_for(url, pid, cfg["image_timeout"], progress)
    name, sub = safe_name(image.get("filename")), safe_name(image.get("subfolder", ""), True)
    progress("Saving")
    query = urllib.parse.urlencode({"filename": name, "subfolder": sub, "type": "output"})
    return request("GET", f"{url}/view?{query}", timeout=60)


def valid_lora_strength(value):
    return type(value) in (int, float) and 0.05 <= value <= 1.5


def generate(prompt, preset=None, size=None, seed=None, env=None, progress=None, ref=None, strength=None, cancel=None, *,
             steps=None, lora=None, lora_strength=None):
    """One picture. `ref` is a picture to start from (the program only) and `strength` how far to move away from it,
    0 to 1 (default: the preset's). Without a size the picture takes the reference's shape, else it is square.
    `steps` overrides the sampling count for this picture only on runner presets with an explicit step count.
    `lora` selects a local style by its discovery ID. Only a snapshot of that validated file goes to the runner.
    `cancel` is an Event: once set, this request (the program only) gives up its place in the queue or ends its own run."""
    progress = progress or (lambda text: None)
    if not isinstance(prompt, str) or not prompt.strip():
        raise WiError("invalid_argument", "Describe the image to make.", 'For example: wi image "a lighthouse at dusk"', USAGE)
    if len(prompt) > PROMPT_LIMIT:
        raise WiError("invalid_argument", f"The description is longer than {PROMPT_LIMIT} characters.", "", USAGE)
    if "\0" in prompt:
        raise WiError("invalid_argument", "The description holds a character that cannot be used.", "", USAGE)
    cfg = config.load(env)
    names = presets(cfg)
    preset = default_preset(names) if preset is None else resolve_preset(preset, names, edit_presets(cfg))
    if names and preset not in names:
        raise WiError("invalid_argument", f"“{clean(str(preset), True)[:40]}” is not an image preset.", "Presets: " + ", ".join(names), USAGE)
    if size is not None and size not in SIZES:
        raise WiError("invalid_argument", f"Choose a size from {', '.join(SIZES)}.", "", USAGE)
    if lora is not None and (cfg["image_backend"] != "runner" or not isinstance(lora, str) or not LORA_ID.fullmatch(lora)):
        raise WiError("invalid_argument", "Choose a local runner style from the image settings.", "", USAGE)
    if lora_strength is not None and (lora is None or not valid_lora_strength(lora_strength)):
        raise WiError("invalid_argument", "Choose a style and a strength from 0.05 to 1.5.", "", USAGE)
    if steps is not None:
        _with_steps(cfg, preset, ref is not None, steps)  # Reject unsupported requests before opening a file or server.
    if strength is not None and (ref is None or isinstance(strength, bool) or not isinstance(strength, (int, float))
                                 or not STRENGTH[0] <= strength <= STRENGTH[1]):
        raise WiError("invalid_argument", f"The strength is a number from {STRENGTH[0]} to {STRENGTH[1]:g}, with a reference picture.", "", USAGE)
    source = None
    if ref is not None:
        able = with_reference(cfg)
        if preset not in able:
            raise WiError("invalid_argument", f"The preset {clean(str(preset), True)[:40]} cannot start from a reference picture.",
                          "Presets that can: " + (", ".join(able) or "none"), USAGE)
        source = read_reference(ref)
    size = size or (shape_of(source[0]) if source else "square")
    if seed is None:
        seed = random.getrandbits(32)
    config.refuse_if_paused(cfg)
    if cfg["image_backend"] == "runner":
        return generate_runner(cfg, prompt, preset, size, seed, progress, env, source, strength, cancel,
                               steps=steps, lora=lora, lora_strength=lora_strength)
    url, names = base_url(cfg), models(cfg)
    started = clock()
    ensure_server(env, progress=progress)
    if preset == "quality" or not cfg["image_keep_llm"]:
        unload_ollama(cfg)
    graph = workflow(preset, prompt, int(seed), size, names)
    retried = False
    try:
        try:
            code, png = render_once(url, graph, cfg, progress)
        except WiError as e:
            if e.code != "image_failed" or not OOM.search(e.message):
                raise
            retried = True
            progress("Out of memory, freeing the GPU and retrying")
            unload_ollama(cfg)
            call("POST", url + "/free", {"unload_models": True, "free_memory": True})
            try:
                code, png = render_once(url, graph, cfg, progress)
            except WiError as e2:
                if e2.code == "image_failed" and OOM.search(e2.message):
                    raise WiError("image_failed", "The GPU ran out of memory, even after freeing it and retrying.",
                                  "Close other GPU programs, or use the fast preset or a smaller shape.") from None
                raise
    except OSError:
        raise WiError("image_unavailable", "Lost contact with ComfyUI.", "", UNAVAILABLE) from None
    if code != 200 or not png.startswith(b"\x89PNG"):
        raise WiError("image_failed", "ComfyUI did not return a PNG.")
    seconds = round(clock() - started, 1)
    path = save(cfg, png, {"prompt": prompt, "preset": preset, "size": size, "seed": int(seed), "seconds": seconds,
                           "models": {k: v for k, v in names.items() if k in MODEL_SLOTS[preset]}})
    return {"path": path, "prompt": prompt, "preset": preset, "size": size, "width": SIZES[size][0],
            "height": SIZES[size][1], "seed": int(seed), "seconds": seconds, "retried": retried}


def save(cfg, png, meta):
    folder = Path(os.path.expanduser(cfg["image_dir"]))
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = folder / f"{datetime.now():%Y%m%d-%H%M%S}-{meta['seed']}.png"
        for path, data in ((target, png), (target.with_suffix(".json"), (json.dumps(meta, indent=2) + "\n").encode())):
            tmp = path.with_name(path.name + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
    except OSError as e:
        raise WiError("image_failed", f"Could not save the image: {clean(e.strerror or e, True)}.", "Check image_dir.") from None
    return str(target)


def name_of(path):
    return clean(os.path.basename(path), True)[:80]


def runner_files(cfg, preset):
    """A preset's model files: its arguments that are absolute paths."""
    return [a for a in cfg["image_runner_presets"].get(preset, ()) if a.startswith("/")]


def runner_status(cfg):
    """Whether the program and each preset's files are there. Names only, never the full argument lists."""
    names = presets(cfg)
    program, lines, ok = cfg["image_runner"], [], bool(cfg["image_runner"]) and os.access(cfg["image_runner"], os.X_OK)
    inventory, first = {}, default_preset(names)
    for preset in names:
        files = runner_files(cfg, preset)
        missing = [name_of(f) for f in files if not os.path.isfile(f)]
        inventory[preset] = {"configured": True, "default": preset == first, "files": [name_of(f) for f in files], "missing": missing}
        lines.append(f"{preset}{' (default)' if preset == first else ''}: " + ("missing " + ", ".join(missing) if missing
                                                                            else "ready" + (f" ({', '.join(inventory[preset]['files'])})" if files else "")))
    state = ("unconfigured" if not program or not inventory
             else "ready" if ok and not any(p["missing"] for p in inventory.values()) else "incomplete")
    lines.extend(cfg.get("library_notes", []))
    lines = lines or ["No preset is configured (image_runner_presets)."]
    head = ("No image program is configured (image_runner)." if not program else "The image program is not installed."
            if not ok else "The image program runs once per picture and exits; nothing stays loaded.")
    return {"backend": "runner", "state": state, "program": name_of(program), "presets": inventory, "detail": "\n".join([head] + lines)}


def die_with_parent():
    """In the child, before the program starts: end when wi does, so a stopped ask leaves nothing running on the GPU.
    Killed, not asked: sd-cli answers SIGTERM by aborting, and its core is the size of the loaded model."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if LIBC:
        LIBC.prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG


def watcher(progress):
    """Feed it the program's output; it reports the model loading, each sampling step and the decode, once each."""
    state = {"rest": "", "last": ""}
    def feed(text):
        *pieces, state["rest"] = re.split(r"[\r\n]", (state["rest"] + text)[-4000:])
        for piece in pieces:
            step = STEP.search(piece)
            # The current CLI mentions "encoding / decoding" during model setup.
            if step:
                now = f"Step {step[1]} of {step[2]}"
            elif "sample completed in " in piece or re.search(r"decoding \d+ latent", piece):
                now = "Decoding…"
            else:
                now = state["last"] or "Loading the model…"
            if now != state["last"]:
                progress(now)
                state["last"] = now
    return feed


def run_runner(argv, cwd, timeout, progress, note=None, cancel=None, *, lora_fd=None):
    """Run the program in its own process group: (exit status, end of its diagnostics). None means it ran out of time.
    note, if given, is called with the group's id once it runs; cancel, once set, ends it as a kill from outside would."""
    feed, gone = watcher(progress), lambda: bool(cancel and cancel.is_set())
    if gone():
        raise stopped()
    # The pinned sd-cli can skip every incompatible tensor and still save a PNG.
    # For a styled request check its actual application count on either output.
    styled = lora_fd is not None
    expected = str(lora_fd).encode("ascii")
    applied, tail = False, b""
    with tempfile.TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if styled else errors,
                                    cwd=cwd, umask=0o077, pass_fds=(lora_fd,) if styled else (), start_new_session=True, preexec_fn=die_with_parent)
        except (OSError, ValueError):
            raise WiError("image_unavailable", "The image program could not start.", "Check image_runner.", UNAVAILABLE) from None
        deadline, fd, late = clock() + timeout, proc.stdout.fileno(), False
        try:
            note and note(proc.pid)
            while not late and not gone():
                if select.select([fd], [], [], 0.2)[0]:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    if styled:
                        tail += chunk
                        applied = applied or any(match[1] == expected for match in LORA_APPLIED.finditer(tail))
                        tail = tail[-8192:]
                    feed(chunk.decode("utf-8", "replace"))
                late = clock() >= deadline
            while not late and not gone() and proc.poll() is None:         # it closed its output: still bounded by the same deadline
                sleep(0.05)
                late = clock() >= deadline
        finally:                                              # also on Ctrl-C: the group never outlives the request
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            proc.stdout.close()
            proc.wait()
        code = None if late else -signal.SIGKILL if gone() else proc.returncode
        if not styled:
            errors.seek(max(0, os.fstat(errors.fileno()).st_size - 8192))
            tail = errors.read()
        elif code == 0 and not applied:
            raise WiError("image_failed", "The image program did not confirm applying the selected style.",
                          "Check the style's base model or choose another style.")
        elif styled:
            # Do not surface a model's prompt echo as an error.
            tail = b"\n".join(line for line in tail.splitlines() if line.startswith((b"[E]", b"[ERROR]")))
        return code, tail.decode("utf-8", "replace")


def runner_error(code, errors):
    """A typed, plain failure from the program's exit status and what it wrote to stderr."""
    if code is None:
        return WiError("image_timeout", "The image took too long and was stopped.", "Raise image_timeout, or try the fast preset.")
    if found := RUNNER_MISSING.search(errors):
        return WiError("image_unavailable", f"A model file is missing or unreadable: {name_of(found[1]) or 'unnamed'}.",
                       "Check image_runner_presets.", UNAVAILABLE)
    lines = [line.strip() for line in errors.splitlines() if line.strip()]
    line = next((l for l in lines if l.startswith(("[ERROR]", "[E]"))), lines[-1] if lines else "")
    line = clean(re.sub(r"^\[ERROR\]\s*\S+:\d+\s*-\s*|^\[E\]\s*| --- \S+:\d+$", "", line), True)[:200]
    if code == -signal.SIGKILL:
        return stopped()
    how = f"signal {-code}" if code < 0 else f"exit status {code}"
    return WiError("image_failed", f"The image program failed ({how})" + (f": {line}" if line else "."))


def running(env):
    """The file that names the program's process group while a picture is made, or None without a runtime directory."""
    base = asks.folder(env, True)
    return base / "image.pid" if base else None


def stop_runner(cfg, env=None):
    """End a picture being made now. Only a recorded group that is still the image program in its own session is killed."""
    try:
        pid = int(running(env).read_text())
        words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:3]
        if os.fsencode(cfg["image_runner"]) not in words or os.getsid(pid) != pid:
            return False
        os.killpg(pid, signal.SIGKILL)
    except (OSError, ValueError, AttributeError):
        return False
    return True


def take_turn(folder, wait, progress, cancel=None):
    """One picture at a time: a lock on the image folder, held through the returned descriptor. Two would not fit on the card."""
    fd, deadline, said = os.open(folder, os.O_RDONLY | os.O_DIRECTORY), clock() + wait, False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if clock() >= deadline:
                os.close(fd)
                raise WiError("image_busy", "Another image is still being made.", "Try again when it is done.", UNAVAILABLE) from None
            if cancel and cancel.is_set():                    # stopped while waiting: the picture being made is someone else's
                os.close(fd)
                raise stopped() from None
        if not said:
            progress("Waiting for another image…")
            said = True
        sleep(0.2)


@contextmanager
def _staged_style(cfg, preset, ident, folder, cancel):
    """sd-cli resolves /proc/self/fd links and reopens the real path. Give it an anonymous
    snapshot so a library rename cannot change what it loads, even during an OOM retry."""
    if ident is None:
        yield None, None
        return
    from wi.lora import open_adapter, unchanged
    with ExitStack() as stack:
        with open_adapter(cfg, preset, ident) as (style, source):
            try:
                staged = stack.enter_context(tempfile.TemporaryFile(dir=folder))
                size = os.fstat(source).st_size
                try:
                    fcntl.ioctl(staged.fileno(), fcntl.FICLONE, source)
                except (AttributeError, OSError):  # Cross-device, or no reflink support.
                    if shutil.disk_usage(folder).free < size:
                        raise OSError(errno.ENOSPC, "Not enough space")
                    while staged.tell() < size:
                        if cancel and cancel.is_set():
                            raise stopped()
                        chunk = os.pread(source, min(1024 * 1024, size - staged.tell()), staged.tell())
                        if not chunk:
                            raise OSError(errno.EIO, "Incomplete style")
                        staged.write(chunk)
                    staged.flush()
                if not unchanged(style, source) or os.fstat(staged.fileno()).st_size != size:
                    raise WiError("lora_unavailable", "The style changed while loading. Select it again.", "", UNAVAILABLE)
            except OSError:
                raise WiError("lora_unavailable", "Could not prepare the selected style.",
                              "Check the style file and free space in the image folder.", UNAVAILABLE) from None
        yield style, staged.fileno()


def generate_runner(cfg, prompt, preset, size, seed, progress, env=None, source=None, strength=None, cancel=None, *,
                    steps=None, lora=None, lora_strength=None):
    """One picture from the configured program. It writes a hidden temporary PNG in the image folder, renamed when whole."""
    seed, program, fixed = int(seed), cfg["image_runner"], cfg["image_runner_presets"].get(preset)
    if not 0 <= seed < 2 ** 32:
        raise WiError("invalid_argument", "The seed must be between 0 and 4294967295.", "", USAGE)
    if not program or not os.access(program, os.X_OK):
        raise WiError("image_unavailable", "The image program is not installed." if program else "No image program is configured.",
                      "Set image_runner to its absolute path in the wi config.", UNAVAILABLE)
    if not fixed:
        raise WiError("image_unavailable", "No image preset is configured.", "Set image_runner_presets in the wi config.", UNAVAILABLE)
    files = runner_files(cfg, preset)
    if missing := [name_of(f) for f in files if not os.path.isfile(f)]:
        raise WiError("image_unavailable", f"A model file is missing: {', '.join(missing)}.", "Check image_runner_presets.", UNAVAILABLE)
    started = clock()
    folder = Path(os.path.expanduser(cfg["image_dir"]))
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        turn = take_turn(folder, cfg["image_timeout"], progress, cancel)
    except OSError as e:
        raise WiError("image_failed", f"Could not save the image: {clean(e.strerror or e, True)}.", "Check image_dir.") from None
    try:
        with _staged_style(cfg, preset, lora, folder, cancel) as (style, fd):
            return runner_picture(cfg, prompt, preset, size, seed, progress, folder, files, started, running(env), source, strength,
                                  cancel, steps=steps, style=style, lora_fd=fd, lora_strength=lora_strength)
    finally:
        os.close(turn)


def runner_picture(cfg, prompt, preset, size, seed, progress, folder, files, started, mark, source=None, strength=None, cancel=None, *,
                   steps=None, style=None, lora_fd=None, lora_strength=None):
    """The run itself, with the folder's lock held: so the name is free and stays this request's.
    A reference is handed over as a private copy of the bytes that were checked, under a name made here."""
    program, fixed, opts = cfg["image_runner"], cfg["image_runner_presets"][preset], options(cfg, preset)
    stem, n = f"{datetime.now():%Y%m%d-%H%M%S}-{seed}", 1
    target = folder / f"{stem}.png"
    while target.exists() or target.with_suffix(".json").exists():       # same second, same seed: never overwrite
        n += 1
        target = folder / f"{stem}-{n}.png"
    tmp = target.with_name(f".{target.stem}.part.png")
    copy_ = target.with_name(f".{target.stem}.ref{REF_KINDS[source[1]]}") if source else None
    extra = {}
    if source:
        strength = opts["strength"] if strength is None else float(strength)
        extra = {"reference": source[2], **({} if opts["reference"] == "edit" else {"strength": strength})}
    # Strip all inline adapter syntax before composing our sole trusted tag.
    # An inherited /proc descriptor pins the file, and no library path appears in the prompt.
    text, tag, adapter = LORA.sub("", prompt), "", []
    limit = opts["prompt_words"]
    if style:
        weight = style["strength"] if lora_strength is None else float(lora_strength)
        trigger = style["trigger"]
        if trigger and not re.search(r"(?<!\w)" + re.escape(trigger) + r"(?!\w)", text, re.I):
            text = f"{trigger}, {text}"
        if "LoRA tensors have been applied" in text:
            raise WiError("invalid_argument", "Remove the runner status message from the description.", "", USAGE)
        if len(text) > PROMPT_LIMIT or (limit and len(text.split()) > limit):
            raise WiError("invalid_argument", "The description and style trigger exceed this model’s prompt limit.",
                          "Shorten the description or turn off prompt enhancement.", USAGE)
        adapter = ["--lora-model-dir", "/proc/self/fd", "--log-level", "info"]
        tag = f"<lora:{lora_fd}:{weight:g}>"
        extra.update(lora=style["id"], lora_strength=weight, lora_label=style["label"])
    words = len(text.split())
    if limit and words > limit:
        extra["unused_words"] = words - limit
    def note(pid):
        try:
            mark and asks.write(mark, str(pid))
        except OSError:
            pass
    width, height = SIZES[size]
    # Each value is one argument after its flag, so a prompt that starts with "-" or holds quotes or newlines stays a prompt.
    # Reference arguments follow the preset so their step count wins. An explicit override replaces both.
    if steps is not None:
        args = _with_steps(cfg, preset, source is not None, steps)
        extra["steps"] = steps
    else:
        args = fixed + opts["reference_args"] if source else fixed
        # Record the actual preset count separately from a user override.
        if default := sampling_steps(cfg, preset, bool(source)):
            extra["preset_steps"] = default
    if source:
        args.extend(["-r", str(copy_)] if opts["reference"] == "edit" else ["-i", str(copy_), "--strength", f"{strength:g}"])
    argv = [program, *args, *adapter, "-p", tag + text, "-s", str(seed), "-W", str(width), "-H", str(height), "-o", str(tmp)]
    if not cfg["image_keep_llm"]:
        unload_ollama(cfg)
    retried = False
    try:
        if source:
            try:
                with open(os.open(copy_, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
                    f.write(source[0])
            except OSError as e:
                raise WiError("image_failed", f"Could not save the image: {clean(e.strerror or e, True)}.", "Check image_dir.") from None
        code, errors = run_runner(argv, str(folder), cfg["image_timeout"], progress, note, cancel, lora_fd=lora_fd)
        if code and RUNNER_OOM.search(errors):
            retried = True
            progress("Out of memory, freeing the GPU and retrying")
            unload_ollama(cfg)
            sleep(1)
            tmp.unlink(missing_ok=True)
            code, errors = run_runner(argv, str(folder), cfg["image_timeout"], progress, note, cancel, lora_fd=lora_fd)
            if code and RUNNER_OOM.search(errors):
                raise WiError("image_failed", "The GPU ran out of memory, even after freeing it and retrying.",
                              "Close other GPU programs, or use a smaller shape.")
        if code != 0:
            raise runner_error(code, errors)
        try:
            with open(tmp, "rb") as f:
                whole = f.read(8) == b"\x89PNG\r\n\x1a\n"
        except OSError:
            whole = False
        if not whole:
            raise WiError("image_failed", "The image program finished without a picture.")
        seconds = round(clock() - started, 1)
        meta = {"prompt": prompt, "preset": preset, "size": size, "seed": seed, "seconds": seconds, "backend": "runner",
                "models": [name_of(f) for f in files], **extra}
        try:
            os.chmod(tmp, 0o600)
            side = target.with_name(f".{target.stem}.part.json")
            with open(os.open(side, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(json.dumps(meta, indent=2) + "\n")
            side.replace(target.with_suffix(".json"))
            tmp.replace(target)
        except OSError as e:
            raise WiError("image_failed", f"Could not save the image: {clean(e.strerror or e, True)}.", "Check image_dir.") from None
    finally:
        for part in (tmp, target.with_name(f".{target.stem}.part.json"), *([mark] if mark else []), *([copy_] if copy_ else [])):
            part.unlink(missing_ok=True)
    return {"path": str(target), "prompt": prompt, "preset": preset, "size": size, "width": width, "height": height,
            "seed": seed, "seconds": seconds, "retried": retried, **extra}


def unused_note(result):
    """A sentence for a description longer than the preset's text encoder reads, else ""."""
    n = result.get("unused_words")
    return f"The last {n} word{'s were' if n != 1 else ' was'} not used: this preset reads fewer." if n else ""


def launch(argv):
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def open_ui(env=None, progress=None, browser=True):
    """Start ComfyUI if needed and show its page in the default browser."""
    cfg = config.load(env)
    if cfg["image_backend"] == "runner":
        raise WiError("image_unavailable", "There is no web interface: images are made by a program that runs once per picture.",
                      'Make one with: wi image "a lighthouse at dusk"', UNAVAILABLE)
    config.refuse_if_paused(cfg)
    url = status(env)["url"]
    ensure_server(env, progress=progress)
    if not browser:
        return f"ComfyUI is running at {url}."
    try:
        launch(["xdg-open", url])
    except OSError:
        raise WiError("image_failed", "xdg-open could not start.", f"Open {url} yourself.") from None
    return f"Opened ComfyUI at {url}."


def stop(env=None):
    cfg = config.load(env)
    if cfg["image_backend"] == "runner":
        return "Stopped the image being made." if stop_runner(cfg, env) else NO_SERVER
    if not cfg["comfyui_stop"]:
        return "No stop command is configured (comfyui_stop), so ComfyUI was left running."
    try:
        spawn(cfg["comfyui_stop"])
    except (OSError, subprocess.SubprocessError):
        raise WiError("image_failed", "The configured ComfyUI stop command failed.", "Check comfyui_stop.") from None
    return "ComfyUI stopped."


def free(env=None):
    cfg = config.load(env)
    if cfg["image_backend"] == "runner":
        return NO_SERVER
    url = base_url(cfg)
    try:
        code, _ = call("POST", url + "/free", {"unload_models": True, "free_memory": True})
    except OSError:
        raise WiError("image_unavailable", "ComfyUI is not running.", "", UNAVAILABLE) from None
    return "ComfyUI released its models and GPU memory." if code == 200 else "ComfyUI did not accept the request."
