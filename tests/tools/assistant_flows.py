"""Exercise a running local assistant with real conversations. See tests/tools/README.md."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import time

PREFIX = "Test · "
FLOWS = {
    "GPU then RAM then compare": [
        "What is using my VRAM?",
        "And how much system RAM is in use?",
        "Which of those two is closer to full, as a percentage?",
    ],
    "containers and ports": [
        "What containers are running?",
        "Which ports do they publish?",
        "Is anything listening on port 22?",
    ],
    "repositories": ["Which git repositories are on this machine?", "Which of them is the NixOS configuration?"],
    "memory": ["What did I copy to the clipboard most recently? Answer in one short sentence."],
    "image: red cube": ["Make an image of a red cube on a white table."],
    "image: archer": ["Make a picture of an archer with a longbow aiming at a straw target, cartoon style."],
    "image: meme caption": ["Make a meme: a grumpy cat with the caption NOPE in big white letters."],
    "image then edit": ["Make an image of a lighthouse at dusk.", "Describe what you made.", "Now make it a stormy night instead."],
    "weather (no web tool)": ["What is the weather forecast for Madison, Wisconsin?"],
}


def options(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("code_dir", type=Path, help="checkout containing wi/ (usually .)")
    parser.add_argument("selection", nargs="?", default="", help="only=TEXT to select titles, or cleanup")
    parser.add_argument("--list", action="store_true", help="list titles without touching the engine")
    parser.add_argument("--model", help="one of the configured local models")
    parser.add_argument("--allow-images", action="store_true", help="permit one local wi_image call per image turn")
    parser.add_argument("--verbose", action="store_true", help="print tool arguments, results and answers, which can contain private data")
    args = parser.parse_args(argv)
    if args.selection not in ("", "cleanup") and not (args.selection.startswith("only=") and args.selection[5:]):
        parser.error("expected only=TEXT or cleanup")
    if args.selection == "cleanup" and (args.list or args.model or args.allow_images or args.verbose):
        parser.error("cleanup takes no additional options")
    if not (args.code_dir / "wi" / "engine.py").is_file():
        parser.error("code_dir must contain wi/engine.py")
    return args


def running_client(env, cleanup=False):
    """Do not call connect(). Starting a stopped engine also prunes old conversations."""
    from wi import asks, config, engine

    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    state = engine.read_state(asks.folder(env) or engine.layout(cfg)["run"])
    if not state or not engine.ours(state):
        raise RuntimeError("Start the local engine first with wi engine start.")
    engine.require_local(state, cfg["ollama_port"])
    if not cleanup:
        # Browser and tmux reads bypass permission prompts. Check the running configuration too.
        generated = json.loads((engine.layout(cfg)["base"] / "opencode.json").read_text())
        for name in ("browser", "tmux"):
            if cfg[name + "_enabled"] or name in generated["mcp"]["servers"]:
                raise RuntimeError(f"Use an engine started with {name} tools disabled for these flows.")
    return engine.Client(engine.public(state), cfg, env)


def read_ids(path):
    """Accept the original one-id-per-line file. Refuse unsafe or malformed lists before any deletion."""
    from wi import engine

    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise RuntimeError(f"Unsafe conversation list at {path}.")
    return list(dict.fromkeys(engine.session_id(line) for line in path.read_text().splitlines() if line))


def save_ids(path, ids):
    from wi import engine

    engine.write_private(path, "".join(sid + "\n" for sid in ids))


def cleanup(client, path, ids):
    """Only the recorded ids qualify. Leave running or renamed chats alone and keep failures for retry."""
    from wi.result import WiError

    titles = {PREFIX + name for name in FLOWS} | {PREFIX + "unrestricted: archer image"}  # prior runner
    keep, deleted = [], 0
    for sid in ids:
        try:
            session = client.get(sid)
            if session["id"] != sid or session["running"] or session["title"] not in titles:
                print("Skipped", sid, "(active or no longer a test conversation)")
                keep.append(sid)
                continue
            client.delete(sid)
            deleted += 1
        except WiError as error:
            if error.code != "not_found":
                print("Could not delete", sid, error.code, file=sys.stderr)
                keep.append(sid)
    save_ids(path, keep)
    print(f"Deleted {deleted} test conversations, kept {len(keep)} for review.")
    return int(bool(keep))


def settle(client, sid, prompt, allow_image=False, timeout=180):
    """Wait for the answer to this prompt, even if the engine is idle briefly while it queues the turn."""
    deadline, handled = time.monotonic() + timeout, set()
    while time.monotonic() < deadline:
        waiting = client.permissions(sid)
        for request in waiting:
            if request["session"] != sid or request["id"] in handled:
                continue
            approve = allow_image and request["tool"] == "wi_image" and client.cfg["image_backend"] == "runner"
            client.reply_permission(sid, request["id"], approve, "" if approve else "Denied by the test runner.")
            handled.add(request["id"])
            if approve:
                allow_image = False
        if not waiting and sid not in client.running():
            messages = client.messages(sid)
            start = next((i for i, m in enumerate(messages) if m["id"] == prompt and m["role"] == "user"), None)
            if start is not None:
                answers = [m for m in messages[start + 1:] if m["role"] == "assistant"]
                if answers and sid not in client.running():
                    return answers
        time.sleep(0.3)
    raise TimeoutError("No completed answer within the turn limit.")


def report(answers, verbose):
    from wi.render import clean

    for message in answers:
        for part in message["parts"]:
            if part["type"] == "tool":
                print("    Tool", part["name"], part["status"])
                if verbose:
                    print("      ", clean(part["input"], True)[:170], clean(part["error"] or part["output"], True)[:160])
            elif part["type"] in ("text", "error") and verbose:
                print("   ", part["type"], clean(part["text"], True)[:330])
            elif part["type"] == "image":
                print("    Image", part["reason"] or "received")
    if any(part["type"] == "error" for part in answers[-1]["parts"]):
        raise RuntimeError("The turn ended with an assistant error.")


def flow(client, title, args, path, ids):
    sid = client.create(PREFIX + title, model=args.model)["id"]
    print(f"\n{title} ({sid})", flush=True)
    ids.append(sid)
    save_ids(path, ids)
    for text in FLOWS[title]:
        start = time.monotonic()
        print("  User", text, flush=True)
        try:
            prompt = client.send(sid, text)
            answers = settle(client, sid, prompt, args.allow_images and title.startswith("image"))
        except (Exception, KeyboardInterrupt):
            # Do not let a failed poll leave a tool approval pending in the user's window.
            with contextlib.suppress(Exception):
                client.abort(sid)
            raise
        report(answers, args.verbose)
        print(f"    Answer received in {time.monotonic() - start:.1f} s")


def main(argv=None):
    args = options(argv)
    if args.list:
        print(*FLOWS, sep="\n")
        return 0
    sys.path.insert(0, str(args.code_dir.resolve()))
    from wi.result import WiError

    removing = args.selection == "cleanup"
    only = args.selection.removeprefix("only=")
    selected = [name for name in FLOWS if only in name and (name != "memory" or only == "memory")]
    if not removing and not selected:
        print("No matching flows. Use --list for titles.", file=sys.stderr)
        return 2
    path = Path.home() / ".cache" / "wi-test-conversations"
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Lock a separate file because each update replaces the list atomically.
        lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock, "w"):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ids = read_ids(path)
            if removing and not ids:
                print("No recorded test conversations.")
                return 0
            with contextlib.closing(running_client(dict(os.environ), removing)) as client:
                if removing:
                    return cleanup(client, path, ids)
                if args.allow_images and client.cfg["image_backend"] != "runner":
                    raise RuntimeError("--allow-images requires the local image runner.")
                for title in selected:
                    flow(client, title, args, path, ids)
    except (WiError, OSError, RuntimeError, ValueError, KeyError) as error:
        print("Flow failed.", error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
