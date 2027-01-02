"""Disposable provider profiles. Nothing reaches an existing terminal or model."""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from wi import agent_archive, agent_terminal, tmux
from wi.result import WiError


class AgentArchive(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = str(self.home / "project with spaces")
        Path(self.folder).mkdir()
        self.ident = str(uuid4())
        self.config = self.home / "config.json"
        self.config.write_text('{"tmux_enabled":true}')
        self.claude, self.codex = self.home / "local claude", self.home / "local codex"
        self.env = {"HOME": str(self.home), "WI_CONFIG": str(self.config), "PATH": str(self.home),
                    "CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex),
                    "CODEX_SQLITE_HOME": str(self.home), "CODEX_REMOTE": "unused"}
        self.tmux = self.enterContext(patch.object(tmux, "_call", return_value=b""))

    def archive(self, provider):
        agent_archive.archive(provider, self.ident, self.folder, self.env)

    def create_claude(self):
        folder = self.claude / "projects" / "-example"
        folder.mkdir(parents=True)
        self.transcript = folder / f"{self.ident}.jsonl"
        self.transcript.write_text(json.dumps(dict(cwd=self.folder, sessionId=self.ident, type="user",
                                                   message={"content": "private prompt"})))
        self.side = folder / self.ident
        self.marker = self.side / "archived.json"

    def create_codex(self):
        self.rollout = self.codex / "sessions" / "2026" / "12" / "03" / f"rollout-2026-12-03-{self.ident}.jsonl"
        self.rollout.parent.mkdir(parents=True)
        self.rollout.write_text("private prompt")
        db = self.enterContext(closing(sqlite3.connect(self.home / "state_5.sqlite", isolation_level=None)))
        db.execute("CREATE TABLE threads (id, cwd, title, updated_at, rollout_path, archived, source)")
        db.execute("INSERT INTO threads VALUES (?, ?, 'Fixture', 100, ?, 0, 'cli')",
                   (self.ident, self.folder, str(self.rollout)))
        self.cli = self.home / "codex"
        self.cli.write_text(f"""#!{sys.executable} -I
import os, sys, sqlite3
assert sys.argv[1:] == ["archive", {self.ident!r}]
assert os.getcwd() == "/" and os.getenv("CODEX_REMOTE") is None
assert os.getenv("CODEX_HOME") == {str(self.codex)!r}
db = sqlite3.connect(os.path.join(os.environ["CODEX_SQLITE_HOME"], "state_5.sqlite"))
db.execute("UPDATE threads SET archived = 1 WHERE id = ?", (sys.argv[2],))
db.commit()
""")
        self.cli.chmod(0o700)
        self.opened = self.enterContext(patch.object(agent_archive, "_codex_open", return_value=False))

    def test_claude_uses_timestamped_marker_and_preserves_its_transcript(self):
        self.create_claude()
        original = self.transcript.read_bytes()
        self.archive("claude")
        data = json.loads(self.marker.read_text())
        self.assertEqual(set(data), {"archived", "at"})
        self.assertIs(data["archived"], True)
        self.assertIsNotNone(datetime.fromisoformat(data["at"]).tzinfo)
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(agent_terminal.saved_sessions(self.env), [])
        self.marker.write_text('{"archived":false}')
        self.assertEqual(len(agent_terminal.saved_sessions(self.env)), 1)
        self.archive("claude")
        self.assertEqual(self.transcript.read_bytes(), original)

    def test_ambiguous_or_redirected_claude_sidecar_is_refused(self):
        self.create_claude()
        self.side.symlink_to(self.home)
        with self.assertRaises(WiError):
            self.archive("claude")
        self.assertFalse(self.marker.exists())
        self.side.unlink()
        other = self.transcript.parent.parent / "duplicate"
        other.mkdir()
        (other / self.transcript.name).write_bytes(self.transcript.read_bytes())
        with self.assertRaises(WiError):
            self.archive("claude")
        self.assertFalse(self.marker.exists())

    def test_wrong_project_untrusted_id_and_disabled_collection(self):
        self.create_claude()
        for target in [("claude", "--help", self.folder), ("claude", self.ident, str(self.home)),
                       ("codex", self.ident, self.folder), ("opencode", self.ident, self.folder)]:
            with self.assertRaises(WiError):
                agent_archive.archive(*target, self.env)
        with patch.object(agent_terminal, "_sessions", side_effect=AssertionError):
            for config in ({}, {"tmux_enabled": True, "pause_file": str(self.config)}):
                self.config.write_text(json.dumps(config))
                with self.assertRaises(WiError):
                    self.archive("claude")
        self.tmux.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_live_tmux_or_claude_registry_blocks_archiving(self):
        self.create_claude()
        self.tmux.return_value = b"%1\n"
        with self.assertRaisesRegex(WiError, "still open"):
            self.archive("claude")
        self.tmux.return_value = b""
        with patch("wi.claude_sessions.live", return_value=True), self.assertRaisesRegex(WiError, "still open"):
            self.archive("claude")
        self.assertFalse(self.marker.exists())

    def test_codex_archives_exact_uuid_using_the_local_cli_and_verifies_the_index(self):
        self.create_codex()
        self.archive("codex")
        self.assertEqual(agent_terminal.saved_sessions(self.env), [])
        self.assertEqual(self.rollout.read_text(), "private prompt")

    def test_codex_rejects_live_writers_and_archive_collisions(self):
        self.create_codex()
        with patch.object(agent_archive.subprocess, "run", side_effect=AssertionError):
            self.opened.return_value = True
            with self.assertRaisesRegex(WiError, "still open"):
                self.archive("codex")
            self.opened.return_value = False
            (self.codex / "archived_sessions").symlink_to(self.home)
            with self.assertRaises(WiError):
                self.archive("codex")

    def test_cli_failure_and_false_success_do_not_leak_output(self):
        self.create_codex()
        for status in (1, 0):
            self.cli.write_text(f"#!/bin/sh\necho 'private title' >&2\nexit {status}\n")
            with self.assertRaises(WiError) as caught:
                self.archive("codex")
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(len(agent_terminal.saved_sessions(self.env)), 1)

    def test_open_rollout_detected_using_file_identity(self):
        fake = self.home / "process"
        (fake / "fd").mkdir(parents=True)
        (fake / "comm").write_text("codex\n")
        (fake / "fd" / "12").symlink_to(self.config)
        with patch.object(Path, "glob", return_value=[fake]):
            self.assertTrue(agent_archive._codex_open(self.config))
            self.assertFalse(agent_archive._codex_open(self.home))
