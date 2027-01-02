"""Archive a confirmed local CLI session. Never delete transcripts or stop a process."""
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess

from wi import agent_terminal, claude_sessions, codex_sessions, stores, tmux
from wi.result import WiError


def _busy():
    return WiError("session_busy", "This session is still open. Exit the agent in its terminal before archiving.")


def _stale():
    return WiError("session_stale", "This session is unavailable, ambiguous or has moved. Refresh the list.")


def _claude(ident, directory, env):
    root = claude_sessions._root(env)
    matches = [(mtime, path) for mtime, key, path in claude_sessions._files(root) if key == ident]
    if len(matches) != 1:
        raise _stale()
    modified, path = matches[0]
    row = claude_sessions._session(ident, path, modified // 1_000_000_000)
    if not row or row["directory"] != directory:
        raise _stale()
    if claude_sessions.live(ident, env):
        raise _busy()

    # Claude Code's local archive sidecar is reversible and timestamped.
    # A later prompt can reactivate the session under Claude's own rules.
    with ExitStack() as stack:
        def folder(name, parent=None):
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        projects = folder(root / "projects")
        project = folder(path.parent.name, projects)
        transcript = os.stat(path.name, dir_fd=project, follow_symlinks=False)
        if not stat.S_ISREG(transcript.st_mode) or transcript.st_mtime_ns != modified:
            raise _stale()
        try:
            os.mkdir(ident, 0o700, dir_fd=project)
        except FileExistsError:
            pass
        side = folder(ident, project)
        name = "archived.json"
        try:
            old = os.stat(name, dir_fd=side, follow_symlinks=False)
        except FileNotFoundError:
            old = None
        if old and not stat.S_ISREG(old.st_mode):
            raise _stale()
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        temp = f".wi-archive-{secrets.token_hex(12)}"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=side)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"archived": True, "at": stamp}, f)
            os.replace(temp, name, src_dir_fd=side, dst_dir_fd=side)
        finally:
            try:
                os.unlink(temp, dir_fd=side)
            except FileNotFoundError:
                pass


def _codex_open(rollout):
    """Catch external local Codex writers without reading any argv or transcript."""
    info = rollout.stat()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid() or (proc / "comm").read_bytes().rstrip() not in (b"codex", b".codex-wrapped"):
                continue
            for fd in (proc / "fd").iterdir():
                try:
                    if os.path.samestat(info, fd.stat()):
                        return True
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def _codex(ident, directory, env):
    home = Path(env.get("CODEX_HOME") or Path(env["HOME"]) / ".codex")
    index = Path(env.get("CODEX_SQLITE_HOME") or home)
    versions = {int(m[1]): path for path in index.glob("state_*.sqlite")
                if (m := re.fullmatch(r"state_([0-9]+)\.sqlite", path.name))}
    if not versions:
        raise _stale()
    db = versions[max(versions)]
    if db.is_symlink() or not db.is_file():
        raise _stale()
    with closing(stores.open_ro(db)) as conn:
        rows = conn.execute("SELECT rollout_path FROM threads WHERE id=? AND cwd=? AND archived=0",
                            (ident, directory)).fetchmany(2)
    if len(rows) != 1 or not codex_sessions._available(home.resolve() / "sessions", ident, rows[0][0]):
        raise _stale()
    rollout = Path(rows[0][0])
    target = home / "archived_sessions"
    if target.is_symlink() or os.path.lexists(target / rollout.name):
        raise _stale()
    if _codex_open(rollout):
        raise _busy()

    # Use the CLI's local archive command so the rollout and index move
    # together. It can echo a title, so never forward stdout or stderr.
    path = agent_terminal._clean_env(env)["PATH"]
    cli = shutil.which("codex", path=path)
    if not cli or not os.path.isabs(cli):
        raise WiError("agent_unavailable", "Codex is unavailable on this device.")
    child = {"HOME": env["HOME"], "CODEX_HOME": str(home), "CODEX_SQLITE_HOME": str(index), "PATH": path}
    subprocess.run([cli, "archive", ident], cwd="/", env=child, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True)
    with closing(stores.open_ro(db)) as conn:
        if not conn.execute("SELECT 1 FROM threads WHERE id=? AND archived=1", (ident,)).fetchone():
            raise WiError("archive_unverified", "Could not confirm the archive. Check Codex before retrying.")


def archive(provider, ident, directory, env):
    """Called only after GUI confirmation. A stale selection can never authorize a new target."""
    agent_terminal._enabled(env)
    if (provider not in ("claude", "codex") or not isinstance(ident, str)
            or not agent_terminal.SESSION_ID.fullmatch(ident)
            or not any(s["id"] == ident and s["directory"] == directory
                       for s in agent_terminal._sessions(provider, env))):
        raise _stale()
    key = hashlib.sha256(f"{provider}\0{ident}\0{directory}".encode()).hexdigest()
    if tmux._call("list-panes", "-a", "-f", "#{&&:#{==:#{@wi_resume}," + key + "},#{==:#{pane_dead},0}}",
                  "-F", "#{pane_id}", missing_ok=True, env=env):
        raise _busy()
    try:
        if provider == "claude":
            _claude(ident, directory, env)
        else:
            _codex(ident, directory, env)
    except (OSError, ValueError, KeyError, RecursionError, sqlite3.Error, subprocess.SubprocessError):
        raise WiError("archive_failed", "Could not confirm the archive. Check the original CLI before retrying.") from None
