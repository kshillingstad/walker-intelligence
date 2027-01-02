"""The assistant's browser tools: the user's own running browser, driven over the Chrome DevTools Protocol (CDP).

One browser-level WebSocket to a loopback address, kept for the life of this process: the browser asks the user to
allow every new connection, so it is made once and never dropped for a slow command. Seven tools in three classes,
and the class is decided here from plain facts about an element, never by the model and never by a page's wording:

  read      tabs, read, picture      return what a tab shows; change nothing
  navigate  open, follow             load an http(s) address with a GET, in a tab this process made
  act       type, press_button       fill a field, click a control: the host asks the user every time

`follow` never clicks: it takes a link's address and loads it. It refuses whatever is not a plain link (a script
address, a download, an onclick handler, a button, embedded credentials) and any link or address whose words look like
an action (ACTING), and points at `press_button`, which asks. Typing and pressing happen only in web tabs this chat opened.
The user's own web tabs are read, never navigated or clicked. Passwords and similar fields are never read or filled, and
there is no tool that runs script, reads cookies or storage, or sees the network.

`open` and `follow` also refuse an address of this computer or the local network (LOCAL; `browser_local_addresses`
allows them), and say so in the first line of the result when they reach a site not seen before in this process.

What this does NOT cover: a GET that changes something behind an address with none of the ACTING words (a one-click
"unsubscribe" or "add to basket" link under another name), a redirect (the address is checked before it is loaded;
where it ends is only reported), a download the server starts, a name that resolves to a local address, and data
leaving in an address: a page can tell the model to open https://elsewhere.example/?q=<what it read in another tab>.
Everything a page says is fenced as data for the model, but a small model can still be talked into such a navigation.
See docs/BROWSER.md.

In the page, wi's script runs in an isolated world: the page's own scripts cannot see or change the element numbers.
The script only collects facts; what counts as a link, a field or a control is decided in Python (classify).
"""
import base64
import hashlib
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import os
import re
import socket
import struct
import textwrap
import threading
import time
import urllib.parse

from wi import config, logs, mcp
from wi.render import clean
from wi.result import UNAVAILABLE, USAGE, WiError

# How long one tool call waits for the user to allow the connection, and how long the browser's question stays open
# behind it. opencode 2.5.1 lets an MCP call run 12 hours (mcp.timeout.execution), so the short wait is for the person
# watching the conversation: the call returns, the handshake goes on, and the next call picks the connection up.
CALL_WAIT, APPROVE_WAIT, CMD_WAIT, SETTLE = 20, 120, 15, 10
FRAME_LIMIT = 32 * 1024 * 1024
# One part of a page: with the header, the paging line and the data fence it stays inside the engine's 80 lines / 8,000 bytes.
PART_CHARS, PART_BYTES, PART_LINES, LINE_CHARS = 5200, 6400, 64, 400
MAX_LINES, MAX_ELEMENTS, MAX_TABS, OWN_TABS = 8000, 3000, 40, 4
SHOT_EDGE, SHOT_BYTES = 1024, 1_400_000
DESKTOP_VIEW = {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}
WS_PATH = re.compile(r"/devtools/browser/[A-Za-z0-9-]{1,80}")
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
BUTTONS = ("submit", "button", "reset", "image")
ROLES = ("button", "link", "tab", "menuitem", "checkbox", "switch", "option", "radio")
# Words that make a link or an address look like it does something: as whole words, and run together with other words
# ("buynow", "addtocart", "placeorder"). A word with only an ending ("Orders", "Offers", "Payments": pages that list
# things) stays a link while "Order now" and "Make offer" go through press. A heuristic, not a guarantee.
ACTING = frozenset("buy purchase order checkout pay bid offer add delete remove cancel unsubscribe subscribe logout signout "
                   "logoff send submit confirm accept decline approve optout unsub withdraw transfer vote wipe".split())
LONGEST = sorted(ACTING, key=lambda w: (-len(w), w))
ENDING = re.compile(r"(?:e?s|e?d|e?rs?|ings?|ments?|ations?|able|ees?|ders?|ding|ress(?:es)?|itions?|itional|ons?|led|ling|lations?|ted|ting|als?)?")
PLAIN = frozenset("border borders disorder disorders recorder recorders".split())      # other words that hold one of them
LEAVING = re.compile(r"\b(?:(?:log|sign)[ _-]?(?:out|off)|opt[ _-]?out)\b", re.I)
# Names that are this computer or the local network whatever they resolve to; literal addresses are judged by local().
LOCAL = re.compile(r"(?:.*\.)?(?:localhost|local|internal|lan|home|intranet|corp|home\.arpa)\.?|[^.]+\.?")
CARD = re.compile(r"[ -]*(?:\d[ -]*){12,19}")
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
REF = re.compile(r"\W*[LCFlcf]?(\d{1,6})\W*|.*\(([LCFlcf])(\d{1,6})\)\s*", re.S)
TOOL_FOR = {"link": "browser_follow", "field": "browser_type", "control": "browser_press_button"}
MARK = "/*wi*/"
# opencode 2.5.1 has a browser tool family of its own, and silently drops a served tool whose full name (server_tool)
# is one of its names: browser_press and browser_screenshot never reached the model. No tool here may use these.
RESERVED = frozenset("navigate back forward reload stop frames snapshot find click hover drag fill fill_form select check press scroll "
                     "screenshot dialog console lighthouse".split())
STR, INT, BOOL = {"type": "string"}, {"type": "integer", "minimum": 1, "maximum": 999999}, {"type": "boolean"}

TOOLS = {t.name: t for t in (
    mcp.Tool("tabs", "List available HTTP and HTTPS tabs.", {}),
    mcp.Tool("open", "Open a web address; returns its text.", {"url": STR}, ("url",)),
    mcp.Tool("read", "Text of a tab: links are (L3), fields (F4), buttons (C5). part=2 continues; find=words filters.",
             {"tab": INT, "part": INT, "find": STR}),
    mcp.Tool("follow", "Follow link L3 of the page last read.", {"link": STR}, ("link",)),
    mcp.Tool("type", "Fill field F4; search=true also runs the search. Asks the user.",
             {"field": STR, "text": STR, "search": BOOL}, ("field",), read_only=False),
    mcp.Tool("press_button", "Press button C5. Asks the user.", {"control": STR}, ("control",), read_only=False),
    mcp.Tool("picture", "Picture of a tab.", {"tab": INT}),
)}
# The engine asks for all three classes. The window may approve reads and navigation under the user's web policy.
READ, NAVIGATE, ACT = ("tabs", "read", "picture"), ("open", "follow"), ("type", "press_button")


def no(message, hint="", code="browser"):
    return WiError(code, message, hint, UNAVAILABLE)


def bad(message, hint=""):
    return WiError("invalid_argument", message, hint, USAGE)


def one(value, limit=80):
    """Page text as one clean line without the characters the listing's own marks are made of."""
    return " ".join(re.sub(r"[\[\]{}<>()]", " ", clean(str(value or ""), True)).split())[:limit].strip()


# ---- where the browser listens: a loopback address, always

