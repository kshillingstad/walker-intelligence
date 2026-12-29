"""The host side of a work run's one way out of its private network: a Unix socket in the run's folder, answered here.

A sandboxed run has no network of its own; work_inner.py passes its connections to this socket as plain bytes, and
what happens to them is decided on this side, where the run cannot reach:
  ModelGate  a local run. Each connection is read as one HTTP request and only a chat completion for the run's own model
             (and the model list) is asked of the model server again, in our words. The server's other calls (pull,
             push, create, delete, copy: Ollama's /api) never pass: a pull of "host/x/<data>" would carry data out.
  HostGate   a remote run whose model lists its `hosts`. Each connection must open with CONNECT to one of those names on
             port 443, at a public address; then the bytes (TLS) are passed along. Nothing else of the network exists.
"""
import contextlib
import http.client
import ipaddress
import json
import os
import re
import socket
import threading

from wi import work_inner

HEAD_BYTES, BODY_BYTES, HEAD_WAIT, CONNECT_WAIT = 16 << 10, 16 << 20, 30, 10
CHAT, LIST = ("POST", "/v1/chat/completions"), ("GET", "/v1/models")
HOST = re.compile(r"(?=.{1,253}\Z)(?:\*\.)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
REASONS = {400: "Bad Request", 403: "Forbidden", 413: "Payload Too Large", 502: "Bad Gateway"}


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def head(conn):
    """(method, target, {header: value}, bytes already read past the head) of one HTTP request, or Refused."""
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > HEAD_BYTES or not (more := conn.recv(4096)):
            raise Refused(400, "Not a request.")
        data += more
    top, _, rest = data.partition(b"\r\n\r\n")
    lines = top.decode("latin-1").split("\r\n")
    first = lines[0].split(" ")
    if len(first) != 3 or not first[2].startswith("HTTP/1."):
        raise Refused(400, "Not a request.")
    return first[0], first[1], {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}, rest


def public(host, port):
    """A connection to the name at a public address only: a listed name that resolves to this machine or the local
    network is not a way in to them."""
    for family, kind, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if ipaddress.ip_address(address[0].split("%")[0]).is_global:
            s = socket.socket(family, kind, proto)
            try:
                s.settimeout(CONNECT_WAIT)
                s.connect(address)
                s.settimeout(None)
                return s
            except OSError:
                s.close()
    raise OSError("no public address")


class Gate:
    """Listens on `folder`/model.sock and gives every connection its own thread in handle(). close() ends them all."""

    def __init__(self, folder):
        self.server, self.open, self.lock, self.refused = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), set(), threading.Lock(), []
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:                                            # through the descriptor: a socket's own path may be at most 107 bytes
            self.server.bind(f"/proc/self/fd/{fd}/model.sock")
        finally:
            os.close(fd)
        self.server.listen(work_inner.BACKLOG)
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def keep(self, sock):
        with self.lock:
            self.open.add(sock)
        return sock

    def one(self, conn):
        self.keep(conn).settimeout(HEAD_WAIT)
        try:
            if self.handle(conn, *head(conn)):
                return                                  # passed on to threads of its own
        except Refused as e:
            self.refused.append(e.message)
            body = json.dumps({"error": {"message": e.message}}).encode()
            with contextlib.suppress(OSError):
                conn.sendall(f"HTTP/1.1 {e.status} {REASONS[e.status]}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                             "Connection: close\r\n\r\n".encode() + body)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        self.drop(conn)

    def drop(self, sock):
        with self.lock:
            self.open.discard(sock)
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        sock.close()

    def close(self):
        with contextlib.suppress(OSError):
            self.server.shutdown(socket.SHUT_RDWR)
        self.server.close()
        with self.lock:
            held = list(self.open)
        for sock in held:                               # a request still waiting on the model would hold its slot
            self.drop(sock)


class ModelGate(Gate):
    """One request per connection, and only the two a run needs. The request is made again from its parsed parts, so
    nothing the run wrote (headers, a second request behind the first, a duplicate key) reaches the server as written."""

    def __init__(self, folder, port, model):
        self.port, self.model = port, model
        super().__init__(folder)

    def handle(self, conn, method, target, headers, rest):
        if (method, target) not in (CHAT, LIST):
            raise Refused(403, "A work run may only ask its model for a completion.")
        size = headers.get("content-length", "0")
        if "transfer-encoding" in headers or not size.isdigit() or int(size) > BODY_BYTES:
            raise Refused(413, "That request cannot be passed on.")
        body = rest[:int(size)]
        while len(body) < int(size):
            if not (more := conn.recv(min(work_inner.CHUNK, int(size) - len(body)))):
                raise Refused(400, "Not a request.")
            body += more
        sent = None
        if (method, target) == CHAT:
            try:
                asked = json.loads(body)
            except ValueError:
                asked = None
            if not isinstance(asked, dict) or asked.get("model") != self.model:
                raise Refused(403, "A work run may only ask its own model.")
            sent = json.dumps(asked).encode()
        up = http.client.HTTPConnection("127.0.0.1", self.port, timeout=CONNECT_WAIT)
        try:
            try:
                up.connect()
            except OSError:
                raise Refused(502, "The model server did not answer.") from None
            self.keep(up.sock).settimeout(None)         # a model may think for as long as the run's own time limit allows
            up.request(method, target, sent, {"Content-Type": "application/json", "Accept": headers.get("accept", "*/*")} if sent else {})
            reply = up.getresponse()
            conn.settimeout(None)
            conn.sendall(f"HTTP/1.1 {reply.status} {reply.reason}\r\nContent-Type: {reply.getheader('Content-Type', 'application/json')}\r\n"
                         "Cache-Control: no-cache\r\nConnection: close\r\n\r\n".encode("latin-1"))
            while data := reply.read1(work_inner.CHUNK):
                conn.sendall(data)
        finally:
            if up.sock:
                with self.lock:
                    self.open.discard(up.sock)
            up.close()


class HostGate(Gate):
    """CONNECT to a listed name on port 443, then bytes. A name is listed exactly, or as `*.example.org` for what is under it."""

    def __init__(self, folder, hosts, connect=None):
        self.hosts, self.connect = [h for h in hosts if HOST.fullmatch(h)], connect
        super().__init__(folder)

    def handle(self, conn, method, target, headers, rest):
        host, _, port = target.lower().rpartition(":")
        if method != "CONNECT" or port != "443" or not HOST.fullmatch(host) or host.startswith("*") or not any(
                host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in self.hosts):
            raise Refused(403, "A work run may only reach its model's provider.")
        try:
            up = self.keep((self.connect or public)(host, 443))
        except (OSError, ValueError):
            raise Refused(502, "The provider could not be reached.") from None
        conn.settimeout(None)
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        if rest:
            up.sendall(rest)
        work_inner.join(conn, up)
        return True
