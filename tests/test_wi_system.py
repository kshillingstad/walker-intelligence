import bz2
import os
import tempfile
import time
import types
import unittest
from unittest import mock

from wi import intent, registry, render
from wi.queries import files, git, nix, system, systemd
from wi.result import WiError

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "system")
OPS = registry.load()


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as handle:
        return handle.read()


def runner(table):
    """table: list of (argv prefix, Completed). The first prefix that matches answers."""
    def run(argv, timeout=10):
        for prefix, done in table:
            if argv[:len(prefix)] == prefix or all(p in argv for p in prefix):
                return done
        return registry.Completed(127, "", "unexpected " + " ".join(argv))
    return run


def ok(text=""):
    return registry.Completed(0, text, "")


def ask(question):
    found, tied = intent.match(intent.normalize(question), OPS)
    return found.op.name if found else None


class Routing(unittest.TestCase):
    def test_examples(self):
        for question, name in (
            ("what's eating my ram", "system.memory"), ("what is using the most memory", "system.memory"),
            ("top memory processes", "system.memory"), ("why is my memory full", "system.memory"),
            ("whats eating all my ram?", "system.memory"), ("show me the top 5 memory hogs", "system.memory"),
            ("how much disk space do I have left", "system.disk"), ("disk usage", "system.disk"),
            ("is my disk full", "system.disk"), ("free space", "system.disk"), ("how much space is left", "system.disk"),
            ("which process is listening on port 8080", "system.port"), ("what is listening on 8080", "system.port"),
            ("what's on port 443", "system.port"), ("show listening ports", "system.port"),
            ("what ports are open", "system.port"), ("what's using port 3000?", "system.port"),
            ("show me failed systemd services", "systemd.failed"), ("which services failed", "systemd.failed"),
            ("any failed units", "systemd.failed"), ("what services are broken", "systemd.failed"),
            ("list failed services", "systemd.failed"),
            ("find the biggest directories here", "files.biggest"), ("largest folders in this directory", "files.biggest"),
            ("what's taking up space here", "files.biggest"), ("biggest dirs", "files.biggest"),
            ("show me the largest directory", "files.biggest"),
            ("what changed in git since yesterday", "git.changes"), ("git changes since last week", "git.changes"),
            ("what did I commit today", "git.changes"), ("recent commits", "git.changes"),
            ("git log for the last 3 days", "git.changes"),
            ("show me the last failed nix build", "nix.lastfailure"),
            ("what was the last nix build failure", "nix.lastfailure"),
            ("why did my nix build fail", "nix.lastfailure"), ("last failed derivation", "nix.lastfailure"),
            ("show me the latest failed nixos build", "nix.lastfailure"),
        ):
            with self.subTest(question):
                self.assertEqual(ask(question), name)

    def test_arguments(self):
        for question, args in (("which process is listening on port 8080", {"port": "8080"}),
                               ("top 5 memory processes", {"limit": "5"})):
            found, _ = intent.match(intent.normalize(question), OPS)
            self.assertEqual(found.args, args)
        found, _ = intent.match(intent.normalize("git log for the last 3 days"), OPS)
        self.assertEqual(found.args["since"], "3 days")

    def test_negatives(self):
        for question in ("docker memory usage", "which container uses the most memory", "docker disk usage",
                         "show docker failed services", "what is listening on docker port 80"):
            with self.subTest(question):
                self.assertFalse(ask(question) and ask(question).startswith(("system.", "systemd.", "files.")))
        for question in ("stop the nginx service", "delete the biggest directories"):
            with self.subTest(question):
                self.assertTrue(intent.changes_state(intent.normalize(question)))
        self.assertIsNone(ask("what is the weather"))


