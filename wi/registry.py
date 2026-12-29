"""The query catalog. An operation is the only thing a question can turn into.

Result shape shared by adapters (render.render_result prints it, JSON carries it unchanged):

    {"heading": ["Docker", "local", "3 published bindings"],
     "columns": [{"key": "binding", "label": "HOST BINDING"}, {"key": "target", "label": "TARGET", "align": "right"}],
     "rows": [{"binding": "127.0.0.1:5432", ...}],
     "sections": [{"title": "Exposed only", "columns": [...], "rows": [...]}],   # optional
     "empty": "No running container publishes a port.",                          # shown when rows is empty
     "notes": ["web uses host networking, so its ports are not listed."]}        # optional
"""
from dataclasses import dataclass, field
import importlib
import os
import pkgutil
import re
import shutil
import subprocess

from wi.result import FAILURE, UNAVAILABLE, USAGE, WiError

PERMISSIONS = ("read", "suggest", "confirm")   # #21. Only "read" ever runs from a question.
OUTPUT_LIMIT = 4 * 1024 * 1024


@dataclass(frozen=True)
class Arg:
    name: str
    kind: str = "str"            # str, int, bool or choice
    default: object = None
    required: bool = False
    choices: tuple = ()
    minimum: int | None = None
    maximum: int | None = None
    pattern: str = r"[\w .:/@+,=-]{1,200}"   # str values are data, never shell text
    help: str = ""

    def coerce(self, value):
        try:
            if self.kind == "int":
                if isinstance(value, bool) or not re.fullmatch(r"-?\d{1,12}", str(value).strip()):
                    raise ValueError
                value = int(value)
                if (self.minimum is not None and value < self.minimum) or (
                        self.maximum is not None and value > self.maximum):
                    raise ValueError
            elif self.kind == "bool":
                if not isinstance(value, bool):
                    value = {"true": True, "false": False}[str(value).lower()]
            elif self.kind == "choice":
                value = str(value).lower()
                if value not in self.choices:
                    raise ValueError
            else:
                value = str(value)
                if not re.fullmatch(self.pattern, value):
                    raise ValueError
        except (ValueError, KeyError, TypeError):
            raise WiError("invalid_argument", f"“{self.name}” is not a valid value for this query.",
                          self.help, USAGE) from None
        return value


@dataclass(frozen=True)
class Operation:
    name: str                      # dotted and stable, for example docker.ports
    purpose: str                   # one sentence shown in the catalog
    source: str                    # what is read, for example "Docker" or "systemd"
    run: object                    # run(args, ctx) -> result dict. May raise WiError.
    permission: str = "read"
    args: tuple = ()
    patterns: tuple = ()           # regexes tried on the normalized question; named groups become args
    examples: tuple = ()           # phrasings for help text and optional semantic matching
    command: object = None         # command(args) -> list of argv lists, for "show the command"
    target: object = None          # target(args, ctx) -> str. A changed target expires the snapshot.
    refine: object = None          # refine(question, result) -> narrowed result or None
    render: object = None          # render(result, style) -> str. Defaults to render.render_result.
    defaults: object = None        # defaults(question) -> extra args derived from words, optional

    def __post_init__(self):
        if self.permission not in PERMISSIONS or not re.fullmatch(r"[a-z][a-z0-9]*(\.[a-z][a-z0-9-]*)+", self.name):
            raise ValueError(f"invalid operation {self.name}")

    def validate(self, raw):
        """Reject unknown names and bad values. Model or regex output never reaches an adapter raw."""
        known = {a.name: a for a in self.args}
        raw = {k: v for k, v in (raw or {}).items() if v is not None}
        if unknown := set(raw) - set(known):
            raise WiError("invalid_argument", f"Unknown argument {sorted(unknown)[0]} for {self.name}.", "", USAGE)
        out = {}
        for name, arg in known.items():
            if name in raw:
                out[name] = arg.coerce(raw[name])
            elif arg.required:
                raise WiError("missing_argument", f"{self.name} needs {name}.", arg.help, USAGE)
            else:
                out[name] = arg.default
        return out

    def commands(self, args):
        return [list(map(str, argv)) for argv in self.command(args)] if self.command else []


@dataclass
class Completed:
    returncode: int
    stdout: str
    stderr: str


@dataclass
class Ctx:
    """What an adapter may touch: fixed argv subprocesses, the environment and the working directory."""
    env: dict = field(default_factory=lambda: dict(os.environ))
    cwd: str = field(default_factory=os.getcwd)
    runner: object = None          # tests pass runner(argv, timeout=..) -> Completed
    warnings: list = field(default_factory=list)
    commands: list = field(default_factory=list)

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def which(self, name):
        return shutil.which(name, path=self.env.get("PATH", ""))

    def run(self, argv, timeout=10):
        """Run one fixed argv without a shell or stdin. Output is text with invalid bytes replaced."""
        argv = [str(a) for a in argv]
        self.commands.append(argv)
        if self.runner:
            return self.runner(argv, timeout=timeout)
        env = dict(self.env, LC_ALL="C", LANG="C")
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                                  cwd=self.cwd, env=env, check=False)
        except FileNotFoundError:
            raise WiError("missing_tool", f"{argv[0]} is not installed or not on PATH.",
                          f"Install {argv[0]} or run this query where it is available.", UNAVAILABLE) from None
        except PermissionError:
            raise WiError("permission_denied", f"{argv[0]} could not be started.", "", UNAVAILABLE) from None
        except subprocess.TimeoutExpired:
            raise WiError("timeout", f"{argv[0]} did not answer within {timeout} seconds.",
                          "Retry, or run the underlying command yourself.", FAILURE) from None
        return Completed(done.returncode, done.stdout[:OUTPUT_LIMIT].decode("utf-8", "replace"),
                         done.stderr[:64 * 1024].decode("utf-8", "replace"))


def load():
    """Import every adapter module and return operations by name."""
    import wi.queries
    found = {}
    for info in sorted(pkgutil.iter_modules(wi.queries.__path__), key=lambda i: i.name):
        module = importlib.import_module("wi.queries." + info.name)
        for op in getattr(module, "OPERATIONS", ()):
            if op.name in found:
                raise ValueError(f"duplicate operation {op.name}")
            found[op.name] = op
    return found
