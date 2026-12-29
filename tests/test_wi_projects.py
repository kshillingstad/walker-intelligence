import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from wi import projects
from wi.commands import projects as command


def repo(root, rel, url=None, worktree_of=None):
    d = Path(root, rel)
    d.mkdir(parents=True, exist_ok=True)
    if worktree_of:
        (d / ".git").write_text(f"gitdir: {worktree_of}/.git/worktrees/{d.name}\n")
    else:
        (d / ".git").mkdir()
        cfg = '[core]\n\tbare = false\n' + (f'[remote "origin"]\n\turl = {url}\n' if url else "")
        (d / ".git" / "config").write_text(cfg)
    return str(d)


def P(name, remote="", path=None):
    return {"name": name, "path": path or "/h/" + name, "kind": "repository", "remote": remote, "host": "", "main": ""}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.realpath(tmp.name)
        self.env = {"HOME": self.home, "XDG_RUNTIME_DIR": self.home + "/run", "WI_CONFIG": self.home + "/none.json"}
        patch = mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)

    def names(self, env=None):
        return [p["name"] for p in projects.scan(env or self.env)]


class ScanTests(Base):
    def test_repository_worktree_and_nesting(self):
        outer = repo(self.home, "code/acme-api", "https://github.com/acme/acme-api.git")
        repo(self.home, "code/acme-api/vendored-lib")          # inside a repository: never reached
        repo(self.home, "code/acme-api-wt", worktree_of=outer)
        found = {p["name"]: p for p in projects.scan(self.env)}
        self.assertEqual(sorted(found), ["acme-api", "acme-api-wt"])
        self.assertEqual(found["acme-api"]["kind"], "repository")
        self.assertEqual(found["acme-api-wt"]["kind"], "worktree")
        self.assertEqual(found["acme-api-wt"]["main"], outer)
        self.assertEqual(found["acme-api-wt"]["remote"], "acme/acme-api")
        self.assertEqual(found["acme-api"]["host"], "github.com")

    def test_skipped_hidden_and_symlinks(self):
        for d in ("node_modules", "target", "result", "__pycache__", "venv", "site-packages", "vendor", "models", ".cache"):
            repo(self.home, f"{d}/inner")
            repo(self.home, f"code/{d}/inner")
        repo(self.home, "code/real")
        os.symlink(self.home + "/code", self.home + "/code/loop")     # symlink loop
        os.symlink(self.home + "/code/real", self.home + "/alias")
        self.assertEqual(self.names(), ["real"])

    def test_exclude_depth_and_roots(self):
        repo(self.home, "a/one")
        repo(self.home, "b/two")
        repo(self.home, "x/y/z/deep")
        cfg = Path(self.home, "c.json")
        cfg.write_text(json.dumps({"project_exclude": ["~/b"], "project_depth": 2}))
        env = {**self.env, "WI_CONFIG": str(cfg)}
        self.assertEqual(self.names(env), ["one"])
        cfg.write_text(json.dumps({"project_roots": ["~/b"]}))
        self.assertEqual(self.names(env), ["two"])
        cfg.write_text(json.dumps({"project_depth": 4}))
        self.assertEqual(sorted(self.names(env)), ["deep", "one", "two"])

    def test_directory_bound(self):
        for i in range(30):
            Path(self.home, f"d{i}").mkdir()
        with mock.patch.object(projects, "MAX_DIRS", 10):
            repo(self.home, "z/late")
            self.assertEqual(self.names(), [])
        self.assertEqual(self.names(), ["late"])

    def test_remote_parsing(self):
        self.assertEqual(projects.parse_remote("https://github.com/acme/acme-api.git"), ("github.com", "acme/acme-api"))
        self.assertEqual(projects.parse_remote("git@github.com:acme/acme-api.git"), ("github.com", "acme/acme-api"))
        self.assertEqual(projects.parse_remote("ssh://git@git.example.org:2222/acme/sub/tool"), ("git.example.org", "sub/tool"))
        self.assertEqual(projects.parse_remote("/srv/local.git"), ("", ""))
        repo(self.home, "p/noremote")
        self.assertEqual(projects.scan(self.env)[0]["remote"], "")

    def test_nothing_run_or_read_from_source(self):
        repo(self.home, "p/tool")
        Path(self.home, "p/tool/main.py").write_text("raise SystemExit(9)")
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            projects.scan(self.env)
        run.assert_not_called()
        popen.assert_not_called()


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.p = [P("acme-api", "acme/acme-api"), P("core"), P("intelligence"), P("dotfiles", "me/nixos-box"), P("ab")]

    def r(self, text, items=None):
        return projects.resolve(text, projects=items or self.p)

    def test_normalisation_and_exact(self):
        for t in ("acme-api", "ACME API", "acme_api", "acme.api", " Acme  Api "):
            p, how = self.r(t)
            self.assertEqual((p["name"], how), ("acme-api", "name"))
        self.assertEqual(p["strength"], "strong")

    def test_remote(self):
        self.assertEqual(self.r("acme/acme-api")[1], "remote")
        p, how = self.r("nixos-box")
        self.assertEqual((p["name"], how), ("dotfiles", "remote"))

    def test_phrase_inside_text(self):
        p, how = self.r("review acme api prs")
        self.assertEqual((p["name"], how, p["strength"]), ("acme-api", "phrase", "strong"))
        self.assertEqual(self.r("open the dotfiles repo")[0]["strength"], "strong")

    def test_longest_wins(self):
        items = [P("api"), P("acme-api")]
        self.assertEqual(self.r("review acme api prs", items)[0]["name"], "acme-api")

    def test_prefix(self):
        p, how = self.r("acme")
        self.assertEqual((p["name"], how), ("acme-api", "prefix"))
        self.assertEqual(self.r("acm")[0], None)       # under 4 characters
        self.assertEqual(self.r("zzzz")[1], "none")

    def test_ambiguity(self):
        items = [P("acme-api", path="/h/a/acme-api"), P("acme-api", path="/h/b/acme-api")]
        self.assertEqual(self.r("acme-api", items), (None, "ambiguous"))
        r = projects.resolve_all("work on acme api", projects=items)
        self.assertEqual((r["project"], r["how"], len(r["candidates"])), (None, "ambiguous", 2))
        two = [P("acme-web"), P("acme-api")]
        self.assertEqual(self.r("acme", two), (None, "ambiguous"))
        tie = [P("alpha"), P("bravo")]
        self.assertEqual(self.r("alpha and bravo", tie), (None, "ambiguous"))

    def test_false_positives(self):
        self.assertEqual(self.r("how many cores do I have"), (None, "none"))
        self.assertEqual(self.r("what is the intelligent choice")[0], None)
        self.assertEqual(self.r("about the ab testing")[0], None)           # too short
        self.assertEqual(self.r("scores and encore")[0], None)

    def test_whole_word_is_weak_unless_projects_are_mentioned(self):
        p, how = self.r("how much core memory is free")
        self.assertEqual((p["name"], how, p["strength"]), ("core", "word", "weak"))
        p, how = self.r("show the core repo status")
        self.assertEqual((p["name"], how, p["strength"]), ("core", "word", "strong"))
        self.assertEqual(self.r("core")[0]["strength"], "strong")            # exact name stays strong
        self.assertEqual(self.r("review intelligence")[0]["strength"], "weak")
        self.assertEqual(self.r("what does acme api do")[0]["strength"], "strong")

    def test_a_project_word_must_sit_next_to_an_ordinary_name(self):
        for text in ("why does my code produce core dumps", "show me intelligence on my codebase", "what is my core temperature",
                     "is there a spike in core temperature", "open intelligence settings", "which repo has the most core dumps"):
            self.assertEqual(self.r(text)[0]["strength"], "weak", text)
        for text in ("show the core repo status", "open project core", "the intelligence codebase needs a readme", "list the open prs in core",
                     "write release notes for intelligence", "what is going on on core"):
            self.assertEqual(self.r(text)[0]["strength"], "strong", text)


