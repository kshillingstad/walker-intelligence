"""What runs first inside the work sandbox: `python -I work_inner.py [--tasks N] [--relay PORT SOCKET] [--auth FILE] -- PROGRAM ARGS...`.

A sandbox without a network cannot reach the model server on the host's loopback, so `--relay` listens on the sandbox's
own 127.0.0.1:PORT and passes every connection to a Unix socket that wi answers outside (see wi.work.Relay): the one
address the sandbox can talk to. `--auth` loads one exported login into the sandbox's own opencode before the run.
`--tasks` caps how many processes and threads the sandbox may hold at once (counted per user namespace, so only its own).
Standard library only, and nothing of wi is imported: this file is bound into the sandbox alone.
"""
import json
import resource
import socket
import subprocess
import sys
import threading

CHUNK, BACKLOG = 65536, 32


def pipe(source, target):
    """Copy one direction until it ends, then close both: a half-open connection would hold a model slot."""
    try:
        while data := source.recv(CHUNK):
            target.sendall(data)
    except OSError:
        pass
    finally:
        for s in (source, target):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


def join(a, b):
    for source, target in ((a, b), (b, a)):
        threading.Thread(target=pipe, args=(source, target), daemon=True).start()


def serve(server, connect):
    """Accept until the listener is closed; `connect()` opens the other side of each connection."""
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        try:
            join(conn, connect())
        except OSError:
            conn.close()


def unix(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)
    return s


def listen(port, path):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(BACKLOG)
    threading.Thread(target=serve, args=(server, lambda: unix(path)), daemon=True).start()
    return server


def fail(message):
    """As one of opencode's own error events, so the reader outside reports it like any other failure."""
    print(json.dumps({"type": "error", "error": {"message": message}}), flush=True)
    return 1


def main(argv):
    relay = auth = tasks = None
    while argv and argv[0] != "--":
        if argv[0] == "--tasks" and len(argv) >= 2 and argv[1].isdigit():
            tasks, argv = int(argv[1]), argv[2:]
        elif argv[0] == "--relay" and len(argv) >= 3 and argv[1].isdigit():
            relay, argv = (int(argv[1]), argv[2]), argv[3:]
        elif argv[0] == "--auth" and len(argv) >= 2:
            auth, argv = argv[1], argv[2:]
        else:
            return fail("The sandbox was started wrongly.")
    command = argv[1:]
    if not command:
        return fail("The sandbox was started wrongly.")
    try:
        if tasks:
            # A host or build runner can already impose a stricter process cap.
            # Never raise its soft limit or try to exceed its hard limit.
            for limit in resource.getrlimit(resource.RLIMIT_NPROC):
                if limit != resource.RLIM_INFINITY:
                    tasks = min(tasks, limit)
            resource.setrlimit(resource.RLIMIT_NPROC, (tasks, tasks))
        if relay:
            listen(*relay)
        if auth:
            done = subprocess.run([command[0], "--standalone", "auth", "import", auth], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            if done.returncode:
                return fail("The login for the remote model could not be loaded.")
        return subprocess.run(command, stdin=subprocess.DEVNULL).returncode
    except (OSError, ValueError, subprocess.SubprocessError):
        return fail("The sandbox could not start its program.")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
