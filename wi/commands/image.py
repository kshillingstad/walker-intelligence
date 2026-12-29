"""wi image: make an image with a local program or the local ComfyUI. `wi image status|stop|free` report on and manage it."""
import argparse
import subprocess
import sys

from wi import image, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail


def text(result, style):
    size = f"{result['width']}×{result['height']}"
    head = render.heading(["Image", result["preset"], size, f"{result['seconds']} s"], style)
    more = "".join(f", {k} {result[k]:g}" if k == "strength" else f", from {result[k]}" for k in ("reference", "strength") if k in result)
    note = image.unused_note(result)
    return f"{head}\n{result['path']}\n" + style.dim(f"seed {result['seed']}{more}") + (f"\n{note}" if note else "")


def run(argv, prog="image"):
    p = argparse.ArgumentParser(prog="wi image", description=__doc__)
    p.add_argument("words", nargs="*", help="the description, or one of: status, stop, free, open")
    p.add_argument("--preset", metavar="NAME", help="a configured preset (see `wi image status`); default: fast, else the first")
    p.add_argument("--quality", action="store_const", const="quality", dest="preset", help="same as --preset quality")
    p.add_argument("--size", choices=list(image.SIZES), help="default: the reference's shape, else square")
    for name in ("wide", "tall"):
        p.add_argument("--" + name, action="store_const", const=name, dest="size", help=f"same as --size {name}")
    p.add_argument("--seed", type=int)
    p.add_argument("--ref", metavar="PATH", help="a picture (PNG, JPEG, WebP) to start from; describe the whole picture you want")
    p.add_argument("--strength", type=float, metavar="0-1", help="with --ref: how far to move from it (default: the preset's)")
    p.add_argument("--no-browser", action="store_true", help="with `open`: start ComfyUI and print its address only")
    p.add_argument("--open", action="store_true", help="open the result with xdg-open")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    words = " ".join(args.words)
    try:
        if words in ("status", "stop", "free", "open"):
            progress = (lambda msg: sys.stderr.write(render.clean(msg, True) + "\n")) if sys.stderr.isatty() and not args.json else None
            value = (image.status() if words == "status" else {"message": image.open_ui(progress=progress, browser=not args.no_browser)}
                     if words == "open" else {"message": getattr(image, words)()})
            line = (f"{'Image program' if value['backend'] == 'runner' else 'ComfyUI'} · {value['state']} · "
                    f"{value.get('url') or value['program'] or 'not set'}\n{value['detail']}" if words == "status" else value["message"])
            emit(envelope("image." + words, value), args.json, line)
            return OK
        if not words and not sys.stdin.isatty():
            words = sys.stdin.read(image.PROMPT_LIMIT + 1).strip()
        if not words:
            raise WiError("invalid_argument", "Describe the image to make.", 'For example: wi image "a lighthouse at dusk"', USAGE)
        tty = sys.stderr.isatty()
        progress = (lambda msg: sys.stderr.write(render.clean(msg, True) + "\n")) if tty and not args.json else None
        result = image.generate(words, args.preset, args.size, args.seed, progress=progress, ref=args.ref, strength=args.strength)
    except WiError as e:
        return fail("image", e, args.json)
    emit(envelope("image", result), args.json, text(result, render.style_for(sys.stdout)))
    if args.open:
        subprocess.Popen(["xdg-open", result["path"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    return OK