class Memory(unittest.TestCase):
    def tree(self):
        root = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, root)
        with open(os.path.join(root, "meminfo"), "w") as f:
            f.write("MemTotal: 8388608 kB\nMemFree: 100 kB\nMemAvailable: 3145728 kB\nSwapTotal: 1048576 kB\nSwapFree: 524288 kB\n")
        for pid, name, rss in ((1, "init", 2048), (20, "browser", 1048576), (21, "browser", 524288), (22, "idle", 0)):
            os.mkdir(os.path.join(root, str(pid)))
            with open(os.path.join(root, str(pid), "status"), "w") as f:
                f.write(f"Name:\t{name}\nState:\tS\n" + (f"VmRSS:\t{rss} kB\n" if rss else ""))
        os.mkdir(os.path.join(root, "self"))
        return root

    def test_groups_by_name(self):
        ctx = registry.Ctx(env={"WI_PROC_ROOT": self.tree()})
        result = OPS["system.memory"].run(OPS["system.memory"].validate({}), ctx)
        self.assertEqual(result["heading"][1:], ["5.0 GiB of 8.0 GiB used", "3.0 GiB available"])
        first = result["rows"][0]
        self.assertEqual((first["process"], first["count"], first["memory"], first["share"]), ("browser", 2, "1.5 GiB", "18.8%"))
        self.assertEqual([r["process"] for r in result["rows"]], ["browser", "init"])
        self.assertTrue(any(n.startswith("Swap · 512.0 MiB of 1.0 GiB") for n in result["notes"]))
        self.assertEqual(ctx.commands, [])

    def test_limit(self):
        op = OPS["system.memory"]
        ctx = registry.Ctx(env={"WI_PROC_ROOT": self.tree()})
        self.assertEqual(len(op.run(op.validate({"limit": "1"}), ctx)["rows"]), 1)
        with self.assertRaises(WiError):
            op.validate({"limit": "51"})

    def test_human(self):
        self.assertEqual([system.human(n) for n in (0, 1023, 1024, 1536, 1 << 30, 5 << 40)],
                         ["0 B", "1023 B", "1.0 KiB", "1.5 KiB", "1.0 GiB", "5.0 TiB"])


class Disk(unittest.TestCase):
    def test_filesystems(self):
        stats = {"/": (100, 40, 30), "/boot": (10, 1, 1), "/mnt/with space": (100, 5, 5)}

        def statvfs(mount):
            if mount not in stats:
                raise OSError("gone")
            blocks, free, avail = stats[mount]
            return types.SimpleNamespace(f_frsize=1048576, f_blocks=blocks, f_bfree=free, f_bavail=avail)

        ctx = registry.Ctx(env={"WI_MOUNTS_FILE": os.path.join(FIX, "mounts")})
        with mock.patch.object(system, "STATVFS", statvfs):
            result = OPS["system.disk"].run({}, ctx)
        self.assertEqual([r["mount"] for r in result["rows"]], ["/", "/boot", "/mnt/with space"])
        root = result["rows"][0]
        self.assertEqual((root["size"], root["used"], root["free"], root["use"]), ("100.0 MiB", "60.0 MiB", "30.0 MiB", "67%"))
        self.assertEqual(result["rows"][1]["use_percent"], 90)
        self.assertEqual(result["notes"], ["/boot, /mnt/with space are 90% full or more."])
        self.assertEqual(result["heading"][2], "3 filesystems")


class Ports(unittest.TestCase):
    def ctx(self, text=None):
        return registry.Ctx(runner=runner([(["ss"], ok(fixture("ss.txt") if text is None else text))]))

    def test_one_port_with_process(self):
        ctx = self.ctx()
        result = OPS["system.port"].run({"port": 8080}, ctx)
        self.assertEqual(ctx.commands, [["ss", "-H", "-l", "-t", "-u", "-n", "-p"]])
        self.assertEqual(result["rows"], [{"proto": "tcp", "address": "127.0.0.1", "port": 8080, "process": "devserver", "pid": 2210}])
        self.assertEqual(result["notes"], [])

    def test_parsing_and_root_note(self):
        rows = OPS["system.port"].run({"port": None}, self.ctx())
        by = {(r["proto"], r["address"], r["port"]): r for r in rows["rows"]}
        self.assertIn(("udp", "127.0.0.53", 53), by)
        self.assertIn(("tcp", "::", 22), by)
        self.assertIn(("tcp", "fe80::1", 8443), by)
        self.assertEqual(by[("tcp", "*", 443)]["process"], "web")
        self.assertEqual(by[("tcp", "*", 443)]["pid"], 88)
        self.assertIn(system.NEED_ROOT, rows["notes"])

    def test_nothing_listening(self):
        result = OPS["system.port"].run({"port": 9}, self.ctx())
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["empty"], "Nothing is listening on port 9.")
        with self.assertRaises(WiError):
            OPS["system.port"].validate({"port": "70000"})


