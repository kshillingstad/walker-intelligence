"""wi engine: the assistant's private, local-only opencode server. start | stop | status | models."""
import argparse

from wi import engine
from wi.render import clean
from wi.result import OK, WiError, emit, envelope, fail

RESTART = "The model list changed since the engine started: run `wi engine stop` to use it"


def model_lines(models):
    return [f"{'*' if m['default'] else ' '} {m['name']}" + (f"  “{clean(m['label'], True)}”" if m["label"] != m["name"] else "")
            + f"  as {m['id']}" + ("" if m["available"] else "  (not installed)") for m in models]


def run(argv, prog="engine"):
    p = argparse.ArgumentParser(prog="wi engine", description=__doc__)
    p.add_argument("action", choices=("start", "stop", "status", "models"))
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.action == "start":
            engine.ensure()
        stopped = args.action == "stop" and engine.stop()
        state = engine.status()
    except WiError as e:
        return fail("engine", e, args.json)
    listed = model_lines(state["models"]) + ([RESTART] if state.get("restart") else [])
    if args.action == "models":
        emit(envelope("engine.models", {"models": state["models"], "restart": bool(state.get("restart"))}), args.json,
             "\n".join(listed) or "No model is configured")
        return OK
    if args.action == "stop":
        text = "Stopped the engine" if stopped else "The engine was not running"
    elif state["state"] == "running":
        text = f"The engine is running on port {state['port']} (pid {state['pid']}) with {state['model']}, local only"
    else:
        text = "The engine is stopped"
    if args.action == "status" and listed:
        text += "\n" + "\n".join(listed)
    emit(envelope("engine", {**state, **({"stopped": bool(stopped)} if args.action == "stop" else {})}), args.json, text)
    return OK
