"""wi status: what works here. Looks at paths and the environment only; starts and probes nothing."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import sys

from wi import __version__, config, registry, render
from wi.result import OK, emit, envelope
from wi.session import Session

TOOLS = ("docker", "systemctl", "journalctl", "git", "ss", "nix", "nix-locate", "zsh")


def is_socket(path):
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def collect(env=None):
    env = os.environ if env is None else env
    cfg, ops = config.load(env), registry.load()
    runtime = env.get("XDG_RUNTIME_DIR") or ""
    socket = cfg["embedding_socket"]
    state = Path(env.get("XDG_STATE_HOME") or Path(env.get("HOME", "/")) / ".local/state") / "desktop-memory"
    enabled = sorted(n for n in ops if config.enabled(cfg, n))
    return {
        "runtime": {"version": __version__, "python": sys.version.split()[0],
                    "config": str(config.path(env) or ""), "config_valid": not cfg["invalid"],
                    "runtime_dir": bool(runtime and os.path.isdir(runtime)),
                    "follow_ups": Session(env).available,
                    "tools": {t: bool(shutil.which(t, path=env.get("PATH", ""))) for t in TOOLS}},
        "queries": {"total": len(ops), "enabled": enabled},
        "source_index": {"state": "not_available", "detail": "Pinned sources arrive with wi ask."},
        "embedding": {"state": "ready" if socket and is_socket(socket) else "not_running" if socket else "not_configured",
                      "socket": socket, "detail": "Socket presence only. No request was sent."},
        "desktop": {"state": "available" if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY") else "not_available",
                    "wayland": bool(env.get("WAYLAND_DISPLAY")), "session_bus": bool(env.get("DBUS_SESSION_BUS_ADDRESS")),
                    "memory_store": state.is_dir()},
        "paused": config.paused(cfg),
        "generation": {"state": "configured" if cfg["ollama_port"] else "not_configured",
                       "port": cfg["ollama_port"], "model": cfg["ollama_model"],
                       "detail": "Not contacted. A model loads only for an explicit --think or --deep request."},
    }


def text(result, style):
    mark = lambda ok: style.paint("●", "green") if ok else style.dim("○")
    r, q = result["runtime"], result["queries"]
    tools = "  ".join((t if ok else style.dim(t + " (missing)")) for t, ok in r["tools"].items())
    lines = [
        render.heading(["wi " + r["version"], "Python " + r["python"]], style), "",
        f"{mark(True)} Runtime       config {r['config'] or 'none'}" + ("" if r["config_valid"] else " (invalid, ignored)"),
        f"{mark(r['follow_ups'])} Follow-ups    " + ("kept in the runtime directory for 10 minutes" if r["follow_ups"]
                                                     else "off: no writable XDG_RUNTIME_DIR"),
        f"{mark(q['enabled'])} Queries       {len(q['enabled'])} of {q['total']} enabled" + (
            "" if q["enabled"] else " · wi queries, then wi enable <name>"),
        f"{mark(False)} Source index  not available yet",
        f"{mark(result['embedding']['state'] == 'ready')} Embedding     " + result["embedding"]["state"].replace("_", " "),
        f"{mark(result['desktop']['state'] == 'available')} Desktop       " + result["desktop"]["state"].replace("_", " "),
        f"{mark(result['generation']['state'] == 'configured')} Generation    " + (
            f"Ollama on port {result['generation']['port']}, not contacted" if result["generation"]["port"] else "not configured"),
        *([f"{mark(False)} Intelligence paused: the local model, images and the agent are off"] if result["paused"] else []),
        "", style.dim("Tools  ") + tools,
    ]
    return "\n".join(lines)


def run(argv, prog="status"):
    p = argparse.ArgumentParser(prog="wi status", description=__doc__)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    result = collect()
    warnings = ["The configuration file could not be read and was ignored."] if not result["runtime"]["config_valid"] else []
    emit(envelope("status", result, warnings), args.json, text(result, render.style_for(sys.stdout)))
    return OK
