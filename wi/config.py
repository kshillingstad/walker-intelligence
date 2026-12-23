"""Which reads the user has enabled, and optional local model endpoints. Nothing is on by default."""
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re

from wi.result import USAGE, WiError

GLOB = re.compile(r"[a-z0-9.*-]{1,64}")


def path(env=None):
    env = os.environ if env is None else env
    if env.get("WI_CONFIG"):
        return Path(env["WI_CONFIG"])
    base = env.get("XDG_CONFIG_HOME") or (os.path.join(env["HOME"], ".config") if env.get("HOME") else "")
    return Path(base) / "wi" / "config.json" if base else None


def load(env=None):
    env = os.environ if env is None else env
    data, target = {}, path(env)
    try:
        if target and target.is_file() and target.stat().st_size < 65536:
            data = json.loads(target.read_text())
    except (OSError, ValueError):
        data = {"_invalid": True}
    if not isinstance(data, dict):
        data = {"_invalid": True}
    enabled = data.get("enabled") if isinstance(data.get("enabled"), list) else []
    if env.get("WI_ENABLE") is not None:
        enabled = env["WI_ENABLE"].split(",")
    port = env.get("WI_OLLAMA_PORT") or data.get("ollama_port")
    socket = str(env.get("WI_EMBEDDING_SOCKET") or data.get("embedding_socket") or "")
    if socket and not os.path.isabs(socket):      # Home Manager gives a path relative to the runtime directory
        socket = os.path.join(env.get("XDG_RUNTIME_DIR") or "/nonexistent", socket)
    return {
        "enabled": [g for g in (str(e).strip() for e in enabled) if GLOB.fullmatch(g)],
        "embedding_socket": socket,
        "ollama_port": int(port) if str(port or "").isdigit() and 0 < int(port) < 65536 else None,
        "ollama_model": env.get("WI_OLLAMA_MODEL") or data.get("ollama_model") or "",
        "invalid": bool(data.get("_invalid")),
    }


def enabled(config, name):
    return any(fnmatchcase(name, glob) for glob in config["enabled"])


def change(globs, enable, env=None):
    """Edit the user's own config file. A declaratively managed (read-only) file is left alone."""
    target = path(env)
    if not target:
        raise WiError("no_config_dir", "No configuration directory is available.", "Set XDG_CONFIG_HOME or HOME.", USAGE)
    if bad := [g for g in globs if not GLOB.fullmatch(g)]:
        raise WiError("invalid_argument", f"“{bad[0]}” is not a query name or pattern.", "See wi queries.", USAGE)
    if target.is_symlink() or (target.exists() and not os.access(target, os.W_OK)):
        raise WiError("managed_config", f"{target} is managed declaratively.",
                      "Change programs.walker-intelligence.terminal.enabledQueries instead.", USAGE)
    data = {}
    if target.is_file():
        try:
            data = json.loads(target.read_text())
        except ValueError:
            raise WiError("invalid_config", f"{target} is not valid JSON.", "Fix or remove it.", USAGE) from None
    current = [e for e in data.get("enabled", []) if isinstance(e, str)]
    current = [e for e in current if e not in globs]
    data["enabled"] = current + list(globs) if enable else current
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(target)
    return data["enabled"]