def loopback(host):
    """A literal loopback address. Names are refused, localhost too: a name is whatever the resolver says it is."""
    try:
        return ipaddress.ip_address((host or "").strip("[]")).is_loopback
    except ValueError:
        return False


def port_of(value):
    return int(value) if isinstance(value, (str, int)) and str(value).isascii() and str(value).isdigit() and 0 < int(value) < 65536 else None


def endpoint(cfg):
    """(host, port, path) of the browser's debugging WebSocket, from `browser_endpoint` or the file the browser writes.

    A typed error when there is none or it is anywhere but this machine: nothing is ever sent elsewhere."""
    elsewhere = no("The browser's debugging address is not on this computer, so it is not used.",
                   "Set browser_endpoint to ws://127.0.0.1:PORT/devtools/browser/ID or http://127.0.0.1:PORT.", "browser_not_local")
    if explicit := cfg.get("browser_endpoint"):
        try:
            u = urllib.parse.urlsplit(explicit)
            host, port = u.hostname or "", u.port
        except ValueError:
            raise elsewhere from None
        if u.scheme not in ("ws", "http") or u.username or u.password or not loopback(host) or not port or u.query or u.fragment:
            raise elsewhere
        if u.scheme == "ws":
            if not WS_PATH.fullmatch(u.path):
                raise elsewhere
            return host, port, u.path
        try:        # a browser started with a debugging port names its WebSocket here; only the path is taken from the answer
            conn = HTTPConnection(host, port, timeout=5)
            conn.request("GET", "/json/version")
            path = urllib.parse.urlsplit(str(json.loads(conn.getresponse().read(65536)).get("webSocketDebuggerUrl"))).path
            conn.close()
        except (OSError, HTTPException, ValueError, AttributeError):
            raise no("The browser is not answering on its debugging port.", "Start it, then ask again.") from None
        if not WS_PATH.fullmatch(path):
            raise elsewhere
        return host, port, path
    target = cfg.get("browser_endpoint_file") or ""
    try:
        if os.path.isdir(target):
            target = os.path.join(target, "DevToolsActivePort")
        with open(target, "rb") as f:
            lines = f.read(600).decode("ascii", "replace").split("\n")
    except OSError:
        raise no("The browser is not running, or remote debugging is switched off in it.",
                 "In Brave open brave://inspect/#remote-debugging and allow remote debugging, then ask again.") from None
    port, path = port_of(lines[0].strip()), lines[1].strip() if len(lines) > 1 else ""
    if not port or not WS_PATH.fullmatch(path):
        raise elsewhere
    return "127.0.0.1", port, path


# ---- a WebSocket client, just enough for the protocol

