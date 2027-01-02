"""The assistant's engine: a private opencode server owned by wi, and a small client for it.

The server gets its own HOME and XDG directories under `engine_home`, so it can never read the providers or logins of
the user's own opencode. Its only providers are local Ollama and explicitly configured loopback forwards.
The full provider list is checked at startup. Each host conversation needs an explicit grant. The password
is chosen here and handed over in the environment: it is never on a command line, in a log or in any output.

Measured on opencode 2.5.1: Ollama ignores `max_completion_tokens`, so the model sets maxTokensField (one thinking turn
ran to 10,728 tokens without it); `reasoning_effort` reaches the request in the model or selected variant's `body`; a session
created with a title makes no second model call; events are never replayed, so a reader re-reads state after a drop.

Models: every name in `engine_models` is offered under the one local provider through its large-context copy (see
wi.agent.model_name); the first is the default. The list is fixed at startup. The app can restart an idle engine
to apply edits, or `wi engine stop` leaves it stopped until the next ask. A conversation's model is changed with
session.switchModel (POST /api/session/ID/model): measured, the next reply comes from the new model.
"""
import base64
import contextlib
import fcntl
import fnmatch
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

from wi import agent, asks, config, hosts, mcp, work
from wi.render import clean
from wi.result import UNAVAILABLE, USAGE, WiError

PROVIDER, HOST, USER = agent.PROVIDER, "127.0.0.1", "opencode"
AGENTS, KINDS = ("assistant", "errand"), ("chat", "errand")
SESSION = re.compile(r"ses[A-Za-z0-9._-]{1,80}")
MESSAGE = re.compile(r"msg[A-Za-z0-9._-]{1,80}")
REQUEST = re.compile(r"per[A-Za-z0-9._-]{1,80}")
START_WAIT, READY_WAIT, STOP_WAIT, MCP_WAIT, TIMEOUT, STREAM_IDLE, RETRIES = 20, 20, 3.0, 5, 10, 45, 5
REPLY_LIMIT, LINE_LIMIT = 64 * 1024 * 1024, 16 * 1024 * 1024
TEXT_LIMIT, TITLE, PREVIEW, OWN_INSTRUCTIONS, LABEL = 8000, 60, 160, 4000, 40
SHOWN_TEXT, SHOWN_OUTPUT, SHOWN_INPUT = 200_000, 4000, 160
MAX_FILES, MAX_IMAGES, IMAGE_BYTES, PAGE, MAX_PAGES, PRUNE_BATCH = 4, 24, 12 * 1024 * 1024, 200, 10, 200
OUTPUT_TOKENS = agent.OUTPUT_TOKENS
# Every built-in tool opencode would otherwise describe to the model (about 13k tokens). The assistant works through wi's tools.
DENIED = ("read", "edit", "webfetch", "websearch", "subagent", "execute", "search", "skill", "question", "glob", "grep", "list",
          "lsp", "todowrite", "automation_*", "opencode_*", "classify", "generate_*", "shell")
