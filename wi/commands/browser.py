"""wi browser-mcp: serve the browser tools (tabs, open, read, follow, type, press, screenshot) to the assistant's engine
over standard input and output. The tools work in your own running browser through its remote-debugging switch."""
import argparse
import signal
import sys

from wi import browser, mcp
from wi.result import OK, WiError, emit, envelope, fail


def run(argv, prog="browser-mcp"):
    p = argparse.ArgumentParser(prog="wi browser-mcp", description=__doc__)
    p.add_argument("--check", action="store_true", help="connect once, say how many tabs are open, and exit (nothing is read)")
    p.add_argument("--wait", type=int, default=browser.CALL_WAIT, metavar="SECONDS", help="with --check: how long to wait for you to allow the connection")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if not args.check:
        server = browser.Server()
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))       # the engine ends its tool servers with this
        try:
            return mcp.serve_stdio(server)
        finally:
            server.browser.close()
    try:
        found = browser.check(wait=max(1, min(args.wait, 600)))
    except WiError as e:
        return fail("browser", e, args.json)
    emit(envelope("browser.check", found), args.json, f"Connected to the browser: {found['tabs']} tabs open")
    return OK
