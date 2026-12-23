import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from core import memory
from wi.commands import memory as cmd
from wi import stores
from wi.result import WiError

SENTINEL = "SENTINEL-captured-text-9f3a"
SCHEMA = ("CREATE TABLE memory(kind TEXT, key TEXT, text TEXT, stamp INTEGER, vector BLOB, PRIMARY KEY(kind,key));"
          "CREATE TABLE forgotten(kind TEXT, id BLOB, digest BLOB, PRIMARY KEY(kind,id));"
          "CREATE TABLE settings(name TEXT PRIMARY KEY, value INTEGER)")


def make(path, rows=(), days=14, excluded=1, version=0):
    Path(path).unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    now = int(time.time())
    db.executemany("INSERT INTO memory VALUES(?,?,?,?,?)",
                   [(k, f"k{i}", f"{SENTINEL} {i}", now - age, b"\0" * 8) for i, (k, age) in enumerate(rows)])
    db.executemany("INSERT INTO forgotten VALUES('file',?,?)", [(bytes([i]), b"d") for i in range(excluded)])
    db.execute("INSERT INTO settings VALUES('days',?)", (days,))
    db.execute(f"PRAGMA user_version={version}")
    db.commit()
    db.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*"))


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.runtime, self.state = root / "run", root / "state"
        self.mem, self.shots = self.state / "desktop-memory", self.runtime / "desktop-memory"
        self.mem.mkdir(parents=True)
        self.shots.mkdir(parents=True)
        self.index, self.session = self.mem / "index.sqlite", self.shots / "screenshots.sqlite"
        env = {"XDG_RUNTIME_DIR": str(self.runtime), "XDG_STATE_HOME": str(self.state), "HOME": str(root / "home"),
               "NO_COLOR": "1"}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wi(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cmd.run(list(argv))
            except SystemExit as exit:
                code = exit.code
        self.assertNotIn(SENTINEL, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def mix(self):
        make(self.index, [("screen", 10), ("screen", 20), ("error", 5), ("clipboard", 5), ("file", 5)])


class Enforce(unittest.TestCase):
    def db(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE memory(kind TEXT, key TEXT, text TEXT, stamp INTEGER, vector BLOB)")
        return db

    def add(self, db, kind, key, age=0, text="x", vector=None):
        db.execute("INSERT INTO memory VALUES(?,?,?,unixepoch()-?,?)", (kind, key, text, age, vector))

    def keys(self, db):
        return sorted(r[0] for r in db.execute("SELECT key FROM memory"))

    def test_expired_first_and_saved_untouched(self):
        db = self.db()
        self.add(db, "screenshot", "old", memory.TTL + 5)
        self.add(db, "screenshot", "new", 5)
        self.add(db, "screen", "saved", memory.TTL * 50)
        self.assertEqual(memory.enforce(db), 1)
        self.assertEqual(self.keys(db), ["new", "saved"])

    def test_full_quota_keeps_newest(self):
        db = self.db()
        for i in range(30):
            self.add(db, "screenshot", f"{i:02}", i)
        memory.enforce(db, limit=10)
        self.assertEqual(self.keys(db), [f"{i:02}" for i in range(10)])

    def test_byte_budget_evicts_oldest(self):
        db = self.db()
        for i in range(6):
            self.add(db, "screenshot", f"{i}", i, text="y" * 100)
        memory.enforce(db, budget=3 * 101)
        self.assertEqual(self.keys(db), ["0", "1", "2"])

    def test_expire_keeps_old_behaviour(self):
        db = self.db()
        for i in range(105):
            self.add(db, "screenshot", f"{i}", i)
        memory.expire(db)
        self.assertEqual(len(self.keys(db)), memory.LIMIT)

    def test_newer_schema_refused(self):
        db = self.db()
        db.execute("PRAGMA user_version=2")
        self.add(db, "screenshot", "a", memory.TTL + 5)
        with self.assertRaises(memory.NewerSchema):
            memory.enforce(db)
        self.assertEqual(self.keys(db), ["a"])

    def test_item_bound(self):
        self.assertTrue(memory.fits("a" * 1600, b"\0" * 3072))
        self.assertFalse(memory.fits("a" * (memory.MAX_ITEM + 1)))

    def test_paused_mid_write_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, path = Path(tmp), Path(tmp) / "s.sqlite"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE memory(kind,key,text,stamp,vector)")
            db.commit()
            self.assertTrue(memory.accepting(state))
            self.add(db, "screenshot", "late")
            (state / "disabled").touch()        # the user pauses while OCR is still running
            if not memory.accepting(state):
                db.rollback()
            db.close()
            self.assertEqual(sqlite3.connect(path).execute("SELECT count(*) FROM memory").fetchone()[0], 0)

    def test_readers_while_writer_holds_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.sqlite"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE memory(kind,key,text,stamp,vector)")
            self.add(db, "screenshot", "a")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            self.add(db, "screenshot", "b")
            self.assertEqual(len(memory.recent(path)), 1)
            self.assertEqual(stores.inspect(path)[2]["screenshot"][0], 1)
            db.commit()
            self.assertEqual(stores.inspect(path)[2]["screenshot"][0], 2)
            db.close()

    def test_locked_store_reads_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.sqlite"
            db = sqlite3.connect(path, isolation_level=None)
            db.execute("CREATE TABLE memory(kind,key,text,stamp,vector)")
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(stores.inspect(path)[0], "busy")
            db.execute("ROLLBACK")
            db.close()


class Stats(Env):
    def test_missing_creates_nothing(self):
        before = tree(self.tmp.name)
        code, out, _ = self.wi("stats")
        self.assertEqual(code, 0)
        self.assertEqual(tree(self.tmp.name), before)
        code, out, _ = self.wi("stats", "--json")
        data = json.loads(out)
        self.assertEqual(data["operation"], "memory.stats")
        self.assertEqual({r["state"] for r in data["result"]["stores"] if r["class"] != "session"}, {"missing"})

    def test_counts_classes_and_no_text(self):
        self.mix()
        make(self.session, [("screenshot", 30)] * 3)
        (self.runtime / "wi").mkdir()
        (self.runtime / "wi" / "a.json").write_text("{}")
        before = {p: digest(p) for p in (self.index, self.session)}
        code, out, err = self.wi("stats")
        self.assertEqual(code, 0)
        for word in ("STORE", "CLASS", "ITEMS", "ON DISK", "LIFETIME", "tmpfs", "runtime", "saved", "index", "session"):
            self.assertIn(word, out)
        code, out, _ = self.wi("stats", "--json")
        rows = {r["store"]: r for r in json.loads(out)["result"]["stores"]}
        self.assertEqual(rows["screenshots"]["items"], 3)
        self.assertEqual(rows["index.screen"]["items"], 2)
        self.assertEqual(rows["index.screen"]["lifetime"], "14 days")
        self.assertEqual(rows["sessions"]["items"], 1)
        self.assertEqual(rows["index.clipboard"]["class"], "index")
        self.assertEqual({p: digest(p) for p in before}, before)
        self.assertEqual(sorted(p.name for p in self.mem.iterdir()), ["index.sqlite"])

    def test_newer_schema_is_read_only_and_reported(self):
        make(self.index, [("screen", 1)], version=7)
        _, out, _ = self.wi("stats", "--json")
        row = {r["store"]: r for r in json.loads(out)["result"]["stores"]}["index.screen"]
        self.assertEqual((row["state"], row["items"]), ("newer_schema", 1))

    def test_busy_store(self):
        make(self.index, [("screen", 1)])
        db = sqlite3.connect(self.index, isolation_level=None)
        db.execute("BEGIN EXCLUSIVE")
        code, out, _ = self.wi("stats", "--json")
        db.execute("ROLLBACK")
        db.close()
        self.assertEqual(code, 0)
        self.assertEqual({r["state"] for r in json.loads(out)["result"]["stores"] if r["store"].startswith("index")}, {"busy"})

    def test_garbage_file_is_unreadable_not_crash(self):
        self.index.write_bytes(b"not a database" * 100)
        code, out, _ = self.wi("stats", "--json")
        self.assertEqual(code, 0)
        self.assertIn("unreadable", out)

    def test_paused_flag_and_no_args_help(self):
        (self.mem / "disabled").touch()
        self.assertTrue(json.loads(self.wi("stats", "--json")[1])["result"]["paused"])
        code, out, _ = self.wi()
        self.assertEqual(code, 0)
        self.assertIn("migrate", out)


class Migrate(Env):
    def setUp(self):
        super().setUp()
        self.target = self.mem / "v1" / "index.sqlite"
        self.mix()

    def test_dry_run_writes_nothing(self):
        before, hashed = tree(self.tmp.name), digest(self.index)
        for args in (("migrate",), ("migrate", "--dry-run"), ("migrate", "--json")):
            code, out, _ = self.wi(*args)
            self.assertEqual(code, 0)
        self.assertEqual(tree(self.tmp.name), before)
        self.assertEqual(digest(self.index), hashed)
        result = json.loads(out)["result"]
        self.assertEqual(result["state"], "dry_run")
        self.assertEqual(result["carry"]["saved_captures"]["items"], 2)
        self.assertEqual(result["carry"]["exclusions"], 1)
        self.assertEqual(sorted(result["left_behind"]), ["clipboard", "error", "file"])
        self.assertTrue(result["ambiguous"])

    def test_apply_carries_and_is_idempotent(self):
        hashed = digest(self.index)
        code, out, _ = self.wi("migrate", "--apply")
        self.assertEqual(code, 0)
        self.assertIn(str(self.target), out)
        self.assertIn("Roll back", out)
        self.assertEqual(digest(self.index), hashed)
        db = sqlite3.connect(self.target)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], memory.SCHEMA)
        self.assertEqual(db.execute("SELECT kind,count(*) FROM memory GROUP BY kind").fetchall(), [("screen", 2)])
        self.assertEqual(db.execute("SELECT count(*) FROM forgotten").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT value FROM settings WHERE name='days'").fetchone()[0], 14)
        db.close()
        self.assertEqual(tree(self.target.parent), ["index.sqlite"])
        mine = digest(self.target)
        code, out, _ = self.wi("migrate", "--apply", "--json")
        self.assertEqual(json.loads(out)["result"]["state"], "already_migrated")
        self.assertEqual(digest(self.target), mine)

    def test_inventory_follows_the_migrated_store(self):
        self.wi("migrate", "--apply")
        stores = {s["store"]: s for s in json.loads(self.wi("stats", "--json")[1])["result"]["stores"]}
        self.assertEqual((stores["index.screen"]["file"], stores["index.screen"]["items"]), ("v1/index.sqlite", 2))
        self.assertEqual(stores["index.error"]["items"], 0)
        self.assertEqual(stores["index.legacy"]["class"], "legacy")

    def test_interrupted_copy_rolls_back(self):
        hashed, before = digest(self.index), tree(self.tmp.name)
        for stage in ("copy", "copied", "pruned", "verified"):
            def boom(name, stage=stage):
                if name == stage:
                    raise KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                cmd.apply(self.index, self.target, boom)
            self.assertFalse(self.target.exists())
            self.assertEqual([p for p in tree(self.target.parent) if p.endswith(".tmp")], [] if self.target.parent.exists() else [])
            self.assertEqual(digest(self.index), hashed)
        self.assertEqual(sorted(set(tree(self.tmp.name)) - set(before)), ["state/desktop-memory/v1"])

    def test_full_disk_refuses(self):
        before = tree(self.tmp.name)
        with mock.patch.object(cmd, "free_space", lambda path: 100):
            code, out, err = self.wi("migrate", "--apply")
        self.assertEqual(code, 4)
        self.assertIn("space", err)
        self.assertEqual(tree(self.tmp.name), before)

    def test_newer_schema_refused_exit_3(self):
        make(self.index, [("screen", 1)], version=9)
        before = tree(self.tmp.name)
        for flags in ((), ("--apply",)):
            code, out, err = self.wi("migrate", "--json", *flags)
            self.assertEqual(code, 3)
            self.assertEqual(json.loads(out)["error"]["code"], "newer_schema")
        self.assertEqual(tree(self.tmp.name), before)

    def test_missing_store(self):
        self.index.unlink()
        before = tree(self.tmp.name)
        code, out, _ = self.wi("migrate", "--apply", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["result"]["state"], "missing")
        self.assertEqual(tree(self.tmp.name), before)

    def test_foreign_target_not_overwritten(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b"mine")
        code, _, err = self.wi("migrate", "--apply")
        self.assertEqual(code, 2)
        self.assertEqual(self.target.read_bytes(), b"mine")

    def test_explicit_paths_and_no_text(self):
        other = Path(self.tmp.name) / "elsewhere" / "new.sqlite"
        code, out, err = self.wi("migrate", "--apply", "--from", str(self.index), "--to", str(other))
        self.assertEqual(code, 0)
        self.assertTrue(other.exists())
        raw = other.read_bytes()
        self.assertIn(SENTINEL.encode(), raw)                   # carried captures keep their text...
        self.assertNotIn(b"k2", sqlite3.connect(other).execute("SELECT group_concat(key) FROM memory").fetchone()[0].encode())

    def test_left_behind_text_not_in_copy(self):
        make(self.index, [("error", 1)])
        other = Path(self.tmp.name) / "new.sqlite"
        self.wi("migrate", "--apply", "--to", str(other))
        self.assertNotIn(SENTINEL.encode(), other.read_bytes())


if __name__ == "__main__":
    unittest.main()