LOCAL_PROBES = ("ollama", "lmstudio", "vllm")
# What an errand may read: where things are, not what the user saw or what the system holds.
ERRAND_READS = ("projects", "desk_list", "calc")
# OpenCode fixes tool permissions at startup. Reject stale grants after an
# upgrade or a change to the user's read policy.
PERMISSION_VERSION = 3
# The server runs with private directories; wi's own tools need the real session back to find the config and the compositor.
SESSION_ENV = ("XDG_RUNTIME_DIR", "HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "WI_CONFIG", "WI_OLLAMA_PORT")
KEPT_ENV = ("PATH", "LANG", "LC_ALL", "TZ")
IMAGES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
WRAPPER = re.compile(r"^\[(?:end of )?untrusted data [0-9a-f]+[^\]\n]*\]\n?", re.M)
# A picture the user attached is kept under the engine's cache and its path follows their words, so the model can name
# it as a reference; the line is taken off again before the words are shown.
ATTACHED = re.compile(r"(?:\n*\[attached picture: [^\]\n]*\])+\s*$")
# The question asked of the conversation's model after a picture was made directly, and its answer. Measured: asking
# for one line gave 24 of 24 right on match or not; asking for a list first gave 1 of 8.
CHECK = ("Check the attached picture against the request it was made from. Do not use any tool.\nRequest: \"\"\"{prompt}\"\"\"\n"
         "Reply with exactly one line: VERDICT: match, VERDICT: partial or VERDICT: mismatch, then a dash and one short sentence naming "
         "what is missing or wrong (or 'everything asked for is there').\nmatch = every requested thing is visible; partial = the main "
         "subject is right but some requested detail is missing or wrong; mismatch = the main subject or a central attribute is wrong.")
VERDICT = re.compile(r"VERDICT:[ \t]*(match|partial|mismatch)\b[ \t]*(?:[-–—:][ \t]*)?([^\n]*)", re.I)
UNCHECKED, CHECK_WAIT, ARGS_BYTES = "Could not check.", 90, 16384
HINT = "Run: wi engine start"
WORK_TOOL, EXTRA_LIMIT = "wi_work", 16000
WORK_RAN = re.compile(r"Ran on [^\n]{1,60} \((?:this device|REMOTE: left this device)\) in [\d.]+ s")
SAVED_IMAGE = re.compile(r"Saved (/[^\n]{1,4000}\.png)(?: \(too large to show inline\))?")
# The watcher that tells the bar a conversation stopped working: its longest life, how long a conversation may take to
# show as working, and how often it looks for itself beside listening to the event stream.
WATCH_LIMIT, WATCH_GRACE, WATCH_STEP = 1800, 5, 5
_children = {}


def down(detail=""):
    return WiError("engine_down", "The assistant engine is not answering." + (" " + detail if detail else ""), HINT, UNAVAILABLE)


def bad(message, hint=""):
    return WiError("invalid_argument", message, hint, USAGE)


def session_id(value):
    if not isinstance(value, str) or not SESSION.fullmatch(value):
        raise bad("That is not a conversation id.", "See: wi chat --help")
    return value


# ---- models

def label_of(cfg, name):
    return clean(cfg["engine_model_labels"].get(name) or "", True)[:LABEL] or clean(name, True)[:LABEL]


def configured(cfg):
    """[{"name" (as installed), "id" (its large-context copy), "label", "default"}], the default first."""
    result = []
    for name in cfg["engine_models"]:
        ident = agent.model_name(cfg, name)
        # Pin user-added models to local inference even if their tag changes after the inventory check.
        # Preserve the IDs of existing managed conversations.
        if name in cfg.get("user_models", ()):
            ident = agent.known(ident) + ":local"
        result.append({"name": name, "id": ident, "label": label_of(cfg, name), "default": not result})
    return result


def route(model):
    """OpenCode keys models by provider and id. :local prevents Ollama following a cloud alias on the host."""
    forwarded_ollama = model.get("host") and model.get("backend", "ollama") == "ollama"
    return model.get("provider", PROVIDER), model["id"] + (":local" if forwarded_ollama else "")


def _efforts(model):
    return [] if model.get("host") else list(agent.reasoning_choices(model["name"]))


def _variants(name):
    """OpenCode 2.5 sets effort on the model reference, not on the prompt."""
    return [{"id": effort, "body": {"reasoning_effort": effort}} for effort in agent.reasoning_choices(name)]


def _model_ref(chosen, effort=""):
    provider, model_id = route(chosen)
    return {"id": model_id, "providerID": provider, **({"variant": effort} if effort else {})}


def host_binding(model):
    """Bind consent to the destination and tool policy shown in the connection prompt."""
    if model.get("host"):
        return (model["name"], model.get("port"), model.get("backend", "ollama"),
                model.get("tools", False), model.get("label"))
    return None


def approved(model, confirmed_host):
    if host_binding(model) != confirmed_host:
        raise WiError("host_confirmation", "The conversation needs a matching model connection.",
                      "Open it in the assistant and confirm the host or choose an on-device model.", UNAVAILABLE)


def models(cfg):
    """Installed models by endpoint. Never pull one or substitute another host."""
    have, blocked = set(), set()
    with contextlib.suppress(OSError, WiError):
        if cfg["ollama_port"]:
            code, tags = agent.call("GET", f"http://{HOST}:{cfg['ollama_port']}/api/tags", timeout=5)
            if code == 200:
                have, blocked = agent.local_tags(tags)
    local = configured(cfg)
    for item in local:
        base = item["name"]
        item["available"] = agent.known(base) in have and agent.known(agent.model_name(cfg, base)).casefold() not in blocked
    listed = local + hosts.models(cfg)
    for item in listed:
        item["efforts"] = _efforts(item)
    return listed


def choose(cfg, name=None):
    """The configured model with this name (default: the first). Anything else is a typed error that lists the choices."""
    listed = configured(cfg)
    if name is not None:
        listed += hosts.configured(cfg)
    if found := next((m for m in listed if name in (None, m["name"])), None):
        return found
    if not listed:
        raise WiError("engine_unavailable", "No model is configured for the assistant.", agent.HINT, UNAVAILABLE)
    raise bad(f"“{clean(str(name), True)[:60]}” is not one of the assistant's models.", "Choose from: " + ", ".join(m["name"] for m in listed))


def named(cfg, raw):
    """Resolve the configured model name and label, including a recognized session effort override."""
    ident = raw.get("id") if isinstance(raw, dict) and isinstance(raw.get("id"), str) else ""
    provider = raw.get("providerID", PROVIDER) if isinstance(raw, dict) else PROVIDER
    found = next((m for m in configured(cfg) + hosts.configured(cfg) if route(m) == (provider, ident)), None)
    if not found and provider != PROVIDER:
        return {"model": "unavailable@" + clean(ident, True)[:128], "model_label": "Host unavailable"}
    result = {"model": found["name"] if found else clean(ident, True)[:128], "model_label": found["label"] if found else clean(ident, True)[:LABEL]}
    if found and raw.get("variant") in _efforts(found):
        result["effort"] = raw["variant"]
    return result


# ---- files and directories

def layout(cfg):
    """Where the server's private world lives. Everything is created 0700 and owned by the user."""
    base = Path(cfg["engine_home"])
    return {"base": base, "home": base / "home", "config": base / "config", "data": base / "data", "state": base / "state",
            "cache": base / "cache", "tmp": base / "tmp", "run": base / "run", "work": base / "work", "images": base / "cache" / "wi-images"}


def prepare(cfg):
    dirs = layout(cfg)
    try:
        dirs["base"].mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in dirs.values():
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise OSError("not a private directory")
            os.chmod(path, 0o700)
    except OSError as e:
        raise WiError("engine_unavailable", f"The engine's folder {dirs['base']} cannot be used: {clean(e.strerror or e, True)}.",
                      "Set engine_home to a folder you own.", UNAVAILABLE) from None
    return dirs


def write_private(target, text):
    """0600 from the first byte, replaced atomically, never through a symlink."""
    tmp = target.with_name(f".{target.name}.{os.urandom(4).hex()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(target)


def state_dir(cfg, env):
    """The runtime directory (gone at logout, like the server); the engine's own run folder without one."""
    return asks.folder(env, create=True) or prepare(cfg)["run"]


def read_state(folder):
    """The recorded server, or None. A file that is not ours, not private or not a local address is ignored."""
    try:
        target = folder / "engine.json"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
            return None
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return None
    ok = (isinstance(data, dict) and data.get("host") == HOST and type(data.get("port")) is int and 0 < data["port"] < 65536
          and isinstance(data.get("password"), str) and data["password"] and type(data.get("pid")) is int and data["pid"] > 1
          and type(data.get("pid_start")) is int)
    return {k: data.get(k) for k in ("host", "port", "password", "pid", "pid_start", "permission_version")} if ok else None


def forget(folder):
    with contextlib.suppress(OSError):
        (folder / "engine.json").unlink()


@contextlib.contextmanager
def locked(folder):
    """One start or stop at a time: the launcher and the app may both ask for the engine in the same moment."""
    fd = os.open(folder / "engine.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# ---- the generated configuration

def instructions(cfg, browser=True, *, rules=(), errand=False):
    """Describe only the agent's tools, fill in monitor aliases, then append the user's own plain text."""
    text = (Path(__file__).with_name("instructions.md")).read_text()
    denied = {"- " + r["action"] for r in rules if r["effect"] == "deny" and r["action"].startswith("wi_")}
    # Each built-in tool has one bullet. The unattended agent must not be told to use chat-only tools.
    text = "\n".join(line for line in text.splitlines() if line.partition(":")[0] not in denied)
    if errand:
        text = "Run this desktop errand unattended. Use only the listed tools. If you cannot do it, say why and stop.\n\n" + text
    # An errand has no way to request web access, even via the desktop.
    text = re.sub(r"(?m)^- You cannot read web pages\..*\n" if cfg["browser_enabled"] and browser and not errand else r"(?m)^- Browser: .*\n", "", text)
    if errand:
        text = re.sub(r"(?m)^- You cannot read web pages\..*", "- You cannot read web pages. To open one, ask the user to start a chat.", text)
    if errand or not cfg.get("tmux_enabled"):
        text = re.sub(r"(?m)^- Tmux: .*\n", "", text)
    names = ", ".join(cfg["desk_monitors"])
    text = text.replace("{monitors}", f"Monitors are named by these aliases: {names}." if names else "Monitors are named by brand or model.")
    try:
        own = Path(cfg["instructions_file"])
        if cfg["instructions_file"] and own.is_file() and own.stat().st_size < 1024 * 1024:
            if extra := clean(own.read_text(errors="replace")).strip()[:OWN_INSTRUCTIONS]:
                text = text.rstrip() + "\n\nThe user's own instructions:\n" + extra
    except OSError:
        pass
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def rule(action, effect):
    return {"action": action, "resource": "*", "effect": effect}


def permission_profile(cfg):
    # An edited endpoint or tool policy makes this server stale, not evidence that it gained
    # an unexpected provider. Check the snapshot before comparing its live providers.
    routes = json.dumps([cfg["ollama_port"], cfg.get("engine_hosts", {})], sort_keys=True).encode()
    return [PERMISSION_VERSION, cfg["browser_enabled"], cfg["tmux_enabled"],
            cfg["tmux_index_enabled"], cfg["tmux_allow_reads"], hashlib.sha256(routes).hexdigest()]


def permissions(writes, reads=None):
    """A read-only tool can still disclose private history. Unattended agents have a smaller allowlist."""
    def read_effect(tool):
        if reads is not None and tool not in reads:
            return "deny"
        return "ask" if tool == "memory_search" else "allow"
    return ([rule(a, "deny") for a in DENIED]
            + [rule("wi_" + t, read_effect(t)) for t in mcp.READ_ONLY]
            + [rule("wi_" + t, writes.get(t, "deny")) for t in mcp.TOOLS if t not in mcp.READ_ONLY])


def browser_rules(act):
    """Every interaction needs a chat decision, including listing tabs. Unknown tools and all errands are denied."""
    from wi import browser
    rules = [rule("browser_*", "deny")]
    if act == "ask":
        rules.extend(rule("browser_" + t, "ask") for t in browser.READ + browser.NAVIGATE + browser.ACT)
    return rules


def browser_entry(env):
    """The browser tools as their own server, so that rules can name them: this wi again, started as `wi browser-mcp`."""
    entry = mcp_entry(env)
    return {**entry, "command": entry["command"][:-1] + ["browser-mcp"]}


def mcp_entry(env):
    """This very wi as the tool server, with the user's real session instead of the server's private directories."""
    entry = mcp.host_config()["mcp"]["servers"]["wi"]
    home = env.get("HOME") or ""
    real = {"HOME": home, "XDG_CONFIG_HOME": env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"),
            "XDG_DATA_HOME": env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"),
            "XDG_STATE_HOME": env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state"),
            "XDG_CACHE_HOME": env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")} if home else {}
    real.update({k: env[k] for k in SESSION_ENV if env.get(k)})
    return {**entry, "environment": {**entry.get("environment", {}), **real, "WI_CHAT_MCP": "1"}}


def opencode_config(cfg, env):
    names = [m["id"] for m in configured(cfg)] or [agent.model_name(cfg)]
    pinned = {"providerID": PROVIDER, "model": names[0]}

    def model(name, *, local=True):
        spec = {"name": name, "capabilities": {"input": ["text", "image"], "output": ["text"]},
                "limit": {"context": cfg["agent_context"], "output": OUTPUT_TOKENS},
                "compatibility": {"maxTokensField": "max_tokens"}, "body": agent.local_model_body(cfg, name)}
        if not local:
            # Some forwarded models reject even a default reasoning effort.
            spec["body"].pop("reasoning_effort")
        elif variants := _variants(name):
            spec["variants"] = variants
        return spec

    def an_agent(description, writes, *, errand=False):
        rules = permissions(writes, ERRAND_READS if errand else None)
        # OpenCode can gate a tool by name, not by the arguments it receives.
        # An unattended errand gets a separate tool that cannot open a URL.
        rules.append(rule("wi_desk_arrange", "allow" if errand else "deny"))
        rules.append(rule("wi_image_settings", "deny" if errand else "ask"))
        if cfg["browser_enabled"]:
            rules += browser_rules(None if errand else "ask")
        if cfg.get("tmux_enabled"):
            from wi import tmux_mcp
            rules.append(rule("tmux_*", "deny"))
            if not errand:
                rules.extend(rule("tmux_" + key, "allow" if tool.read_only and cfg["tmux_allow_reads"] else "ask")
                             for key, tool in tmux_mcp.TOOLS.items() if key != "search" or cfg["tmux_index_enabled"])
        return {"model": pinned, "system": instructions(cfg, errand=errand, rules=rules),
                "description": description, "mode": "primary", "permissions": rules}
    # Work handoffs must never carry these servers. A private chat uses the same rules as an on-device chat
    # only when its model was explicitly configured for tools.
    servers = {"wi": mcp_entry(env), **({"browser": browser_entry(env)} if cfg["browser_enabled"] else {})}
    if cfg.get("tmux_enabled"):
        entry = mcp_entry(env)
        servers["tmux"] = {**entry, "command": entry["command"][:-1] + ["tmux", "mcp"]}
    result = {"$schema": "https://opencode.ai/config.json", "model": pinned, "default_agent": "assistant",
            "update": "disable", "share": "disabled", "snapshots": False, "lsp": False, "formatter": False,
            # Both provider allowlists are needed. OpenCode 2.5 enforces the policies.
            "enabled_providers": [PROVIDER],
            "policies": [{"action": "provider.use", "resource": "*", "effect": "deny"},
                         {"action": "provider.use", "resource": PROVIDER, "effect": "allow"}],
            # Without these opencode looks for model servers on their usual local ports every half minute, 11434 among them.
            "plugins": ["-opencode.provider." + name for name in LOCAL_PROBES],
            "tool_output": {"max_lines": agent.TOOL_LINES, "max_bytes": agent.TOOL_BYTES},
            "providers": {PROVIDER: {"name": "Ollama (local)", "package": "aisdk:@ai-sdk/openai-compatible",
                                     "settings": {"baseURL": f"http://{HOST}:{cfg['ollama_port']}/v1"},
                                     "models": {name: model(name) for name in names}}},
            # Work is asked about every time, so the owner sees the task, the paths and where it would run; an errand never gets it.
            "agents": {"assistant": an_agent("The local assistant", {"desk_act": "ask", "image": "ask", "work": "ask"}),
                       "errand": an_agent("The local assistant, unattended", {}, errand=True),
                       "title": {"disabled": True}},
            "mcp": {"servers": servers}}
    for item in hosts.configured(cfg):
        provider, ident = route(item)
        if provider not in result["providers"]:
            result["enabled_providers"].append(provider)
            result["policies"].append({"action": "provider.use", "resource": provider, "effect": "allow"})
            result["providers"][provider] = {"name": item["host_label"], "package": "aisdk:@ai-sdk/openai-compatible",
                                             "settings": {"baseURL": f"http://{HOST}:{item['port']}/v1"}, "models": {}}
        result["providers"][provider]["models"][ident] = model(ident, local=False)
        if not item["tools"]:
            result["agents"]["chat-only"] = {"mode": "primary", "description": "Chat without tools",
                                             "system": "Answer from the conversation. You cannot use tools or inspect the device.",
                                             "permissions": [rule("*", "deny")]}
    return result


def server_env(cfg, env, password):
    """Nothing inherited but PATH and locale: the server sees only its private directories and the generated config."""
    dirs = layout(cfg)
    out = {k: env[k] for k in KEPT_ENV if env.get(k)}
    out.setdefault("PATH", os.defpath)
    out.update(HOME=str(dirs["home"]), XDG_CONFIG_HOME=str(dirs["config"]), XDG_DATA_HOME=str(dirs["data"]),
               XDG_STATE_HOME=str(dirs["state"]), XDG_CACHE_HOME=str(dirs["cache"]), XDG_RUNTIME_DIR=str(dirs["run"]),
               TMPDIR=str(dirs["tmp"]), OPENCODE_CONFIG=str(dirs["base"] / "opencode.json"), **agent.NO_PROJECT_CONFIG,
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_CLAUDE_CODE="1", OPENCODE_SERVER_PASSWORD=password)
    return out


# ---- HTTP

def call(svc, method, path, body=None, query=None, timeout=TIMEOUT):
    """One request: (status, parsed JSON or {}). A server that does not answer is a typed error with a hint."""
    if query:
        path += "?" + urllib.parse.urlencode(query, doseq=True)
    headers = {"Authorization": "Basic " + base64.b64encode(f"{USER}:{svc['password']}".encode()).decode()}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn = HTTPConnection(svc["host"], svc["port"], timeout=timeout)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        reply = conn.getresponse()
        raw = reply.read(REPLY_LIMIT)
        try:
            return reply.status, json.loads(raw) if raw else {}
        except ValueError:
            return reply.status, {}
    except (OSError, HTTPException):
        raise down() from None
    finally:
        conn.close()


def data_of(reply, kind=list):
    value = reply.get("data") if isinstance(reply, dict) else None
    return value if isinstance(value, kind) else kind()


def offered(svc):
    """The providers the server offers as [(id, base URL)], or None while it is still starting."""
    status, reply = call(svc, "GET", "/api/provider")
    if status != 200:
        return None
    return [(str(p.get("id")), str((p.get("settings") or {}).get("baseURL") or "") if isinstance(p.get("settings"), dict) else "")
            for p in data_of(reply) if isinstance(p, dict)]


def providers(svc):
    return [name for name, _ in offered(svc) or []]


def require_local(svc, port, private=None):
    """Pin the exact loopback addresses. A saved provider login or any extra provider blocks startup."""
    expected = {PROVIDER: f"http://{HOST}:{port}/v1"}
    expected.update({hosts.provider(key, host): f"http://{HOST}:{host['port']}/v1" for key, host in (private or {}).items()})
    listed = offered(svc)
    status, reply = call(svc, "GET", "/api/credential")
    if listed and sorted(listed) == sorted(expected.items()) and status == 200 and isinstance(reply, dict) and reply.get("data") == []:
        return
    raise WiError("engine_not_local", "The engine's providers, addresses or credentials differ from the approved configuration.",
                  "Nothing was sent. Check the configuration and restart the engine.", UNAVAILABLE)


# ---- lifecycle

def ours(state):
    """The recorded process still runs (same start time, so not a recycled pid) and answers to our password."""
    if not asks.alive(state["pid"], state["pid_start"]):
        return False
    try:
        return call(state, "GET", "/api/info", timeout=3)[0] == 200
    except WiError:
        return False


def public(state):
    return {"host": state["host"], "port": state["port"], "password": state["password"], "pid": state["pid"]}


def end(pid, start):
    """Politely, then firmly. Only ever the process recorded with this start time, and the tool servers in its group."""
    def send(sig):
        if not asks.alive(pid, start):
            return False
        try:
            os.killpg(pid, sig) if os.getpgid(pid) == pid else os.kill(pid, sig)
        except OSError:
            return False
        return True
    if not send(signal.SIGTERM):
        return
    deadline = time.monotonic() + STOP_WAIT
    while asks.alive(pid, start) and time.monotonic() < deadline:
        time.sleep(0.05)
    send(signal.SIGKILL)
    if proc := _children.pop(pid, None):
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(STOP_WAIT)


def wait_for(check, seconds, proc=None, step=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (value := check()) is not None:
            return value
        if proc is not None and proc.poll() is not None:
            return None
        time.sleep(step)
    return check()


def listening_port(pid):
    """Find the server's kernel-selected port without capturing process output.

    Linux lists TCP sockets by network namespace. Only trust a loopback
    listener whose inode also appears among this process's open files.
    """
    base = Path("/proc") / str(pid)
    loopback = f"{int.from_bytes(socket.inet_aton(HOST), sys.byteorder):08X}"
    sockets, ports = set(), set()
    try:
        for fd in (base / "fd").iterdir():
            with contextlib.suppress(FileNotFoundError):  # a descriptor closed during the scan
                target = os.readlink(fd)
                if target.startswith("socket:["):
                    sockets.add(target.removeprefix("socket:[").removesuffix("]"))
        if sockets:
            with (base / "net/tcp").open() as table:
                for line in table:
                    fields = line.split()
                    if len(fields) >= 10 and fields[3] == "0A" and fields[9] in sockets:  # TCP_LISTEN
                        address, _, port = fields[1].partition(":")
                        if address != loopback:
                            return None
                        ports.add(int(port, 16))
    except (OSError, ValueError):
        return None
    return ports.pop() if len(ports) == 1 else None


def start(cfg, env, folder, *, defer_model=False):
    ready = agent.available(env)
    if ready["state"] != "ready":
        raise WiError("engine_unavailable", ready["detail"], agent.HINT if ready["state"] == "unconfigured" else "", UNAVAILABLE)
    # Opening a direct image, an alternative model or a private server can work without
    # the local default installed. A chat turn always checks its actual selection.
    if not defer_model and not cfg.get("engine_hosts") and not cfg.get("user_models"):
        agent.ensure_model(cfg, choose(cfg)["name"])
    dirs = prepare(cfg)
    write_private(dirs["base"] / "opencode.json", json.dumps(opencode_config(cfg, env), indent=2) + "\n")
    password = secrets.token_urlsafe(32)
    try:
        proc = subprocess.Popen(["opencode", "serve", "--hostname", HOST, "--port", "0"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=dirs["work"],
                                env=server_env(cfg, env, password), start_new_session=True)
    except OSError as e:
        raise WiError("engine_unavailable", f"opencode could not start: {clean(e.strerror or e, True)}.", "", UNAVAILABLE) from None
    _children[proc.pid] = proc
    stat_ = wait_for(lambda: asks.proc_stat(proc.pid), 2, proc)
    state = {"host": HOST, "port": 0, "password": password, "pid": proc.pid, "pid_start": stat_[1] if stat_ else 0,
             "permission_version": permission_profile(cfg)}

    def fail(error):
        end(state["pid"], state["pid_start"])
        forget(folder)
        return error

    port = wait_for(lambda: listening_port(proc.pid), START_WAIT, proc)
    if not stat_ or not port:
        raise fail(WiError("engine_unavailable", "Could not identify the opencode server's local port.",
                           "Check that opencode can start and its sockets are visible in /proc.", UNAVAILABLE))
    state["port"] = port
    write_private(folder / "engine.json", json.dumps(state) + "\n")
    try:
        # The first answers are an empty list while the location boots; the check below runs on the settled list.
        if not wait_for(lambda: PROVIDER in providers(state) or None, READY_WAIT, proc, 0.1):
            raise WiError("engine_unavailable", "The engine started without the local model.", "Check wi engine models.", UNAVAILABLE)
        require_local(state, cfg["ollama_port"], cfg.get("engine_hosts"))
    except WiError as e:
        raise fail(e) from None
    with contextlib.suppress(WiError):
        Client(public(state), cfg).prune()
    return public(state)


def ensure(env=None, *, image_only=False):
    """Start the engine unless it runs, and return {"host", "port", "password", "pid"} for a Client."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    folder = state_dir(cfg, env)
    with locked(folder):
        if state := read_state(folder):
            if ours(state):
                if state["permission_version"] != permission_profile(cfg):
                    raise WiError("engine_outdated", "Model servers or privacy rules changed. Run wi engine stop, then reopen the assistant.",
                                  "Wait for any active tasks to finish first.", UNAVAILABLE)
                try:
                    require_local(state, cfg["ollama_port"], cfg.get("engine_hosts"))
                except WiError:
                    end(state["pid"], state["pid_start"])
                    forget(folder)
                    raise
                return public(state)
            if asks.alive(state["pid"], state["pid_start"]):
                raise WiError("engine_unverified", "Cannot verify the running engine. Try again when it responds.", "", UNAVAILABLE)
        forget(folder)
        return start(cfg, env, folder, defer_model=image_only)


def stop(env=None):
    """End the recorded server and forget it. True when one was running."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    folder = asks.folder(env) or layout(cfg)["run"]
    if not folder.is_dir():
        return False
    with locked(folder):
        state = read_state(folder)
        running = bool(state) and asks.alive(state["pid"], state["pid_start"])
        if running:
            end(state["pid"], state["pid_start"])
        forget(folder)
        return running


@contextlib.contextmanager
def _model_lock(cfg, *, refresh=False):
    """Exclude a model refresh during dispatch and direct image turns, across WI processes.

    Shared access keeps simultaneous conversations independent. The private engine runtime
    directory exists for the lifetime of the server, including when XDG_RUNTIME_DIR differs.
    """
    try:
        fd = os.open(layout(cfg)["run"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise down("The private runtime directory is unavailable.") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if refresh else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def _idle(state, folder, env):
    """Require positive evidence of idleness. A missing or malformed API response is not an empty list."""
    from wi import bar_processes, direct_activity
    for path, kind in (("/api/session/active", dict), ("/api/permission/request", list)):
        code, reply = call(state, "GET", path)
        if code != 200 or not isinstance(reply, dict) or reply.get("error") or not isinstance(reply.get("data"), kind):
            raise WiError("engine_unverified", "Could not check for active chats. The engine is still running.", "", UNAVAILABLE)
        if reply["data"]:
            return False
    if direct_activity.sessions(env):
        return False
    for path in folder.iterdir():
        if work.RUN.fullmatch(path.name):
            record = bar_processes._record(path)
            if not isinstance(record, dict) or not asks.pid_of(record.get("pid")) or type(record.get("pid_start")) is not int:
                return False
            if asks.alive(record["pid"], record["pid_start"]):
                return False
    return True


def apply_model_changes(env=None):
    """Apply saved model settings to an idle engine. A stopped engine stays stopped.

    Call from a worker. Return True after a restart, False if no restart was needed.
    A busy engine keeps its current jobs and can be refreshed again when idle.
    """
    env = os.environ if env is None else env
    cfg = config.load(env)
    folder = asks.folder(env) or layout(cfg)["run"]
    if not folder.is_dir():
        return False
    busy = WiError("engine_busy", "Models saved. Finish active chats and tasks, then apply the changes again.", "", UNAVAILABLE)
    try:
        with locked(folder):
            state = read_state(folder)
            if not state and not (folder / "engine.json").exists():
                return False
            if state and not asks.alive(state["pid"], state["pid_start"]):
                return False
            if not state or not ours(state):
                raise WiError("engine_unverified", "Could not verify the running engine. Try again when it responds.", "", UNAVAILABLE)
            cfg = config.load(env)
            config.refuse_if_paused(cfg)
            if state["permission_version"] == permission_profile(cfg):
                require_local(state, cfg["ollama_port"], cfg.get("engine_hosts"))
                expected = {route(m): _efforts(m) for m in configured(cfg) + hosts.configured(cfg)}
                if Client(public(state), cfg).catalog() == expected:
                    return False
            with _model_lock(cfg, refresh=True):
                if not _idle(state, folder, env):
                    raise busy
                end(state["pid"], state["pid_start"])
                forget(folder)
                start(cfg, env, folder, defer_model=True)
                return True
    except BlockingIOError:
        raise busy from None
    except OSError:
        raise WiError("engine_unverified", "Could not verify the engine's private files.", "", UNAVAILABLE) from None


def status(env=None):
    """What `wi engine status` shows. Never the password."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    folder = asks.folder(env) or layout(cfg)["run"]
    state = read_state(folder) if folder.is_dir() else None
    running = bool(state) and ours(state)
    listed = models(cfg)
    out = {"state": "running" if running else "stopped", "home": cfg["engine_home"], "model": listed[0]["id"] if listed else agent.model_name(cfg),
           "provider": PROVIDER, "models": listed}
    if running:
        out.update(port=state["port"], pid=state["pid"], providers=providers(state))
        catalog = {}
        with contextlib.suppress(WiError):             # started before the list was edited: it serves the old one until stopped
            catalog = Client(public(state), cfg).catalog()
            out["restart"] = state["permission_version"] != permission_profile(cfg) or catalog != {route(m): m["efforts"] for m in listed}
        for item in listed:
            item["efforts"] = catalog.get(route(item), [])
    return out


def identity(env=None):
    """(pid, port) of the recorded server, or None. A window compares it with its client's to see a restart underneath it."""
    env = os.environ if env is None else env
    folder = asks.folder(env) or layout(config.load(env))["run"]
    state = read_state(folder) if folder.is_dir() else None
    return (state["pid"], state["port"]) if state else None


def capabilities(env=None):
    """What the assistant can do, read from the configuration the engine is generated from, never from a model:
    {"models", "work_models", "presets": [{"name", "reference", "default"}], "tools": [{"name", "about", "effect": allow | ask}],
    "approval", "browser", "places": {"conversations", "pictures", "work"}}. A denied tool is not listed."""
    from wi import browser, image
    env = os.environ if env is None else env
    cfg = config.load(env)
    rules = opencode_config(cfg, env)["agents"]["assistant"]["permissions"]

    def effect(name):                                   # the last matching rule wins; a tool with no rule would run
        return ([r["effect"] for r in rules if fnmatch.fnmatchcase(name, r["action"])] or ["allow"])[-1]
    served = [("wi_" + n, t) for n, t in mcp.TOOLS.items()] + ([("browser_" + n, t) for n, t in browser.TOOLS.items()] if cfg["browser_enabled"] else [])
    if cfg.get("tmux_enabled"):
        from wi import tmux_mcp
        served.extend(("tmux_" + n, t) for n, t in tmux_mcp.TOOLS.items())
    served.append(("wi_image_settings", mcp.settings_tool()))
    names, able = image.presets(cfg), image.with_reference(cfg)
    return {"models": models(cfg), "work_models": work.listing(env), "approval": cfg["assistant_approval"], "browser": cfg["browser_enabled"],
            "presets": [{"name": n, "reference": n in able, "default": n == image.default_preset(names)} for n in names],
            "tools": [{"name": name, "about": re.split(r"(?<!e\.g)\. ", clean(t.description, True))[0].rstrip(".")[:200], "effect": effect(name)}
                      for name, t in served if effect(name) != "deny"],
            "places": {"conversations": cfg["engine_home"], "pictures": os.path.expanduser(cfg["image_dir"]),
                       "work": work.expand(cfg["work_output_dir"], env)}}


def work_report(text, cfg, env=None):
    """A finished work step's result for display: {"ran": its first line as the tool wrote it, "steps", "files", "folder"}.
    The list of files is text, and the app opens what is in it: only a regular file under work_output_dir, named by its
    real path, is kept."""
    env = os.environ if env is None else env
    head = text.split("\n", 1)[0]
    body, found, listed = text.rpartition("\n\nFiles written:\n")
    _, stepped, steps = (body if found else text).rpartition("\n\nSteps:\n")
    root, files = os.path.realpath(work.expand(cfg["work_output_dir"], env)), []
    for line in listed.split("\n")[:work.MAX_WRITTEN] if found else []:
        if os.path.isabs(line) and line.isprintable() and os.path.realpath(line) == line and work.inside(line, root) and line != root and os.path.isfile(line):
            files.append(line)
    return {"ran": head if WORK_RAN.fullmatch(head) else "", "files": files,
            "steps": [clean(s[2:], True)[:work.STEP_LIMIT] for s in steps.split("\n\n", 1)[0].split("\n") if s.startswith("- ")][:12] if stepped else [],
            "folder": os.path.join(root, os.path.relpath(files[0], root).split(os.sep)[0]) if files and os.sep in os.path.relpath(files[0], root) else ""}


def saved_picture(text, cfg):
    """Only wi_image's own PNG output can stand in for an omitted inline picture. Both image backends write
    directly into image_dir. Never follow a link or open another directory named by a tool result."""
    match = SAVED_IMAGE.fullmatch(text.partition("\n")[0])
    folder = os.path.normpath(os.path.expanduser(cfg["image_dir"]))
    if not match or not match[1].isprintable() or os.path.dirname(match[1]) != folder:
        return ""
    path = os.path.join(os.path.realpath(folder), os.path.basename(match[1]))
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_size <= IMAGE_BYTES and sniff(os.read(fd, 16)) == "image/png":
                return path
        finally:
            os.close(fd)
    except (OSError, ValueError):
        pass
    return ""


def connect(env=None, *, image_only=False):
    """ensure() and a Client for it."""
    env = os.environ if env is None else env
    return Client(ensure(env, image_only=image_only), config.load(env), env)


def watch(ident, env=None, limit=WATCH_LIMIT, grace=WATCH_GRACE, step=WATCH_STEP):
    """Wait until the conversation stops working, the engine goes or `limit` passes, then run the change hook once.

    One watcher per conversation: a second one returns False at once. The engine is never started from here."""
    env = os.environ if env is None else env
    cfg, folder = config.load(env), asks.folder(env)
    try:
        lock = os.open(folder / f"watch-{session_id(ident)}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except (OSError, TypeError):
        return False
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        state, done, seen, began = read_state(folder), threading.Event(), [], time.monotonic()
        if state:
            client = Client(public(state), cfg)

            def on(event):
                kind, mine = event.get("type"), event.get("session") == ident
                if kind == "running" and mine or kind == "sync" and ident in event["running"]:
                    seen.append(True)
                elif kind == "down" or kind == "idle" and mine or kind == "sync" and seen:
                    done.set()
            threading.Thread(target=client.events, args=(on,), daemon=True).start()
            while not done.wait(step) and time.monotonic() - began < limit and asks.alive(state["pid"], state["pid_start"]):
                try:                                    # events are never replayed: look as well as listen
                    if ident in client.running():
                        seen.append(True)
                    elif seen or time.monotonic() - began >= grace:
                        break
                except WiError:
                    break
            client.close()
        with contextlib.suppress(OSError):
            os.unlink(folder / f"watch-{ident}.lock")
    finally:
        os.close(lock)
    asks.changed(env)
    return True


# ---- text made safe for display

def title_of(text):
    line = clean(text, True)
    return (line[:TITLE - 1] + "…" if len(line) > TITLE else line) or "New conversation"


def summary(value):
    """A tool's arguments on one short line."""
    if isinstance(value, dict):
        value = ", ".join(f"{k}={v if isinstance(v, (str, int, float, bool)) else json.dumps(v)}" for k, v in value.items())
    line = clean(value if isinstance(value, str) else "", True)
    return line[:SHOWN_INPUT - 1] + "…" if len(line) > SHOWN_INPUT else line


def image_recipe(given, cfg, ident):
    """A tool's full, checked settings for the refine strip. Never reconstruct the prompt from summary()."""
    from wi.image import LORA_ID
    try:
        recipe = mcp.check(mcp.TOOLS["image"], given)
        if "preset" in recipe:
            recipe["preset"] = mcp.canonical_preset(cfg, recipe["preset"])
    except WiError:
        return {}
    if ("preset" in recipe and not config.PRESET.fullmatch(recipe["preset"])
            or "lora" in recipe and not LORA_ID.fullmatch(recipe["lora"])
            or "lora_strength" in recipe and "lora" not in recipe
            or "strength" in recipe and "reference" not in recipe):
        return {}
    recipe["prompt"] = clean(recipe["prompt"].strip(), keep_tabs=True)
    if not recipe["prompt"]:
        return {}
    if size := mcp.image_size(recipe):
        recipe["size"] = size
    if "reason" in recipe:
        recipe["reason"] = clean(recipe["reason"], True)[:220]
    if ref := recipe.pop("reference", None):
        # A previous reference is a proposed input, never permission to reuse
        # an arbitrary path or an attachment cached for another conversation.
        recipe["had_reference"] = True
        with contextlib.suppress(WiError, OSError, ValueError):
            path = mcp.own_picture(ref, cfg)
            folders = (os.path.expanduser(cfg["image_dir"]), layout(cfg)["images"] / session_id(ident),
                       layout(cfg)["cache"] / "wi-attach" / ident)
            if (os.path.dirname(path) in {os.path.realpath(folder) for folder in folders}
                    and path.isprintable() and os.path.isfile(path)):
                recipe["reference"] = path
    return recipe


def rendered_recipe(recipe, text):
    """Fill in defaults the image runner actually used. Result text never supplies paths or a style ID."""
    from wi.image import STEPS, STRENGTH, valid_lora_strength
    lines = text.splitlines()
    if len(lines) < 2 or not SAVED_IMAGE.fullmatch(lines[0]):
        return recipe
    made = re.fullmatch(r"([a-z][a-z0-9_-]{0,31}), (\d{1,5})×(\d{1,5}), (\d{1,9}(?:\.\d{1,6})?) s, seed (\d{1,10})", lines[1])
    if not made or int(made[5]) >= 2**32:
        return recipe
    result = dict(recipe, preset=made[1], width=int(made[2]), height=int(made[3]), seed=int(made[5]), seconds=float(made[4]))
    for name, dims in config.IMAGE_SIZES.items():
        if dims == (result["width"], result["height"]):
            result["size"] = name
    for line in lines[2:]:
        if steps := re.fullmatch(r"steps ([1-9]\d?)", line):
            if STEPS[0] <= int(steps[1]) <= STEPS[1]:
                result["steps"] = int(steps[1])
        if source := re.fullmatch(r"from .+, strength (\d(?:\.\d{1,10})?)", line):
            if recipe.get("had_reference") and STRENGTH[0] <= float(source[1]) <= STRENGTH[1]:
                result.setdefault("strength", float(source[1]))
        if style := re.fullmatch(r"LoRA ([0-9a-f]{16}), weight (\d(?:\.\d{1,10})?)", line):
            if style[1] == recipe.get("lora") and valid_lora_strength(weight := float(style[2])):
                result.setdefault("lora_strength", weight)
    return result


def shown(value, limit=SHOWN_TEXT, *, markdown=False):
    # Copied answers need the original indentation, including Makefile tabs.
    text = clean(value if isinstance(value, str) else "", keep_tabs=markdown)
    if not markdown:
        text = text.strip()
    return text[:limit - 1] + "…" if len(text) > limit else text


def seconds(value):
    return value / 1000 if asks.number(value) else 0


def error_text(value):
    value = value if isinstance(value, dict) else {}
    return shown(value.get("message") or value.get("type") or "", 400)


def sniff(head):
    """The image type from the first bytes; a file's name says nothing."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return ""


def verdict(text):
    """{"verdict": match | partial | mismatch | unchecked, "reason"} from the model's answer to CHECK: the last verdict
    line it wrote. Only those three words count; anything else is "unchecked"."""
    found = VERDICT.findall(text if isinstance(text, str) else "")
    if not found:
        return {"verdict": "unchecked", "reason": UNCHECKED}
    return {"verdict": found[-1][0].lower(), "reason": clean(found[-1][1], True)[:200]}


def attachment(path, limit):
    """{"uri", "name"} for a picture the user chose: a regular file of an allowed type under the size cap."""
    raw, kind, label = picture(path, limit)
    return {"uri": f"data:{kind};base64,{base64.b64encode(raw).decode()}", "name": label}


def picture(path, limit):
    """(bytes, type, name) of a picture the user chose."""
    label = clean(os.path.basename(str(path)), True)[:80] or "image"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except (OSError, ValueError, TypeError):
        raise bad(f"“{label}” cannot be read.", "Attach an existing image file.") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise bad(f"“{label}” is not a file.")
        if info.st_size > limit:
            raise bad(f"“{label}” is larger than {limit // 1024} KB.", "Set chat_attach_bytes to allow larger pictures.")
        with os.fdopen(os.dup(fd), "rb") as f:
            raw = f.read(limit + 1)
    finally:
        os.close(fd)
    kind = sniff(raw[:16])
    if not kind or len(raw) > limit:
        raise bad(f"“{label}” is not a PNG, JPEG, WebP or GIF image.")
    return raw, kind, label


GARBLED = re.compile(r"\s*XML syntax error on line \d+: element <[\w.-]+> closed by </[\w.-]+>\s*")


def recovered(messages):
    """Drop the model server's "XML syntax error" lines for tool calls that came out garbled and were then retried.

    A thinking model writes a broken call now and then; opencode asks again and the turn carries on. The line is noise
    once something follows it, so only one that ends the conversation, where nothing recovered, is kept.
    """
    def noise(part):
        return part.get("type") in ("text", "error") and bool(GARBLED.fullmatch(part.get("text") or ""))
    last = max((i for i, m in enumerate(messages) if m.get("role") != "user"), default=-1)
    out = []
    for i, m in enumerate(messages):
        parts = m.get("parts") or []
        if m.get("role") != "user" and any(noise(p) for p in parts) and not (i == last and all(noise(p) for p in parts)):
            parts = [p for p in parts if not noise(p)]
            if not parts:
                continue
            m = {**m, "parts": parts}
        out.append(m)
    return out


class Client:
    """Conversations on the engine. Every method raises WiError; `engine_down` means the server is gone.

    Ids are opencode's (ses…, msg…, per…); times are seconds since the epoch. Text handed back is cleaned of control
    sequences and is plain text: never markup, never a command.
    """

    def __init__(self, svc, cfg, env=None):
        self.svc, self.cfg, self.env = svc, cfg, env
        self.images, self.attached = layout(cfg)["images"], layout(cfg)["cache"] / "wi-attach"
        self.previews, self.tools, self.stream, self.closed = {}, {}, None, threading.Event()

    def call(self, method, path, body=None, query=None, timeout=TIMEOUT, expect=(200, 204)):
        with _model_lock(self.cfg) if method == "POST" and self.svc.get("pid") else contextlib.nullcontext():
            code, reply = call(self.svc, method, path, body, query, timeout)
        if code == 404:
            raise WiError("not_found", "That conversation no longer exists.", "", USAGE)
        if code not in expect:
            detail = shown(reply.get("message") if isinstance(reply, dict) else "", 200)
            raise WiError("engine_failed", f"The engine refused the request ({code})." + (" " + detail if detail else ""))
        return reply

    # -- models

    def _refuse_if_paused(self):
        """A window can stay connected while the pause marker or its configured path changes."""
        config.refuse_if_paused(config.load(self.env) if self.env is not None else self.cfg)

    @contextlib.contextmanager
    def _routing(self):
        """OpenCode chooses the provider from the session, not the prompt. Serialize changes and dispatch
        across WI clients using the private engine directory, including when the CLI and app run together."""
        local = self.cfg.get("engine_models", ())
        if not self.cfg.get("engine_hosts") and len(local) <= 1 and not any(map(agent.reasoning_choices, local)):
            yield
            return
        fd = os.open(self.cfg["engine_home"], os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def catalog(self):
        """Map each served route to the exact effort overrides advertised by this engine."""
        result = {}
        for m in data_of(self.call("GET", "/api/model")):
            if not isinstance(m, dict) or not isinstance(m.get("providerID"), str) or not isinstance(m.get("id"), str):
                continue
            variants = m.get("variants")
            expected = _variants(m["id"]) if m["providerID"] == PROVIDER and isinstance(variants, list) else []
            result[m["providerID"], m["id"]] = [v["id"] for v in expected if v in variants]
        return result

    def served(self):
        """The provider and model pairs the running server was started with."""
        return set(self.catalog())

    def models(self):
        """Offer only installed models that the running server knows at this exact endpoint."""
        served = self.catalog()
        return [{**m, "available": m["available"] and route(m) in served,
                 "efforts": served.get(route(m), []),
                 "note": ("" if route(m) in served else "restart the engine") if m["available"] else m.get("note") or "not installed"}
                for m in models(self.cfg)]

    def _verify_host(self, chosen, confirmed_host):
        approved(chosen, confirmed_host)
        if self.env is not None and chosen["name"] in self.cfg.get("user_models", ()) and chosen not in configured(config.load(self.env)):
            raise WiError("engine_stale", "This on-device model changed. Choose a model again.", "", UNAVAILABLE)
        if chosen.get("host"):
            # The app can outlive a configuration switch. Never reuse an old connection for a changed endpoint.
            if self.env is not None and chosen not in hosts.configured(config.load(self.env)):
                raise WiError("engine_stale", "The host configuration changed. Reopen the assistant.", "", UNAVAILABLE)
            require_local(self.svc, self.cfg["ollama_port"], self.cfg["engine_hosts"])
            if not hosts.reachable(chosen):
                raise WiError("host_offline", f"{chosen['label']} is unavailable.", "Check the private connection or choose a local model.", UNAVAILABLE)

    def _verify_selection(self, chosen, confirmed_host, effort):
        if effort != "" and effort not in _efforts(chosen):
            raise bad("This model does not offer that reasoning effort.")
        self._verify_host(chosen, confirmed_host)
        served = self.catalog()
        if route(chosen) not in served:
            raise WiError("engine_stale", f"The engine was started before {chosen['label']} was one of its models.", "Run: wi engine stop", UNAVAILABLE)
        if effort and effort not in served[route(chosen)]:
            raise WiError("engine_stale", "The running engine does not offer that reasoning effort.", "Apply model changes when idle.", UNAVAILABLE)

    def use(self, name=None, confirmed_host=None, *, image_only=False, effort=""):
        """Only the on-device Ollama may create a context copy. A host receives inference requests only."""
        self._refuse_if_paused()
        chosen = choose(self.cfg, name)
        self._verify_selection(chosen, confirmed_host, effort)
        if not image_only and not chosen.get("host"):
            agent.ensure_model(self.cfg, chosen["name"])
        return chosen

    def set_effort(self, ident, effort):
        """Change only an idle local chat's reasoning variant. An empty string restores the model default."""
        self._refuse_if_paused()
        with self._routing():
            before = self.get(ident)
            if before["running"]:
                raise bad("Wait for this conversation to finish before changing effort.")
            if before["provider"] != PROVIDER or before["kind"] != "chat" or before["agent"] != "assistant":
                raise bad("Reasoning effort is available only for on-device chats.")
            chosen = choose(self.cfg, before["model"])
            if route(chosen) != (PROVIDER, before["model_id"]):
                raise WiError("engine_stale", "This conversation's model is no longer configured.", "Select a model again.", UNAVAILABLE)
            self._verify_selection(chosen, None, effort)
            self._select(ident, chosen, "assistant", effort)
            return {"effort": effort}

    def switch_model(self, ident, name, *, confirmed_host=None):
        """Pin both the provider and the tool policy, then verify what the engine actually selected."""
        chosen = self.use(name, confirmed_host)
        with self._routing():
            return self._switch(ident, chosen)

    def _switch(self, ident, chosen):
        before = self.get(ident)
        if before["running"]:
            raise bad("Wait for this conversation to finish before switching models.")
        if chosen.get("host") and before["kind"] == "errand":
            raise bad("Unattended errands stay on this device.")
        desired = "errand" if before["kind"] == "errand" else "assistant" if chosen.get("tools", True) else "chat-only"
        if before["agent"] != desired:
            self.call("POST", f"/api/session/{ident}/agent", {"agent": desired})
        now = self._select(ident, chosen, desired, "")
        return {"model": now["model"], "model_label": now["model_label"]}

    def _select(self, ident, chosen, desired, effort):
        self._refuse_if_paused()
        self.call("POST", f"/api/session/{ident}/model", {"model": _model_ref(chosen, effort)})
        now = self.get(ident, expected_effort=effort)
        if (now["provider"], now["model_id"], now["agent"]) != (*route(chosen), desired):
            raise WiError("engine_failed", "The engine did not select the requested model and tools.", "Restart it if the model list was edited: wi engine stop")
        return now

    # -- conversations

    def session(self, raw, running=()):
        meta, when = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}, raw.get("time") if isinstance(raw.get("time"), dict) else {}
        place = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        return {"id": raw["id"], "title": shown(raw.get("title"), 200).replace("\n", " ") or "New conversation",
                "updated": seconds(when.get("updated")), "preview": "", "running": raw["id"] in running,
                "directory": place.get("directory") if isinstance(place.get("directory"), str) else "",
                "kind": meta.get("kind") if meta.get("kind") in KINDS else "chat", **named(self.cfg, raw.get("model")),
                "remote": bool(self.remote_calls(raw["id"]))}       # a work run of this conversation went to a remote model

    def running(self):
        """Ids of the conversations working right now (one waiting for a permission counts)."""
        return sorted(k for k in data_of(self.call("GET", "/api/session/active"), dict) if SESSION.fullmatch(k))

    def preview(self, ident):
        """The start of the last answer, for the list. Read with a small limit: a listing repeats attached pictures."""
        reply = self.call("GET", f"/api/session/{session_id(ident)}/message", query={"type": "assistant", "order": "desc", "limit": 3})
        for message in data_of(reply):
            parts = message.get("content") if isinstance(message, dict) and isinstance(message.get("content"), list) else []
            text = " ".join(p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str))
            if line := clean(text, True):
                return line[:PREVIEW - 1] + "…" if len(line) > PREVIEW else line
        return ""

    def sessions(self, limit=50, search=""):
        """Newest first: [{"id", "title", "updated", "preview", "running", "directory", "kind", "model", "model_label"}].
        `model` is the configured name the conversation is on. `search` matches titles."""
        query = {"limit": max(1, min(int(limit), PAGE)), "order": "desc"}
        if search := clean(search, True)[:200]:
            query["search"] = search
        listed, running = data_of(self.call("GET", "/api/session", query=query)), self.running()
        out = []
        for raw in listed:
            if not (isinstance(raw, dict) and isinstance(raw.get("id"), str) and SESSION.fullmatch(raw["id"])) or raw.get("parentID"):
                continue
            item = self.session(raw, running)
            key = (item["id"], item["updated"])
            if item["running"] or key not in self.previews:         # an answer still being written is read every time
                if len(self.previews) > 2000:
                    self.previews.clear()
                self.previews[key] = self.preview(item["id"])
            item["preview"] = self.previews[key]
            out.append(item)
        return out

    def get(self, ident, *, expected_effort=None):
        """One conversation in the shape sessions() lists (its preview left empty)."""
        raw = data_of(self.call("GET", f"/api/session/{session_id(ident)}"), dict)
        if raw.get("id") != ident:
            raise WiError("engine_failed", "The engine returned no conversation.")
        pinned = raw.get("model") if isinstance(raw.get("model"), dict) else {}
        # OpenCode 2.5 returns the literal "default" for references with no variant.
        if expected_effort is not None and pinned.get("variant", "default") != (expected_effort or "default"):
            raise WiError("engine_failed", "The engine did not select the requested reasoning effort.")
        return {**self.session(raw, self.running()), "provider": pinned.get("providerID"), "model_id": pinned.get("id"), "agent": raw.get("agent")}

    def create(self, text, agent="assistant", directory=None, kind="chat", model=None, *, confirmed_host=None, image_only=False, effort=""):
        """A new conversation titled from `text` (nothing is sent yet) on `model`, a configured name (default: the
        first). Returns it as sessions() lists it.

        It is read back and deleted again unless its endpoint, model, effort and tool policy match.
        A direct image can create a local session without an installed chat model. Sending
        to the model later still requires all the usual checks."""
        if agent not in AGENTS or kind not in KINDS:
            raise bad("Unknown agent or kind.")
        if image_only and (agent != "assistant" or kind != "chat"):
            raise bad("A direct picture needs a chat.")
        if effort != "" and (agent != "assistant" or kind != "chat"):
            raise bad("Reasoning effort is available only for on-device chats.")
        chosen = self.use(model, confirmed_host, image_only=image_only, effort=effort)
        if chosen.get("host") and (agent != "assistant" or kind != "chat"):
            raise bad("Unattended errands stay on this device.")
        provider, model_id = route(chosen)
        if not chosen.get("tools", True):
            agent = "chat-only"
        directory = directory or str(layout(self.cfg)["work"])
        if not (os.path.isabs(directory) and os.path.isdir(directory)):
            raise bad("There is no such folder to work in.")
        reply = self.call("POST", "/api/session", {"agent": agent, "model": _model_ref(chosen, effort),
                                                   "location": {"directory": directory}, "title": title_of(text), "metadata": {"kind": kind}})
        ident = data_of(reply, dict).get("id")
        if not (isinstance(ident, str) and SESSION.fullmatch(ident)):
            raise WiError("engine_failed", "The engine did not create a conversation.")
        try:
            made = self.get(ident, expected_effort=effort)
            verified = (made["provider"], made["model_id"], made["agent"]) == (provider, model_id, agent)
        except WiError:
            verified = False
        if not verified:
            with contextlib.suppress(WiError):
                self.call("DELETE", f"/api/session/{ident}")
            raise WiError("engine_not_local", "The conversation was discarded: its model, effort or tools did not match.", "Nothing was sent.", UNAVAILABLE)
        if agent != "chat-only" and not image_only:
            self.wait_for_tools(directory)
        return {k: made[k] for k in ("id", "title", "updated", "preview", "running", "directory", "kind", "model", "model_label", "effort") if k in made}

    def wait_for_tools(self, directory):
        """wi's tool server starts per folder and takes a second or two; a prompt sent before that has no tools."""
        need = {"wi"} | {name for name in ("browser", "tmux") if self.cfg.get(name + "_enabled")}

        def connected():
            with contextlib.suppress(WiError):
                settled = {server.get("name") for server in data_of(self.call("GET", "/api/mcp", query={"location[directory]": directory}))
                           if isinstance(server, dict) and (server.get("status") or {}).get("status") in ("connected", "failed", "disabled")}
                return need <= settled or None
        return bool(wait_for(connected, MCP_WAIT, step=0.1))

    def _destination(self, ident, confirmed_host, expected_model=None):
        """Read back the actual session. Never guess a provider from a model tag or retry on another machine."""
        current = self.get(ident)
        selected = (current["provider"], current["model_id"])
        found = next((m for m in configured(self.cfg) + hosts.configured(self.cfg) if route(m) == selected), None)
        if not found or (found.get("host") and current["kind"] == "errand"):
            raise WiError("engine_stale", "This conversation's model is no longer configured.", "Select a model in the assistant.", UNAVAILABLE)
        if expected_model and found["name"] != expected_model:
            raise WiError("model_changed", "The chat model changed while drawing. The picture was saved without a check.", "", UNAVAILABLE)
        expected = "errand" if current["kind"] == "errand" else "assistant" if found.get("tools", True) else "chat-only"
        if current["agent"] != expected:
            raise WiError("engine_stale", "The conversation's tools differ from the configured model.", "Select a model again.", UNAVAILABLE)
        self._verify_host(found, confirmed_host)
        return found

    def _prepare_turn(self, ident, confirmed_host, expected_model=None):
        self._refuse_if_paused()
        found = self._destination(ident, confirmed_host, expected_model)
        if not found.get("host"):
            agent.ensure_model(self.cfg, found["name"])

    def _prompt(self, ident, body, confirmed_host, expected_model=None):
        with self._routing():
            self._refuse_if_paused()
            if self.cfg.get("engine_hosts") or expected_model:
                self._destination(ident, confirmed_host, expected_model)    # attachments and setup may have taken a while
            reply = self.call("POST", f"/api/session/{session_id(ident)}/prompt", body, timeout=60)
        self.announce(ident)
        return str(data_of(reply, dict).get("id") or "")

    def send(self, ident, text, files=(), extra="", *, confirmed_host=None):
        """Send the user's words, with pictures they chose. Returns the message id at once; the answer arrives as events.
        `extra` is what the app adds after the words in its own fixed form (attached documents): bounded apart from them."""
        if not isinstance(text, str) or not (text := text.strip()):
            raise bad("Say something to send.")
        if len(text) > TEXT_LIMIT:
            raise bad(f"The text is longer than {TEXT_LIMIT} characters.")
        if len(files := list(files)) > MAX_FILES:
            raise bad(f"At most {MAX_FILES} pictures can be attached.")
        self._prepare_turn(ident, confirmed_host)
        if not isinstance(extra, str) or len(extra) > EXTRA_LIMIT:
            raise bad("What is attached is too long to send as text.")
        body = {"text": text + extra}
        if files:
            read = [picture(path, self.cfg["chat_attach_bytes"]) for path in files]
            body["files"] = [{"uri": f"data:{kind};base64,{base64.b64encode(raw).decode()}", "name": label} for raw, kind, label in read]
            kept = [self.keep(ident, raw, kind) for raw, kind, _ in read]
            body["text"] += "\n" + "".join(f"\n[attached picture: {path}]" for path in kept)
        return self._prompt(ident, body, confirmed_host)

    def keep(self, ident, raw, kind):
        """Keep the reference privately. A missing path would leave the model guessing, so fail before sending."""
        folder = self.attached / session_id(ident)
        target = folder / (hashlib.sha256(raw).hexdigest()[:32] + IMAGES[kind])
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not target.is_file():
                tmp = folder / f".{os.urandom(4).hex()}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(raw)
                    tmp.replace(target)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    raise
        except OSError:
            raise WiError("attachment_failed", "Could not save the attached picture. Nothing was sent.",
                          "Check free space and write access to the assistant's cache, then try again.", UNAVAILABLE) from None
        return str(target)

    # -- pictures made directly

    def image_turn(self, ident, prompt, preset=None, size=None, ref=None, strength=None, check=None, progress=None,
                   seed=None, cancel=None, *, confirmed_host=None, steps=None, check_model=None, enhance=False, prompt_model=None,
                   lora=None, lora_strength=None):
        """Make a picture, optionally adding visual detail with an on-device model. The original request and
        the picture become a message of the user's (waiting in the conversation's inbox until its next turn, which
        delivers it first), so it is in the history and the model sees it later. Then, unless `check` is False (default:
        image_check), the conversation's model is asked once whether the picture shows what was asked for.

        `cancel` is an Event that stops this picture only (see wi.image.generate).

        Returns wi.image.generate's result with "session" and "check": {"verdict", "reason"} or None. Blocks."""
        from wi import direct_activity, image
        progress = progress or (lambda text: None)
        session_id(ident)
        if self.cfg.get("engine_hosts") or confirmed_host:
            self._destination(ident, confirmed_host)
        guard = _model_lock(self.cfg) if self.svc.get("pid") else contextlib.nullcontext()
        with guard, direct_activity.track(ident, self.env):
            if self.env is not None and self.svc.get("pid") and identity(self.env) != (self.svc["pid"], self.svc["port"]):
                raise down("The engine changed. Reopen the chat and try again.")
            options = {"steps": steps} if steps is not None else {}
            if lora is not None or lora_strength is not None:
                options.update(lora=lora, lora_strength=lora_strength)
            rendered, skipped = prompt, False
            if enhance:
                from wi import image_prompt
                self._refuse_if_paused()
                cfg = config.load(self.env) if self.env is not None else self.cfg
                names, edits = image.presets(cfg), image.edit_presets(cfg)
                selected = image.default_preset(names) if preset is None else image.resolve_preset(preset, names, edits)
                mode = "generate" if not ref else "edit" if selected in edits else "variation"
                progress("Enhancing prompt on this device…")
                try:
                    rendered = image_prompt.enhance(cfg, prompt, selected, mode=mode, model=prompt_model, size=size, cancel=cancel,
                                                    **({"styled": True} if lora else {}))
                except WiError as error:
                    if error.code != "image_prompt":
                        raise
                    skipped = True
                    progress("Enhancement unavailable. Using your original prompt…")
                self._refuse_if_paused()
                if cancel and cancel.is_set():
                    raise image.stopped()
            made = image.generate(rendered, preset, size, seed, env=self.env, progress=progress, ref=ref, strength=strength, cancel=cancel, **options)
            if rendered != prompt:
                made = {**made, "prompt": prompt, "rendered_prompt": rendered}
            if skipped:
                made["enhance_skipped"] = True
            self.record(ident, made, ref)
            out = {"session": ident, **made, "check": None}
            if self.cfg["image_check"] if check is None else check:
                progress("Checking the picture…")
                try:
                    out["check"] = self.check(ident, prompt, confirmed_host=confirmed_host, expected_model=check_model)
                except WiError as e:
                    # The picture is already in history. A failed optional check must
                    # never put the prompt back into the composer as a failed draw.
                    out["check"] = {"verdict": "unchecked", "reason": e.message}
            return out

    def record(self, ident, made, ref=None):
        """Queue the made picture as the user's message without starting the model. What wi needs to draw it again
        (preset, seed, the saved path, the reference) rides in the message's metadata, which the model never sees."""
        raw, kind, _ = picture(made["path"], IMAGE_BYTES)
        about = {k: made[k] for k in ("prompt", "rendered_prompt", "enhance_skipped", "preset", "size", "seed", "steps",
                                      "seconds", "width", "height", "preset_steps", "path", "strength", "unused_words", "lora", "lora_strength", "lora_label") if k in made}
        if ref is not None:
            about["reference"] = os.path.realpath(ref)
        body = {"text": f"Picture made directly ({made['preset']}, seed {made['seed']}, saved as {made['path']}): {made['prompt']}"[:TEXT_LIMIT],
                "files": [{"uri": f"data:{kind};base64,{base64.b64encode(raw).decode()}", "name": os.path.basename(made["path"])}],
                "resume": False, "metadata": {"wi": {"kind": "image", **about}}}
        self.call("POST", f"/api/session/{session_id(ident)}/prompt", body, timeout=60)

    def check(self, ident, prompt, wait=CHECK_WAIT, *, confirmed_host=None, expected_model=None):
        """One real turn: the queued picture is delivered with the question. {"verdict", "reason"}; never retried, and a
        model that asks to use a tool instead, fails or takes too long leaves the picture unchecked."""
        self._prepare_turn(ident, confirmed_host, expected_model)
        asked = self._prompt(ident, {"text": CHECK.format(prompt=prompt)[:TEXT_LIMIT], "metadata": {"wi": {"kind": "check"}}}, confirmed_host, expected_model)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(0.3)
            if waiting := self.permissions(ident):
                for p in waiting:
                    with contextlib.suppress(WiError):
                        self.reply_permission(ident, p["id"], False)
                with contextlib.suppress(WiError):          # denied, it would carry on and may ask again: the check ends here
                    self.abort(ident)
                break
            listed = data_of(self.call("GET", f"/api/session/{ident}/message", query={"order": "desc", "limit": 12}))
            after = []
            for raw in listed:
                if isinstance(raw, dict) and raw.get("id") == asked:
                    break
                after.append(raw)
            else:
                continue                                    # the question is still in the inbox
            if ident not in self.running() and (answers := [m for m in after if isinstance(m, dict) and m.get("type") == "assistant"]):
                parts = [p for m in reversed(answers) for p in (m.get("content") if isinstance(m.get("content"), list) else [])]
                return verdict("\n".join(p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)))
        else:
            with contextlib.suppress(WiError):
                self.abort(ident)
        return {"verdict": "unchecked", "reason": UNCHECKED}

    def announce(self, ident):
        """Run the bar's change hook now that a conversation works, and leave a small detached watcher (this module, with
        the conversation's id as its only argument) to run it again when the work ends. Nothing without a hook."""
        if self.env is None or not self.cfg["asks_changed"]:
            return
        asks.changed(self.env)
        with contextlib.suppress(OSError):
            subprocess.Popen([sys.executable, "-BP", "-m", "wi.engine", ident], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True,
                             env={**self.env, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))})

    def abort(self, ident):
        self.call("POST", f"/api/session/{session_id(ident)}/interrupt")

    def rename(self, ident, title):
        self.call("PATCH", f"/api/session/{session_id(ident)}", {"title": title_of(title)})

    def delete(self, ident):
        self.call("DELETE", f"/api/session/{session_id(ident)}")
        for folder in (self.images, self.attached):
            shutil.rmtree(folder / ident, ignore_errors=True)
        work.forget_remote(self.cfg, ident)

    def prune(self, older_than_days=None):
        """Delete conversations untouched for that many days (default: engine_keep_days). Returns how many went."""
        days = self.cfg["engine_keep_days"] if older_than_days is None else older_than_days
        cutoff, running, gone = time.time() - days * 86400, set(self.running()), 0
        for raw in data_of(self.call("GET", "/api/session", query={"limit": PRUNE_BATCH, "order": "asc"})):
            when = seconds((raw.get("time") or {}).get("updated")) if isinstance(raw, dict) else 0
            if when and when < cutoff and isinstance(raw.get("id"), str) and SESSION.fullmatch(raw["id"]) and raw["id"] not in running:
                with contextlib.suppress(WiError):
                    self.delete(raw["id"])
                    gone += 1
        return gone

    # -- permissions

    def permission(self, raw):
        source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
        given = (raw.get("metadata") or {}).get("input") if isinstance(raw.get("metadata"), dict) else ""
        try:                                            # the arguments themselves, whole, for the app's own decision; None when unusable
            # A valid 6,000-character prompt can exceed the usual bound in
            # UTF-8, particularly if it includes an attachment path as well.
            image = raw.get("action") == "wi_image"
            limit = 4 * ARGS_BYTES if image else ARGS_BYTES
            args = given if isinstance(given, dict) and len(json.dumps(given, ensure_ascii=not image).encode()) <= limit else None
            if image and args and isinstance(args.get("preset"), str):
                args = dict(args, preset=mcp.canonical_preset(self.cfg, args["preset"]))
            if raw.get("action") == "wi_image_settings" and args:
                from wi import image_settings
                args = given = image_settings.normalize(args, self.cfg)
        except (WiError, OSError, TypeError, ValueError, RecursionError):
            args = None
        out = {"id": raw.get("id"), "session": raw.get("sessionID"), "tool": shown(raw.get("action"), 80),
               "input": summary(given), "args": args,
               "call": source.get("id") if isinstance(source.get("id"), str) else "",
               "message": source.get("messageID") if isinstance(source.get("messageID"), str) else ""}
        if raw.get("action") == WORK_TOOL:                  # the whole request for the card: what would run, on what, and where
            req = work.request(given, self.cfg)
            out["work"] = {"task": clean(req["task"], keep_tabs=True)[:work.TASK_LIMIT], "directory": clean(req["directory"])[:work.PATH_LIMIT],
                           "files": [clean(f)[:work.PATH_LIMIT] for f in req["files"][:work.MAX_FILES]],
                           "model": clean(req["model"], True)[:128], "label": req["label"], "remote": req["remote"], **work.reach(self.cfg, req["model"], req["remote"])}
        if raw.get("action") == "tmux_build" and self.cfg.get("tmux_enabled"):
            from wi import tmux_mcp
            out["tmux"] = tmux_mcp.target(args, self.env)
        return out

    def permissions(self, ident=None):
        """Requests waiting for an answer: [{"id", "session", "tool", "input", "call", "message"}], for one conversation or all."""
        path = f"/api/session/{session_id(ident)}/permission" if ident else "/api/permission/request"
        return [self.permission(p) for p in data_of(self.call("GET", path))
                if isinstance(p, dict) and isinstance(p.get("id"), str) and REQUEST.fullmatch(p["id"])
                and isinstance(p.get("sessionID"), str) and SESSION.fullmatch(p["sessionID"])]

    def reply_permission(self, ident, request, allow, message="", *, confirmed_host=None):
        """Allow this one call, or refuse it. A refusal with a message lets the model carry on; without one the run stops."""
        if not isinstance(request, str) or not REQUEST.fullmatch(request):
            raise bad("That is not a permission request.")
        if allow is True or message:                      # a plain refusal can still stop the run while paused
            self._refuse_if_paused()
            if self.cfg.get("engine_hosts") or confirmed_host:
                self._destination(ident, confirmed_host)
        body = {"decision": "once" if allow is True else "reject"}
        if allow is not True and (message := clean(message, True)[:400]):
            body["message"] = message
        self.call("POST", f"/api/session/{session_id(ident)}/permission/{request}/reply", body)

    def confirm_tmux(self, ident, request, target, connected, *, confirmed_host=None):
        """Authorize a single build approved by the connected chat. Recheck its displayed target."""
        from wi import tmux_mcp
        self._refuse_if_paused()
        if not self.cfg.get("tmux_enabled") or not target:
            raise bad("Tmux is off or the target is unavailable.")
        pending = next((p for p in self.permissions(ident)
                        if p["session"] == ident and p["id"] == request and p["tool"] == "tmux_build"), None)
        if not pending or pending.get("tmux") != target:
            raise bad("The tmux request or target changed. List the panes again.")
        if not config.load(self.env).get("tmux_enabled") or not connected():
            raise WiError("disconnected", "The tmux connection ended.")
        path = tmux_mcp.receipt(ident, pending["args"], self.env, create=True)
        try:
            if not connected():
                raise WiError("disconnected", "The tmux connection ended.")
            self.reply_permission(ident, request, True, confirmed_host=confirmed_host)
        except Exception:
            with contextlib.suppress(OSError):
                path.unlink()
            raise
        return pending

    def confirm_remote(self, ident, request, *, confirmed_host=None):
        """The owner clicked “Send to remote” on this one request: record that for the tool, then allow the call.

        The request is read from the engine again, not taken from the caller, and the record is good for exactly its task,
        paths and model, once, for a minute (see wi.work). A request for a local model is simply allowed. Returns the
        request as permissions() shows it."""
        if not isinstance(request, str) or not REQUEST.fullmatch(request):
            raise bad("That is not a permission request.")
        self._refuse_if_paused()
        raw = next((p for p in data_of(self.call("GET", f"/api/session/{session_id(ident)}/permission"))
                    if isinstance(p, dict) and p.get("id") == request and p.get("sessionID") == ident), None)
        if not raw or raw.get("action") != WORK_TOOL:
            raise bad("That request is not waiting, or is not a work request.")
        asked = self.permission(raw)
        if self.cfg.get("engine_hosts") or confirmed_host:
            self._destination(ident, confirmed_host)
        if asked["work"]["remote"]:
            work.confirm(work.request(raw["metadata"]["input"] if isinstance(raw.get("metadata"), dict) else None, self.cfg), self.env,
                         ident=request, origin={"session": ident, "call": asked["call"], "message": asked["message"]})
        self.reply_permission(ident, request, True, confirmed_host=confirmed_host)
        return asked

    def remote_calls(self, ident):
        """The conversation's work runs that went to a remote model: [{"call", "message", "model", "label", "time"}]."""
        return work.remote_calls(self.cfg, ident)

    # -- messages

    def image(self, ident, encoded, mime, name, source, budget):
        """An image part. The picture is written under the engine's cache, named by its content, and nowhere else."""
        part = {"type": "image", "path": None, "mime": mime if mime in IMAGES else "", "name": clean(name or "", True)[:80], "source": source, "reason": ""}
        if mime not in IMAGES or not isinstance(encoded, str):
            return {**part, "reason": "unsupported"}
        if len(encoded) > IMAGE_BYTES * 4 // 3 + 4:
            return {**part, "reason": "too large"}
        if budget[0] <= 0:
            return {**part, "reason": "too many"}
        budget[0] -= 1
        folder = self.images / session_id(ident)
        target = folder / (hashlib.sha256(encoded.encode("ascii", "replace")).hexdigest()[:32] + IMAGES[mime])
        try:
            if not target.is_file():
                raw = base64.b64decode(encoded, validate=True)
                if sniff(raw[:16]) != mime:
                    return {**part, "reason": "unsupported"}
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                tmp = folder / f".{os.urandom(4).hex()}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                tmp.replace(target)
        except (OSError, ValueError):
            return {**part, "reason": "unreadable"}
        return {**part, "path": str(target)}

    def data_uri(self, ident, uri, name, source, budget):
        m = re.match(r"data:([a-z]+/[a-z0-9.+-]+);base64,", uri[:80]) if isinstance(uri, str) else None
        return self.image(ident, uri[m.end():] if m else None, m[1] if m else "", name, source, budget)

    def tool_parts(self, ident, part, budget, recipe=None):
        """A tool call as a part, followed by an image part for each picture in its result."""
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        content = state.get("content") if isinstance(state.get("content"), list) else []
        text = "\n".join(c["text"] for c in content if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str))
        text = WRAPPER.sub("", text)
        status = state.get("status") if state.get("status") in ("completed", "error") else "running"
        out = [{"type": "tool", "id": str(part.get("id") or ""), "name": shown(part.get("name"), 80), "input": summary(state.get("input")),
                "status": status, "output": shown(text, SHOWN_OUTPUT), "error": error_text(state.get("error")) if status == "error" else ""}]
        if part.get("name") == "wi_image" and status != "error":
            if recipe := recipe or image_recipe(state.get("input"), self.cfg, ident):
                out[0]["recipe"] = rendered_recipe(recipe, text) if status == "completed" else recipe
        if part.get("name") == "wi_image_settings" and status == "completed" and len(text) <= SHOWN_OUTPUT:
            # Parse only a successful tool's result. Reading old messages
            # must never apply the settings or import the model's input.
            from wi import image_settings
            with contextlib.suppress(WiError, OSError, ValueError, RecursionError):
                patch = json.loads(text)
                if isinstance(patch, dict) and patch:
                    out[0]["settings"] = image_settings.normalize(patch, self.cfg)
        if part.get("name") == WORK_TOOL:                   # where this step ran: recorded by the run itself as it started
            sent = next((r for r in self.remote_calls(ident) if r["call"] and r["call"] == out[0]["id"]), None)
            out[0].update(remote=bool(sent), remote_label=sent["label"] if sent else "", **(work_report(text, self.cfg, self.env) if status == "completed" else {}))
        images = [self.data_uri(ident, c.get("uri"), c.get("name"), "tool", budget) for c in content if isinstance(c, dict) and c.get("type") == "file"]
        if part.get("name") == "wi_image" and status == "completed" and (saved := saved_picture(text, self.cfg)):
            if images:
                images[0]["saved"] = saved
            elif budget[0] > 0:                       # MCP leaves large PNGs out of the model's context, but we can show them locally.
                budget[0] -= 1
                images.append({"type": "image", "path": saved, "saved": saved, "mime": "image/png",
                               "name": os.path.basename(saved)[:80], "source": "tool", "reason": ""})
        return out + images

    def message(self, ident, raw, budget):
        """One message for rendering, or None for the markers opencode keeps between runs."""
        kind, base = raw.get("type"), {"id": raw.get("id") if isinstance(raw.get("id"), str) else "", "time": seconds((raw.get("time") or {}).get("created"))}
        if kind == "user":
            files = raw.get("files") if isinstance(raw.get("files"), list) else []
            mark = raw["metadata"].get("wi") if isinstance(raw.get("metadata"), dict) else None
            mark = mark if isinstance(mark, dict) and mark.get("kind") in ("image", "check") else {}
            words = mark["prompt"] if mark.get("kind") == "image" and isinstance(mark.get("prompt"), str) else raw.get("text")
            parts = [{"type": "text", "text": shown(ATTACHED.sub("", words) if isinstance(words, str) else "")}] if words else []
            more = {"check": True} if mark.get("kind") == "check" else {"direct": self.direct(mark)} if mark else {}
            return {**base, "role": "user", **more, "parts": parts + [self.image(ident, f.get("data"), f.get("mime"), f.get("name"), "user", budget)
                                                                      for f in files if isinstance(f, dict)]}
        if kind == "compaction":
            return {**base, "role": "summary", "parts": [{"type": "text", "text": shown(raw.get("summary"))}]}
        if kind != "assistant":
            return None
        parts = []
        for part in raw.get("content") if isinstance(raw.get("content"), list) else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") in ("text", "reasoning") and isinstance(part.get("text"), str) and part["text"].strip():
                parts.append({"type": part["type"], "text": shown(part["text"], markdown=part["type"] == "text")})
            elif part.get("type") == "tool":
                parts += self.tool_parts(ident, part, budget)
        if raw.get("error"):
            parts.append({"type": "error", "text": error_text(raw["error"]), "kind": shown((raw["error"] or {}).get("type") if isinstance(raw["error"], dict) else "", 60)})
        tokens = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else {}
        return {**base, "role": "assistant", "parts": parts, "finish": raw.get("finish") if isinstance(raw.get("finish"), str) else "",
                **(named(self.cfg, raw["model"]) if isinstance(raw.get("model"), dict) else {}),
                "tokens": {k: tokens[k] if type(tokens.get(k)) is int else 0 for k in ("input", "output")}}

    def direct(self, mark):
        """What a directly made picture's message says about itself, for display: nothing in it is trusted. `path` is
        the saved original only while it is a file in the image folder; `reference` only while it is still a file."""
        from wi.image import LORA_ID, PROMPT_LIMIT, STEPS, valid_lora_strength
        text = lambda key, limit: clean(mark[key], True)[:limit] if isinstance(mark.get(key), str) else ""
        number = lambda key: mark[key] if isinstance(mark.get(key), (int, float)) and not isinstance(mark.get(key), bool) else None
        folder = os.path.realpath(os.path.expanduser(self.cfg["image_dir"]))
        path, ref = (os.path.realpath(mark[k]) if isinstance(mark.get(k), str) and os.path.isabs(mark[k]) else "" for k in ("path", "reference"))
        rendered, prompt = mark.get("rendered_prompt"), mark.get("prompt")
        enhanced = (isinstance(rendered, str) and isinstance(prompt, str) and 0 < len(prompt) < len(rendered) <= PROMPT_LIMIT
                    and rendered.startswith(prompt) and "\0" not in rendered)
        style = {}
        if (isinstance(mark.get("lora"), str) and LORA_ID.fullmatch(mark["lora"])
                and valid_lora_strength(mark.get("lora_strength"))):
            style = {"lora": mark["lora"], "lora_strength": mark["lora_strength"], "lora_label": text("lora_label", 64)}
        return {"preset": text("preset", 32), "size": text("size", 16), "seed": number("seed"), "seconds": number("seconds"),
                **({"preset_steps": mark["preset_steps"]} if type(mark.get("preset_steps")) is int and STEPS[0] <= mark["preset_steps"] <= STEPS[1] else {}),
                **style, **{k: mark[k] for k in ("width", "height") if type(mark.get(k)) is int and 0 < mark[k] < 100000},
                **({"rendered_prompt": shown(rendered, PROMPT_LIMIT)} if enhanced else {}),
                **({"enhance_skipped": True} if mark.get("enhance_skipped") is True else {}),
                "strength": number("strength"), "unused_words": number("unused_words"),
                **({"steps": mark["steps"]} if type(mark.get("steps")) is int and STEPS[0] <= mark["steps"] <= STEPS[1] else {}),
                "path": path if path.startswith(folder + "/") and os.path.isfile(path) else "",
                "reference": ref if ref and os.path.isfile(ref) else "", "had_reference": bool(mark.get("reference"))}

    def inbox(self, ident):
        """What waits for the conversation's next turn (a picture made directly), as raw user messages. A server without
        an inbox has none."""
        try:
            code, reply = call(self.svc, "GET", f"/api/session/{session_id(ident)}/inbox", timeout=30)
        except WiError:
            return []
        return [{**(item["payload"] if isinstance(item.get("payload"), dict) else {}), "id": item.get("id"), "time": item.get("time"), "type": "user"}
                for item in (data_of(reply) if code == 200 else []) if isinstance(item, dict) and item.get("type") == "user"]

    def messages(self, ident):
        """The conversation, oldest first: [{"id", "role", "time", "parts": [...]}]. See the module's part shapes.
        An answer also has "model" and "model_label": the model that wrote it, where opencode recorded one."""
        out, cursor, budget, waiting = [], None, [MAX_IMAGES], self.inbox(ident)      # read first: what is delivered meanwhile is not lost
        for _ in range(MAX_PAGES):
            query = {"order": "asc", "limit": PAGE, **({"cursor": cursor} if cursor else {})}
            reply = self.call("GET", f"/api/session/{session_id(ident)}/message", query=query, timeout=30)
            page = data_of(reply)
            out += [m for m in (self.message(ident, raw, budget) for raw in page if isinstance(raw, dict)) if m]
            cursor = (reply.get("cursor") or {}).get("next") if isinstance(reply.get("cursor"), dict) else None
            if not cursor or len(page) < PAGE:
                break
        out = recovered(out)
        have = {m["id"] for m in out}
        return out + [{**m, "queued": True} for m in (self.message(ident, raw, budget) for raw in waiting) if m and m["id"] not in have]

    # -- events

    def sync(self):
        """What a reader needs after connecting, since nothing is replayed: who is working and who is waiting for a yes."""
        return {"type": "sync", "running": self.running(), "permissions": self.permissions()}

    def normalise(self, raw):
        """opencode's event as the list of events a UI needs (often empty)."""
        kind, data = raw.get("type"), raw.get("data") if isinstance(raw.get("data"), dict) else {}
        ident = data.get("sessionID")
        if not isinstance(kind, str) or not (isinstance(ident, str) and SESSION.fullmatch(ident)):
            return []
        mid = data.get("assistantMessageID") if isinstance(data.get("assistantMessageID"), str) and MESSAGE.fullmatch(data["assistantMessageID"]) else ""
        base, call_id = {"session": ident}, str(data.get("id") or "")
        ordinal = data["ordinal"] if type(data.get("ordinal")) is int else 0
        if kind in ("session.text.delta", "session.reasoning.delta") and isinstance(data.get("delta"), str):
            text = clean(data["delta"], keep_tabs=kind == "session.text.delta")
            return [{"type": "delta", **base, "message": mid, "ordinal": ordinal, "kind": kind.split(".")[1], "text": text}]
        if kind in ("session.text.ended", "session.reasoning.ended") and isinstance(data.get("text"), str):
            text = shown(data["text"], markdown=kind == "session.text.ended")
            return [{"type": "part", **base, "message": mid, "ordinal": ordinal, "part": {"type": kind.split(".")[1], "text": text}}]
        if kind == "session.tool.input.started":
            if len(self.tools) > 500:
                self.tools.clear()
            self.tools[ident, call_id] = data.get("name"), None
            return []
        if kind in ("session.tool.called", "session.tool.success", "session.tool.failed"):
            state = {"status": {"called": "running", "success": "completed", "failed": "error"}[kind.rsplit(".", 1)[1]],
                     "input": data.get("input"), "content": data.get("content"), "error": data.get("error")}
            name, recipe = self.tools.get((ident, call_id), (None, None))
            parts = self.tool_parts(ident, {"id": call_id, "name": name or "tool", "state": state}, [MAX_IMAGES], recipe)
            if kind == "session.tool.called":
                if "recipe" in parts[0]:
                    self.tools[ident, call_id] = name, parts[0]["recipe"]
            else:
                parts[0].pop("input")                   # only the call carries the arguments; keep what the UI already shows
                self.tools.pop((ident, call_id), None)
            return [{"type": "part", **base, "message": mid, "ordinal": None, "part": p} for p in parts]
        if kind == "session.step.started":
            return [{"type": "step", **base, "message": mid}]
        if kind == "session.execution.started":
            return [{"type": "running", **base}]
        if kind in ("session.execution.succeeded", "session.execution.interrupted", "session.execution.failed"):
            return [{"type": "idle", **base, "outcome": kind.rsplit(".", 1)[1], "error": error_text(data.get("error"))}]
        if kind == "session.retry.scheduled":
            return [{"type": "retry", **base, "attempt": data["attempt"] if type(data.get("attempt")) is int else 0, "error": error_text(data.get("error"))}]
        if kind == "permission.asked" and isinstance(data.get("id"), str) and REQUEST.fullmatch(data["id"]):
            return [{"type": "permission", **self.permission(data)}]
        if kind == "permission.replied":
            return [{"type": "permission_replied", **base, "id": str(data.get("requestID") or ""), "allowed": data.get("reply") in ("once", "always")}]
        what = {"session.created": "created", "session.inbox.enqueued": "prompt", "session.renamed": "renamed", "session.deleted": "deleted",
                "session.archived": "deleted", "session.compaction.ended": "compacted"}.get(kind)
        return [{"type": "session", **base, "what": what}] if what else []

    def parse(self, line):
        """One line of the stream (bytes) as normalised events. Comments, blank lines and damaged JSON are nothing."""
        if not line.startswith(b"data:"):
            return []
        if len(line) > LINE_LIMIT:                      # a line cut off at the limit: say only that its conversation changed
            m = re.search(rb'"sessionID"\s*:\s*"(ses[A-Za-z0-9._-]{1,80})"', line[:4096])
            return [{"type": "session", "session": m[1].decode(), "what": "changed"}] if m else []
        try:
            raw = json.loads(line[5:])
        except (ValueError, RecursionError):
            return []
        return self.normalise(raw) if isinstance(raw, dict) else []

    def events(self, callback):
        """Read the event stream until close(), calling `callback(event)` for each event. Blocks: run it on its own thread.

        After every connection a "sync" event comes first; the reader should then re-read the open conversation. When the
        server stays away the last event is {"type": "down"} and the call returns."""
        failures = 0
        headers = {"Authorization": "Basic " + base64.b64encode(f"{USER}:{self.svc['password']}".encode()).decode()}
        while not self.closed.is_set():
            conn = HTTPConnection(self.svc["host"], self.svc["port"], timeout=STREAM_IDLE)
            try:
                conn.connect()
                self.stream = conn.sock                     # kept apart: the connection lets go of it once the reply is open
                conn.request("GET", "/api/event", headers=headers)
                reply = conn.getresponse()
                if reply.status != 200:
                    raise OSError("refused")
                callback(self.sync())
                failures = 0
                while not self.closed.is_set():
                    line = reply.readline(LINE_LIMIT + 1)
                    if not line:
                        break
                    whole = line.endswith(b"\n")
                    for event in self.parse(line):
                        callback(event)
                    while not whole and (rest := reply.readline(LINE_LIMIT)):
                        whole = rest.endswith(b"\n")
            except (OSError, HTTPException, WiError, ValueError, AttributeError):
                pass
            finally:
                self.stream = None
                self.tools.clear()
                conn.close()
            failures += 1
            if failures > RETRIES and not self.closed.is_set():
                callback({"type": "down", "error": "The assistant engine is not answering."})
                return
            self.closed.wait(min(0.25 * 2 ** failures, 5))

    def close(self):
        """Stop events() from another thread."""
        self.closed.set()
        if sock := self.stream:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


if __name__ == "__main__":                              # the watcher announce() starts: python -m wi.engine SESSION
    with contextlib.suppress(WiError, IndexError):
        watch(sys.argv[1])
