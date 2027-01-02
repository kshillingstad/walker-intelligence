"""Exercise the resume picker against synthetic Codex metadata only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from wi.codex_sessions import sessions


class CodexSessions(TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = {"HOME": str(self.project)}
        self.home = self.project / ".codex"
        self.live = self.home / "sessions" / "2026" / "12" / "31"
        self.live.mkdir(parents=True)
        self.state = self.home / "state_5.sqlite"
        self.db = self.enterContext(closing(sqlite3.connect(self.state, isolation_level=None)))
        self.db.execute("""CREATE TABLE threads (
            id TEXT PRIMARY KEY, name TEXT, title TEXT, cwd TEXT, updated_at INTEGER, rollout_path TEXT,
            source TEXT, archived INTEGER DEFAULT 0, archived_at INTEGER, agent_path TEXT,
            attached_thread_parent_id TEXT, ephemeral INTEGER DEFAULT 0, first_user_message TEXT, preview TEXT
        )""")

    def add(self, **values):
        ident = str(uuid4())
        path = self.live / f"rollout-2026-12-31T10-20-30-{ident}.jsonl"
        path.write_text("private transcript")
        row = {"id": ident, "title": "Initial title", "cwd": str(self.project),
               "updated_at": 1700000000, "rollout_path": str(path), "source": "cli", **values}
        self.db.execute(f"INSERT INTO threads ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                        list(row.values()))
        return ident, path

    def test_only_live_interactive_threads_newest_first(self):
        cli, _ = self.add(agent_path="/root")
        gui, _ = self.add(source="vscode", updated_at=1700000001, name="Name\nwith \u202econtrols")
        for details in ({"archived": 1}, {"archived_at": 1}, {"ephemeral": 1}, {"source": "exec"},
                        {"source": '{"subagent":"review"}'}, {"agent_path": "/root/worker"},
                        {"attached_thread_parent_id": cli}, {"id": "--last"}, {"cwd": "relative"},
                        {"cwd": "/bad\npath"}, {"cwd": str(self.project / "gone")}):
            self.add(**details)
        with patch.object(Path, "open", side_effect=AssertionError("no transcript reads")):
            self.assertEqual(sessions(self.env), [
                {"id": gui, "title": "Name with controls", "directory": str(self.project), "updated": 1700000001},
                {"id": cli, "title": "Initial title", "directory": str(self.project), "updated": 1700000000}])

    def test_moved_missing_mismatched_or_symlinked_rollouts_are_excluded(self):
        archive = self.home / "archived_sessions"
        archive.mkdir()
        ident, path = self.add()
        moved = path.rename(archive / path.name)
        self.db.execute("UPDATE threads SET rollout_path = ? WHERE id = ?", (str(moved), ident))
        self.add()[1].unlink()
        mismatch, other = self.add()
        wrong = other.with_name(f"rollout-{uuid4()}.jsonl")
        other.rename(wrong)
        self.db.execute("UPDATE threads SET rollout_path = ? WHERE id = ?", (str(wrong), mismatch))
        _, link = self.add()
        link.unlink()
        link.symlink_to(moved)
        self.assertEqual(sessions(self.env), [])

    def test_prompts_do_not_become_titles(self):
        self.add(title="private text", first_user_message="private text")
        self.add(title=" private text", preview="private text ")
        self.add(title="pin: 456789", updated_at=1700000001)
        self.add(name="a" * 512, updated_at=1700000002)
        rows = sessions(self.env)
        self.assertEqual(len(rows), 4)
        self.assertNotIn("private", str(rows))
        self.assertNotIn("456789", str(rows))
        self.assertEqual(rows[0]["title"], "a" * 120)

    def test_live_wal_changes_are_visible_and_index_is_read_only(self):
        self.db.execute("PRAGMA journal_mode = WAL")
        self.add()
        changes = self.db.execute("PRAGMA data_version").fetchone()
        self.assertEqual(len(sessions(self.env)), 1)
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone(), changes)
        self.db.execute("UPDATE threads SET archived = 1")
        self.assertEqual(sessions(self.env), [])

    def test_incompatible_newer_index_never_reveals_stale_metadata(self):
        self.add()
        (self.home / "state_10.sqlite").write_bytes(b"bad")
        self.assertEqual(sessions(self.env), [])
        self.assertEqual(sessions({}), [])

    def test_separate_index_location_and_explicit_home(self):
        self.add()
        folder = self.project / "state #1?"
        folder.mkdir()
        self.db.close()
        self.state.rename(folder / self.state.name)
        self.assertEqual(sessions(self.env), [])
        self.assertEqual(len(sessions({"CODEX_HOME": str(self.home), "CODEX_SQLITE_HOME": str(folder)})), 1)
