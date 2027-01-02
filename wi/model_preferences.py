"""Additional on-device models and loopback forwards saved by the assistant.

The declarative configuration always owns its entries and the default model.
A saved host describes where to find a model. It grants no chat permission.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from wi import config
from wi.result import UNAVAILABLE, USAGE, WiError

FILE, MAX_BYTES, MAX_MODELS = "models.json", 65536, 32
RESERVED = {"local", "on device", "on-device", "on this device", "this device", "ollama (local)"}


def _invalid(message):
    return WiError("invalid_models", message, "", USAGE)


def host_id(label, port):
    """Suggest an ID for a new host. Keep that ID when editing its label."""
    ascii_name = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    key = re.sub("[^a-z0-9]+", "-", ascii_name.lower())[:24].strip("-")
    if config.HOST_ID.fullmatch(key) and key not in config.RESERVED_HOSTS:
        return key
    return f"server-{port}"


valid_tag = config.host_model


def default_label(tag):
    """Use a readable name for the default Qwen MoE quant. Keep other variants distinct."""
    if match := re.fullmatch(r"(?:library/)?qwen(\d+(?:\.\d+)?):(\d+)b-a(\d+)b-q4_k_m(?:-(\d+)k)?", tag, re.I):
        suffix = f" · {match[4]}K" if match[4] else ""
        label = f"Qwen {match[1]} {match[2]}B A{match[3]}B{suffix}"
        if len(label) <= 80:
            return label
    return tag if len(tag) <= 80 else tag[:47] + "…" + tag[-32:]


def _port(port):
    return type(port) is int and 1024 <= port <= 65535


def list_tags(port, backend="ollama"):
    """An explicit inventory request only. Never send a prompt, follow redirects or load a model."""
    from wi import hosts
    if not _port(port) or backend not in ("ollama", "llama.cpp"):
        raise _invalid("Choose Ollama or llama.cpp and a local port between 1024 and 65535.")
    tags = hosts._installed(port, backend)
    if tags is None:
        raise WiError("host_offline", "Could not list models. Check the local server or private tunnel.", "", UNAVAILABLE)
    return sorted(tag for tag in tags if valid_tag(tag))


def _key(tag):
    return tag.lower().removesuffix(":latest")


def _display_key(label):
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def _models(models, ollama=True):
    if not isinstance(models, dict) or len(models) > MAX_MODELS:
        raise _invalid(f"Choose up to {MAX_MODELS} models per server.")
    for tag, label in models.items():
        if not valid_tag(tag):
            raise _invalid("Use the exact model tag without a URL, cloud alias or :local suffix.")
        if not config.host_label(label):
            raise _invalid("Each model needs a display name of 1–80 printable characters.")
    if ollama and len({_key(tag) for tag in models}) != len(models):
        raise _invalid("That Ollama model is already listed. An omitted tag means :latest.")


def _normalize(user):
    if not isinstance(user, dict) or user.keys() - {"local", "hosts", "library", "cache"}:
        raise _invalid("Unknown model setting. Check wi/models.json.")
    cache = user.get("cache", {})
    if (not isinstance(cache, dict) or cache.keys() - {"registry", "ollama_host", "hf_host", "hf_root"} or
            not all(isinstance(v, str) and 0 < len(v) <= 1024 and v.isprintable() for v in cache.values())):
        raise _invalid("Check the model cache settings. Credentials do not belong in this file.")
    library = user.get("library", "")
    if library != "" and (not isinstance(library, str) or not library.isprintable() or len(library) > 2048
                          or not library.startswith("/") or Path(library).parent == Path(library)
                          or ".." in Path(library).parts):
        raise _invalid("Choose an absolute path to a model folder.")
    local, hosts = user.get("local", {}), user.get("hosts", {})
    _models(local)
    if not isinstance(hosts, dict) or len(hosts) > 8:
        raise _invalid("Choose up to eight private servers.")
    ports = set()
    for key, host in hosts.items():
        if not (isinstance(key, str) and config.HOST_ID.fullmatch(key) and key not in config.RESERVED_HOSTS and isinstance(host, dict)):
            raise _invalid("Choose a short server ID starting with a lowercase letter. The IDs local and unavailable are reserved.")
        name = host.get("label", key)
        if not config.host_label(name) or _display_key(name) in RESERVED:
            raise _invalid("Give the private server a distinct display name of 1–80 printable characters.")
        port = host.get("port")
        if not _port(port) or port in ports:
            raise _invalid("Give each server a distinct local port between 1024 and 65535.")
        ports.add(port)
        _models(host.get("models"), host.get("backend", "ollama") == "ollama")
        if not host["models"]:
            raise _invalid("Choose at least one model for each private server.")
    clean = config.engine_hosts(hosts, None)
    if len(clean) != len(hosts):
        raise _invalid("Check the server type and tool permissions for each selected model.")
    result = {"local": dict(local), "hosts": clean}
    if library:
        result["library"] = str(Path(library))
    if cache:
        result["cache"] = dict(cache)
    return result


def _copies(cfg, tags):
    from wi import agent
    return [agent.model_name(cfg, tag) for tag in tags]


def _check(user, cfg):
    """Apply managed constraints after parsing so a conflicting preference can still be edited."""
    if cfg["invalid"]:
        raise _invalid("Fix the WI configuration before changing models.")
    local, hosts = user["local"], user["hosts"]
    declared = cfg["engine_hosts"]
    if len(hosts) + len(declared) > 8:
        raise _invalid("WI supports eight private servers including managed ones.")
    if hosts.keys() & declared.keys():
        raise _invalid("A managed server already has that ID. Choose another name.")
    ports = {cfg["ollama_port"], *(h["port"] for h in declared.values())}
    if any(host["port"] in ports for host in hosts.values()):
        raise _invalid("That port belongs to on-device Ollama or a managed server.")
    labels = {_display_key(h["label"]) for h in declared.values()}
    for host in hosts.values():
        label = _display_key(host["label"])
        if label in labels:
            raise _invalid("Give each private server a distinct display name.")
        labels.add(label)
    if not local:
        return
    declared_tags = {_key(tag) for tag in cfg["engine_models"]}
    extra_tags = {_key(tag) for tag in local}
    if extra_tags & declared_tags:
        raise _invalid("An on-device model with that tag is already configured.")
    copies = {_key(tag) for tag in _copies(cfg, local)}
    if copies & (declared_tags | extra_tags) or extra_tags & {_key(tag) for tag in _copies(cfg, cfg["engine_models"])}:
        raise _invalid("Select the original model instead of a WI context copy.")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid("Remove duplicate entries from wi/models.json.")
    return result


@contextmanager
def _folder(env, create=False):
    """Open each component without following links and pin the directory for the whole edit."""
    env = os.environ if env is None else env
    root = env.get("XDG_CONFIG_HOME") or (os.path.join(env["HOME"], ".config") if env.get("HOME") else "")
    path = Path(root) / "wi"
    if not path.is_absolute() or ".." in path.parts or path / FILE == config.path(env):
        raise _invalid("Choose a separate, absolute WI settings directory.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise _invalid("The WI settings directory must be yours and writable only by you.")
        yield fd
    finally:
        os.close(fd)


def _read(fd):
    try:
        raw = os.open(FILE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY, dir_fd=fd)
    except FileNotFoundError:
        return {"local": {}, "hosts": {}}
    with os.fdopen(raw, "rb") as stream:
        info = os.fstat(raw)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise _invalid("Check wi/models.json. It must be a private file owned by you.")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _invalid("The saved model preferences are too large.")
    try:
        return _normalize(json.loads(data, object_pairs_hook=_unique))
    except (ValueError, RecursionError):
        raise _invalid("Check the JSON in wi/models.json.") from None


def _load(env):
    try:
        with _folder(env) as fd:
            return _read(fd)
    except FileNotFoundError:
        return {"local": {}, "hosts": {}}
    except OSError:
        raise WiError("model_settings", "Could not read wi/models.json. Check its permissions and links.", "", UNAVAILABLE) from None


def inventory(env=None):
    """Offline data for the editor. Keep the source of each entry visible."""
    cfg = config.managed(env)
    user = _load(env)
    managed = {"local": {tag: cfg["engine_model_labels"].get(tag) or tag for tag in cfg["engine_models"]},
               "hosts": cfg["engine_hosts"]}
    warning = ""
    try:
        _check(user, cfg)
    except WiError as e:
        warning = "App model additions are inactive. " + e.message
    return {"managed": managed, "user": user, "port": cfg["ollama_port"], "warning": warning,
            "copies": _copies(cfg, [*managed["local"], *user["local"]])}


def apply(cfg, env):
    """Ignore unusable additions as a unit. A partial merge could silently change destinations."""
    cfg["user_models"] = []
    cfg["model_library"] = ""
    try:
        user = _load(env)
        cfg["model_library"] = user.get("library", "")
        if not cfg.get("model_cache"):
            cfg["model_cache"] = dict(user.get("cache", {}))
        if not user["local"] and not user["hosts"]:
            return
        _check(user, cfg)
    except WiError:
        return
    cfg["user_models"] = list(user["local"])
    cfg["engine_models"].extend(user["local"])
    cfg["engine_model_labels"].update(user["local"])
    cfg["engine_hosts"].update(user["hosts"])


def candidates(env):
    """Scan only the opted-in folder, without changing the engine or contacting Ollama."""
    from wi import gguf_library
    cfg = config.load(env)
    if not cfg["model_library"]:
        return [], []
    entries, notes = gguf_library.scan(Path(cfg["model_library"]))
    known = {_key(tag) for tag in cfg["engine_models"]}
    return [entry for entry in entries if _key(entry["name"]) not in known], notes


def folder_info(env):
    """Details for the folder settings page. Never index model files on a routine config read."""
    from wi import image
    cfg = config.load(env)
    root = cfg["model_library"]
    if not root:
        return [], [], []
    files, notes = candidates(env)
    names = set(cfg["image_runner_presets"])
    available = [image.preset_label(cfg, p) for p in image.presets(cfg) if p not in names]
    if not Path(root).is_dir():
        notes.append("The folder is unavailable. Check the path and drive mount.")
    return files, available, notes + cfg.get("library_notes", [])


def import_candidate(env, user, entry, progress=None, *, expected_sha256=None):
    """Only the explicit Import action registers a file with the local service."""
    from wi import gguf_library
    if user != _load(env) or not user.get("library"):
        raise _invalid("The model list changed. Reopen settings before importing.")
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    if not cfg["ollama_port"]:
        raise _invalid("Set up on-device Ollama before importing a chat model.")
    tag = entry["name"]
    proposed = {**user, "local": {**user["local"], tag: entry["label"]}}
    validate(proposed, env)
    gguf_library.import_file(Path(user["library"]), tag, cfg["ollama_port"], progress=progress, expected_sha256=expected_sha256)
    save(proposed, env, expected=user)


def validate(user, env=None):
    user = _normalize(user)
    _check(user, config.managed(env))
    if len(_encode(user)) > MAX_BYTES:
        raise _invalid("The model list is too large. Remove some entries.")
    return user


def _encode(user):
    return (json.dumps(user, ensure_ascii=False, indent=2) + "\n").encode()


def save(user, env=None, *, expected=None):
    """Replace only user-added models. Omit an entry to remove it. Never alter the managed config."""
    try:
        with _folder(env, create=True) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            current = _read(fd)
            if expected is not None and current != expected:
                raise WiError("model_conflict", "The model list changed. Reopen settings before saving.")
            clean = validate(user, env)
            tmp = f".{FILE}.{os.urandom(12).hex()}"
            raw = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(raw, "wb") as stream:
                    stream.write(_encode(clean))
                    stream.flush()
                    os.fsync(raw)
                os.replace(tmp, FILE, src_dir_fd=fd, dst_dir_fd=fd)
            except Exception:
                os.unlink(tmp, dir_fd=fd)
                raise
            return clean
    except OSError:
        raise WiError("model_settings", "Could not save wi/models.json. Check its permissions and links.", "", UNAVAILABLE) from None
