"""Hand a piece of work to the OpenCode desktop app, in a session pinned to the local model.

The app and the opencode CLI share one background service (address and password in its service.json). A session is
created there with the local model, read back, and deleted again unless it really is on the local provider: a session
whose model did not take would fall back to opencode's default, which may be a cloud model. The text only ever travels
as JSON to that local service; the one thing put on a command line is the validated session id.

Measured on opencode 2.5.1 with only the local provider enabled: a first prompt makes a second model call to name the
session unless the session is created with a title, and a prompt queued with resume=false makes no model call at all.
So every session gets a title here, and the text is sent only when the service shows the agents that make their own
model calls (title, summary, compaction) are each set to the local provider. A folder's own opencode.json can repoint a
provider, so the local provider's address is read back for the folder too, and such a folder is never sent to unasked.
"""
import base64
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import shutil
import subprocess
from threading import Thread
import time
import urllib.parse

from wi import agent, asks, config, projects
from wi.render import clean
from wi.result import UNAVAILABLE, USAGE, WiError

PROVIDER = agent.PROVIDER
SESSION = re.compile(r"ses[A-Za-z0-9._-]{1,80}")
LOCAL = ("127.0.0.1", "localhost", "::1")
TIMEOUT, START_TIMEOUT, START_WAIT, LOAD_WAIT, TEXT_LIMIT, REPLY_LIMIT = 4, 10, 5, 3, 8000, 4 * 1024 * 1024
AUXILIARY = ("title", "summary", "compaction")
DOWN = "OpenCode did not answer."


