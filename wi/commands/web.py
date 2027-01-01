"""wi web: the optional browser front end (docs/WEB.md). serve [--demo] | open | url | status | stop.

serve runs the server in the foreground on 127.0.0.1 (what the user service runs); open starts it when needed and
shows the page with web_open; url prints the address with its token, for ssh -L; status prints JSON without the token;
stop ends a running server. Off unless web_enabled is set.
"""
import argparse
import json
import sys

from wi import config, web
from wi.result import OK, UNAVAILABLE, WiError, emit, envelope, fail


def run(argv, prog="web"):
    p = argparse.ArgumentParser(prog="wi web", description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    for name, text in (("serve", "run the server in the foreground"), ("open", "start the server when needed and show the page"),
                       ("url", "print the page address with its token"), ("status", "print {running, port, pid} as JSON (never the token)"),
                       ("stop", "stop the running server")):
        one = sub.add_parser(name, help=text)
        if name == "serve":
            one.add_argument("--demo", action="store_true", help="serve made-up conversations instead of the engine (source checkout only)")
        if name in ("open", "stop"):
            one.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    as_json = getattr(args, "json", False)
    try:
        cfg = config.load()
        # Stopping stays possible after the front end was switched off; everything else refuses.
        if args.action != "stop":
            web.require_enabled(cfg)
        if args.action == "serve":
            def ready(server):
                sys.stderr.write(f"wi web: serving on http://{web.HOST}:{server.port}/ (wi web url prints the address with its token)\n")
            web.serve(demo=args.demo, ready=ready)
            return OK
        if args.action == "status":
            info = web.running()
            print(json.dumps({"running": bool(info), "port": info["port"] if info else None, "pid": info["pid"] if info else None}))
            return OK
        if args.action == "url":
            info = web.running()
            if not info:
                raise WiError("not_running", "The web server is not running.", "Run: wi web open", UNAVAILABLE)
            print(web.url(info))
            return OK
        if args.action == "open":
            info = web.start()
            web.show(info, cfg)
            emit(envelope("web.open", {"running": True, "port": info["port"], "pid": info["pid"]}), as_json, "Opened the page")
            return OK
        stopped = web.stop()
        emit(envelope("web.stop", {"stopped": stopped}), as_json, "Stopped the web server" if stopped else "The web server was not running")
        return OK
    except WiError as error:
        return fail("web", error, as_json)
