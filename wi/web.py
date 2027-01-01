"""wi web: the optional browser front end's server (docs/WEB.md). Loopback only, one token per start, no CORS.

The page is a thin client: every route calls the same engine.Client the assistant window uses, or the same wi.voice
functions the push-to-talk keys use. The server holds web.lock for its whole life, so a second one refuses, and
web.json ({"port", "token", "pid", "start"}, 0600) beside it tells `wi web url|status|stop` where it is.

The page attaches to a running engine and never starts one by itself: only sending words does, as in the window.
On Linux every connection must come from a process of the server's own user (from /proc/net/tcp), so the token in a
browser's command line is of no use to another account.
"""
import contextlib
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import secrets
import select
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
import urllib.parse

from wi import __version__, asks, config, engine, hosts
from wi.result import FAILURE, NO_ANSWER, UNAVAILABLE, USAGE, WiError

HOST = "127.0.0.1"
ROOT = Path(__file__).resolve().parent.parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/vibes.js": ("vibes.js", "text/javascript; charset=utf-8")}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
# The engine's own limit: a longer text would be refused by Client.send after create() had made the conversation.
BODY_LIMIT, TEXT_LIMIT, SEARCH_LIMIT = 64 * 1024, engine.TEXT_LIMIT, 200
# A keepalive comment this often keeps proxies (ssh -L) from dropping a quiet stream and finds a closed tab.
KEEPALIVE, STREAMS, QUEUED, READ_TIMEOUT, START_WAIT, STOP_WAIT = 15.0, 8, 5000, 30, 5.0, 3.0
# held() probes web.lock by taking it for a moment, so a starting server tries a few times before it gives up.
LOCK_TRIES, LOCK_STEP = 50, 0.01
PROC_NET = "/proc/net"
SHOWN = ("tool", "input", "args", "work", "tmux")        # what the page shows of a permission, and so what its digest covers
UNIT = "wi-web.service"
STATUS = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "method": 405, "changed": 409, "not_ours": 409, "host_only": 409,
          "not_listening": 409, "busy": 409, "window_only": 409, "length_required": 411, "too_large": 413,
          "unsupported_media": 415, "engine_failed": 502}
BY_EXIT = {USAGE: 400, NO_ANSWER: 409, UNAVAILABLE: 503}


def disabled():
    return WiError("disabled", "The web front end is not enabled.",
                   "Set web_enabled in wi's config.json (Home Manager: programs.workstation-intelligence.web.enable).", UNAVAILABLE)


def require_enabled(cfg):
    if not cfg["web_enabled"]:
        raise disabled()


def bad(message, hint=""):
    return WiError("invalid_argument", message, hint, USAGE)