class Gpu(unittest.TestCase):
    GPUS, APPS = system.GPUS, system.GPU_APPS

    def ctx(self, gpus=None, apps=None):
        # The longer argv first: the stand-in runner answers with the first prefix that matches.
        return registry.Ctx(runner=lambda argv, timeout=10: {tuple(self.GPUS): gpus or ok(fixture("nvidia_gpus.csv")),
                                                             tuple(self.APPS): apps or ok(fixture("nvidia_apps.csv"))}[tuple(argv)])

    def test_memory_by_program(self):
        ctx = self.ctx()
        result = OPS["system.gpu"].run({"limit": 10}, ctx)
        self.assertEqual(ctx.commands, [["nvidia-smi", "--query-gpu=index,uuid,name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                                        ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory,process_name", "--format=csv,noheader,nounits"]])
        self.assertEqual(result["heading"], ["GPU memory", "6.3 GiB of 32.0 GiB used", "2 GPUs"])
        self.assertEqual([(r["gpu"], r["process"], r["count"], r["pid"], r["memory"]) for r in result["rows"]],
                         [("0", "modelserver", 2, 4101, "4.5 GiB"), ("1", "painter", 1, 6300, "256.0 MiB"), ("0", "browser", 1, 5200, "84.0 MiB"),
                          ("?", "stray", 1, None, "10.0 MiB")])
        self.assertEqual(result["notes"], ["GPU 0 · Example RTX 9000 · 6.0 GiB of 24.0 GiB used", "GPU 1 · Example RTX 9000 · 300.0 MiB of 8.0 GiB used",
                                           system.GPU_REST])
        self.assertNotIn("pwned", str(result))                                         # names only, never command lines
        self.assertNotIn("--model", str(result))
        self.assertEqual(len(OPS["system.gpu"].run({"limit": 1}, self.ctx())["rows"]), 1)

    def test_one_gpu_with_nothing_computing(self):
        result = OPS["system.gpu"].run({"limit": 10}, self.ctx(ok("0, GPU-1, Example RTX 9000, 40, 24564\n"), ok("")))
        self.assertEqual((result["heading"], result["rows"], result["notes"], result["empty"]),
                         (["GPU memory", "40.0 MiB of 24.0 GiB used", "Example RTX 9000"], [], [], "No program is computing on the GPU."))

    def test_failures_are_typed(self):
        for gpus, code in ((registry.Completed(9, "", "NVIDIA-SMI has failed"), "failed"), (ok("No devices were found\n"), "unreadable"),
                           (ok("0, GPU-1, Example, [N/A], [N/A]\n"), "unreadable")):
            with self.assertRaises(WiError) as caught:
                OPS["system.gpu"].run({"limit": 10}, self.ctx(gpus))
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(WiError) as caught:
            OPS["system.gpu"].run({"limit": 10}, registry.Ctx(env={"PATH": "/nonexistent"}))
        self.assertEqual(caught.exception.code, "missing_tool")
        self.assertEqual(OPS["system.gpu"].permission, "read")

    def test_questions(self):
        for question in ("what is using my vram?", "what's eating my gpu memory", "how much vram is free", "what is on my gpu", "vram usage"):
            self.assertEqual(ask(question), "system.gpu", question)
        for question in ("what's eating my ram", "what is using the most memory", "docker gpu memory usage"):
            self.assertNotEqual(ask(question), "system.gpu", question)


