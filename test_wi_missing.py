import contextlib
import io
import json
import unittest

from wi import registry
from wi.commands import missing


class FakeNix:
    """Records every argv. `locate` maps NAME to nix-locate output; `store` maps attribute to a state."""

    def __init__(self, locate=None, store=None, locate_error=None):
        self.argvs, self.locate, self.store, self.locate_error = [], locate or {}, store or {}, locate_error

    def __call__(self, argv, timeout=10):
        self.argvs.append(argv)
        if argv[0] == "nix-locate":
            if self.locate_error:
                return registry.Completed(1, "", self.locate_error)
            return registry.Completed(0, self.locate.get(argv[-1].removeprefix("/bin/"), ""), "")
        attr = argv[-1].split("#", 1)[1]
        state = self.store.get(attr, "unknown")
        if argv[1] == "path-info":
            if state == "cached":
                return registry.Completed(0, json.dumps({f"/nix/store/aaa-{attr}": {"narSize": 1}}), "")
            return registry.Completed(0, json.dumps({f"/nix/store/aaa-{attr}": None}), "")
        assert argv[:4] == ["nix", "build", "--dry-run", "--json"], argv
        if state == "download":
            return registry.Completed(0, "[]", "this path will be fetched (1.5 MiB download, 5.9 MiB unpacked):\n  /x\n")
        if state == "build":
            return registry.Completed(0, "[]", "this derivation will be built:\n  /x.drv\n")
        return registry.Completed(1, "", "error: timeout")


def make(nix, path=(), tools=("nix-locate",), index_age=None, env=None):
    env = dict({"PATH": "/fakebin", "HOME": "/home/x"}, **(env or {}))
    ctx = registry.Ctx(env=env, runner=nix)
    ctx.which = lambda n: n in tools or n in path_present
    path_present = set(path)
    names = {n: "/fakebin" for n in path}
    mtime = (lambda p: 1_000_000.0 - index_age * 86400) if index_age is not None else (lambda p: None)
    return missing.Deps(ctx=ctx, names=lambda e: names, executable=lambda d, n: True, exists=lambda p: True,
                        index_mtime=mtime, now=lambda: 1_000_000.0)


def run(name, nix, args=(), network=True, **kw):
    return missing.analyse(name, list(args), make(nix, **kw), network)


class Typos(unittest.TestCase):
    def check(self, typed, expected, path=("git", "docker", "python3", "ls", "cat", "cargo")):
        result, _ = run(typed, FakeNix(), path=path, tools=())
        self.assertEqual([c["command"][0] for c in result["candidates"] if c["kind"] == "typo"], expected)

    def test_known_typos(self):
        self.check("gti", ["git"])
        self.check("dokcer", ["docker"])
        self.check("pyhton3", ["python3"])

    def test_short_names_are_strict(self):
        self.check("cta", ["cat"])
        self.check("lz", [])
        self.check("car", [])        # a substitution in a 3 letter name is not enough
        self.check("zzzzzz", [])

    def test_present_name(self):
        result, _ = run("git", FakeNix(), path=("git",), tools=())
        self.assertEqual((result["kind"], result["candidates"]), ("present", []))


