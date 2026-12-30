"""Read-only WI bar state and fixed desktop actions. No GTK dependency."""
import json
import os
import subprocess
from threading import Thread

from wi import asks, tmux, tmux_agents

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


def snapshot(env=None, *, agents=None):
    """One poll for all monitors. Call off the GTK thread. Never start the engine."""
    env = os.environ if env is None else env
    live, waiting, rows = asks.engine_activity(env)
    # The engine orders approvals before running work. Legacy asks have no
    # conversation to open, so they contribute to counts only, as in --activity.
    active = [{k: item[k] for k in ("session", "title", "state", "kind")}
              for item in rows if item["state"] in ("waiting", "running")][:MAX_TASKS]
    total = live + asks.running(env)
    child = _child_env(env)
    workspace, windows = _workspace(child)
    data = {"active": active, "running": total - waiting, "waiting": waiting,
            "more": total - len(active), "workspace": workspace, "windows": windows}
    # Terminal bells are advisory. They never become chat approval buttons.
    if agents is None:
        agents = tmux_agents.activity(child)
    if agents:
        data["agent_count"] = sum(row["state"] != "exited" for row in agents)
        data["agent_alerts"] = sum(row["state"] in ("alert", "failed") for row in agents)
    return data


def activity_rows(data):
    """Build the example popup's rows. Terminal labels use only provider and pane ID."""
    chats, recent = [], []
    items = data.get("items")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        state, session = item.get("state"), item.get("session")
        if (state not in ("waiting", "running", "recent") or not isinstance(session, str)
                or not asks.SESSION.fullmatch(session)):
            continue
        title = " ".join(str(item.get("title") or "Chat").split())
        (recent if state == "recent" else chats).append((state, title, "session", session))
    yield from chats
    agents = data.get("agents")
    for item in agents if isinstance(agents, list) else []:
        if not isinstance(item, dict):
            continue
        ref, provider, state = item.get("ref"), item.get("provider"), item.get("state")
        if (not isinstance(ref, str) or not tmux.REF.fullmatch(ref)
                or not isinstance(provider, str) or provider not in tmux_agents.NAMES
                or state not in ("alert", "open", "failed", "exited")):
            continue
        yield state, f"{tmux_agents.NAMES[provider]} · Pane {ref.split(':')[0]}", "agent", ref
    yield from recent


def launch(action, session=None, env=None, *, monitor=None, inset=None):
    """Spawn a desktop helper without waiting for the popup or chat to close."""
    env = _child_env(os.environ if env is None else env)
    if action == "session":
        if not isinstance(session, str) or not asks.SESSION.fullmatch(session):
            return False
        argv = ["assistant-open", session]
    elif action == "agent":
        if not isinstance(session, str) or not tmux.REF.fullmatch(session):
            return False
        argv = ["wi", "tmux", "open", session]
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
