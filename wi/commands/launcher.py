"""wi launcher: the pieces behind asking from Walker. `ask` sends the words to the assistant: an errand runs unattended,
anything else becomes a conversation in the assistant app, and the command returns as soon as the words are sent.
With --print it only says which. Nothing is printed on success otherwise.
With launcher_route "auto" or "menu", `ask` computes and opens the answer menu instead, `rows` feeds it, and `act`
handles a row on the stored answer. "auto" recommends a handoff when a local answer is unavailable. The user
chooses whether to run it."""
import argparse
import json

from wi import launcher
from wi.result import OK, WiError, fail

ACTS = ("copy-answer", "copy-row", "copy-command", "copy-memory", "run", "agent", "session", "command", "web")


def run(argv, prog="launcher"):
    p = argparse.ArgumentParser(prog="wi launcher", description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    a = sub.add_parser("ask", help="send TEXT (or wi-ask:<url-encoded text>) to the assistant; a URL is opened")
    a.add_argument("words", nargs="+")
    a.add_argument("--print", action="store_true", help="print the chosen route as JSON without acting on it (or the answer menu's rows)")
    sub.add_parser("rows", help="print the stored answer as Elephant menu entries (JSON)")
    c = sub.add_parser("act", help="act on the stored answer")
    c.add_argument("kind", choices=ACTS)
    c.add_argument("number", nargs="?", type=int)
    args = p.parse_args(argv)
    try:
        if args.action == "act":
            launcher.act(args.kind, args.number)
        elif args.action == "rows":
            print(json.dumps(launcher.rows(), ensure_ascii=False))
        elif (outcome := launcher.ask(args.words, dry=args.print)) is None:
            pass
        elif outcome.get("kind") == "routed":           # direct request or route preview
            if args.print:
                print(json.dumps(outcome, ensure_ascii=False))
        elif args.print:
            print(json.dumps(launcher.answer_rows(outcome["question"], outcome), ensure_ascii=False))
        else:
            launcher.open_menu()
    except WiError as e:
        return fail("launcher", e, False)
    return OK
