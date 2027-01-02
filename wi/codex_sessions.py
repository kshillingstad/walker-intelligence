"""Local Codex resume candidates. Read the live index, never a rollout or a prompt."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from wi import logs, render, stores, tmux


def _rows(db):
    db.execute("PRAGMA trusted_schema = OFF")
    fields = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
    where = ["archived = 0", """source IN ('cli', 'vscode', 'appServer', 'app_server',
              '{"custom":"atlas"}', '{"custom":"chatgpt"}')"""]
    for field in ("archived_at", "attached_thread_parent_id"):
        if field in fields:
            where.append(f"{field} IS NULL")
    if "agent_path" in fields:
        where.append("(agent_path IS NULL OR agent_path = '/root')")
    if "ephemeral" in fields:
        where.append("ephemeral = 0")

    # Older Codex versions copied the first message into title. Compare in
    # SQLite so neither the message nor the preview enters the picker.
    title = "trim(title)"
    for field in ("first_user_message", "preview"):
        if field in fields:
            title = f"NULLIF({title}, trim({field}))"
    if "name" in fields:
        title = f"COALESCE(NULLIF(trim(name), ''), {title})"
    return db.execute(f"""
        SELECT id, substr({title}, 1, 256), cwd, updated_at, rollout_path
        FROM threads WHERE {' AND '.join(where)}
        ORDER BY updated_at DESC, id DESC LIMIT 2000
    """)


def _available(root, ident, path):
    if not isinstance(path, str):
        return False
    file = Path(path)
    if not file.is_relative_to(root) or not file.name.endswith(f"-{ident}.jsonl"):
        return False
    try:
        return file.resolve(strict=True) == file and file.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def sessions(env):
    """Only the newest versioned index is authoritative for archive state."""
    home = Path(env.get("CODEX_HOME") or Path(env.get("HOME") or "") / ".codex")
    index = Path(env.get("CODEX_SQLITE_HOME") or home)
    if not home.is_absolute() or not index.is_absolute():
        return []
    try:
        versions = {int(m[1]): path for path in index.glob("state_*.sqlite")
                    if (m := re.fullmatch(r"state_([0-9]+)\.sqlite", path.name))}
        if not versions:
            return []
        current = versions[max(versions)]
        if current.is_symlink() or not current.is_file():
            return []
        root = home.resolve(strict=True) / "sessions"
        result = []
        with closing(stores.open_ro(current)) as db:
            for ident, title, cwd, updated, path in _rows(db):
                if (not isinstance(ident, str)
                        or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", ident)
                        or not isinstance(cwd, str) or not tmux._safe(cwd) or not Path(cwd).is_absolute()
                        or type(updated) is not int or not 0 < updated < 253402300800
                        or not _available(root, ident, path) or not Path(cwd).is_dir()):
                    continue
                display = logs.redact(render.clean(title, True))[0] if isinstance(title, str) else ""
                result.append({"id": ident, "title": display[:120] or f"Codex · {ident[:8]}",
                               "directory": cwd, "updated": updated})
        return result
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        # A busy, missing or incompatible index must not reveal archived
        # sessions via a fallback scan of history.jsonl or an older index.
        return []