def digest(permission):
    """SHA-256 of the canonical JSON of what the page shows. An allow must name it, so what was seen is what runs."""
    shown = {k: permission[k] for k in SHOWN if k in permission}
    return hashlib.sha256(json.dumps(shown, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def with_digest(permissions):
    return [{**p, "digest": digest(p)} for p in permissions]


def annotated(event):
    """An event as the page gets it: every permission it carries has its digest and window reason, like the API's lists
    (without the host check, which needs the engine; the page re-reads the list on these events anyway)."""
    if event.get("type") == "permission":
        return {**event, "digest": digest(event), "window": window_reason(event)}
    if event.get("type") == "sync" and isinstance(event.get("permissions"), list):
        return {**event, "permissions": with_window(with_digest(event["permissions"]))}
    return event


def stopped():
    return WiError("engine_stopped", "The assistant engine is stopped.", "Send a message to start it, or run: wi engine start", UNAVAILABLE)


def desk_verified(args):
    """Whether wi_desk_act's arguments are ones the tool itself accepts, as the window checks before it offers Allow
    (panel/assistant_model.request_class): declared fields only, and exactly what the action needs."""
    from wi import mcp
    try:
        given = mcp.check(mcp.TOOLS["desk_act"], args)
        action = given.pop("action")
        if action == "open":
            given = {k: v for k, v in given.items() if k not in mcp.PLACING}     # the tool drops them
        fields = mcp.DESK_FIELDS.get(action)
        if fields is None or any(k not in fields for k in given) or mcp.DESK_NEEDS.get(action, "action") not in {**given, "action": action}:
            return False
        return not (action in ("go", "move") and ("workspace" in given) == ("monitor" in given))
    except Exception:                                   # whatever cannot be checked is not verified
        return False


def window_reason(permission, hosted=False):
    """Why a request can be allowed only in the assistant window, or "" when the page may allow it. Tmux builds, work
    sent off the device and conversations on a host model have their own confirmation there; a request whose arguments
    the page cannot show whole (over engine.ARGS_BYTES, or not an object) or cannot verify must not be allowed unseen."""
    if permission.get("tool") == "tmux_build" or "tmux" in permission:
        return "Tmux builds are confirmed in the assistant window."
    work = permission.get("work")
    if isinstance(work, dict) and work.get("remote"):
        return "Work sent off this device is confirmed in the assistant window."
    if hosted:
        return "This conversation is on a model on another host. Answer it in the assistant window."
    if permission.get("args") is None and permission.get("input"):
        return "This request is too large to show here in full. Answer it in the assistant window."
    if permission.get("tool") == "wi_desk_act" and not desk_verified(permission.get("args")):
        return "This desktop request could not be verified. Deny it and ask again."
    return ""


def hosted(cfg, session):
    """Whether a conversation (as Client lists it) is on a model on another host. The engine refuses to send to one or
    answer its requests without the window's confirmed connection, so the page leaves those to the window."""
    name = session.get("model") if isinstance(session, dict) and isinstance(session.get("model"), str) else ""
    if name.startswith("unavailable@"):
        return True
    return bool(cfg.get("engine_hosts")) and any(m["name"] == name for m in hosts.configured(cfg))


def marked(cfg, session):
    return {**session, "host": hosted(cfg, session)} if isinstance(session, dict) else session


def with_window(permissions, hosted_sessions=()):
    return [{**p, "window": window_reason(p, p.get("session") in hosted_sessions)} for p in permissions]


def text_of(value, what="text"):
    if not isinstance(value, str) or not value.strip():
        raise bad("Say something to send." if what == "text" else f"“{what}” must be text.")
    if len(value) > TEXT_LIMIT:
        raise bad(f"The {what} is longer than {TEXT_LIMIT} characters.")
    return value


# ---- backends: where the routes' answers come from


class EngineBackend:
    """The real engine and voice. `connect`, `status` and `identity` are injectable so tests need no engine."""

    def __init__(self, env=None, connect=None, status=None, identity=None):
        self.env = os.environ if env is None else env
        self._connect, self._status = connect or engine.connect, status or engine.status
        self._identity = identity or engine.identity
        self.lock, self.cached, self.ident = threading.Lock(), None, None

    def cfg(self):
        return config.load(self.env)

    def engine_status(self):
        return self._status(self.env)                   # never starts the engine

    def running(self):
        """Whether the engine runs, read without starting it (what the window checks before it attaches)."""
        return self._identity(self.env) is not None and self._status(self.env).get("state") == "running"

    def client(self, start=False):
        """One Client for requests, replaced when the engine restarted underneath it (as the window does). Only `start`
        (sending words) may bring a stopped engine up: `wi engine stop` and `wi release` must stay in force while a tab
        is open."""
        with self.lock:
            now = self._identity(self.env)
            if self.cached is None or now is None or now != self.ident:
                self.cached = None
                if not start and not self.running():
                    raise stopped()
                self.cached = self._connect(self.env)
                self.ident = self._identity(self.env)
            return self.cached

    def forget(self):
        with self.lock:
            self.cached = None

    def stream(self):
        """A Client of its own per event stream: close() on one must not end another's. Attaches only, so a page that
        reconnects after the engine went away does not start it again."""
        if not self.running():
            raise stopped()
        return self._connect(self.env)

    def voice(self, action):
        from wi import voice                             # looked up per call, so tests can replace the functions
        if action == "start":
            return voice.start(self.env, then="print")
        return {"stop": voice.finish, "cancel": voice.cancel, "status": voice.status}[action](self.env)

    def close(self):
        pass


class _Hub:
    """Fans the demo client's single event queue out to any number of page streams, each starting with its own sync."""

    def __init__(self, client):
        self.client, self.readers, self.lock, self.thread = client, set(), threading.Lock(), None

    def broadcast(self, event):
        with self.lock:
            readers = list(self.readers)
        for reader in readers:
            reader.put(event)

    def subscribe(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self.client.events, args=(lambda e: None if e["type"] == "sync" else self.broadcast(e),), daemon=True)
                self.thread.start()
        return _Reader(self)


class _Reader:
    def __init__(self, hub):
        self.hub, self.queue = hub, queue.Queue()

    def put(self, event):
        self.queue.put(event)

    def events(self, callback):
        with self.hub.lock:
            self.hub.readers.add(self)
        try:
            callback({"type": "sync", "running": self.hub.client.running(), "permissions": self.hub.client.permissions()})
            while (event := self.queue.get()) is not None:
                callback(event)
        finally:
            with self.hub.lock:
                self.hub.readers.discard(self)

    def close(self):
        self.queue.put(None)


class DemoBackend:
    """panel/assistant_demo.py's made-up conversations, from a source checkout, to try the page with no model."""

    def __init__(self):
        root = Path(__file__).resolve().parent.parent
        if not ((root / "flake.nix").is_file() and (root / "panel" / "assistant_demo.py").is_file()):
            raise WiError("no_demo", "The demo backend is only in a source checkout.", "Run it from the repository: python3 -m wi web serve --demo", UNAVAILABLE)
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        try:
            from panel import assistant_demo
        except ImportError as error:
            raise WiError("no_demo", f"The demo backend could not be loaded: {error}.", "", UNAVAILABLE) from None
        self.demo, self.tmp = assistant_demo, tempfile.TemporaryDirectory(prefix="wi-web-demo-")
        self.fake = assistant_demo.FakeClient(self.tmp.name)
        self.hub, self.recording = _Hub(self.fake), None

    def cfg(self):
        return {"voice_stop_on_pause": 1.5, "web_enabled": True}

    def engine_status(self):
        return {"state": "running", "models": self.demo.fake_models(), "provider": engine.PROVIDER, "demo": True}

    def client(self, start=False):
        return self.fake

    def forget(self):
        pass

    def stream(self):
        return self.hub.subscribe()

    def voice(self, action):
        """A pretend microphone: listening after start, a fixed sentence on stop."""
        if action == "start":
            self.recording = time.monotonic()
            return {"state": "starting", "mode": "print", "max_seconds": 60}
        if action == "status":
            if self.recording is None:
                return {"state": "idle", "mode": "", "seconds": 0, "note": ""}
            held = time.monotonic() - self.recording
            return {"state": "listening", "mode": "print", "seconds": int(held), "note": "", "level": round(abs(((held * 3) % 2) - 1), 3),
                    "quiet": max(0.0, round(held - 3, 2))}
        was, self.recording = self.recording, None
        if action == "cancel":
            return {"state": "idle", "cancelled": was is not None}
        return {"text": "what is on workspace two" if was is not None else "", "then": "print", "cancelled": False, "note": "" if was else "Heard nothing"}

    def close(self):
        self.fake.close()
        self.tmp.cleanup()


# ---- HTTP


def _ends(ip, port):
    """How /proc/net/tcp and tcp6 write an IPv4 address and port: each 32-bit word as hex in host byte order."""
    raw = socket.inet_aton(ip)
    word = lambda b: f"{int.from_bytes(b, sys.byteorder):08X}"
    return f"{word(raw)}:{port:04X}", "".join(map(word, (bytes(4), bytes(4), b"\0\0\xff\xff", raw))) + f":{port:04X}"


def peer_uid(client, server, proc=PROC_NET):
    """The uid owning the client end of a loopback TCP connection, from the kernel's socket table, or None."""
    (client_v4, client_v6), (server_v4, server_v6) = _ends(*client[:2]), _ends(*server[:2])
    for name, local, remote in (("tcp", client_v4, server_v4), ("tcp6", client_v6, server_v6)):
        try:
            with open(os.path.join(proc, name)) as table:
                next(table, None)                        # the column names
                for line in table:
                    fields = line.split()
                    if len(fields) > 7 and fields[1] == local and fields[2] == remote:
                        return int(fields[7])
        except (OSError, ValueError):
            continue
    return None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True                           # a restart right after a stop must not wait out TIME_WAIT

    def __init__(self, port, token, backend, root=None):
        self.token, self.backend, self.root = token, backend, Path(root) if root else ROOT
        # Any local account can reach a loopback port, and a browser keeps the tokened address in its command line,
        # which every user can read. On Linux the kernel says who owns the other end; wi runs nowhere else.
        self.owner, self.proc = (os.getuid() if sys.platform.startswith("linux") else None), PROC_NET
        self.streams, self.streams_lock, self.stopping = set(), threading.Lock(), threading.Event()
        super().__init__((HOST, port), Handler)
        self.port = self.server_address[1]
        self.hosts = {f"{HOST}:{self.port}", f"localhost:{self.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    def stop_streams(self):
        self.stopping.set()
        with self.streams_lock:
            streams = list(self.streams)
        for stream in streams:
            with contextlib.suppress(Exception):
                stream.close()


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "wi", "", READ_TIMEOUT

    def log_message(self, format, *args):            # quiet: the journal needs no line per request
        pass

    def version_string(self):
        return "wi"

    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store" if getattr(self, "path", "").startswith("/api/") else "no-cache")
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        """http.server's own refusals (malformed request, unknown method) as JSON, with the same headers."""
        self.fail(WiError("method" if code == 501 else "bad_request", "That request is not supported." if code == 501 else "That request is malformed."), code)

    def reply(self, value, code=200, content_type="application/json; charset=utf-8", body=None):
        data = body if body is not None else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(data)

    def fail(self, error, code=None):
        self.close_connection = True
        if getattr(self, "started", False):              # a stream is open: nothing more can be said
            return
        code = code or STATUS.get(error.code) or BY_EXIT.get(error.exit, 500)
        with contextlib.suppress(OSError):
            self.reply({"error": error.as_dict()}, code)

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        self.started = False
        try:
            if self.server.owner is not None and not getattr(self, "peer_ok", False):
                if peer_uid(self.client_address, self.server.server_address, self.server.proc) != self.server.owner:
                    raise WiError("forbidden", "This server answers only its owner's programs.")
                self.peer_ok = True                      # one handler per connection: checked once
            named = self.headers.get_all("Host") or []
            if len(named) != 1 or named[0] not in self.server.hosts:
                raise WiError("forbidden", "This server answers only as 127.0.0.1 or localhost.")
            path, _, query = self.path.partition("#")[0].partition("?")
            if not path.startswith("/") or path.startswith("//"):
                raise WiError("not_found", "There is no such page.")
            if path == "/api" or path.startswith("/api/"):
                origins = self.headers.get_all("Origin") or []
                if len(origins) > 1 or (origins and origins[0] not in self.server.origins):
                    raise WiError("forbidden", "Requests from other pages are refused.")
                scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
                if scheme != "Bearer" or not hmac.compare_digest(given.encode(), self.server.token.encode()):
                    raise WiError("unauthorized", "The page's token is missing or wrong.", "Open the page again with: wi web open")
                self.api(method, path.split("/")[2:], urllib.parse.parse_qs(query, max_num_fields=8))
            else:
                self.static(method, path)
        except WiError as error:
            if error.code in ("engine_down", "engine_stopped"):
                self.server.backend.forget()
            self.fail(error)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as error:                       # a bug: say so plainly, never with a traceback
            sys.stderr.write(f"wi web: {type(error).__name__} on {method} {self.path.partition('?')[0][:100]}\n")
            self.fail(WiError("internal", "Something went wrong in wi web.", "", FAILURE))

    def static(self, method, path):
        if path not in STATIC:
            raise WiError("not_found", "There is no such page.")
        if method not in ("GET", "HEAD"):
            raise WiError("method", "That method is not allowed here.")
        name, kind = STATIC[path]
        try:
            data = (self.server.root / name).read_bytes()
        except OSError:
            raise WiError("not_found", "The page's files are not installed.") from None
        self.reply(None, content_type=kind, body=data)

    def body(self):
        """A JSON object of at most BODY_LIMIT bytes, or a refusal before anything larger is read."""
        if self.headers.get("Transfer-Encoding"):
            raise WiError("length_required", "Send the body with a Content-Length.")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise WiError("unsupported_media", "Send JSON (Content-Type: application/json).")
        raw = self.headers.get("Content-Length") or ""
        if not raw.isdigit():
            raise WiError("length_required", "Send the body with a Content-Length.")
        if int(raw) > BODY_LIMIT:
            raise WiError("too_large", f"The request is larger than {BODY_LIMIT // 1024} KiB.")
        try:
            value = json.loads(self.rfile.read(int(raw)) or b"{}")
        except (ValueError, RecursionError):
            raise bad("The body is not valid JSON.") from None
        if not isinstance(value, dict):
            raise bad("The body must be a JSON object.")
        return value

    def api(self, method, parts, query):
        backend, route = self.server.backend, tuple(parts)
        body = self.body() if method == "POST" else {}
        if method == "HEAD":
            raise WiError("method", "That method is not allowed here.")

        def want(*methods):
            if method not in methods:
                raise WiError("method", "That method is not allowed here.")

        def session(value):
            if not isinstance(value, str) or not engine.SESSION.fullmatch(value):
                raise bad("That is not a conversation id.")
            return value

        if route == ("status",):
            want("GET")
            return self.reply(status(backend))
        if route == ("events",):
            want("GET")
            return self.events()
        if route == ("sessions",):
            want("GET", "POST")
            if method == "GET":
                search = (query.get("search") or [""])[0]
                if len(search) > SEARCH_LIMIT:
                    raise bad(f"The search is longer than {SEARCH_LIMIT} characters.")
                cfg = backend.cfg()
                return self.reply({"sessions": [marked(cfg, s) for s in backend.client().sessions(limit=50, search=search)]})
            text = text_of(body.get("text"))
            client = backend.client(start=True)        # sending words is what may start the engine, as in the window
            made = client.create(text)
            try:
                client.send(made["id"], text)          # create() only titles the conversation; this sends the words
            except BaseException:
                with contextlib.suppress(Exception):   # an empty conversation must not be left behind for each retry
                    client.delete(made["id"])
                raise
            return self.reply({"session": marked(backend.cfg(), made)})
        if len(route) in (2, 3) and route[0] == "sessions":
            ident = session(route[1])
            if len(route) == 2:
                want("GET", "DELETE")
                client = backend.client()
                if method == "DELETE":
                    client.delete(ident)
                    return self.reply({})
                cfg, found = backend.cfg(), client.get(ident)
                on_host = hosted(cfg, found)
                return self.reply({"session": {**found, "host": on_host}, "messages": client.messages(ident),
                                   "permissions": with_window(with_digest(client.permissions(ident)), {ident} if on_host else ())})
            want("POST")
            if route[2] == "messages":
                text = text_of(body.get("text"))
                client = backend.client(start=True)
                cfg = backend.cfg()
                if cfg.get("engine_hosts") and hosted(cfg, client.get(ident)):
                    raise WiError("host_only", "This conversation is on a model on another host.",
                                  "Continue it in the assistant window, which confirms the connection.", USAGE)
                client.send(ident, text)
                return self.reply({})
            if route[2] == "abort":
                backend.client().abort(ident)
                return self.reply({})
            raise WiError("not_found", "There is no such API path.")
        if route == ("permissions",):
            want("GET")
            client = backend.client()
            listed = with_digest(client.permissions())
            return self.reply({"permissions": with_window(listed, hosted_sessions(backend.cfg(), client, listed))})
        if len(route) == 2 and route[0] == "permissions":
            want("POST")
            return self.reply(answer(backend.client(), route[1], body, backend.cfg()))
        if route == ("voice",):
            want("GET")
            return self.reply(backend.voice("status"))
        if len(route) == 2 and route[0] == "voice" and route[1] in ("start", "stop", "cancel"):
            want("POST")
            if route[1] == "start":
                return self.reply(backend.voice("start"))
            now = backend.voice("status")
            if now.get("state") in ("starting", "listening") and now.get("mode") != "print":
                # Stopping a push-to-talk recording from here would act on its mode (ask, type, copy), not fill the text
                # box, and cancelling it would throw away what the key is recording.
                raise WiError("not_ours", "This recording was started by the push-to-talk key.", "Release the key to finish it.", USAGE)
            if route[1] == "cancel":
                backend.voice("cancel")
                return self.reply({})
            heard = backend.voice("stop")
            return self.reply({"text": heard.get("text", ""), "note": heard.get("note", ""), "cancelled": bool(heard.get("cancelled"))})
        raise WiError("not_found", "There is no such API path.")

    def events(self):
        """Client.events on a thread of its own, forwarded as `data:` lines, until the tab, the engine or the server goes."""
        server = self.server
        with server.streams_lock:
            if len(server.streams) >= STREAMS:
                raise WiError("busy", "Too many pages are open.", "Close another tab of the page.", UNAVAILABLE)
        stream = server.backend.stream()
        events, done = queue.Queue(maxsize=QUEUED), threading.Event()

        def deliver(event):
            try:
                events.put_nowait(event)
            except queue.Full:                           # a page that stopped reading: end it, it resyncs on reconnect
                done.set()
                stream.close()

        def read():
            try:
                stream.events(deliver)
            except Exception:
                pass
            finally:
                done.set()
                with contextlib.suppress(queue.Full):
                    events.put_nowait(None)

        with server.streams_lock:
            server.streams.add(stream)
        reader = threading.Thread(target=read, daemon=True)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.started = True
            self.wfile.flush()
            reader.start()
            last = time.monotonic()
            while not server.stopping.is_set():
                try:
                    event = events.get(timeout=min(1.0, KEEPALIVE))
                except queue.Empty:
                    if done.is_set() or self.gone():
                        break
                    if time.monotonic() - last >= KEEPALIVE:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last = time.monotonic()
                    continue
                if event is None:
                    break
                self.wfile.write(b"data: " + json.dumps(annotated(event), ensure_ascii=False).encode() + b"\n\n")
                self.wfile.flush()
                last = time.monotonic()
        except (OSError, ValueError):
            pass
        finally:
            self.close_connection = True
            with contextlib.suppress(Exception):
                stream.close()
            with server.streams_lock:
                server.streams.discard(stream)
            if reader.is_alive():
                reader.join(timeout=2)

    def gone(self):
        """The browser closed the connection: readable with nothing to read. A quiet stream learns it at once this way."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True


def status(backend):
    """GET /api/status. engine.status() only reads state: this never starts the engine."""
    cfg = backend.cfg()
    try:
        state = backend.engine_status()
    except WiError as error:
        state = {"state": "unknown", "note": error.message}
    listed = [m for m in state.get("models") or [] if isinstance(m, dict) and m.get("name")]
    chosen = next((m for m in listed if m.get("default")), listed[0] if listed else None)
    return {"version": __version__, "engine": state, "model": {"name": chosen["name"], "label": chosen.get("label") or chosen["name"]} if chosen else None,
            "voice": backend.voice("status"), "stop_on_pause": cfg.get("voice_stop_on_pause", 0.0), "paused": config.paused(cfg)}


def hosted_sessions(cfg, client, permissions):
    """Which of these requests' conversations are on a host model. Only asked of the engine when hosts are set."""
    if not cfg.get("engine_hosts"):
        return set()
    found = set()
    for ident in {p.get("session") for p in permissions}:
        with contextlib.suppress(WiError):
            if hosted(cfg, client.get(ident)):
                found.add(ident)
    return found


def answer(client, request, body, cfg=None):
    """POST /api/permissions/{request}. An allow must carry the digest of what the page showed, checked against the
    request as the engine holds it now, and must be one the page could show whole; a refusal needs none. A refusal with
    a reason goes through the same host check in the engine as an allow, so on a host model it is refused here first."""
    if not engine.REQUEST.fullmatch(request):
        raise bad("That is not a permission request.")
    ident, allow, message = body.get("session"), body.get("allow"), body.get("message", "")
    if not isinstance(ident, str) or not engine.SESSION.fullmatch(ident):
        raise bad("That is not a conversation id.")
    if type(allow) is not bool:
        raise bad("“allow” must be true or false.")
    if not isinstance(message, str) or len(message) > TEXT_LIMIT:
        raise bad(f"The message must be text of at most {TEXT_LIMIT} characters.")
    cfg = cfg or {}
    on_host = bool((allow or message) and cfg.get("engine_hosts")) and hosted(cfg, client.get(ident))
    if allow:
        shown = body.get("digest")
        pending = next((p for p in client.permissions(ident) if p.get("id") == request and p.get("session") == ident), None)
        if not pending or not isinstance(shown, str) or not hmac.compare_digest(digest(pending).encode(), shown.encode()):
            raise WiError("changed", "The request changed or is no longer waiting.", "Look at it again before allowing it.", USAGE)
        if why := window_reason(pending, on_host):
            raise WiError("window_only", "Answer this request in the assistant window.", why, USAGE)
    elif on_host:
        raise WiError("window_only", "Answer this request in the assistant window.", "Deny it without a reason here, or answer it there.", USAGE)
    client.reply_permission(ident, request, allow, message)
    return {}


# ---- the server's record in the runtime directory


def folder(env, create=False):
    base = asks.folder(env, create)
    if not base:
        raise WiError("unavailable", "wi web needs a runtime directory.", "XDG_RUNTIME_DIR is not set or not private.", UNAVAILABLE)
    return base


def held(base):
    """Whether a server holds web.lock right now."""
    try:
        fd = os.open(base / "web.lock", os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def read_info(base):
    """web.json when it is ours, private and well formed, else None."""
    try:
        target = base / "web.json"
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
            return None
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return None
    ok = (isinstance(data, dict) and type(data.get("port")) is int and 0 < data["port"] < 65536 and isinstance(data.get("token"), str)
          and data["token"] and type(data.get("pid")) is int and data["pid"] > 1 and (data.get("start") is None or type(data.get("start")) is int))
    return {k: data.get(k) for k in ("port", "token", "pid", "start")} if ok else None


def running(env=None):
    """The live server's record, or None."""
    base = asks.folder(os.environ if env is None else env)
    if not base or not held(base):
        return None
    return read_info(base)


def url(info):
    """The page address. The token is in the fragment, which a browser never sends to the server."""
    return f"http://{HOST}:{info['port']}/#token={info['token']}"


def serve(env=None, *, demo=False, port=None, backend=None, root=None, ready=None):
    """Run the server until a signal (or server.shutdown()). `ready(server)` is called once it listens."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    require_enabled(cfg)
    base = folder(env, create=True)
    lock = os.open(base / "web.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        for attempt in range(LOCK_TRIES):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if attempt == LOCK_TRIES - 1:
                    raise WiError("running", "A wi web server is already running.", "Run: wi web url", UNAVAILABLE) from None
                time.sleep(LOCK_STEP)                    # perhaps only held() probing it for a moment
        # A server that was killed (SIGKILL, out of memory) left its record behind. Until this one writes its own, the
        # lock is held, so running() would hand out the dead server's port and token.
        with contextlib.suppress(FileNotFoundError):
            (base / "web.json").unlink()
        backend = backend or (DemoBackend() if demo else EngineBackend(env))
        try:
            token = secrets.token_urlsafe(32)
            try:
                server = Server(cfg["web_port"] if port is None else port, token, backend, root)
            except OSError as error:
                raise WiError("port_busy", f"Cannot listen on {HOST}:{cfg['web_port'] if port is None else port}: {error.strerror or error}.",
                              "Set web_port to a free port.", UNAVAILABLE) from None
            try:
                stat_ = asks.proc_stat(os.getpid())
                asks.write(base / "web.json", json.dumps({"port": server.port, "token": token, "pid": os.getpid(), "start": stat_[1] if stat_ else None}))
                if threading.current_thread() is threading.main_thread():
                    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                        signal.signal(sig, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
                if ready:
                    ready(server)
                server.serve_forever(poll_interval=0.5)
            finally:
                server.stop_streams()
                server.server_close()
                if (read_info(base) or {}).get("token") == token:
                    with contextlib.suppress(OSError):
                        (base / "web.json").unlink()
        finally:
            backend.close()
    finally:
        os.close(lock)


def unit_exists(timeout=5):
    """Whether the user's systemd knows wi-web.service (the Home Manager module installs it)."""
    import shutil
    import subprocess
    if not shutil.which("systemctl"):
        return False
    try:
        out = subprocess.run(["systemctl", "--user", "show", "-p", "LoadState", "--value", UNIT], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "loaded"


def systemctl(action, timeout=10):
    import subprocess
    try:
        done = subprocess.run(["systemctl", "--user", action, UNIT], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise WiError("service_failed", f"systemctl --user {action} {UNIT} failed: {error}.", "", UNAVAILABLE) from None
    if done.returncode:
        raise WiError("service_failed", f"systemctl --user {action} {UNIT} failed.", (done.stderr or "").strip()[:300], UNAVAILABLE)


def start(env=None):
    """Start the user service, or without one a detached `wi web serve`, and wait for its record. Returns it."""
    import subprocess
    env = os.environ if env is None else env
    if info := running(env):
        return info
    if unit_exists():
        systemctl("start")
    else:
        lib = str(Path(__file__).resolve().parent.parent)
        try:
            subprocess.Popen([sys.executable, "-B", "-m", "wi", "web", "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, cwd="/",
                             env={**env, "PYTHONPATH": lib + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")})
        except OSError as error:
            raise WiError("start_failed", f"Could not start wi web serve: {error.strerror or error}.", "", UNAVAILABLE) from None
    deadline = time.monotonic() + START_WAIT
    while time.monotonic() < deadline:
        if info := running(env):
            return info
        time.sleep(0.05)
    raise WiError("start_failed", "The web server did not start.", "Run wi web serve to see why.", UNAVAILABLE)


def show(info, cfg, env=None):
    """Run web_open with the address in place of {url} (a whole argument or part of one). Never through a shell."""
    import subprocess
    address = url(info)
    argv = [arg.replace("{url}", address) for arg in cfg["web_open"]]
    if not any("{url}" in arg for arg in cfg["web_open"]):
        argv.append(address)
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env=os.environ if env is None else env)
    except OSError as error:
        raise WiError("open_failed", f"Could not run {os.path.basename(argv[0])}: {error.strerror or error}.", "Check web_open in wi's config.json.", UNAVAILABLE) from None
    return argv


def stop(env=None):
    """Stop the server: the user service when it runs one, else the recorded process. True when one was running."""
    env = os.environ if env is None else env
    info = running(env)
    if not info:
        return False
    if unit_exists():
        import subprocess
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            if subprocess.run(["systemctl", "--user", "is-active", "--quiet", UNIT], timeout=5).returncode == 0:
                systemctl("stop")
                return True
    if not asks.alive(info["pid"], info["start"]):     # a recycled pid is not ours to signal
        raise WiError("unverified", "Cannot verify the running web server's process.", "Stop it where it was started.", UNAVAILABLE)
    with contextlib.suppress(ProcessLookupError):
        os.kill(info["pid"], signal.SIGTERM)
    deadline = time.monotonic() + STOP_WAIT
    while time.monotonic() < deadline and running(env):
        time.sleep(0.05)
    return True
