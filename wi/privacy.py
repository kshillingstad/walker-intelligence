"""Local data removal for WI's owner, never an assistant tool.

Preview returns counts and paths without listing private contents. Each selected
group gets a fresh inventory under the writer locks before deletion. Only files
known to WI are unlinked, never an entire configured directory.
"""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import gettempdir
import time

from wi import asks, config, work
from wi.result import WiError

LABELS = {"history": "Chat history, attachments and engine logs",
          "runtime": "Runtime records and temporary files",
          "images": "Generated images and prompt sidecars", "work": "Unchanged work outputs"}
GROUPS = tuple(LABELS)
IMAGE = re.compile(r"[0-9]{8}-[0-9]{6}-(-?[0-9]+)(?:-[0-9]+)?\.json")
ATTACHMENT = re.compile(r"(?:(?:screenshot|clipboard)-[0-9]{6}-[0-9a-f]{6}\.(?:png|jpg|webp|gif)|"
                        r"ses[A-Za-z0-9._-]{1,80}/(?:[a-f0-9]{32}\.(?:png|jpg|webp|gif)|\.[a-f0-9]{8}\.tmp))")
RUN = re.compile(r"[0-9]{8}-[0-9]{6}(?:-[0-9]{1,2})?")
RUNTIME = re.compile(r"(?:(?:ask-|work-)[a-f0-9]{8}|(?:intent-)?[a-f0-9]{20}|asks|answer|desk-front|desk-opened|"
                     r"engine|voice|tmux-builds|tmux-agents|tmux-index)\.json|voice-[a-f0-9]{8}\.wav|tmux-allow-[a-f0-9]{64}|image\.pid")
DIRECT = re.compile(r"direct-[a-f0-9]{16}\.ses[A-Za-z0-9._-]{1,80}")
WORK_TEMP = re.compile(r"work-([0-9a-f]{8})-[a-z0-9_]{8}")
SKIPPED = "Unrecognized, linked or inaccessible files are excluded."


