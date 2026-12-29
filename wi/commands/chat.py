"""wi chat: start or continue a conversation with the local assistant, and show it in the assistant app.

With words a conversation is created (in a project named in them, else your home folder) and the words are sent.
An errand is sent the same way but runs unattended: the app is not opened, and the conversation is its record.
With --image the words are not sent to the model at all: they go to the image program whole, the picture is kept in
the conversation, and its model is then asked once whether the picture shows what was asked for.
"""
import argparse
import os
import sys

from wi import config, engine, handoff, projects
from wi.launcher import detach
from wi.render import clean
from wi.result import OK, USAGE, WiError, emit, envelope, fail


def open_argv(cfg, ident=None):
    """The app's command. {id} is replaced as one whole argument; without a conversation it and its option are left out."""
    argv = list(cfg["chat_open"])
    if ident is not None:
        engine.session_id(ident)
        return [ident if a == "{id}" else a for a in argv]
    out = []
    for a in argv:
        if a == "{id}":
            if out[1:] and out[-1].startswith("-"):
                out.pop()
        else:
            out.append(a)
    return out


def place(text, project, env):
    """(folder, project name or ""). Only a strong match in the text picks a project; otherwise the home folder."""
    if project is None:
        found = projects.resolve_all(text, env)["project"]
        project = found if found and found["strength"] == "strong" else None
    folder = project["path"] if project else env.get("HOME") or ""
    if not (os.path.isabs(folder) and os.path.isdir(folder)):
        raise WiError("invalid_argument", "There is no folder to start the conversation in.", "Use --project.", USAGE)
    return folder, project["name"] if project else ""


def chat(text="", session=None, attach=(), errand=False, show=True, project=None, env=None, model=None, image=None, progress=None,
         *, from_launcher=False):
    """{"session", "title", "opened", "kind", "model"}. Nothing is written to the old asks history.

    `model` is one of the configured names: a new conversation starts on it, an existing one changes to it.
    `image` ({"preset", "size", "ref", "strength", "check"}, any left out) makes a picture from the words instead of
    sending them (see engine.Client.image_turn); the result is returned as "image"."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    text = text.strip()
    if session is not None:
        engine.session_id(session)
    if errand and (session or not text):
        raise WiError("invalid_argument", "An errand needs words and starts its own conversation.", "", USAGE)
    if attach and not text:
        raise WiError("invalid_argument", "Say something about the attached picture.", "", USAGE)
    if image is not None and (errand or attach or not text):
        raise WiError("invalid_argument", "A picture needs a description, and takes --ref instead of --attach.", "", USAGE)
    if model is not None:
        engine.choose(cfg, model)
        if not text:
            raise WiError("invalid_argument", "A model is chosen for words to send.", "", USAGE)
    out = {"session": session, "title": "", "opened": False, "kind": "errand" if errand else "chat", "model": ""}
    if text:
        client = engine.connect(env)
        if session:
            found = client.get(session)
            if model is not None and model != found["model"]:
                found.update(client.switch_model(session, model))
            out.update(title=found["title"], kind=found["kind"], model=found["model"])
        else:
            folder, _ = place(text, handoff.explicit_project(project, env) if project else None, env)
            made = client.create(text, "errand" if errand else "assistant", folder, out["kind"], **({"model": model} if model else {}))
            out.update(session=made["id"], title=made["title"], model=made.get("model", ""))
        # Starting the engine and waiting for its tools can take seconds. Respect a pause in the meantime.
        config.refuse_if_paused(cfg)
        if from_launcher and errand and cfg["desk_foreground_errands"]:
            from wi import deskwork
            if deskwork.wants_front(text):
                # Install the note before sending. The first tool can run before send() returns.
                deskwork.allow_front(out["session"], env)
        if image is not None:
            out["image"] = client.image_turn(out["session"], text, image.get("preset"), image.get("size"), image.get("ref"),
                                             image.get("strength"), image.get("check"), progress)
        else:
            client.send(out["session"], text, attach)
    if show and not errand:
        detach(open_argv(cfg, out["session"]), env=dict(env))
        out["opened"] = True
    return out


def run(argv, prog="chat"):
    p = argparse.ArgumentParser(prog="wi chat", description=__doc__)
    p.add_argument("words", nargs="*", help="what to say; without words (and without --session) the app is just opened")
    p.add_argument("--session", metavar="ID", help="continue this conversation instead of starting one")
    p.add_argument("--attach", metavar="PATH", action="append", default=[], help="a picture to send with the words (PNG, JPEG, WebP, GIF); repeatable")
    p.add_argument("--errand", action="store_true", help="run unattended: do not open the app, return at once")
    p.add_argument("--no-open", action="store_true", help="do not show the app")
    p.add_argument("--project", metavar="NAME", help="a project name (see wi projects) or a folder to work in")
    p.add_argument("--model", metavar="NAME", help="one of the configured models (see `wi engine models`); default: the first")
    p.add_argument("--image", action="store_true", help="make a picture from the words, whole and unchanged, without asking the model")
    p.add_argument("--preset", metavar="NAME", help="with --image: a configured image preset (see `wi image status`)")
    p.add_argument("--size", choices=("square", "wide", "tall"), help="with --image; default: the reference's shape, else square")
    p.add_argument("--ref", metavar="PATH", help="with --image: a picture (PNG, JPEG, WebP) to start from")
    p.add_argument("--strength", type=float, metavar="0-1", help="with --ref: how far to move from it")
    p.add_argument("--no-check", action="store_true", help="with --image: do not ask the model whether the picture matches")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        picture = {"preset": args.preset, "size": args.size, "ref": args.ref, "strength": args.strength, "check": False if args.no_check else None}
        if not args.image and (args.preset or args.size or args.ref or args.strength is not None or args.no_check):
            raise WiError("invalid_argument", "--preset, --size, --ref, --strength and --no-check go with --image.", "", USAGE)
        tty = sys.stderr.isatty() and not args.json
        r = chat(" ".join(args.words), args.session, args.attach, args.errand, not args.no_open, args.project, model=args.model,
                 image=picture if args.image else None, progress=(lambda msg: sys.stderr.write(clean(msg, True) + "\n")) if tty else None)
    except WiError as e:
        return fail("chat", e, args.json)
    title = f"“{clean(r['title'], True)}”"
    if not args.words:
        text = "Opened the assistant" if r["opened"] else "Nothing to do"
    elif args.errand:
        text = f"Started the errand {title} ({r['session']})"
    else:
        text = ("Continued " if args.session else "Started ") + title + (" in the assistant" if r["opened"] else f" ({r['session']})")
    if made := r.get("image"):
        from wi import image
        checked = made["check"]
        text += (f"\n{made['path']}\n{made['preset']}, {made['width']}×{made['height']}, {made['seconds']} s, seed {made['seed']}"
                 + (f"\n{note}" if (note := image.unused_note(made)) else "")
                 + (f"\nCheck: {checked['verdict']}" + (f" - {clean(checked['reason'], True)}" if checked["reason"] else "") if checked else ""))
    emit(envelope("chat", r), args.json, text)
    return OK