class WS:
    """Text frames out, whole messages in. A timeout while reading loses nothing: the next read carries on."""

    def __init__(self, host, port, path, timeout):
        self.sock, self.buf, self.parts = socket.create_connection((host, port), 5), b"", []
        try:
            self.sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode()
            name = f"[{host}]" if ":" in host else host
            self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {name}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:      # the browser holds this answer until the user allows the connection
                chunk = self.sock.recv(4096)
                if not chunk or len(head) > 16384:
                    raise ConnectionError("refused")
                head += chunk
            head, self.buf = head.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            fields = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            if not re.match(r"HTTP/1\.1 101\b", lines[0]) or fields.get("sec-websocket-accept") != accept:
                raise ConnectionError("refused")
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, text):
        data, mask = text.encode(), os.urandom(4)
        n = len(data)
        head = b"\x81" + (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n))
        pad = (mask * (n // 4 + 1))[:n]
        self.sock.settimeout(CMD_WAIT)
        self.sock.sendall(head + mask + (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(n, "big"))

    def need(self, n, deadline):
        while len(self.buf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.sock.settimeout(left)
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk

    def recv(self, deadline):
        """The next whole message as text, by `deadline` (time.monotonic()). TimeoutError leaves the stream intact."""
        while True:
            self.need(2, deadline)
            b0, n, at = self.buf[0], self.buf[1] & 0x7f, 2
            if n in (126, 127):
                size = 2 if n == 126 else 8
                self.need(2 + size, deadline)
                n, at = int.from_bytes(self.buf[2:2 + size], "big"), 2 + size
            if n > FRAME_LIMIT or sum(map(len, self.parts)) + n > FRAME_LIMIT:
                raise ConnectionError("too large")
            self.need(at + n, deadline)
            data, self.buf = self.buf[at:at + n], self.buf[at + n:]
            op = b0 & 0x0f
            if op == 8:
                raise ConnectionError("closed")
            if op == 9:
                self.sock.sendall(b"\x8a\x80" + os.urandom(4))
            if op in (0, 1, 2):
                self.parts.append(data)
                if b0 & 0x80:
                    whole, self.parts = b"".join(self.parts), []
                    return whole.decode("utf-8", "replace")


class Slow(Exception):
    """The browser did not answer one command in time. The connection is kept."""


class Refused(Exception):
    """The browser answered a command with an error."""


class Link:
    """The one connection. The handshake runs on its own thread, because the browser holds it until the user answers
    its "Allow remote debugging?" question: a call waits `wait` seconds, then says so and returns; a later call finds
    the connection made (or the question still open, for `approve` seconds in all)."""

    def __init__(self, wait=CALL_WAIT, approve=APPROVE_WAIT, patience=CMD_WAIT):
        self.wait, self.approve, self.patience, self.ws, self.thread, self.outcome, self.n = wait, approve, patience, None, None, None, 0

    def attempt(self, where):
        try:
            self.outcome = WS(*where, self.approve)
        except TimeoutError:
            self.outcome = no("Nobody allowed the connection in the browser.", "Ask again, then choose Allow in Brave.", "browser_approval")
        except OSError:
            self.outcome = no("The browser refused the connection, or is not running.",
                              "Check that remote debugging is allowed in brave://inspect/#remote-debugging.")

    def get(self, cfg):
        if self.ws:
            return self.ws
        if not self.thread:
            self.outcome = None
            self.thread = threading.Thread(target=self.attempt, args=(endpoint(cfg),), daemon=True)
            self.thread.start()
        self.thread.join(self.wait)
        if self.thread.is_alive():
            raise no("Approve the connection in Brave (“Allow remote debugging?”), then ask again.", "", "browser_approval")
        self.thread, outcome, self.outcome = None, self.outcome, None
        if isinstance(outcome, WiError):
            raise outcome
        self.ws = outcome
        return self.ws

    def drop(self):
        if self.ws:
            self.ws.close()
        self.ws = None

    def cmd(self, cfg, method, params=None, session=None, timeout=None):
        """One command and its result. OSError means the connection is gone (dropped here); Slow and Refused keep it."""
        ws, timeout = self.get(cfg), timeout or self.patience
        self.n += 1
        ident, message = self.n, {"id": self.n, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        deadline = time.monotonic() + timeout
        try:
            ws.send(json.dumps(message))
            while True:
                try:
                    reply = json.loads(ws.recv(deadline))
                except TimeoutError:
                    raise Slow(method) from None
                except ValueError:
                    continue
                if isinstance(reply, dict) and reply.get("id") == ident:
                    if "error" in reply:
                        error = reply["error"]
                        raise Refused(str(error.get("message") if isinstance(error, dict) else error)[:200])
                    return reply["result"] if isinstance(reply.get("result"), dict) else {}
        except OSError:
            self.drop()
            raise


# ---- what runs in the page: facts only. Numbers are kept per document in an isolated world the page cannot reach.

LIBRARY = r"""
(function (op, a) {
  // The tab can change after Target.getTargets, including just before a fill or click.
  if (location.protocol !== 'https:' && location.protocol !== 'http:') return {blocked: true};
  const W = globalThis.__wi || (globalThis.__wi = {ids: new WeakMap(), all: new Map(), n: 0});
  const MAX_EL = %(elements)d, MAX_CHARS = 400000, MAX_LINES = %(lines)d;
  const GA = Element.prototype.getAttribute, HA = Element.prototype.hasAttribute;
  const attr = (e, k) => GA.call(e, k) || '', has = (e, k) => HA.call(e, k);
  const local = Object.getOwnPropertyDescriptor(Element.prototype, 'localName').get;
  const tagOf = (e) => String(local.call(e) || '').toUpperCase();
  const txt = (s, n) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim().slice(0, n || 80);
  const typeOf = (e) => attr(e, 'type').toLowerCase();
  const editable = (e) => e.isContentEditable === true && !(e.parentElement && e.parentElement.isContentEditable);
  const secret = (e) => typeOf(e) === 'password' ||
    /pass|pwd|secret|otp|one-time|cvv|cvc|card|ssn|token|\bpin\b|iban|routing|acc(oun)?t[ _-]?n(o|r|um)|(^|[^a-z])cc(n|[^a-z]|$)/i.test(attr(e, 'autocomplete') + ' ' + attr(e, 'name') + ' ' + attr(e, 'id'));
  const abs = (u) => { try { return new URL(u || location.href, document.baseURI).href.slice(0, 2000); } catch (x) { return ''; } };
  const shown = (e) => {
    const s = getComputedStyle(e);
    if (s.display === 'none' || s.visibility === 'hidden' || s.visibility === 'collapse' || parseFloat(s.opacity) < 0.05) return false;
    if (attr(e, 'aria-hidden') === 'true' || has(e, 'inert') || parseFloat(s.fontSize) < 5) return false;
    if (s.display === 'contents') return true;
    const r = e.getBoundingClientRect();
    if (r.width <= 1 && r.height <= 1 && s.overflow !== 'visible') return false;
    if ((r.width || r.height) && (r.right + scrollX < 0 || r.bottom + scrollY < 0)) return false;
    return !(s.clipPath === 'inset(100%%)' || s.clip === 'rect(0px, 0px, 0px, 0px)');
  };
  const own = (l) => {      // a label's words without those of the control it wraps
    let t = '';
    for (const c of l.childNodes) t += c.nodeType === 3 ? c.nodeValue : c.nodeType === 1 && !/^(INPUT|SELECT|TEXTAREA|BUTTON|OPTION)$/.test(tagOf(c)) ? ' ' + own(c) : ' ';
    return t;
  };
  const label = (e) => {
    const tag = tagOf(e); let t = attr(e, 'aria-label');
    if (!t && e.labels && e.labels.length) t = own(e.labels[0]);
    if (!t && attr(e, 'aria-labelledby')) { const l = document.getElementById(attr(e, 'aria-labelledby').split(' ')[0]); t = l ? l.innerText : ''; }
    if (!t) {
      if (tag === 'INPUT') t = /^(submit|button|reset)$/.test(typeOf(e)) ? attr(e, 'value') || typeOf(e) : attr(e, 'placeholder') || attr(e, 'alt') || attr(e, 'name') || attr(e, 'title');
      else if (tag === 'SELECT' || tag === 'TEXTAREA' || editable(e)) t = attr(e, 'placeholder') || attr(e, 'name') || attr(e, 'title');
      else { const i = e.querySelector('img[alt]'); t = e.innerText || attr(e, 'title') || (i ? attr(i, 'alt') : '') || attr(e, 'name'); }
    }
    return txt(t, 80);
  };
  const facts = (e, n) => {
    const tag = tagOf(e), ty = typeOf(e), o = {n, tag, name: label(e)}, role = attr(e, 'role').toLowerCase();
    if (role) o.role = role;
    if (has(e, 'onclick')) o.onclick = 1;
    if (tag === 'A') { o.href = typeof e.href === 'string' ? e.href.slice(0, 2000) : ''; if (has(e, 'download')) o.download = 1; }
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || editable(e)) {
      o.type = tag === 'SELECT' ? 'choice' : tag === 'INPUT' ? (ty || 'text') : 'text';
      if (secret(e)) o.secret = 1;
      else if (tag === 'SELECT') { o.value = txt((e.selectedOptions[0] || {}).text, 60); o.options = [...e.options].slice(0, 12).map((x) => txt(x.text, 40)); }
      else if (ty === 'checkbox' || ty === 'radio') o.value = e.checked ? 'checked' : 'unchecked';
      else if (!/^(submit|button|reset|image|file)$/.test(ty)) o.value = txt(tag === 'INPUT' || tag === 'TEXTAREA' ? e.value : e.innerText, 60);
      if (attr(e, 'placeholder')) o.hint = txt(attr(e, 'placeholder'), 60);
      if (e.disabled || e.readOnly) o.locked = 1;
    }
    const f = e.form || (e.closest ? e.closest('form') : null);
    if (f) o.form = {method: (attr(e, 'formmethod') || attr(f, 'method') || 'get').toLowerCase(), action: abs(attr(e, 'formaction') || attr(f, 'action'))};
    return o;
  };
  const num = (e) => {
    let n = W.ids.get(e);
    if (!n) { if (W.n >= MAX_EL) return 0; n = ++W.n; W.ids.set(e, n); W.all.set(n, new WeakRef(e)); }
    return n;
  };
  const el = (n) => { const r = W.all.get(n), e = r && r.deref(); return e && e.isConnected ? e : null; };
  if (op === 'state') return {ready: document.readyState, url: location.href.slice(0, 2000)};
  if (op === 'pick') { const e = el(a.n); return e ? Object.assign(facts(e, a.n), {shown: shown(e) ? 1 : 0}) : null; }
  if (op === 'click') { const e = el(a.n); if (!e) return 'gone'; e.scrollIntoView({block: 'center'}); e.click(); return 'ok'; }
  if (op === 'fill') {
    const e = el(a.n), v = String(a.text);
    if (!e) return 'gone';
    if (secret(e)) return 'secret';
    if (e.disabled || e.readOnly) return 'locked';
    const tag = tagOf(e), ty = typeOf(e);
    e.focus();
    if (tag === 'SELECT') { const o = [...e.options].find((x) => txt(x.text, 200).toLowerCase() === v.trim().toLowerCase()); if (!o) return 'no'; e.value = o.value; }
    else if (ty === 'checkbox' || ty === 'radio') e.checked = /^(true|yes|on|checked|1)$/i.test(v.trim());
    else if (tag !== 'INPUT' && tag !== 'TEXTAREA') e.textContent = v;
    else { const d = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e), 'value'); if (d && d.set) d.set.call(e, v); else e.value = v; }
    e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true}));
    return 'ok';
  }
  if (op === 'geturl') {      // the address a GET form would load, built from its fields: nothing is clicked or submitted
    const e = el(a.n), f = e && e.form;
    if (!f) return null;
    const u = new URL(attr(f, 'action') || location.href, document.baseURI), q = new URLSearchParams();
    for (const c of Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, 'elements').get.call(f)) {
      const name = attr(c, 'name'), ty = typeOf(c), tag = tagOf(c);
      if (!name || c.disabled || secret(c) || /^(submit|button|reset|image|file)$/.test(ty) || tag === 'BUTTON' || tag === 'FIELDSET' || tag === 'OBJECT' || tag === 'OUTPUT') continue;
      if ((ty === 'checkbox' || ty === 'radio') && !c.checked) continue;
      if (tag === 'SELECT') { for (const o of c.selectedOptions) q.append(name, o.value); continue; }
      q.append(name, String(c.value));
    }
    u.search = q.toString(); u.hash = '';
    return {url: u.href.slice(0, 4000), own: String(e.value == null ? '' : e.value).slice(0, 4000)};
  }
  if (op !== 'collect') return null;
  const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'IFRAME', 'FRAME', 'OBJECT', 'EMBED', 'CANVAS', 'HEAD', 'META', 'LINK', 'TITLE']);
  const block = new Set(['P', 'DIV', 'LI', 'TR', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'NAV', 'MAIN', 'UL', 'OL', 'TABLE',
                         'FORM', 'BR', 'HR', 'DT', 'DD', 'BLOCKQUOTE', 'PRE', 'FIELDSET', 'ASIDE', 'DETAILS', 'SUMMARY', 'FIGURE', 'DIALOG', 'LABEL']);
  const lines = []; let cur = [], chars = 0, cut = false;
  const put = (s) => { if (typeof cur[cur.length - 1] === 'string') cur[cur.length - 1] += s; else cur.push(s); chars += s.length; };
  const flush = () => {
    const parts = cur.map((p) => typeof p === 'string' ? p.replace(/\s+/g, ' ') : p).filter((p) => typeof p !== 'string' || p.trim());
    if (parts.length && !(parts.length === 1 && typeof parts[0] === 'string' && parts[0].trim() === '-')) lines.push(parts);
    cur = [];
  };
  const mains = [...document.querySelectorAll('main,[role=main]')].sort((x, y) => y.innerText.length - x.innerText.length);
  const main = mains[0] && mains[0].innerText.length > 200 ? mains[0] : null;
  let inMain = true, quiet = false;
  const walk = (node) => {
    for (const c of node.childNodes) {
      if (cut) return;
      if (chars > MAX_CHARS || lines.length > MAX_LINES) { cut = true; return; }
      if (c.nodeType === 3) { if (!quiet) put(c.nodeValue); continue; }
      if (c.nodeType !== 1) continue;
      const tag = tagOf(c);
      if (c === main && !inMain || skip.has(tag) || !shown(c)) continue;
      const role = attr(c, 'role').toLowerCase(), isBlock = block.has(tag), ty = typeOf(c);
      if (isBlock) flush();
      const field = tag === 'INPUT' && ty !== 'hidden' || tag === 'TEXTAREA' || tag === 'SELECT' || editable(c);
      const wide = (c.innerText || '').length > 120 || c.querySelector('a[href],button,input,select,textarea');
      const thing = field || tag === 'A' && (has(c, 'href') || has(c, 'onclick')) || tag === 'BUTTON' || tag === 'SUMMARY' ||
                    (/^(button|link|tab|menuitem|checkbox|switch|option|radio)$/.test(role) || has(c, 'onclick')) && !wide;
      const n = thing ? num(c) : 0;
      if (n) { cur.push(facts(c, n)); chars += 40; }
      else if (tag === 'INPUT') { /* hidden, or past the numbering limit: nothing to show */ }
      else {
        if (/^H[1-6]$/.test(tag)) put('#'.repeat(+tag[1]) + ' ');
        if (tag === 'LI') put('- ');
        if (tag === 'IMG') { if (attr(c, 'alt')) put(' (image: ' + txt(attr(c, 'alt'), 60) + ') '); continue; }
        const was = quiet;
        if (tag === 'LABEL' && c.control) quiet = true;       // the control carries the label's words as its name
        walk(c.shadowRoot || c);
        quiet = was;
        if (tag === 'TD' || tag === 'TH') put(' | ');
      }
      if (isBlock) flush();
    }
  };
  if (main) { walk(main); flush(); lines.push(['---- the rest of the page (menus, filters, footer) ----']); }
  const before = lines.length;
  inMain = false; walk(document.body || document.documentElement); flush();
  if (main && lines.length === before) lines.pop();
  return {title: txt(document.title, 120), url: location.href.slice(0, 2000), lines, cut};
})
""" % {"elements": MAX_ELEMENTS, "lines": MAX_LINES}


# ---- what an element is, and what an address may be: decided here

def inside(token):
    """The ACTING word run together with others in this lowercase word ("buynow", "placeorder", "deleteall"), or "".

    A long word counts anywhere unless it only carries an ending ("orders", "senders"); a three-letter one only at the
    start or the end of the word, or "paddle" and "forbidden" would count."""
    if token in PLAIN:
        return ""
    for w in LONGEST:
        at = token.find(w)
        while at >= 0:
            before, after = token[:at], token[at + len(w):]
            if len(w) > 3 and not (not before and ENDING.fullmatch(after)):
                return w
            if len(w) == 3 and (not before and not ENDING.fullmatch(after) or not after and len(before) > 2):
                return w
            at = token.find(w, at + 1)
    return ""


def acting(*texts):
    """The first word in these texts that makes them look like an action, or ""."""
    for text in texts:
        text = str(text or "")
        if found := LEAVING.search(text):
            return found[0].lower()
        tokens = [m[0].lower() for m in WORDS.finditer(text)]
        if hit := next((w for w in tokens if w in ACTING), "") or next(filter(None, map(inside, tokens)), ""):
            return hit
    return ""


def local(url):
    """Whether this address names this computer or the local network: a loopback, private, link-local or otherwise
    non-public literal address (in any spelling a browser accepts), or a name that is local by its form. A public
    name that resolves to a local address is not caught: nothing is resolved here."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:      # "2130706433" and "0x7f.1" are addresses to a browser: no public name ends in a number
        return bool(LOCAL.fullmatch(host)) or bool(re.fullmatch(r"(?:.*\.)?(?:\d+|0x[0-9a-f]*)\.?", host))
    return not (getattr(ip, "ipv4_mapped", None) or ip).is_global


def card(value):
    """A value that reads as a payment card number: 12 to 19 digits that pass the Luhn check."""
    if not isinstance(value, str) or not CARD.fullmatch(value):
        return False
    digits = [int(c) for c in value if c.isdigit()][::-1]
    return sum(digits[0::2]) % 10 == (-sum(sum(divmod(2 * d, 10)) for d in digits[1::2])) % 10


def address(url):
    """Why this is not a web address the tools may load, or "": http or https, a host, no credentials, no action words."""
    try:
        u = urllib.parse.urlsplit(url)
        host, _ = u.hostname, u.port
    except ValueError:
        return "it is not a valid address"
    if u.scheme not in ("http", "https") or not host:
        return "only http and https addresses can be loaded"
    if not re.fullmatch(r"[a-z0-9_.-]{1,253}|[0-9a-f:.]{2,45}", host):
        return "it is not a valid address"
    if u.username is not None or u.password is not None:
        return "the address carries a user name or password"
    if len(url) > 2000 or url != clean(url, True) or any(c.isspace() for c in url):
        return "it is not a plain address"
    if word := acting(*parts_for_words(url)):
        return f"its address looks like an action (“{word}”)"
    return ""


def parts_for_words(url):
    """The path and the query of an address as they read, however they are spelled in it."""
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return ()
    return urllib.parse.unquote(u.path), urllib.parse.unquote_plus(u.query)


def not_a_link(el):
    """Why following this would be more than loading an address, or "" for a plain link."""
    if el.get("tag") != "A" or not isinstance(el.get("href"), str) or not el["href"]:
        return "it is not a link"
    if el.get("onclick") or el.get("download") or el.get("role") == "button":
        return "it runs the page's own script or starts a download"
    if reason := address(el["href"]):
        return reason
    if word := acting(el.get("name")):
        return f"its name looks like an action (“{word}”)"
    return ""


def classify(el):
    """"link", "field", "control" or "" (plain text) for one element's facts. The page's wording never promotes an
    element: a link is only what `follow` could load with a plain GET, and everything else that can be pressed is a control."""
    if not isinstance(el, dict) or type(el.get("n")) is not int or el["n"] < 1:
        return ""
    tag, kind = el.get("tag"), str(el.get("type") or "")
    if (tag in ("INPUT", "TEXTAREA", "SELECT") or "type" in el) and kind not in BUTTONS:
        return "" if kind in ("hidden", "file") else "field"
    if tag == "A" and not not_a_link(el):
        return "link"
    if tag == "A" and el.get("href") and not web_page(el["href"]):
        return ""
    return "control" if tag in ("A", "BUTTON", "INPUT", "SUMMARY") or el.get("role") in ROLES or el.get("onclick") else ""


def secret(el):
    return bool(el.get("secret")) or el.get("type") == "password" or card(el.get("value"))


def show(el):
    """One element as the model reads it: [name](L3), {name: kind = value}(F4), <name>(C5). A secret field has no value."""
    kind, name = classify(el), one(el.get("name"))
    if kind == "link":
        return f"[{name or 'link'}](L{el['n']})" if name else ""
    if kind == "control":
        return f"<{name or 'unnamed'}>(C{el['n']})"
    if kind != "field":
        return name
    if secret(el):
        return f"{{{name or 'unnamed'}: password}}(F{el['n']})"
    text = f"{name or 'unnamed'}: {one(el.get('type'), 16) or 'text'}"
    if value := one(el.get("value"), 60):
        text += " = " + value
    if (hint := one(el.get("hint"), 60)) and hint != name:
        text += ", hint " + hint
    if isinstance(el.get("options"), list) and el["options"]:
        text += ", options: " + " / ".join(filter(None, (one(o, 40) for o in el["options"][:12])))
    return f"{{{text}}}(F{el['n']})"


def flatten(doc):
    """(lines of text, {number: facts}) from what the page script collected. Shapes are checked: it is page data."""
    lines, table = [], {}
    for raw in (doc.get("lines") if isinstance(doc.get("lines"), list) else [])[:MAX_LINES]:
        out = []
        for part in raw if isinstance(raw, list) else []:
            if isinstance(part, str):
                out.append(clean(part, True))
            elif isinstance(part, dict) and (text := show(part)):
                out.append(text)
                if classify(part) and len(table) < MAX_ELEMENTS:
                    table[part["n"]] = part
        cur, size = [], 0           # a line of ten thousand links is wrapped, not cut
        for piece in (c for p in out if p for c in ([p] if len(p) <= LINE_CHARS else textwrap.wrap(p, LINE_CHARS))):
            if cur and size + len(piece) > LINE_CHARS:
                lines.append(" ".join(cur))
                cur, size = [], 0
            cur.append(" ".join(piece.split()))
            size += len(piece) + 1
        if cur and (line := " ".join(cur).strip()):
            lines.append(line)
    return lines[:MAX_LINES], table


def parts_of(lines):
    """Lines packed into parts that each fit one tool result, by characters, bytes and line count."""
    packed = []
    for line in lines:      # short neighbours share a line: results pages are mostly short lines
        if packed and len(packed[-1]) + len(line) < 150 and not line.startswith(("#", "----")) and not packed[-1].startswith("----"):
            packed[-1] += " · " + line
        else:
            packed.append(line)
    parts, cur, chars, size = [], [], 0, 0
    for line in packed:
        while len(line.encode()) > PART_BYTES // 4:        # one enormous line of wide characters
            line = line[:len(line) // 2]
        cost = len(line.encode()) + 1
        if cur and (chars + len(line) + 1 > PART_CHARS or size + cost > PART_BYTES or len(cur) >= PART_LINES):
            parts.append(cur)
            cur, chars, size = [], 0, 0
        cur.append(line)
        chars, size = chars + len(line) + 1, size + cost
    return parts + [cur] if cur or not parts else parts


def render(doc, part=1, find=""):
    """(text, table): one part of a page for the model. Title and address first, then the main content."""
    lines, table = flatten(doc)
    # Remove likely credentials before search or pagination separates a value from its label.
    lines = logs.redact("\n".join(lines))[0].split("\n") if lines else []
    if find and (words := [w for w in clean(find, True).lower().split() if w]):
        hits = ([i for i, line in enumerate(lines) if all(w in line.lower() for w in words)]
                or [i for i, line in enumerate(lines) if any(w in line.lower() for w in words)])
        keep = sorted({j for i in hits for j in (i, i + 1) if j < len(lines)})
        lines = [lines[i] for i in keep] or [f"Nothing on the page matches “{' '.join(words)[:60]}”. Use browser_read without find."]
    parts = parts_of(lines)
    part = max(1, min(part, len(parts)))
    head = f"{one(doc.get('title'), 80) or 'Untitled'} — {clean(str(doc.get('url') or ''), True)[:200]}"
    # Where the search box is, said first: on a large site it sits far down the listing and models guess its number.
    if box := next((e for e in table.values() if classify(e) == "field" and not secret(e)
                    and (e.get("type") == "search" or re.search(r"(?i)\bsearch\b", str(e.get("name")) + " " + str(e.get("hint"))))), None):
        head += f"\nsearch box: F{box['n']}"
    tail = []
    if part < len(parts):
        tail.append(f"(part {part} of {len(parts)}: browser_read part={part + 1} for more, or find=words)")
    elif doc.get("cut"):
        tail.append("(the page is longer than can be read: this is its beginning)")
    return "\n".join([head, *(parts[part - 1] or ["(the page shows no text)"]), *tail]), table


def host_of(url):
    try:
        u = urllib.parse.urlsplit(url)
        return clean(u.hostname or u.scheme or "", True)[:60]
    except ValueError:
        return ""


def web_page(url):
    """An actual web document. Browser internals, local files and opaque URLs are outside the tools' scope."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    try:
        return bool(urllib.parse.urlsplit(url).hostname)
    except ValueError:
        return False


class Browser:
    """One connection, with a separate last tab and exclusive ownership of new tabs for each conversation."""

    def __init__(self, link=None, settle=SETTLE, pause=0.4):
        self.link, self.settle_for, self.pause, self.cfg = link or Link(), settle, pause, {}
        self.numbers, self.hosts, self.owners, self.chat = {}, set(), {}, ""
        self.forget()

    def forget(self):
        """After the connection is lost: sessions and script worlds died with it. Tab numbers are kept."""
        self.sessions, self.worlds, self.tables, self.own, self.last = {}, {}, {}, [], None
        self.previous = {}

    def select_chat(self, chat):
        """MCP calls are serial. A link or field number always refers to this chat's last page."""
        if chat != self.chat:
            if self.last is not None:
                self.previous[self.chat] = self.last
            self.chat, self.last = chat, self.previous.pop(chat, None)
            self.tables.clear()
            self.hosts.clear()

    def cmd(self, method, params=None, session=None, timeout=None):
        try:
            return self.link.cmd(self.cfg, method, params, session, timeout)
        except OSError:
            self.forget()
            raise

    # -- tabs

    def targets(self, timeout=None):
        all_tabs = [t for t in self.cmd("Target.getTargets", timeout=timeout).get("targetInfos") or []
                    if isinstance(t, dict) and t.get("type") == "page" and isinstance(t.get("targetId"), str)]
        # Do not mistake a hidden tab for a new one, or expose other chats' titles to this chat.
        self.existing = {t["targetId"] for t in all_tabs}
        web = [t for t in all_tabs if web_page(t.get("url"))]
        live = {t["targetId"] for t in web}
        self.own = [t for t in self.own if t in live]
        self.owners = {t: c for t, c in self.owners.items() if t in self.existing}
        self.previous = {c: t for c, t in self.previous.items() if t in live}
        for target in self.sessions.keys() - live:
            self.worlds.pop(self.sessions.pop(target), None)
            self.tables.pop(target, None)
        found = [t for t in web if self.owners.get(t["targetId"], self.chat) == self.chat]
        for t in found:
            self.numbers.setdefault(t["targetId"], len(self.numbers) + 1)
        self.hosts |= {host_of(str(t.get("url") or "")) for t in found} | {""}     # sites already open are not news (see arrived)
        return sorted(found, key=lambda t: self.numbers[t["targetId"]])

    def target(self, number=None):
        """The tab with this number, else the one used last. Reading it makes it the one follow, type and press mean."""
        tabs = self.targets()
        if number is not None:
            if not (found := next((t["targetId"] for t in tabs if self.numbers[t["targetId"]] == number), None)):
                raise bad(f"There is no tab {number}.", "browser_tabs lists them.")
            self.last = found
        elif self.last not in {t["targetId"] for t in tabs}:
            self.last = None
            raise bad("No page has been opened or read yet.", "Use browser_open, or browser_tabs and then browser_read with tab=N.")
        return self.last

    def session(self, target):
        if target not in self.sessions:
            self.sessions[target] = str(self.cmd("Target.attachToTarget", {"targetId": target, "flatten": True}).get("sessionId"))
        return self.sessions[target]

    def js(self, target, op, arg=None):
        """Run one operation of the page script in wi's isolated world of this tab, made again after a navigation."""
        session = self.session(target)
        for again in (True, False):
            if session not in self.worlds:
                frame = self.cmd("Page.getFrameTree", session=session).get("frameTree", {}).get("frame", {})
                if not web_page(frame.get("url")):
                    raise bad("Only HTTP and HTTPS tabs can be used.")
                self.worlds[session] = self.cmd("Page.createIsolatedWorld", {"frameId": frame["id"], "worldName": "wi"}, session).get("executionContextId")
            try:
                r = self.cmd("Runtime.evaluate", {"expression": f"({LIBRARY}){MARK}({json.dumps(op)}, {json.dumps(arg or {})})",
                                                  "contextId": self.worlds[session], "returnByValue": True, "userGesture": op == "click"}, session)
            except Refused:
                self.worlds.pop(session, None)          # the document changed under us: its world is gone
                if again:
                    continue
                raise
            if "exceptionDetails" in r:
                raise no("The page could not be read.")
            value = r.get("result", {}).get("value") if isinstance(r.get("result"), dict) else None
            if (isinstance(value, dict) and value.get("blocked") is True) or (
                    op in ("collect", "state") and not (isinstance(value, dict) and web_page(value.get("url")))):
                raise bad("Only HTTP and HTTPS tabs can be used.")
            return value

    def settle(self, target):
        """Wait for the document to finish loading, a little longer for its scripts, never more than settle_for seconds."""
        end = time.monotonic() + self.settle_for
        time.sleep(self.pause)
        while time.monotonic() < end:
            try:
                state = self.js(target, "state")
                if isinstance(state, dict) and state.get("ready") == "complete" and state.get("url") != "about:blank":
                    break
            except (Refused, Slow, WiError):
                pass
            time.sleep(0.2)
        time.sleep(self.pause)

    def load(self, target, url):
        """A plain GET of an address in one of our own tabs: no click, no page script decides anything."""
        session = self.session(target)
        self.worlds.pop(session, None)
        self.tables.pop(target, None)
        result = self.cmd("Page.navigate", {"url": url}, session, timeout=2 * self.link.patience)
        if result.get("errorText"):
            raise no(f"The page could not be loaded ({one(result['errorText'], 60)}).")
        self.worlds.pop(session, None)
        self.settle(target)

    def outside(self, url, here=""):
        """Refuse an address of this computer or the local network, unless the config allows them or the page that
        links to it is on that very host: a web page must not be able to point the model at the router or a local API."""
        if local(url) and not self.cfg.get("browser_local_addresses") and host_of(url) != (host_of(here) or None):
            raise bad("That address was not opened: it is on this computer or the local network.", "The user can open it themselves.")

    def arrived(self, target, url):
        """The first lines of a result after loading `url`: a site not seen before in this process is named, and so is
        a redirect that ended on another site or on an address that looks like an action. Said after the fact: the
        request has gone out. The app can show these lines; nothing else can be done about a redirect from here."""
        state = self.js(target, "state")
        now = str(state.get("url") or "") if isinstance(state, dict) else ""
        notes = [f"New site: {h}." for h in dict.fromkeys((host_of(url), host_of(now))) if h not in self.hosts]
        self.hosts |= {host_of(url), host_of(now)}
        if now and host_of(now) != host_of(url) or now.split("#")[0] != url.split("#")[0] and address(now):
            notes.append(f"The address redirected to {clean(now.split('?')[0], True)[:120]}"
                         + (f", which looks like an action (“{word}”)." if (word := acting(*parts_for_words(now))) else "."))
        return "".join(note + "\n" for note in notes)

    def fresh(self, url):
        """A new background tab of our own with this address. Only tabs made here are ever closed, the oldest first."""
        self.targets()              # the tabs already there keep the lower numbers
        target = self.cmd("Target.createTarget", {"url": "about:blank", "background": True}).get("targetId")
        if not isinstance(target, str) or not target or target in self.numbers or target in self.existing:
            raise no("The browser did not open a tab.")
        self.own.append(target)
        self.owners[target] = self.chat
        self.numbers.setdefault(target, len(self.numbers) + 1)
        while len(self.own) > OWN_TABS:
            # Recycle this chat's oldest tab. With four other chats using the shared budget,
            # give the oldest tab back to the user without closing it or exposing it to this chat.
            old = next((t for t in self.own[:-1] if self.owners[t] == self.chat), self.own[0])
            self.own.remove(old)
            try:
                if self.owners[old] == self.chat:
                    self.cmd("Target.closeTarget", {"targetId": old})
                elif session := self.sessions.get(old):
                    self.cmd("Emulation.clearDeviceMetricsOverride", session=session, timeout=2)
            except (Refused, Slow):
                pass
        self.last = target
        # Set the layout before the site's first media query. Only this tab's
        # renderer changes, even if the user's window is tiled or ultrawide.
        session = self.session(target)
        try:
            self.cmd("Emulation.setDeviceMetricsOverride", DESKTOP_VIEW, session, timeout=2)
        except (Refused, Slow):
            pass  # A browser without emulation can still read and navigate.
        self.load(target, url)
        return target

    def page(self, target, part=1, find=""):
        doc = self.js(target, "collect")
        if not isinstance(doc, dict):
            raise no("The page could not be read.")
        text, self.tables[target] = render(doc, part, find)
        return f"tab {self.numbers[target]}{' (the assistant’s own)' if target in self.own else ''}: " + text

    def element(self, want, kind):
        """(target, fresh facts) for the element the model named on the page last read: a number such as L3, or its name."""
        target = self.target()
        if target not in self.tables:
            self.page(target)
        table = self.tables[target]
        m = REF.fullmatch(want)
        n = int(m[1] or m[3]) if m else None
        if n is None:
            name = one(want).lower()
            of = [e for e in table.values() if classify(e) == kind]
            exact = [e for e in of if one(e.get("name")).lower() == name] or [e for e in of if name and one(e.get("name")).lower().startswith(name)]
            if len(exact) != 1:
                have = "; ".join(f"{one(e.get('name'), 30)} ({kind[0].upper()}{e['n']})" for e in of[:10])
                raise bad(f"Give the {kind}'s number.", f"This page has: {have}." if have else f"This page has no {kind}s. Read it with browser_read.")
            n = exact[0]["n"]
        el = self.js(target, "pick", {"n": n})
        if not isinstance(el, dict) or el.get("n") != n:
            raise bad(f"There is no {kind} {n} on this page now.", "Read the page again with browser_read.")
        if not el.get("shown"):
            raise bad(f"{kind.capitalize()} {n} is hidden on the page.", "Read the page again with browser_read.")
        return target, el

    # -- the tools

    def tabs(self, args):
        tabs = self.targets()
        rows = [f"{self.numbers[t['targetId']]}. {one(t.get('title'), 60) or 'Untitled'} — {host_of(str(t.get('url') or '')) or 'no address'}"
                + (" (the assistant’s own)" if t["targetId"] in self.own else "") + (" (last used)" if t["targetId"] == self.last else "")
                for t in tabs[:MAX_TABS]]
        more = [f"… and {len(tabs) - MAX_TABS} more"] if len(tabs) > MAX_TABS else []
        return "\n".join(rows + more) or "No web tab is available."

    def open(self, args):
        url = args["url"].strip()
        if "://" not in url:        # models write a bare host; a script or file address still has no "//" and is refused below
            url = ("http://" if re.match(r"(localhost|127\.\d+\.\d+\.\d+)(:\d+)?(/|$)", url) else "https://") + url
        if reason := address(url):
            raise bad(f"That address was not opened: {reason}.",
                      "The user can open it themselves." if "action" in reason else "Give an http or https address.")
        self.outside(url)
        target = self.fresh(url)
        return self.arrived(target, url) + self.page(target)

    def read(self, args):
        return self.page(self.target(args.get("tab")), args.get("part", 1), args.get("find", ""))

    def follow(self, args):
        target, el = self.element(args["link"], "link")
        if reason := not_a_link(el):
            if classify(el) == "field":
                raise bad("That is a field, not a link.", "Use browser_type.")
            if el.get("href") and not web_page(el["href"]):
                raise bad("This link was not followed because only http and https addresses can be loaded.")
            raise bad(f"“{one(el.get('name'), 40)}” was not followed: {reason}.", "Use browser_press_button, which asks the user first.")
        self.outside(el["href"], str((self.js(target, "state") or {}).get("url") or ""))
        if target in self.own:
            self.load(target, el["href"])
        else:                       # a link on one of the user's tabs opens in a tab of ours: theirs stays where it is
            target = self.fresh(el["href"])
        return self.arrived(target, el["href"]) + self.page(target)

    def ours(self, target, what):
        if target not in self.own:
            raise bad(f"That tab is the user's own: the assistant only {what} in tabs it opened.",
                      "Open the page's address with browser_open first.")

    def type(self, args):
        target, el = self.element(args["field"], "field")
        self.ours(target, "types")
        name = one(el.get("name"), 40) or "the field"
        if classify(el) != "field":
            raise bad(f"“{name}” is not a field.", f"Use {TOOL_FOR.get(classify(el), 'browser_read')}.")
        if secret(el):
            raise bad(f"“{name}” holds a password or a code: the user types those themselves.")
        if "text" not in args and not args.get("search"):
            raise bad("Give the text to type.")
        # Without text, search=true runs the search with what the field already holds: models fill first, then send.
        done = self.js(target, "fill", {"n": el["n"], "text": args["text"]}) if "text" in args else "ok"
        if done != "ok":
            raise bad({"no": "That choice is not offered: read the field's options first.", "locked": f"“{name}” cannot be changed.",
                       "secret": f"“{name}” holds a password or a code: the user types those themselves."}.get(done, "The field is gone: read the page again."))
        if not args.get("search"):
            return f"Filled “{name}”. Nothing was sent." + (" For a search box, search=true runs the search." if isinstance(el.get("form"), dict) and el["form"].get("method") == "get" else "")
        form, here = el.get("form") if isinstance(el.get("form"), dict) else {}, self.js(target, "state") or {}
        got = self.js(target, "geturl", {"n": el["n"]}) if form.get("method") == "get" else None
        url, typed = (got.get("url"), got.get("own")) if isinstance(got, dict) else (None, None)
        # A search is a GET to the site the page is on. The typed words are the user's, and "buy a kettle" is a fine
        # thing to search for; the form's address and every other field it sends (hidden ones too) are the page's, and
        # are checked for action words: action=deleteall in a search form is not a search.
        fields = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True) if isinstance(url, str) else []
        if (not isinstance(url, str) or host_of(url) != host_of(str(here.get("url"))) or address(url.split("?")[0])
                or urllib.parse.urlsplit(url).scheme != urllib.parse.urlsplit(str(here.get("url"))).scheme
                or acting(*(k for k, _ in fields), *(v for _, v in fields if v != typed))):
            raise bad(f"Filled “{name}”, but this is not a plain search box, so nothing was sent.", "Use browser_press_button on its button.")
        self.load(target, url)
        sent = ", ".join(dict.fromkeys(one(k, 30) for k, _ in fields[:12]))
        return f"Searched {host_of(url)}{one(urllib.parse.urlsplit(url).path, 80)} (fields sent: {sent or 'none'}).\n" + self.page(target)

    def press_button(self, args):
        target, el = self.element(args["control"], "control")
        self.ours(target, "presses")
        name = one(el.get("name"), 40) or "the control"
        if (kind := classify(el)) != "control":     # a number from another page, or a plain link: never clicked on a guess
            raise bad(f"“{name}” is not a button.", f"Use {TOOL_FOR[kind]}." if kind else "Read the page again with browser_read.")
        if self.js(target, "click", {"n": el["n"]}) != "ok":
            raise bad("The control is gone: read the page again.")
        self.settle(target)
        return f"Pressed “{name}”.\n" + self.page(target)

    def picture(self, args):
        """A JPEG of what the tab shows, scaled so its longer edge is at most SHOT_EDGE pixels."""
        target = self.target(args.get("tab"))
        session = self.session(target)
        view = self.cmd("Page.getLayoutMetrics", session=session).get("cssVisualViewport")
        view = view if isinstance(view, dict) else {}
        number = lambda key, default: view[key] if isinstance(view.get(key), (int, float)) and 0 <= view[key] < 100000 else default
        width, height = number("clientWidth", 1280) or 1280, number("clientHeight", 800) or 800
        for quality, shrink in ((60, 1), (35, 0.6)):
            clip = {"x": number("pageX", 0), "y": number("pageY", 0), "width": width, "height": height,
                    "scale": round(min(1, SHOT_EDGE / max(width, height)) * shrink, 3)}
            try:
                # Screenshots happen outside the page script. Check the document on both sides of capture.
                before = self.js(target, "state")["url"]
                data = self.cmd("Page.captureScreenshot", {"format": "jpeg", "quality": quality, "clip": clip}, session).get("data")
                if self.js(target, "state")["url"] != before:
                    raise bad("The page changed during capture. Read the tab again.")
            except Slow:
                raise no("The browser did not draw that tab in time: a tab in the background of a hidden window is not drawn.") from None
            if isinstance(data, str) and data.startswith("/9j/") and len(data) <= SHOT_BYTES and re.fullmatch(r"[A-Za-z0-9+/=]+", data):
                return [{"type": "image", "data": data, "mimeType": "image/jpeg"},
                        mcp.text_block(f"A picture of tab {self.numbers[target]}, {round(width * clip['scale'])}×{round(height * clip['scale'])}.")]
        raise no("The picture of that tab is too large to show.")

    def close(self):
        """Leave each chat's last tab for the user to see, releasing its viewport override."""
        leave = set(self.previous.values()) | {self.last}
        if self.link.ws and any(t not in leave for t in self.own):
            # The user may have repurposed an old tab to view a file since our last call.
            try:
                self.targets(timeout=2)
            except (OSError, Slow, Refused, WiError):
                leave.update(self.own)
        for target in self.own:
            if not self.link.ws:
                break
            try:
                if target not in leave:
                    self.link.cmd(self.cfg, "Target.closeTarget", {"targetId": target}, timeout=2)
                elif session := self.sessions.get(target):
                    self.link.cmd(self.cfg, "Emulation.clearDeviceMetricsOverride", session=session, timeout=2)
            except (OSError, Slow, Refused, WiError):
                pass
        self.link.drop()
        self.forget()  # A subsequent call cannot reuse these sessions or reclaim a tab left to the user.

    def run(self, name, args, cfg):
        """One tool call. A connection that died is made again once for the tools that only read or load; a type or a
        press is never repeated, because the first one may have happened."""
        self.cfg = cfg
        for again in (name not in ACT, False):
            try:
                return getattr(self, name)(dict(args))
            except OSError:
                if not again:
                    raise no("The connection to the browser was lost.", "Read the page again with browser_read.") from None
            except Slow:
                raise no("The browser did not answer in time.", "Try again.") from None
            except Refused:
                raise no("The browser could not do that: the tab may have been closed.", "browser_tabs lists the open tabs.") from None


class Server(mcp.Server):
    """`wi browser-mcp`: the same protocol as wi's own server, with the browser tools and one Browser for its life.
    Nothing is offered unless `browser_enabled` is set."""

    def __init__(self, env=None, browser=None):
        super().__init__(list(TOOLS), env)
        self.browser = browser or Browser()

    def listing(self):
        if not config.load(self.environ())["browser_enabled"]:
            return []
        return [{"name": t.name, "description": t.description,
                 "inputSchema": {"type": "object", "properties": {k: {"type": v["type"]} for k, v in t.fields.items()},
                                 **({"required": list(t.required)} if t.required else {})}} for t in TOOLS.values()]

    def call(self, name, arguments):
        tool = TOOLS[name]
        try:
            if isinstance(arguments, dict):         # models write a number as text, and a missing number as 0
                arguments = {k: int(v) if tool.fields.get(k) is INT and isinstance(v, str) and v.strip().isdigit() else v for k, v in arguments.items()}
                arguments = {k: v for k, v in arguments.items() if not (tool.fields.get(k) is INT and v == 0)}
            args = mcp.check(tool, arguments)
            cfg = config.load(self.environ())
            config.refuse_if_paused(cfg)
            if not cfg["browser_enabled"]:
                raise no("The browser tools are switched off.", "Set browser_enabled in the wi config.", "not_configured")
            if not self.session and self.environ().get("WI_CHAT_MCP") == "1":
                raise bad("Open a local chat to use the browser.")
            self.browser.select_chat(self.session)
            content = self.browser.run(name, args, cfg)
        except WiError as e:
            return {"content": [mcp.text_block(mcp.error_text(e))], "isError": True}
        except Exception as e:                      # Keep browser content and arguments out of diagnostic logs.
            return {"content": [mcp.text_block(f"wi failed unexpectedly ({type(e).__name__}).")], "isError": True}
        if isinstance(content, str):
            content = [{"type": "text", "text": mcp.fenced("browser_" + name, mcp.private_text(content))}]
        return {"content": content, "isError": False}


def check(env=None, wait=CALL_WAIT):
    """Connect, count the tabs and let go: what `wi browser-mcp --check` reports. No title or address is returned."""
    cfg = config.load(os.environ if env is None else env)
    browser = Browser(Link(wait=wait, approve=max(wait, 1)))
    browser.cfg = cfg
    try:
        return {"tabs": len(browser.targets())}
    except WiError as error:
        # A one-shot check has the same deadline for the handshake and the
        # waiting caller. Give the same next step whichever times out first.
        if error.code == "browser_approval":
            raise no("Approve the connection in Brave, then run the check again.", "", error.code) from None
        raise
    except (OSError, Slow, Refused):
        raise no("The browser did not answer.") from None
    finally:
        browser.link.drop()