def service(env):
    """(host, port, password) from the service file opencode writes, or None. Only a local address is accepted."""
    home = env.get("HOME") or ""
    base = env.get("XDG_STATE_HOME") or (os.path.join(home, ".local", "state") if home else "")
    try:
        target = os.path.join(base, "opencode", "service.json")
        if not base or os.path.getsize(target) > 65536:
            return None
        with open(target) as f:
            data = json.load(f)
        url = urllib.parse.urlsplit(data["url"])
        if url.scheme != "http" or url.hostname not in LOCAL or not url.port or not isinstance(data["password"], str):
            return None
        return url.hostname, url.port, data["password"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def request(svc, method, path, body=None, directory=None):
    """One call to the service: (status, parsed JSON or {}). Raises OSError when it does not answer in time."""
    host, port, password = svc
    if directory:
        path += "?" + urllib.parse.urlencode({"location[directory]": directory})
    headers = {"Authorization": "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn = HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        reply = conn.getresponse()
        raw = reply.read(REPLY_LIMIT)
        try:
            return reply.status, json.loads(raw) if raw else {}
        except ValueError:
            return reply.status, {}
    except HTTPException as e:
        raise OSError(str(e)) from None
    finally:
        conn.close()


def data_of(reply):
    return reply.get("data") if isinstance(reply, dict) else None


def models(svc, directory):
    status, reply = request(svc, "GET", "/api/model", directory=directory)
    found = data_of(reply)
    if status != 200 or not isinstance(found, list):
        raise OSError("no model list")
    return [m for m in found if isinstance(m, dict)]


def connect(env, directory):
    """The running service and its model list. Starts the service once when it is not answering."""
    svc = service(env)
    try:
        if svc:
            return svc, models(svc, directory)
    except OSError:
        pass
    if not shutil.which("opencode", path=env.get("PATH", os.defpath)):
        raise WiError("handoff_unavailable", "opencode is not installed.", "Install opencode and its desktop app to use wi open.", UNAVAILABLE)
    try:
        subprocess.run(["opencode", "service", "start"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=START_TIMEOUT, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
    deadline = time.monotonic() + START_WAIT
    while True:
        svc = service(env)
        try:
            if svc:
                return svc, models(svc, directory)
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise WiError("handoff_unavailable", DOWN, "Check: opencode service status", UNAVAILABLE)
        time.sleep(0.25)


def session_id(value):
    """The id, only if it is safe to put in a URL path and on the app's command line."""
    if not isinstance(value, str) or not SESSION.fullmatch(value):
        raise WiError("handoff_failed", "OpenCode returned a session id wi does not recognise, so nothing was opened.")
    return value


def is_local(info, model):
    ref = info.get("model") if isinstance(info, dict) else None
    return isinstance(ref, dict) and ref.get("providerID") == PROVIDER and ref.get("id") == model


def endpoint_is_local(svc, directory, port):
    """Whether the local provider, as the service resolves it for this folder, is this machine's Ollama."""
    status, reply = request(svc, "GET", "/api/provider", directory=directory)
    found = data_of(reply)
    mine = [p for p in found if isinstance(p, dict) and p.get("id") == PROVIDER] if status == 200 and isinstance(found, list) else []
    try:
        url = urllib.parse.urlsplit(mine[0]["settings"]["baseURL"])
        return len(mine) == 1 and url.scheme == "http" and url.hostname in LOCAL and url.port == port
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        return False


def local_ready(svc, directory, model, port, listed):
    """(model listed, endpoint local). Waits a moment: a folder the service has not opened yet lists nothing at first."""
    deadline = time.monotonic() + LOAD_WAIT
    while True:
        has = any(m.get("providerID") == PROVIDER and m.get("id") == model for m in listed)
        if (ok := has and endpoint_is_local(svc, directory, port)) or time.monotonic() >= deadline:
            return has, ok
        time.sleep(0.25)
        listed = models(svc, directory)


def auxiliary_is_local(svc, directory):
    """True only when the service lists each agent that makes its own model calls, set to the local provider.

    An agent that is not listed (opencode leaves a disabled one out) proves nothing, so it counts as not local.
    """
    try:
        status, reply = request(svc, "GET", "/api/agent", directory=directory)
    except OSError:
        return False
    found = data_of(reply)
    if status != 200 or not isinstance(found, list) or not all(isinstance(a, dict) for a in found):
        return False
    local = lambda a: isinstance(a.get("model"), dict) and a["model"].get("providerID") == PROVIDER
    return all((named := [a for a in found if a.get("id") == name]) and all(map(local, named)) for name in AUXILIARY)


def delivery(cfg, titled, svc, directory, env):
    """("send" | "prefill", why). auto sends only when no title, summary or compaction call can leave this machine."""
    want = cfg["handoff_send"]
    if want == "prefill":
        return "prefill", "handoff_send is prefill"
    if not titled:
        return "prefill", "OpenCode did not keep the session title, so it might name the session with another model"
    if agent.has_project_config(directory, env.get("HOME") or ""):
        return "prefill", "the folder has its own opencode configuration, which wi cannot vouch for"
    if want == "send":
        return "send", "handoff_send is send"
    if auxiliary_is_local(svc, directory):
        return "send", "OpenCode's title, summary and compaction agents are local"
    return "prefill", "OpenCode's title, summary and compaction agents are not all set to the local model"


def create(text, directory, env, cfg=None):
    """Create the pinned session, check it, and send or queue the text. Returns what happened."""
    cfg = cfg or config.load(env)
    if not (cfg["ollama_port"] and (cfg["agent_base_model"] or cfg["ollama_model"])):
        raise WiError("handoff_unavailable", "No local model is configured.", agent.HINT, UNAVAILABLE)
    model = agent.ensure_model(cfg)
    try:
        svc, listed = connect(env, directory)
        has, ok = local_ready(svc, directory, model, cfg["ollama_port"], listed)
        if not has:
            raise WiError("handoff_no_local_model", f"OpenCode does not list the local model {clean(model, True)}.",
                          f"Add it to the {PROVIDER} provider in your opencode configuration.", UNAVAILABLE)
        if not ok:
            raise WiError("handoff_not_local", f"In this folder OpenCode's {PROVIDER} provider is not this machine's Ollama, so nothing was sent.",
                          "Check the folder's opencode.json and your opencode configuration.", UNAVAILABLE)
        title = asks.line(text, 60)
        status, reply = request(svc, "POST", "/api/session", {
            "agent": cfg["handoff_agent"], "model": {"id": model, "providerID": PROVIDER}, "location": {"directory": directory},
            "title": title, "metadata": {"source": "wi"}})
        made = data_of(reply)
        if status != 200 or not isinstance(made, dict):
            raise WiError("handoff_failed", f"OpenCode refused to create a session (HTTP {status}).",
                          clean(str(reply.get("message", "")) if isinstance(reply, dict) else "", True)[:200])
        ident = session_id(made.get("id"))
        try:
            status, reply = request(svc, "GET", f"/api/session/{ident}")
            info = data_of(reply) if status == 200 else None
            if not is_local(info, model):
                raise WiError("handoff_not_local", "OpenCode did not keep the local model for the session, so nothing was sent.",
                              "The session was deleted.")
            mode, why = delivery(cfg, info.get("title") == title, svc, directory, env)
            body = {"text": text} if mode == "send" else {"text": text, "delivery": "queue", "resume": False}
            status, reply = request(svc, "POST", f"/api/session/{ident}/prompt", body)
            if status != 200:
                raise WiError("handoff_failed", f"OpenCode did not accept the text (HTTP {status}).", "The session was deleted.")
        except BaseException:
            try:
                request(svc, "DELETE", f"/api/session/{ident}")
            except OSError:
                pass
            raise
    except OSError:
        raise WiError("handoff_unavailable", DOWN, "Check: opencode service status", UNAVAILABLE) from None
    return {"session": ident, "directory": directory, "agent": cfg["handoff_agent"], "model": model, "provider": PROVIDER,
            "delivery": "sent" if mode == "send" else "waiting", "reason": why}


def open_app(ident, env):
    """Show the session in the desktop app. A second launch is forwarded to the window that is already open."""
    try:
        child = subprocess.Popen(["opencode-desktop", "opencode://session/" + session_id(ident)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=env)
        Thread(target=child.wait, daemon=True).start()
    except OSError:
        raise WiError("handoff_unavailable", "The OpenCode desktop app could not start.", "Is opencode-desktop installed?",
                      UNAVAILABLE) from None


def explicit_project(value, env):
    """--project: a directory, or a name that resolves to exactly one repository."""
    home = env.get("HOME") or ""
    path = os.path.join(home, value[2:]) if value.startswith("~/") and home else value
    if os.path.isabs(path) and os.path.isdir(path):
        path = os.path.normpath(path)
        return {"name": os.path.basename(path) or path, "path": path}
    found = projects.resolve_all(value, env)["project"]
    if not found:
        raise WiError("invalid_argument", f"No single project matches “{clean(value, True)[:60]}”.", "See wi projects.", USAGE)
    return found


def place(text, project, env, cfg):
    """(directory, project or None, weakly matched name or None). Only a strong match in the text is used."""
    weak = None
    if project is None:
        found = projects.resolve_all(text, env)["project"]
        project, weak = (found, None) if found and found["strength"] == "strong" else (None, found["name"] if found else None)
    directory = project["path"] if project else cfg["handoff_directory"] or env.get("HOME") or ""
    if not (os.path.isabs(directory) and os.path.isdir(directory)):
        raise WiError("invalid_argument", "There is no folder to open the session in.", "Set handoff_directory or use --project.", USAGE)
    return directory, project, weak


def shown(path, env):
    home = env.get("HOME") or ""
    return "~" + path[len(home):] if home and (path == home or path.startswith(home + "/")) else path


def sentence(r, env):
    where = clean(shown(r["directory"], env), True)
    if r["project"]:
        where = f"{clean(r['project'], True)} ({where})"
    state = "The text was sent." if r["delivery"] == "sent" else "The text is waiting in the session's queue: send it from the app."
    return f"{'Opened' if r['opened'] else 'Prepared'} an OpenCode session in {where} on {clean(r['model'], True)} (local). {state}"


def run(text, env=None, source="cli", project=None, show=True, ident=None):
    """The whole hand-off, recorded in the ask history. `project` is a resolved project or None to look in the text."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    if not isinstance(text, str) or not (text := clean(text).strip()):
        raise WiError("invalid_argument", "Say what the work is.", 'For example: wi open "review the open pull requests in acme-api"', USAGE)
    if len(text) > TEXT_LIMIT:
        raise WiError("invalid_argument", f"The text is longer than {TEXT_LIMIT} characters.", "", USAGE)
    ident = ident or asks.begin(text, source, env)
    failed = lambda title, detail="", code="failure": asks.finish(
        ident, {"kind": "message", "title": title, "detail": detail, "code": code}, env, seen=source == "cli")
    try:
        directory, project, weak = place(text, project, env, cfg)
        result = create(text, directory, env, cfg)
    except WiError as e:
        failed(e.message, e.hint, e.code)
        raise
    except BaseException:
        failed("The hand-off failed.")
        raise
    result.update(project=project["name"] if project else None, suggestion=weak, opened=False)
    problem = None
    if show:
        try:
            open_app(result["session"], env)
            result["opened"] = True
        except WiError as e:
            problem = e
    label = clean(result["project"] or shown(directory, env), True)
    title = f"{'Opened in OpenCode' if result['opened'] else 'Ready in OpenCode'} · {label}"
    asks.finish(ident, {"kind": "session", "title": title, "detail": sentence(result, env), **result}, env, seen=result["opened"] or source == "cli")
    if problem:      # the session exists and is in the history, so `wi asks open` can try the app again
        raise WiError(problem.code, problem.message, "The session is ready: wi asks open " + ident if ident else problem.hint, problem.exit)
    return result


def reopen(outcome, env=None):
    """Show a recorded session again."""
    open_app(outcome.get("session"), os.environ if env is None else env)