class Providers(unittest.TestCase):
    def test_cached_binary(self):
        nix = FakeNix({"shellcheck": "shellcheck.bin\nhaskellPackages.ShellCheck.bin\n"},
                      {"shellcheck": "cached", "haskellPackages.ShellCheck": "download"})
        result, warnings = run("shellcheck", nix, ["deploy.sh"], index_age=2)
        runs = [c for c in result["candidates"] if c["kind"] == "run"]
        self.assertEqual([c["attribute"] for c in runs], ["shellcheck", "haskellPackages.ShellCheck"])
        self.assertEqual([c["state"] for c in runs], ["cached", "download"])
        self.assertEqual(runs[0]["command"], ["nix", "shell", "nixpkgs#shellcheck", "--command", "shellcheck", "deploy.sh"])
        self.assertIn("already in store", runs[0]["label"])
        self.assertIn("1.5 MiB", runs[1]["label"])
        self.assertEqual(result["candidates"][-1]["kind"], "shell")
        self.assertEqual(result["index"]["state"], "ok")
        self.assertEqual(warnings, [])

    def test_package_name_differs_from_executable(self):
        result, _ = run("rg", FakeNix({"rg": "ripgrep.out\n"}, {"ripgrep": "cached"}), index_age=1)
        self.assertEqual(result["candidates"][0]["attribute"], "ripgrep")
        self.assertEqual(result["candidates"][0]["command"][-1], "rg")

    def test_ranking_parens_and_dedupe(self):
        out = "python3Packages.black.out\n(black.out)\nblack.dist\nblack.out\nnested.deep.black.out\n"
        result, _ = run("black", FakeNix({"black": out}), index_age=1)
        runs = [c["attribute"] for c in result["candidates"] if c["kind"] == "run"]
        self.assertEqual(runs, ["black", "python3Packages.black", "nested.deep.black"])
        self.assertEqual(runs[0], "black")
        self.assertEqual(len(runs), len(set(runs)))
        self.assertLess(runs.index("python3Packages.black"), runs.index("nested.deep.black"))

    def test_invalid_attributes_and_cap(self):
        out = "bad attr;x.out\n" + "".join(f"p{i}.out\n" for i in range(9))
        result, _ = run("tool", FakeNix({"tool": out}), index_age=1)
        runs = [c["attribute"] for c in result["candidates"] if c["kind"] == "run"]
        self.assertEqual(len(runs), 5)
        self.assertNotIn("bad attr;x", runs)

    def test_stale_index(self):
        result, warnings = run("rg", FakeNix({"rg": "ripgrep.out\n"}), index_age=45)
        self.assertEqual(result["index"]["state"], "stale")
        self.assertTrue(any("45 days" in w for w in warnings))

    def test_missing_index_reported_by_nix_locate(self):
        nix = FakeNix(locate_error="error: reading from the database failed: No such file or directory")
        result, warnings = run("rg", nix)
        self.assertEqual((result["kind"], result["index"]["state"]), ("none", "missing"))
        self.assertTrue(any("nix-index" in w for w in warnings))

    def test_wrapped_nix_locate_without_index_file(self):
        result, _ = run("rg", FakeNix({"rg": "ripgrep.out\n"}, {"ripgrep": "cached"}))
        self.assertEqual(result["kind"], "suggestions")
        self.assertEqual(result["index"]["state"], "unknown_age")

    def test_missing_nix_locate(self):
        nix = FakeNix()
        result, warnings = run("rg", nix, tools=())
        self.assertEqual((result["kind"], result["index"]["state"]), ("none", "unavailable"))
        self.assertTrue(any("nix-locate is not installed" in w for w in warnings))
        self.assertEqual(nix.argvs, [])

    def test_locate_argv_is_fixed(self):
        nix = FakeNix()
        run("rg", nix, ["--x"], index_age=1)
        self.assertEqual(nix.argvs[0], ["nix-locate", "--minimal", "--no-group", "--type", "x", "--type", "s",
                                        "--whole-name", "--at-root", "/bin/rg"])

    def test_store_states(self):
        nix = FakeNix({"t": "a.out\nb.out\nc.out\nd.out\n"}, {"a": "cached", "b": "download", "c": "build"})
        result, _ = run("t", nix, index_age=1)
        runs = {c["attribute"]: c["state"] for c in result["candidates"] if c["kind"] == "run"}
        self.assertEqual(runs, {"a": "cached", "b": "download", "c": "build", "d": "unknown"})
        build = next(c for c in result["candidates"] if c["attribute"] == "c")
        self.assertIn("will build first", build["label"])

    def test_no_network_runs_no_dry_run(self):
        nix = FakeNix({"t": "a.out\nb.out\n"}, {"a": "cached", "b": "download"})
        result, _ = run("t", nix, index_age=1, network=False)
        self.assertEqual({c["attribute"]: c["state"] for c in result["candidates"] if c["kind"] == "run"},
                         {"a": "cached", "b": "unknown"})
        self.assertFalse(any(a[:2] == ["nix", "build"] for a in nix.argvs))

    def test_preview_never_builds_or_shells(self):
        nix = FakeNix({"t": "a.out\nb.out\nc.out\n"}, {"a": "build", "b": "download"})
        run("t", nix, index_age=1)
        for argv in nix.argvs:
            self.assertNotEqual(argv[:2], ["nix", "shell"])
            if argv[:2] == ["nix", "build"]:
                self.assertIn("--dry-run", argv)

    def test_budget_spent_means_unknown(self):
        deps = make(FakeNix({"t": "a.out\n"}, {"a": "cached"}), index_age=1)
        ticks = iter(range(0, 1000, 5))
        deps.monotonic = lambda: float(next(ticks))
        result, _ = missing.analyse("t", [], deps)
        self.assertEqual([c["state"] for c in result["candidates"] if c["kind"] == "run"], ["unknown"])

    def test_registry_override(self):
        nix = FakeNix({"t": "a.out\n"}, {"a": "cached"})
        result, _ = run("t", nix, index_age=1, env={"WI_NIXPKGS_REF": "github:NixOS/nixpkgs/nixos-25.05"})
        self.assertEqual(result["candidates"][0]["command"][2], "github:NixOS/nixpkgs/nixos-25.05#a")
        result, warnings = run("t", FakeNix({"t": "a.out\n"}), index_age=1, env={"WI_NIXPKGS_REF": "x; rm -rf"})
        self.assertEqual(result["candidates"][0]["command"][2], "nixpkgs#a")
        self.assertTrue(warnings)