class Systemd(unittest.TestCase):
    def test_both_managers(self):
        ctx = registry.Ctx(runner=runner([(["--user"], ok(fixture("failed_user.json"))),
                                          (["systemctl"], ok(fixture("failed_system.json")))]))
        result = OPS["systemd.failed"].run({}, ctx)
        self.assertEqual([(r["scope"], r["unit"], r["state"]) for r in result["rows"]],
                         [("system", "backup.service", "failed/failed"), ("system", "bad unit;rm.service", "failed/failed"),
                          ("user", "sync.service", "failed/failed")])
        self.assertEqual(result["notes"], ["Next: journalctl -u backup.service -b | wi explain"])
        self.assertEqual(ctx.warnings, [])
        text = render.render_result(result, render.Style())
        self.assertNotIn("\x1b", text)

    def test_unsafe_unit_gets_no_suggestion(self):
        bad = '[{"unit":"x;reboot","active":"failed","sub":"failed","description":""}]'
        result = OPS["systemd.failed"].run({}, registry.Ctx(runner=runner([(["systemctl"], ok(bad))])))
        self.assertEqual(result["notes"], [])

    def test_user_manager_missing_is_a_warning(self):
        ctx = registry.Ctx(runner=runner([(["--user"], registry.Completed(1, "", "Failed to connect to bus")),
                                          (["systemctl"], ok("[]"))]))
        result = OPS["systemd.failed"].run({}, ctx)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["empty"], "No failed units.")
        self.assertEqual(len(ctx.warnings), 1)

    def test_plain_text_fallback(self):
        unsupported = registry.Completed(1, "", "systemctl: unrecognized option '--output=json'")
        ctx = registry.Ctx(runner=runner([(["--output=json"], unsupported), (["--plain"], ok(fixture("failed_plain.txt")))]))
        result = OPS["systemd.failed"].run({}, ctx)
        self.assertEqual([(r["unit"], r["state"], r["description"]) for r in result["rows"][:1]],
                         [("backup.service", "failed/failed", "Nightly backup")])


class Files(unittest.TestCase):
    def test_biggest(self):
        ctx = registry.Ctx(cwd="/home/u/project", env={"HOME": "/home/u"},
                           runner=runner([(["du"], ok(fixture("du.txt")))]))
        result = OPS["files.biggest"].run({"limit": 2}, ctx)
        self.assertEqual(ctx.commands, [["du", "-x", "-k", "-d", "1", "."]])
        self.assertEqual([(r["size"], r["directory"]) for r in result["rows"]], [("4.2 MiB", "build"), ("120.0 KiB", "src")])
        self.assertEqual(result["heading"], ["Files", "~/project", "4.3 MiB in 3 directories"])
        self.assertEqual(OPS["files.biggest"].target({}, ctx), "/home/u/project")

    def test_partial_output_is_a_warning(self):
        ctx = registry.Ctx(runner=runner([(["du"], registry.Completed(1, fixture("du.txt"), "du: cannot read directory"))]))
        OPS["files.biggest"].run({"limit": 10}, ctx)
        self.assertEqual(len(ctx.warnings), 1)

    def test_failure(self):
        ctx = registry.Ctx(runner=runner([(["du"], registry.Completed(2, "", "du: bad"))]))
        with self.assertRaises(WiError):
            OPS["files.biggest"].run({"limit": 10}, ctx)