class CommandTests(Base):
    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = command.run(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_list_and_find(self):
        repo(self.home, "code/acme-api", "git@github.com:acme/acme-api.git")
        code, out, _ = self.call()
        self.assertEqual(code, 0)
        self.assertIn("~/code/acme-api", out)
        self.assertIn("acme/acme-api", out)
        code, out, _ = self.call("find", "review", "acme", "api", "prs", "--json")
        data = json.loads(out)
        self.assertEqual((data["operation"], data["result"]["match"]["name"], data["result"]["how"]), ("projects", "acme-api", "phrase"))
        code, out, _ = self.call("find", "nothing-here", "--json")
        self.assertEqual((code, json.loads(out)["result"]["match"]), (0, None))
        self.assertEqual(self.call("find")[0], 2)
        self.assertEqual(self.call("bogus")[0], 2)

    def test_hostile_names_are_cleaned_and_not_executed(self):
        marker = Path.cwd() / "pwned"
        name = "evil\x1b]0;title\x07\nname$(touch pwned)"
        repo(self.home, "code/" + name)
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            code, out, _ = self.call()
            _, found, _ = self.call("find", "evil", "--json")
        run.assert_not_called()
        popen.assert_not_called()
        self.assertFalse(marker.exists())
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertEqual(len([l for l in out.splitlines() if "evil" in l]), 1)    # newline did not split the row
        self.assertNotIn("\x1b", found)
        self.assertIn("\\u001b", found)
        self.assertEqual(json.loads(found)["result"]["how"], "prefix")



class GitWordsMakeAMatchStrong(unittest.TestCase):
    """"review for acme prs" names a project as surely as "the acme repo" does."""

    def test_pull_request_words_next_to_the_name(self):
        acme, core = {"name": "acme", "path": "/x/acme"}, {"name": "core", "path": "/x/core"}
        self.assertEqual(projects.strength(acme, "i need to do code review for acme prs", "word"), "strong")
        self.assertEqual(projects.strength(acme, "what changed on the acme branch", "word"), "strong")
        self.assertEqual(projects.strength(core, "how many core threads are busy", "word"), "weak")

if __name__ == "__main__":
    unittest.main()