class Output(unittest.TestCase):
    def invoke(self, argv, nix=None, **kw):
        deps = make(nix or FakeNix({"shellcheck": "shellcheck.bin\n"}, {"shellcheck": "cached"}), index_age=1, **kw)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = missing.run(argv, "missing", deps)
        return code, out.getvalue(), err.getvalue()

    def test_args_survive_quoting(self):
        code, out, _ = self.invoke(["--json", "--", "shellcheck", "my file.sh", "it's", "$(x)"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["operation"], "missing")
        first = data["result"]["candidates"][0]
        self.assertEqual(first["command"][-3:], ["my file.sh", "it's", "$(x)"])
        import shlex
        self.assertEqual(shlex.split(first["text"]), first["command"])
        _, human, _ = self.invoke(["--", "shellcheck", "my file.sh"])
        self.assertIn("'my file.sh'", human)
        self.assertIn("already in store", human)
        self.assertIn("Nothing is installed", human)

    def test_zsh_protocol_has_no_args(self):
        code, out, _ = self.invoke(["--zsh", "--", "shellcheck", "secret arg"])
        self.assertEqual(code, 0)
        self.assertNotIn("secret", out)
        rows = [line.split("\t") for line in out.splitlines()]
        self.assertEqual([r[0] for r in rows], ["run", "shell"])
        self.assertEqual(rows[0][2], "nix shell nixpkgs#shellcheck --command")
        self.assertEqual(rows[1][2], "nix shell nixpkgs#shellcheck")
        self.assertTrue(all(len(r) == 3 for r in rows))

    def test_zsh_label_is_ascii_in_c_locale(self):
        _, out, _ = self.invoke(["--zsh", "--", "shellcheck"], env={"LANG": "C"})
        out.encode("ascii")
        _, out, _ = self.invoke(["--zsh", "--", "shellcheck"], env={"LANG": "en_US.UTF-8"})
        self.assertIn("·", out)

    def test_invalid_names(self):
        for bad in ("a b", "-x", "a/b", "$(x)", "", "x" * 65, "a;b", ".hidden"):
            code, _, err = self.invoke(["--", bad]) if bad else (2, "", "")
            self.assertEqual(code, 2, bad)

    def test_exit_status_none(self):
        code, out, _ = self.invoke(["--", "nothing"], FakeNix())
        self.assertEqual(code, 1)
        code, out, _ = self.invoke(["--zsh", "--", "nothing"], FakeNix())
        self.assertEqual((code, out), (1, ""))


if __name__ == "__main__":
    unittest.main()
