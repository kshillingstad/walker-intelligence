"""Read-only WI bar state and fixed desktop actions. No GTK dependency."""
import json
import os
import subprocess
from threading import Thread

from wi import asks

MAX_TASKS = 3


def _child_env(env):
    # The bar preloads GTK layer shell. Desktop helpers have their own wrappers.
    return {k: v for k, v in env.items() if k not in ("LD_PRELOAD", "GI_TYPELIB_PATH", "PYTHONPATH")}


def _query(what, env):
    try:
        reply = subprocess.run(["hyprctl", "-j", what], env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=0.25, check=True)
        return json.loads(reply.stdout)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None


def _workspace(env):
    if not env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False, 0
    name = env.get("WI_WORKSPACE") or "assistant-work"
    focused = _query("activeworkspace", env)
    clients = _query("clients", env)
    count = 0
    if isinstance(clients, list):
        for client in clients:
            if not isinstance(client, dict) or client.get("mapped") is False:
                continue
            ws = client.get("workspace")
            if isinstance(ws, dict) and ws.get("name") == name:
                count += 1
    return isinstance(focused, dict) and focused.get("name") == name, count


def snapshot(env=None):
    """One poll for all monitors. Call off the GTK thread. Never start the engine."""
    env = os.environ if env is None else env
    live, waiting, rows = asks.engine_activity(env)
    # The engine orders approvals before running work. Legacy asks have no
    # conversation to open, so they contribute to counts only, as in --activity.
    active = [{k: item[k] for k in ("session", "title", "state", "kind")}
              for item in rows if item["state"] in ("waiting", "running")][:MAX_TASKS]
    total = live + asks.running(env)
    workspace, windows = _workspace(_child_env(env))
    return {"active": active, "running": total - waiting, "waiting": waiting,
            "more": total - len(active), "workspace": workspace, "windows": windows}


def launch(action, session=None, env=None, *, monitor=None, inset=None):
    """Spawn a desktop helper without waiting for the popup or chat to close."""
    env = _child_env(os.environ if env is None else env)
    if action == "session":
        if not isinstance(session, str) or not asks.SESSION.fullmatch(session):
            return False
        argv = ["assistant-open", session]
    elif action == "workspace":
        argv = ["assistant-work"]
    elif action == "chat":
        argv = ["assistant-toggle"]
    elif action == "activity":
        popup = env.get("WI_ACTIVITY", "")
        argv = [popup if os.path.isabs(popup) else "assistant-open"]
        if os.path.isabs(popup):
            if monitor:
                env["WI_ACTIVITY_MONITOR"] = monitor
            if inset:
                env["WI_ACTIVITY_INSET"] = str(inset)
    else:
        return False
    try:
        child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, ValueError):
        return False
    Thread(target=child.wait, daemon=True).start()
    return True