class Git(unittest.TestCase):
    LOG = "abc1234\t2026-01-02\tAda\t" + "x" * 90 + "\nfed9876\t2026-01-01\tBob\tFix thing\n"

    def ctx(self, top=ok("/work/repo\n"), status=ok(" M a.py\n")):
        return registry.Ctx(runner=runner([(["rev-parse"], top), (["log"], ok(self.LOG)), (["status"], status)]))

    def test_since_vocabulary(self):
        for question, since in (("what did i commit today", "today"), ("recent commits", "yesterday"),
                                ("git log for the last 3 days", "3 days"), ("commits 2 weeks ago", "2 weeks"),
                                ("git changes since last week", "last week"), ("the last 1 hour of commits", "1 hour")):
            self.assertEqual(git.since_words(question), {"since": since}, question)
        self.assertEqual(git.git_since("yesterday"), "--since=yesterday.midnight")
        self.assertEqual(git.git_since("3 days"), "--since=3.days.ago")
        for bad in ("--output=x", "3 days; rm", "0 days", "forever"):
            with self.assertRaises(WiError):
                git.git_since(bad)
        with self.assertRaises(WiError):
            OPS["git.changes"].validate({"since": "--exec=evil"})

    def test_changes(self):
        ctx = self.ctx()
        result = OPS["git.changes"].run({"since": "yesterday"}, ctx)
        self.assertEqual(result["heading"], ["Git", "repo", "2 commits since yesterday", "1 uncommitted file"])
        self.assertEqual(len(result["rows"][0]["subject"]), 70)
        log = next(a for a in ctx.commands if "log" in a)
        self.assertIn("--since=yesterday.midnight", log)
        self.assertIn("--no-pager", log)

    def test_not_a_repository(self):
        ctx = self.ctx(top=registry.Completed(128, "", "fatal: not a git repository"))
        with self.assertRaises(WiError) as caught:
            OPS["git.changes"].run({"since": "today"}, ctx)
        self.assertEqual((caught.exception.code, caught.exception.exit), ("not_a_repository", 2))


class Nix(unittest.TestCase):
    A, B = "a" * 32, "b" * 32

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.dir)
        self.present = set()

    def log(self, name, age, text):
        sub = os.path.join(self.dir, name[:2])
        os.makedirs(sub, exist_ok=True)
        path = os.path.join(sub, name[2:] + ".drv.bz2")
        with open(path, "wb") as handle:
            handle.write(bz2.compress(text.encode()))
        os.utime(path, (time.time() - age, time.time() - age))

    def ctx(self):
        def run(argv, timeout=10):
            drv = argv[-1]
            return ok(drv[:-4].replace("-", "-out-", 1) + "\n")
        return registry.Ctx(env={"WI_NIX_LOG_DIR": self.dir}, runner=run)

    def test_finds_newest_failed_build(self):
        good, bad = f"{self.A}-good-1.0", f"{self.B}-broken-2.1"
        self.log(good, 10, "fine\n")
        self.log(bad, 100, "".join(f"line {i}\n" for i in range(50)) + "error: \x1b]0;pwn\x07builder failed\n")
        self.present = {f"/nix/store/{good}.drv", f"/nix/store/{bad}.drv", f"/nix/store/{self.A}-out-good-1.0"}
        with mock.patch.object(nix, "path_exists", lambda p: p in self.present):
            result = OPS["nix.lastfailure"].run({}, self.ctx())
        row = result["rows"][0]
        self.assertEqual((row["derivation"], row["drv"]), ("broken-2.1", f"/nix/store/{bad}.drv"))
        self.assertEqual(len(result["log_tail"]), 12)
        self.assertTrue(result["log_tail"][-1].endswith("builder failed"))
        self.assertIn(f"Full log: nix log /nix/store/{bad}.drv | wi explain", result["notes"])
        text = OPS["nix.lastfailure"].render(result, render.Style())
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertIn("  line 49", text)

    def test_nothing_failed(self):
        self.log(f"{self.A}-good-1.0", 10, "fine\n")
        self.present = {f"/nix/store/{self.A}-good-1.0.drv", f"/nix/store/{self.A}-out-good-1.0"}
        with mock.patch.object(nix, "path_exists", lambda p: p in self.present):
            result = OPS["nix.lastfailure"].run({}, self.ctx())
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["empty"], "No failed build among the 40 most recent build logs.")

    def test_missing_log_dir(self):
        with self.assertRaises(WiError) as caught:
            OPS["nix.lastfailure"].run({}, registry.Ctx(env={"WI_NIX_LOG_DIR": self.dir + "/none"}))
        self.assertEqual(caught.exception.exit, 3)


if __name__ == "__main__":
    unittest.main()
