"""Dispatch `wi <command>`. Only the chosen command's module is imported, to keep startup short."""
import importlib
import sys

from wi import __version__
from wi.result import FAILURE, INTERRUPTED, USAGE

COMMANDS = {
    "query": ("wi.commands.query", "Answer a question with an enabled read-only query"),
    "explain": ("wi.commands.explain", "Explain a piped log or one file: summary, evidence, next step"),
    "status": ("wi.commands.status", "Show which capabilities work in this session"),
    "image": ("wi.commands.image", "Make an image locally: wi image \"a lighthouse at dusk\""),
    "models": ("wi.commands.models", "List picker models, inspect the cache or pull weights"),
    "desk": ("wi.commands.desk", "Look at windows, focus or move one, switch workspace, open a web page (Hyprland)"),
    "agent": ("wi.commands.agent", "Answer a question that needs looking around, using opencode with a local model"),
    "launcher": ("wi.commands.launcher", "Ask from the Walker launcher: wi launcher ask|rows|act (used by its menu)"),
    "chat": ("wi.commands.chat", "Talk to the local assistant: wi chat \"what is using port 8080\" [--attach shot.png] [--errand]"),
    "engine": ("wi.commands.engine", "The assistant's private, local-only opencode server: wi engine start|stop|status"),
    "open": ("wi.commands.open","Hand work to the OpenCode app on the local model: wi open \"review acme-api's pull requests\""),
    "work": ("wi.commands.work", "Hand a task to a sandboxed OpenCode run: wi work --file data.json \"summarise this file\" | models | stop"),
    "asks": ("wi.commands.asks", "See recent asks: wi asks [--bar] | show ID | open ID | seen | clear"),
    "projects": ("wi.commands.projects", "List git repositories on this machine or find one: wi projects [find TEXT]"),
    "mcp": ("wi.commands.mcp", "Serve wi's tools to an MCP host such as OpenCode over stdio: wi mcp [--read-only] [--config]"),
    "browser-mcp": ("wi.commands.browser", "Serve the browser tools to the assistant's engine over stdio: wi browser-mcp [--check]"),
    "tmux": ("wi.commands.tmux", "List tmux panes and search recent local output: wi tmux list | search TEXT"),
    "web": ("wi.commands.web", "The optional browser front end, when web_enabled: wi web serve|open|url|status|stop"),
    "voice": ("wi.commands.voice", "Press a key, speak, release: wi voice start|stop|toggle|cancel|status (transcribed locally)"),
    "release": ("wi.commands.release", "Free the graphics card now: stop image generation, the engine and running asks, and unload Ollama models"),
    "warm": ("wi.commands.warm", "Load the question model now so the first question is fast"),
    "queries": ("wi.commands.catalog", "List the questions wi can answer and which are enabled"),
    "enable": ("wi.commands.catalog", "Allow a query to run, for example: wi enable docker.ports"),
    "disable": ("wi.commands.catalog", "Stop allowing a query"),
    "memory": ("wi.commands.memory", "Inspect what working memory holds: wi memory stats"),
    "missing": ("wi.commands.missing", "Suggest a typo fix or a temporary Nix command for a missing program"),
    "shell-init": ("wi.commands.shellinit", "Print shell integration: eval \"$(wi shell-init zsh)\""),
}
ALIASES = {"understand": "explain", "ask": "query", "help": "--help"}

USAGE_TEXT = """usage: wi <command> [options]

{commands}

  wi query "show me all docker ports"      wi query --json "what's eating my ram"
  nix build 2>&1 | wi explain              wi explain --json build.log

Each command accepts --help. Machine output (--json) is one JSON value on stdout.
Exit status: 0 result, 1 no answer, 2 invalid usage or input, 3 capability unavailable,
4 operational failure, 130 interrupted.
"""


def usage():
    width = max(map(len, COMMANDS))
    return USAGE_TEXT.format(commands="\n".join(f"  {name:<{width}}  {text}" for name, (_, text) in COMMANDS.items()))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    name = ALIASES.get(argv[0], argv[0]) if argv else "--help"
    if name in ("--help", "-h"):
        sys.stdout.write(usage())
        return 0
    if name in ("--version", "-V"):
        print(f"wi {__version__}")
        return 0
    if name not in COMMANDS:
        from wi.render import clean
        sys.stderr.write(f"wi: unknown command “{clean(name[:40], True)}”\n\n" + usage())
        return USAGE
    try:
        module = importlib.import_module(COMMANDS[name][0])
        return int(module.run(argv[1:], name) or 0)
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        return INTERRUPTED
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return FAILURE


if __name__ == "__main__":
    sys.exit(main())
