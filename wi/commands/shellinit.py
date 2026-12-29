"""wi shell-init: print the optional shell integration for eval or sourcing."""
import argparse
from pathlib import Path
import sys

from wi.result import USAGE

SCRIPTS = {"zsh": "wi.zsh"}


def script(shell):
    return Path(__file__).resolve().parents[2] / "desktop" / "zsh" / SCRIPTS[shell]


def run(argv, prog="shell-init"):
    p = argparse.ArgumentParser(prog="wi shell-init", description="Print shell integration. "
                                "Zsh: eval \"$(wi shell-init zsh)\" in .zshrc. Other shells: use wi query directly.")
    p.add_argument("shell", choices=sorted(SCRIPTS))
    p.add_argument("--path", action="store_true", help="print the script location instead of its contents")
    args = p.parse_args(argv)
    target = script(args.shell)
    if not target.is_file():
        sys.stderr.write("wi: the shell integration script is not installed.\n")
        return USAGE
    sys.stdout.write(str(target) + "\n" if args.path else target.read_text())
    return 0