@contextmanager
def _directory(path):
    """Pin every parent in turn. A replaced symlink must never redirect a read or deletion."""
    if not path.is_absolute() or ".." in path.parts or not str(path).isprintable():
        raise OSError
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _file(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise OSError
    return info


def _read(fd, name, size, *, prefix=False):
    expected = _file(fd, name)
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not os.path.samestat(expected, info) or (not prefix and info.st_size > size):
            raise OSError
        return stream.read(size)


def _record(fd, name, limit=4096):
    try:
        return json.loads(_read(fd, name, limit))
    except (OSError, ValueError, RecursionError):
        return None


class _Group:
    def __init__(self, key, path):
        self.key, self.path, self.label = key, path, LABELS[key]
        self.files, self.warnings = {}, set()
        self.extra_path = None

    def add(self, path, info):
        self.files[path] = work.output_signature(info)

    def describe(self):
        paths = str(self.path) + (f"\n{self.extra_path}" if self.extra_path else "")
        return {"label": self.label, "path": paths, "count": len(self.files), "warnings": sorted(self.warnings)}

    def digest(self):
        # An active tmux indexer atomically replaces its one fixed cache every
        # poll. Bind its location, then validate the current inode at unlink.
        records = [(str(p), None if self.key == "runtime" and p.name == "tmux-index.json" else sig)
                   for p, sig in sorted(self.files.items())]
        return hashlib.sha256(json.dumps([self.key, str(self.path), records]).encode()).hexdigest()

    def delete(self):
        removed, dirs = 0, set()
        # Process the output manifest after its files. Keep it on failure so
        # a later retry can still identify the remaining outputs.
        skip = set()
        for path, expected in self.files.items():
            if path in skip:
                continue
            try:
                with _directory(path.parent) as fd:
                    if work.output_signature(_file(fd, path.name)) != expected:
                        raise OSError
                    os.unlink(path.name, dir_fd=fd)
                removed += 1
                if self.key in ("work", "history"):
                    parent = path.parent
                    while parent != self.path:
                        dirs.add(parent)
                        parent = parent.parent
            except OSError:
                if self.key == "work":
                    run = path.relative_to(self.path).parts[0]
                    skip.add(self.path / f".wi-{run}.json")
                elif self.key == "images":
                    skip.add(path.with_suffix(".json"))
                    self.warnings.add("Some image prompts remain. Review the image folder again.")
                elif self.key == "runtime" and path.name == "auth.json":
                    skip.add(path.with_name("opencode.json"))
                    self.warnings.add("An exported login may remain in a temporary work folder.")
        if removed != len(self.files):
            self.warnings.add(f"{self.label}: {len(self.files) - removed} files changed or could not be deleted.")
        # Do not recurse into anything that appeared since the preview.
        for folder in sorted(dirs, reverse=True):
            try:
                with _directory(folder.parent) as fd:
                    os.rmdir(folder.name, dir_fd=fd)
            except OSError:
                pass
        return removed


def _tree(group, root, accept=None):
    """Enumerate only named WI subtrees. No links, special files or mounted volumes."""
    def error(_):
        group.warnings.add(SKIPPED)
    try:
        with _directory(root) as fd:
            device = os.fstat(fd).st_dev
            if device != group.device or os.fstat(fd).st_uid != os.getuid():
                raise OSError
            for base, dirs, files, current in os.fwalk(".", dir_fd=fd, onerror=error):
                for name in list(dirs):
                    info = os.stat(name, dir_fd=current, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_dev != device:
                        dirs.remove(name)
                        error(None)
                for name in files:
                    path = root / base / name
                    try:
                        if accept and not accept(path.relative_to(root)):
                            raise OSError
                        group.add(path, _file(current, name))
                    except OSError:
                        error(None)
    except FileNotFoundError:
        pass
    except (OSError, RecursionError):
        error(None)


def _history(group, fd, default):
    record = _record(fd, "opencode.json", 2 << 20)
    mcp = record.get("mcp") if isinstance(record, dict) else None
    ours = (isinstance(record, dict) and record.get("default_agent") == "assistant"
            and record.get("share") == "disabled" and isinstance(mcp, dict)
            and isinstance(mcp.get("servers"), dict) and "wi" in mcp["servers"])
    if group.path != default and not ours:
        group.warnings.add("Custom engine location could not be verified. No chat files selected.")
        return
    for name in ("serve.log", "opencode.json"):
        if name == "opencode.json" and not ours:
            continue
        try:
            group.add(group.path / name, _file(fd, name))
        except FileNotFoundError:
            pass
        except OSError:
            group.warnings.add(SKIPPED)
    for name in ("data/opencode", "state/opencode", "cache/opencode"):
        _tree(group, group.path / name, lambda p: p.suffix.lower() not in (".safetensors", ".gguf", ".onnx"))
    for name in ("wi-images", "wi-attach"):
        _tree(group, group.path / "cache" / name, lambda p: ATTACHMENT.fullmatch(str(p)))
    _tree(group, group.path / "remote", lambda p: p.suffix == ".json" and asks.SESSION.fullmatch(p.stem))


def _runner_prompt(meta, info):
    """A missing PNG alone is never a reason to delete an arbitrary JSON file."""
    from wi import image
    required = {"backend", "models", "preset", "prompt", "size", "seconds", "seed"}
    style = {"lora", "lora_label", "lora_strength"}
    if style & meta.keys():
        if not (style <= meta.keys() and isinstance(meta["lora"], str) and image.LORA_ID.fullmatch(meta["lora"])
                and image.valid_lora_strength(meta["lora_strength"]) and isinstance(meta["lora_label"], str)
                and 1 <= len(meta["lora_label"]) <= 64 and meta["lora_label"].isprintable()):
            return False
        required |= style
    if "steps" in meta and not (type(meta["steps"]) is int and image.STEPS[0] <= meta["steps"] <= image.STEPS[1]):
        return False
    return (stat.S_IMODE(info.st_mode) == 0o600 and meta.get("backend") == "runner"
            and required <= meta.keys() <= required | {"reference", "strength", "unused_words", "steps"}
            and type(meta["seed"]) is int and meta["seconds"] >= 0
            and config.PRESET.fullmatch(meta["preset"]) and meta["prompt"].strip() and len(meta["prompt"]) <= 6000
            and isinstance(meta["models"], list) and all(isinstance(n, str) and n and "/" not in n for n in meta["models"])
            and isinstance(meta.get("reference", ""), str) and asks.number(meta.get("strength", 0))
            and type(meta.get("unused_words", 0)) is int)


def _images(group, fd):
    names = set(os.listdir(fd))
    for name in sorted(names):
        if not (match := IMAGE.fullmatch(name)):
            continue
        partner = name[:-5] + ".png"
        try:
            meta = _record(fd, name, 256 << 10)
            if not (isinstance(meta, dict) and isinstance(meta.get("prompt"), str)
                    and isinstance(meta.get("preset"), str) and isinstance(meta.get("size"), str) and meta["size"] in config.IMAGE_SIZES
                    and str(meta.get("seed")) == match[1] and isinstance(meta.get("models"), (dict, list))
                    and asks.number(meta.get("seconds"))):
                raise OSError
            side = _file(fd, name)
            if partner not in names and _runner_prompt(meta, side):
                group.add(group.path / name, side)
                continue
            if _read(fd, partner, 8, prefix=True) != b"\x89PNG\r\n\x1a\n":
                raise OSError
            png = _file(fd, partner)
            if png.st_mtime_ns > side.st_mtime_ns:
                raise OSError  # The runner always finishes writing the PNG before writing the sidecar.
            group.add(group.path / partner, png)
            group.add(group.path / name, side)
        except OSError:
            group.warnings.add("Some image prompt files could not be verified and will remain.")
    if len(group.files) != len(names):
        group.warnings.add("Review unmatched or changed pictures and prompt files separately.")


def _outputs(group, fd):
    names = set(os.listdir(fd))
    if any(n.startswith(".wi-") and n.endswith(".json") and n[4:-5] not in names for n in names):
        group.warnings.add("Some work records have no matching folder. Review them separately.")
    for name in sorted(names):
        if not RUN.fullmatch(name):
            continue
        marker, root = f".wi-{name}.json", group.path / name
        data = _record(fd, marker, work.OUTPUT_MARKER_LIMIT)
        files = data.get("files") if isinstance(data, dict) else None
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                    and isinstance(files, dict) and 0 < len(files) <= work.OUTPUT_MARKER_FILES
                    and data.get("version") == 1 and data.get("directory") == [info.st_dev, info.st_ino]
                    and not _file(fd, marker).st_mode & 0o077):
                raise OSError
            found = _Group("work", root)
            found.device = group.device
            _tree(found, root)
            for path, sig in found.files.items():
                if files.get(str(path.relative_to(root))) == sig:
                    group.files[path] = sig
                else:
                    group.warnings.add("Changed or added work files will be kept.")
            group.warnings.update(found.warnings)
            if not found.warnings:
                group.add(group.path / marker, _file(fd, marker))
        except OSError:
            group.warnings.add("Unverified work folders will be kept. Review older outputs separately.")


def _live(data, key="pid_start"):
    return (isinstance(data, dict) and asks.pid_of(data.get("pid")) > 1 and type(data.get(key)) is int
            and asks.alive(data["pid"], data[key]))


def _work_temp(group, fd, name, ident):
    """A crashed sandbox can leave an exported login. Verify its private generated
    config first, so we need never open or parse the credentials themselves."""
    root = group.path / name
    try:
        marker = _record(fd, f"work-{ident}.json")
        if _live(marker):
            return  # The active marker also blocks deletion of its own record.
        with _directory(root) as current:
            info = os.fstat(current)
            if info.st_uid != os.getuid() or info.st_dev != group.device or stat.S_IMODE(info.st_mode) != 0o700:
                raise OSError
            entries = set(os.listdir(current))
            if not entries - {"net"}:  # A previously cleared temporary folder.
                return
            # Startup writes these files before the process record appears.
            if time.time() - info.st_mtime < 60:
                raise OSError
            cfg = _record(current, "opencode.json", 256 << 10)
            agents = cfg.get("agents") if isinstance(cfg, dict) else None
            agent = agents.get(work.AGENT) if isinstance(agents, dict) else None
            if not (isinstance(agent, dict) and agent.get("system") == work.PROMPT
                    and cfg.get("default_agent") == work.AGENT and cfg.get("share") == "disabled"
                    and cfg.get("model") == agent.get("model") and isinstance(cfg.get("model"), dict)):
                raise OSError
            known = {n: _file(current, n) for n in ("auth.json", "opencode.json") if n in entries}
            if "opencode.json" not in known or any(stat.S_IMODE(i.st_mode) != 0o600 for i in known.values()):
                raise OSError
            for child, entry in known.items():
                group.add(root / child, entry)
            if entries - known.keys() - {"net"}:
                group.warnings.add("Review other files in temporary work folders separately.")
    except OSError:
        group.warnings.add("Recent or unverified temporary work folders may still hold exported logins. Review them separately.")


def _runtime(group, fd, jobs):
    for name in sorted(os.listdir(fd)):
        if match := WORK_TEMP.fullmatch(name):
            _work_temp(group, fd, name, match[1])
            continue
        if not RUNTIME.fullmatch(name) and not DIRECT.fullmatch(name):
            continue
        try:
            info = _file(fd, name)
            if info.st_mode & 0o077:
                raise OSError
            if DIRECT.fullmatch(name):
                with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as turn:
                    try:
                        fcntl.flock(turn, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        jobs.add("image generation")
            if name == "engine.json":
                state = _record(fd, name)
                if _live(state):
                    jobs.add("engine")
                elif not isinstance(state, dict) or "pid_start" not in state:
                    jobs.add("unverified engine")
            if name == "voice.json" and _live(_record(fd, name), "start"):
                jobs.add("voice")
            if work.RUN.fullmatch(name) and _live(_record(fd, name)):
                jobs.add("work")
            if name == "image.pid" and (pid := asks.pid_of(_record(fd, name))) > 1 and asks.proc_stat(pid):
                jobs.add("image generation")
            if name in ("asks.json", "tmux-builds.json"):
                data = _record(fd, name, asks.LIMIT)
                if isinstance(data, list) and any(_live(r) for r in data):
                    jobs.add("background tasks")
            group.add(group.path / name, info)
        except OSError:
            group.warnings.add(SKIPPED)
            if name == "engine.json":
                jobs.add("unverified engine")
    _tree(group, group.path / "work-confirm", lambda p: work.TOKEN.fullmatch(p.name))


def _lock(stack, fd, name):
    lock = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
    stack.callback(os.close, lock)
    _file(fd, name)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _runtime_location(env, base):
    # The engine and work records fall back to engine/run when XDG_RUNTIME_DIR
    # is absent. Never follow a link in search of an alternative target.
    if value := env.get("XDG_RUNTIME_DIR"):
        if os.path.isdir(value) and os.access(value, os.W_OK):
            return Path(value) / "wi"  # _directory checks every component before use.
    return base / "run"


def _launcher_fallback(group):
    """The launcher alone uses a second private store without a writable XDG runtime."""
    from wi.launcher import LIMIT
    folder = Path(gettempdir()) / f"wi-{os.getuid()}"
    try:
        with _directory(folder) as fd:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise OSError
            answer = _file(fd, "answer.json")
            if stat.S_IMODE(answer.st_mode) != 0o600:
                raise OSError
            data = _record(fd, "answer.json", LIMIT)
            if not (isinstance(data, dict) and asks.number(data.get("created")) and isinstance(data.get("outcome"), dict)
                    and isinstance(data.get("question"), str) and isinstance(data.get("id"), str)
                    and data.keys() <= {"created", "outcome", "question", "id", "selection"}):
                raise OSError
            group.extra_path = folder / "answer.json"
            group.add(group.extra_path, answer)
            group.warnings.add("Temporary data also includes the launcher answer at the second path shown.")
    except FileNotFoundError:
        pass
    except OSError:
        group.warnings.add(f"Could not verify the temporary launcher answer in {folder}. Review it separately.")


def _scan(env, locks=None):
    cfg = config.load(env)
    if cfg["invalid"] or not env.get("HOME"):
        raise WiError("invalid_config", "A valid WI configuration and home folder are needed to review local data.")
    home = Path(env["HOME"])
    default = Path(env.get("XDG_DATA_HOME") or home / ".local/share") / "wi/engine"
    base = Path(cfg["engine_home"])
    runtime = _runtime_location(env, base)
    groups = {"history": _Group("history", base), "runtime": _Group("runtime", runtime),
              "images": _Group("images", Path(work.expand(cfg["image_dir"], env))),
              "work": _Group("work", Path(work.expand(cfg["work_output_dir"], env)))}
    jobs = set()
    for key in ("runtime", "history", "images", "work"):
        group = groups[key]
        try:
            if group.path in (home, *home.parents) or len(group.path.parts) < 3:
                raise OSError
            with _directory(group.path) as fd:
                info = os.fstat(fd)
                group.device = info.st_dev
                if info.st_uid != os.getuid() or (key in ("runtime", "history") and info.st_mode & 0o077):
                    raise OSError
                if key == "runtime":
                    if locks is not None:
                        for name in ("engine.lock", "asks.lock", "voice.lock", "desk.lock", "tmux-builds.lock"):
                            _lock(locks, fd, name)
                    _runtime(group, fd, jobs)
                    if cfg["tmux_enabled"] and not config.paused(cfg) and group.path / "tmux-index.json" in group.files:
                        group.warnings.add("The tmux index may refill until the indexer stops.")
                elif key == "history":
                    _history(group, fd, default)
                elif key == "images":
                    if locks is not None:
                        held = os.dup(fd)
                        locks.callback(os.close, held)
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    _images(group, fd)
                else:
                    _outputs(group, fd)
        except FileNotFoundError:
            pass
        except BlockingIOError:
            raise WiError("privacy_busy", "WI is busy. Wait for current work to finish and review again.") from None
        except OSError:
            group.warnings.add("Could not verify this location. Check ownership, permissions and links.")
            if key == "runtime":
                jobs.add("unverified runtime")
    if runtime == base / "run":
        _launcher_fallback(groups["runtime"])
    # A custom output path may be nested in an engine store. It must never
    # turn a history-only deletion into removal of saved outputs or settings.
    protected = [groups["work"].path, groups["images"].path, runtime]
    settings = {config.path(env), Path(cfg["instructions_file"])}
    for group in groups.values():
        for path in list(group.files):
            if path in settings or (group.key == "history" and any(root in path.parents for root in protected)):
                del group.files[path]
                group.warnings.add("Overlapping data or settings locations are excluded.")
    return groups, jobs


def preview(env=None):
    """Read-only. Do not start the engine, contact a service or create runtime directories."""
    groups, jobs = _scan(os.environ if env is None else env)
    running = "engine" in jobs
    jobs.discard("engine")
    return {"groups": {k: g.describe() for k, g in groups.items()}, "running": running,
            "busy": "Stop " + ", ".join(sorted(jobs)) + " before deleting." if jobs else "",
            "token": ".".join(groups[k].digest() for k in GROUPS), "warnings": []}


def wipe(groups, token, env=None):
    """Delete only the selected, previewed WI files. A partial deletion is reported, never silently retried."""
    try:
        selected = set(groups)
    except TypeError:
        selected = set()
    parts = token.split(".") if isinstance(token, str) else []
    if (not selected or not selected.issubset(GROUPS) or len(parts) != len(GROUPS)
            or any(not re.fullmatch(r"[a-f0-9]{64}", part) for part in parts)):
        raise WiError("invalid_argument", "Choose what to delete and review the file counts first.")
    with ExitStack() as locks:
        found, jobs = _scan(os.environ if env is None else env, locks)
        if jobs:
            raise WiError("privacy_busy", "Stop the engine and running tasks before deleting WI data.")
        expected = dict(zip(GROUPS, parts))
        if any(expected.get(k) != found[k].digest() for k in selected):
            raise WiError("privacy_changed", "The selection changed. Review the file counts and confirm again.")
        removed = {k: g.delete() for k, g in found.items() if k in selected}
        warnings = [text for k in removed for text in sorted(found[k].warnings)]
        return {"removed": removed, "warnings": warnings}
