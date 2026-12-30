"""Session-scoped terminal tools for the local chat engine, separate from the general WI tool server."""
import hashlib
import json
import os
import stat
import time

from wi import asks, config, indexing, mcp, tmux, tmux_index
from wi.result import UNAVAILABLE, WiError

TOOLS = {tool.name: tool for tool in (
    mcp.Tool("list", "List local tmux sessions, pane IDs, working directories and refs.", {}),
    mcp.Tool("search", "Search recent local tmux output for a build, error or message.", {"query": mcp.STR}, ("query",)),
    mcp.Tool("read", "Read the last lines of a tmux pane by ID such as %2.", {"pane": mcp.STR}, ("pane",)),
    mcp.Tool("build", "Start one shell command in a new detached window in the selected pane's directory. "
             "Copy ref exactly from tmux_list. Requires a session connection from chat.",
             {"ref": mcp.STR, "command": mcp.STR}, ("ref", "command"), read_only=False),
)}


def target(args, env=None):
    """Resolve the grant scope from local tmux, never from model-supplied session names or paths."""
    try:
        args = mcp.check(TOOLS["build"], args)
        if not tmux.REF.fullmatch(args["ref"]) or not tmux.valid_command(args["command"]):
            return None
        row = tmux.resolve(args["ref"], env=env)
        return {**{key: row[key] for key in ("session_ref", "name", "cwd", "pane", "ref")}, "command": args["command"]}
    except (WiError, OSError):
        return None


def describe(row):
    row = tmux.public_pane(row)
    state = f"exited {row['exit']}" if row["dead"] else row["program"]
    return (f'{row["name"]} window {row["index"]} pane {row["pane"]} · {state} · '
            f'{"attached" if row["attached"] else "detached"} · {row["cwd"]} · ref {row["ref"]}')


def receipt(session, args, env=None, *, create=False):
    """Bind a single engine approval to one chat, pane and literal command.

    The persistent connection lives only in the window. Its independent tool
    process sees a short-lived receipt for each approved call, never a grant.
    """
    base = asks.folder(env, create=create)
    if not base or not asks.SESSION.fullmatch(session):
        raise WiError("tmux_access", "No private runtime folder or conversation for tmux.")
    digest = hashlib.sha256(json.dumps([session, args["ref"], args["command"]]).encode()).hexdigest()
    path = base / ("tmux-allow-" + digest)
    try:
        if create:
            asks.write(path, "")
            return path
        info = path.lstat()
        path.unlink()  # Only one consumer can remove this entry.
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and info.st_size == 0 and 0 <= time.time() - info.st_mtime < 30):
            return path
    except OSError:
        pass
    raise WiError("tmux_access", "Connect this chat to the tmux session before starting a build.")


class Server(mcp.Server):
    def __init__(self, env=None):
        super().__init__(list(TOOLS), env)

    def listing(self):
        cfg = config.load(self.environ())
        if not cfg["tmux_enabled"]:
            return []
        # The engine caches tool listings. Check the live preference on each call
        # so a user can resume searching without reconnecting the engine.
        return [{"name": t.name, "description": t.description,
                 "inputSchema": {"type": "object", "properties": t.fields, "required": list(t.required)}}
                for t in TOOLS.values() if t.name != "search" or cfg.get("tmux_index_enabled", True)]

    def call(self, name, arguments):
        try:
            cfg = config.load(self.environ())
            config.refuse_if_paused(cfg)
            if not cfg["tmux_enabled"]:
                raise WiError("not_configured", "Tmux access is off.", exit=UNAVAILABLE)
            if not self.session:
                raise mcp.bad("Open a local chat to use tmux.")
            if name == "search" and not cfg.get("tmux_index_enabled", True):
                raise WiError("tmux_index_disabled", "Tmux indexing is off.", exit=UNAVAILABLE)
            if name == "search" and not indexing.enabled("terminal", self.environ()):
                raise WiError("tmux_index_paused", "Terminal indexing is paused.", exit=UNAVAILABLE)
            text = self.run_tool(name, mcp.check(TOOLS[name], arguments), cfg)
        except WiError as error:
            return {"content": [mcp.text_block(tmux.redact(mcp.error_text(error)))], "isError": True}
        except Exception as error:
            # Keep this server alive and keep terminal contents out of error logs.
            return {"content": [mcp.text_block(f"Tmux unavailable ({type(error).__name__}).")], "isError": True}
        return {"content": [{"type": "text", "text": mcp.fenced("tmux_" + name, text)}], "isError": False}

    def run_tool(self, name, args, cfg):
        env = self.environ()
        if name == "list":
            return "\n".join(describe(row) for row in tmux.panes(env)) or "No tmux panes."
        if name == "search":
            hits = tmux_index.search(args["query"], cfg, env=env)
            return "\n".join(f'{hit["name"]} pane {hit["pane"]}\n{hit["text"]}' for hit in hits) or "No recent match."
        if name == "read":
            row = tmux.resolve(args["pane"], env=env)
            return describe(row) + "\n" + tmux_index.redact(tmux.read(row, env=env))[-4800:]
        if name != "build" or not tmux.REF.fullmatch(args["ref"]) or not tmux.valid_command(args["command"]):
            raise mcp.bad("Use the exact ref from tmux_list and a single printable command.")
        # The engine always asks for this tool. The GTK app alone remembers a connection.
        # Revalidate the exact pane and directory here, even after an approval.
        receipt(self.session, args, env)
        created = tmux.build(args["ref"], args["command"], env=env)
        return "Started a new build window. Read this pane to check its status.\n" + describe(created)
