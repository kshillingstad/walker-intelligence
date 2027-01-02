"""Local synthetic Claude Code files. No CLI, credentials or provider access."""
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid

from wi import claude_sessions as catalog


class ClaudeSessions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {"HOME": str(self.home)}
        self.root = self.home / ".claude"
        self.folder = self.root / "projects" / "-work-example"
        self.folder.mkdir(parents=True)

    def transcript(self, *extra, **overrides):
        ident = str(uuid.uuid4())
        path = self.folder / (ident + ".jsonl")
        first = {"type": "user", "cwd": str(self.home), "sessionId": ident,
                 "message": {"content": "private prompt"}, **overrides}
        path.write_text("".join(json.dumps(obj) + "\n" for obj in (first, *extra)))
        return path

    def test_titles_without_messages_and_newest_first(self):
        older = self.transcript({"type": "ai-title", "aiTitle": "Automatic"})
        os.utime(older, (10, 10))
        newer = self.transcript({"type": "custom-title", "customTitle": "Mine\n\x00\t" + "α" * 200},
                                {"type": "ai-title", "aiTitle": "Override"})
        os.utime(newer, (20, 20))
        rows = catalog.sessions(self.env)
        self.assertEqual([row["id"] for row in rows], [newer.stem, older.stem])
        self.assertEqual(rows[0]["title"], "Mine " + "α" * 115)
        self.assertEqual(rows[1], {"id": older.stem, "title": "Automatic", "directory": str(self.home),
                                   "updated": 10})
        self.assertNotIn("private prompt", repr(rows))

    def test_does_not_use_tool_summaries_or_display_credentials(self):
        self.transcript({"type": "ai-title", "aiTitle": "Fix PIN 4567"})
        self.transcript({"type": "tool", "summary": "private output"})
        rows = catalog.sessions(self.env)
        self.assertIn("Fix PIN [redacted]", [row["title"] for row in rows])
        self.assertNotIn("private", repr(rows))

    def test_custom_root_renamed_and_archived_in_place(self):
        path = self.transcript({"type": "custom-title", "customTitle": "Old"})
        side = path.with_suffix("")
        side.mkdir()
        (side / "custom-title.json").write_text('{"customTitle":"New"}')
        marker = side / "archived.json"
        env = {"HOME": str(self.home / "elsewhere"), "CLAUDE_CONFIG_DIR": str(self.root)}
        for contents in ('{"archived":true}', "{}", "invalid", " " * 100000):
            marker.write_text(contents)
            self.assertEqual(catalog.sessions(env), [])
        marker.write_text('{"archived":false}')
        self.assertEqual(catalog.sessions(env)[0]["title"], "New")
        path.unlink()
        self.assertEqual(catalog.sessions(env), [])

    def test_only_top_level_conversations_in_valid_project_folders(self):
        for flags in ({"isSidechain": True}, {"teamName": "team"}, {"isMeta": True}, {"archived": True},
                      {"deleted": True}, {"cwd": "missing"}, {"cwd": "/x\n"}, {"cwd": None},
                      {"cwd": str(self.home / "gone")},
                      {"sessionId": "unrelated"}, {"type": "summary"}):
            self.transcript(**flags)
        path = self.transcript()
        nested = self.folder / "subagents"
        nested.mkdir()
        path.rename(nested / path.name)
        self.transcript().rename(self.folder / "invalid.jsonl")
        self.assertEqual(catalog.sessions(self.env), [])
        self.assertEqual(catalog.sessions({}), [])

    def test_skips_links_pipes_and_ambiguous_archive_sidecars(self):
        path = self.transcript()
        outside = path.rename(self.home / path.name)
        path.symlink_to(outside)
        (self.folder.parent / "link").symlink_to(self.home)
        path = self.transcript()
        path.with_suffix("").symlink_to(self.home)
        path = self.transcript()
        path.with_suffix("").mkdir()
        os.mkfifo(path.with_suffix("") / "archived.json")
        os.mkfifo(self.folder / (str(uuid.uuid4()) + ".jsonl"))
        self.assertEqual(catalog.sessions(self.env), [])

    def test_head_tail_missing_title_and_duplicates(self):
        path = self.transcript()
        self.assertNotIn("private prompt", repr(catalog.sessions(self.env)))
        with path.open("a") as stream:
            stream.write("x" * (3 * catalog._EDGE) + '\n{"type":"ai-title","aiTitle":"Tail"}\n{"type":')
        duplicate = self.folder.parent / "duplicate"
        duplicate.mkdir()
        (duplicate / path.name).write_text(path.read_text())
        rows = catalog.sessions(self.env)
        self.assertEqual([row["title"] for row in rows], ["Tail"])

    def test_pid_registry_matched_to_live_process_and_start_time(self):
        ident = self.transcript().stem
        registry = self.root / "sessions"
        registry.mkdir()
        pid = os.getpid()
        path = registry / f"{pid}.json"
        start = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
        record = {"pid": pid, "sessionId": ident, "procStart": start}
        for change in ({"pid": pid + 1}, {"sessionId": "other"}, {"procStart": "0"}):
            path.write_text(json.dumps({**record, **change}))
            self.assertFalse(catalog.live(ident, self.env))
        path.write_text(json.dumps(record))
        self.assertTrue(catalog.live(ident, self.env))
        self.assertEqual(catalog.sessions(self.env)[0]["id"], ident)
        path.rename(registry / "999999999.json")
        self.assertFalse(catalog.live(ident, self.env))
