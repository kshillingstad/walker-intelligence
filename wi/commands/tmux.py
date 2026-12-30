"""Read local tmux panes, search recent output and open WI's terminal agents. Build access is granted in chat."""
import argparse
import signal
from threading import Event

from wi import config, indexing, tmux, tmux_index
from wi.render import clean
from wi.result import OK, UNAVAILABLE, USAGE, WiError, emit, envelope, fail


def watch(stop):
    """Reload settings each poll. A paused desktop keeps no terminal index."""
    paused = False
    try:
        while not stop.is_set():
            cfg = config.load()
            if not cfg.get("tmux_enabled") or not cfg.get("tmux_index_enabled", True):
                break
            if config.paused(cfg) or not indexing.enabled("terminal"):
                if not paused:
                    tmux_index.clear()
                paused = True
            else:
                tmux_index.refresh(cfg)
                paused = False
            stop.wait(2)
    finally:
        tmux_index.clear()
    return OK


def run(argv, prog="tmux"):
    parser = argparse.ArgumentParser(prog="wi tmux", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("watch", help="keep the local index current until stopped")
    sub.add_parser("mcp", help="serve the local assistant's tmux tools over stdio")
    for name, help_text in (("list", "show sessions, windows and panes"),
                            ("agents", "show coding agents in local tmux panes and their status"),
                            ("open", "focus an agent using its reference from wi tmux agents"),
                            ("search", "find recent pane output in the local index"),
                            ("clear", "drop the index (watch will rebuild it if enabled)")):
        action = sub.add_parser(name, help=help_text)
        action.add_argument("--json", action="store_true")
        if name == "search":
            action.add_argument("query")
        elif name == "open":
            action.add_argument("ref", metavar="REF")
    args = parser.parse_args(argv)
    if args.action == "mcp":
        from wi import mcp, tmux_mcp
        return mcp.serve_stdio(tmux_mcp.Server())

    operation = "tmux." + args.action
    as_json = getattr(args, "json", False)
    try:
        if args.action == "watch":
            stop = Event()
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
            try:
                return watch(stop)
            finally:
                signal.signal(signal.SIGTERM, previous)
        if args.action == "clear":
            tmux_index.clear()
            emit(envelope(operation, {"cleared": True}), as_json, "Cleared the tmux index.")
            return OK

        cfg = config.load()
        config.refuse_if_paused(cfg)
        if not cfg.get("tmux_enabled"):
            raise WiError("tmux_disabled", "Local tmux access is off.", "Enable terminal.tmux.enable to use it.", UNAVAILABLE)
        if args.action == "list":
            rows = [tmux.public_pane(row) for row in tmux.panes()]
            text = "\n".join(clean(f"{p['name']}:{p['index']} {p['pane']}  {p['program']}  {p['cwd']}", True) for p in rows)
            emit(envelope(operation, {"panes": rows}), as_json, text or "No tmux panes.")
        elif args.action == "agents":
            from wi import tmux_agents
            rows = tmux_agents.activity()
            text = "\n".join(clean(f"{p['provider']}  {p['session']}:{p['index']}  {p['state']}  {p['ref']}", True)
                             for p in rows)
            emit(envelope(operation, {"agents": rows}), as_json, text or "No terminal agents.")
        elif args.action == "open":
            if not tmux.REF.fullmatch(args.ref):
                raise WiError("invalid_argument", "Use a full agent reference from wi tmux agents.", exit=USAGE)
            from wi import agent_terminal
            agent_terminal.open_agent(args.ref)
            emit(envelope(operation, {"opened": True}), as_json)
        else:
            if not cfg.get("tmux_index_enabled", True):
                tmux_index.clear()
                raise WiError("tmux_index_disabled", "Tmux indexing is off.", "Enable terminal.tmux.index to search.", UNAVAILABLE)
            if not indexing.enabled("terminal"):
                tmux_index.clear()
                raise WiError("tmux_index_paused", "Terminal indexing is paused.", "Resume indexing in the assistant's privacy settings.", UNAVAILABLE)
            if not args.query.strip():
                raise WiError("invalid_argument", "Give some text to search for.", "", USAGE)
            hits = tmux_index.search(args.query, cfg)
            text = "\n\n".join(clean(f"{hit['name']} {hit['pane']}", True) + "\n" + clean(hit["text"]) for hit in hits)
            emit(envelope(operation, {"hits": hits}), as_json, text or "No matching pane output.")
    except WiError as error:
        return fail(operation, error, as_json)
    except OSError:
        if args.action in ("agents", "open"):
            return fail(operation, WiError("tmux_unavailable", "Could not reach the terminal agent.", exit=UNAVAILABLE), as_json)
        return fail(operation, WiError("tmux_index", "Could not access the local tmux index.", "Check XDG_RUNTIME_DIR."), as_json)
    return OK
