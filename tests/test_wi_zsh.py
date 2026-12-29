"""Drive a real interactive zsh through a pty to prove the leader and missing-command integration."""
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "desktop" / "zsh" / "wi.zsh"
ZSH = shutil.which("zsh")

FAKE_WI = """#!/bin/sh
d=$(dirname "$0")
printf '%s\\n' "$*" >> "$d/argv.log"
case $1 in
query)
  cat > "$d/stdin.last"
  if [ -e "$d/slow" ]; then : > "$d/started"; sleep 30; fi
  echo "WI-ANSWER" ;;
queries) echo "WI-QUERIES" ;;
missing)
  [ -s "$d/missing.out" ] || exit 1
  cat "$d/missing.out" ;;
esac
"""
FAKE_GIT = "#!/bin/sh\nfor a in \"$@\"; do echo \"G[$a]\"; done\n"
FAKE_NIX = """#!/bin/sh
d=$(dirname "$0")
: > "$d/nix.argv"
for a in "$@"; do printf '%s\\n' "$a" >> "$d/nix.argv"; done
echo NIX-RAN
"""


class Shell:
    def __init__(self, root, extra="", keymap="viins", missing=False, leader=None, wi=True, prefill=None):
        self.root = Path(root)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in (("wi", FAKE_WI), ("nix", FAKE_NIX), ("sudo", "#!/bin/sh\nexit 0\n"), ("git", FAKE_GIT)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.history = self.root / "history"
        (self.home / ".zshenv").write_text("")
        (self.home / ".zshrc").write_text(
            f"PROMPT='%% '; RPROMPT=''\nHISTFILE={self.history}; HISTSIZE=1000; SAVEHIST=1000\n"
            "setopt SHARE_HISTORY INC_APPEND_HISTORY INTERACTIVE_COMMENTS\n"
            f"{'bindkey -e' if keymap == 'emacs' else 'bindkey -v'}\n"
            f"export PATH={self.bin}:$PATH\nWI_BIN={self.bin / 'wi'}\n" + (f"WI_LEADER='{leader}'\n" if leader else "")
            + ("WI_MISSING_COMMAND=1\n" if missing else "") + extra
            + f"source {SCRIPT}\n_wi_ready() {{ :; }}\n")
        env = {"HOME": str(self.home), "ZDOTDIR": str(self.home), "TERM": "xterm", "LANG": "C.UTF-8",
               "PATH": f"{self.bin}:/usr/bin:/bin:" + os.environ.get("PATH", ""), "COLUMNS": "100", "LINES": "30"}
        if prefill is not None:
            env["WI_PREFILL"] = prefill
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(self.work)
            os.execve(ZSH, [ZSH, "-d", "-i"], env)
        self.out = b""
        if prefill is None:
            self.sync()

    def read(self, timeout=0.2):
        end = time.time() + timeout
        while time.time() < end:
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    return
                if not data:
                    return
                self.out += data

    def expect(self, text, timeout=8):
        mark = len(self.out)
        end = time.time() + timeout
        while text.encode() not in self.out[mark:]:
            if time.time() > end:
                raise AssertionError(f"timed out waiting for {text!r}; got {self.out[mark:]!r}")
            self.read(0.1)
        return self.out[mark:].decode("utf-8", "replace")

    def send(self, data):
        os.write(self.fd, data.encode() if isinstance(data, str) else data)

    def line(self, text):
        self.send(text + "\r")

    def sync(self, timeout=8):
        """Wait until the shell is back at a prompt: a computed marker only the executed command can print."""
        n = getattr(self, "_n", 0) + 1
        self._n = n
        self.send(f"\x15echo SYNC$((1000+{n}))\r")
        self.expect(f"SYNC{1000 + n}", timeout)
        self.read(0.15)

    def run(self, text):
        self.line(text)
        self.sync()

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except OSError:
            pass
        os.close(self.fd)

    def argv(self):
        path = self.bin / "argv.log"
        return path.read_text().splitlines() if path.exists() else []

    def history_text(self):
        return self.history.read_text(errors="replace") if self.history.exists() else ""


@unittest.skipUnless(ZSH, "zsh is not installed")
class Base(unittest.TestCase):
    def shell(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sh = Shell(tmp.name, **kw)
        self.addCleanup(sh.close)
        return sh


QUESTION = 'show me *.py "quoted" $(touch SENTINEL) `touch SENTINEL2` $HOME ; rm -rf x | cat > out'


class Leader(Base):
    def check_question(self, keymap):
        sh = self.shell(keymap=keymap)
        sh.line("?? " + QUESTION)
        sh.expect("WI-ANSWER")
        sh.sync()
        self.assertEqual((sh.bin / "stdin.last").read_text(), QUESTION)
        self.assertEqual(sh.argv(), ["query --draft-fd 3 -"])
        self.assertEqual(sorted(p.name for p in sh.work.iterdir()), [])
        sh.run("echo after-$((1+1))")
        text = sh.history_text()
        self.assertIn("echo after-$((1+1))", text)
        self.assertNotIn("SENTINEL", text)
        self.assertNotIn("show me", text)

    def test_question_is_literal_vi(self):
        self.check_question("viins")

    def test_question_is_literal_emacs(self):
        self.check_question("emacs")

    def test_ordinary_lines_untouched(self):
        sh = self.shell()
        sh.run("setopt nonomatch")
        sh.line("echo ??")
        self.assertIn("??", sh.expect("??"))
        sh.sync()
        sh.run("echo a ?? b")
        sh.run("ls ??")
        self.assertEqual(sh.argv(), [])
        self.assertIn("echo ??", sh.history_text())

    def test_leader_is_glob_when_not_first(self):
        sh = self.shell()
        (sh.work / "ab").write_text("")
        sh.run("echo ??")
        self.assertEqual(sh.argv(), [])

    def test_leader_must_be_a_word(self):
        sh = self.shell()
        sh.run("setopt nonomatch")
        sh.run("??x")
        self.assertEqual(sh.argv(), [])

    def test_bare_leader_lists_queries(self):
        sh = self.shell()
        sh.line("??")
        sh.expect("WI-QUERIES")
        sh.sync()
        self.assertEqual(sh.argv(), ["queries"])
        self.assertNotIn("??", sh.history_text())

    def test_custom_leader(self):
        sh = self.shell(leader=",,")
        sh.line(",, hello")
        sh.expect("WI-ANSWER")
        self.assertEqual((sh.bin / "stdin.last").read_text(), "hello")

    def test_ctrl_c_returns_to_prompt(self):
        sh = self.shell()
        (sh.bin / "slow").write_text("")
        sh.line("?? slow one")
        for _ in range(50):
            if (sh.bin / "started").exists():
                break
            time.sleep(0.1)
        self.assertTrue((sh.bin / "started").exists())
        sh.send("\x03")
        sh.read(0.5)
        (sh.bin / "slow").unlink()
        sh.run("echo still-works-$((2+3))")
        self.assertIn("still-works-5", sh.out.decode("utf-8", "replace"))
        sh.run("stty -a | grep -c icanon")

    def test_hooks_never_see_the_question(self):
        sh = self.shell(extra="autoload -Uz add-zsh-hook\n_pre() { print -r -- \"PRE:$1\" >> hooks.log }\n"
                              "add-zsh-hook preexec _pre\n")
        sh.line("?? secret question")
        sh.expect("WI-ANSWER")
        sh.run("echo visible")
        log = (sh.work / "hooks.log").read_text()
        self.assertIn("echo visible", log)
        self.assertNotIn("secret", log)

    def test_source_twice_is_harmless(self):
        sh = self.shell(extra=f"source {SCRIPT}\n")
        sh.line("?? once")
        sh.expect("WI-ANSWER")
        sh.sync()
        self.assertEqual(sh.argv(), ["query --draft-fd 3 -"])

    def test_session_id_and_exports(self):
        sh = self.shell()
        sh.run("print -r -- \"[$WI_SESSION]\" > sess; print -r -- \"[${(t)WI_SESSION}]\" > sesst")
        import re
        self.assertRegex((sh.work / "sess").read_text().strip()[1:-1], r"^[A-Za-z0-9_.-]{1,64}$")
        self.assertIn("export", (sh.work / "sesst").read_text())

    def test_missing_wi_binary_prints_hint(self):
        sh = self.shell(extra="WI_BIN=/nonexistent/wi\n")
        sh.run("setopt nonomatch")
        sh.line("?? hi")
        sh.expect("was not found")
        sh.sync()
        sh.run("echo normal-$((1+1))")

    def test_plain_zsh_without_wi_loaded_in_non_interactive(self):
        done = subprocess.run([ZSH, "-fc", f"source {SCRIPT}; print ${{+functions[_wi_leader]}}"],
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(done.stdout.strip(), "0")


PROTOCOL = ("run\tzzcheck | nixpkgs#zzcheck | already in store\tnix shell nixpkgs#zzcheck --command\n"
            "run\tzzcheck | nixpkgs#haskellPackages.ZzCheck | will download first\t"
            "nix shell nixpkgs#haskellPackages.ZzCheck --command\n"
            "shell\ttemporary shell\tnix shell nixpkgs#zzcheck\n")


DRAFT_WI = """#!/bin/sh
d=$(dirname "$0")
printf '%s\\n' "$*" >> "$d/argv.log"
case $1 in
query)
  [ "$2" = "--draft-fd" ] || { echo "usage: wi query: unrecognised arguments" >&2; exit 2; }
  cat > "$d/stdin.last"
  if [ -t 1 ]; then echo TTY-YES; else echo TTY-NO; fi
  echo ANSWER-MARKER
  [ -e "$d/draft.sh" ] && . "$d/draft.sh" ;;
esac
exit 0
"""


class Draft(Base):
    def shell(self, draft=None, **kw):
        sh = super().shell(**kw)
        (sh.bin / "wi").write_text(DRAFT_WI)
        if draft is not None:
            (sh.bin / "draft.sh").write_text(draft)
        return sh

    def ask(self, sh, hint=True):
        sh.line("?? make something")
        sh.expect("Enter runs" if hint else "ANSWER-MARKER")
        self.assertIn(b"ANSWER-MARKER", sh.out)
        sh.read(0.3)

    def check_run(self, keymap):
        sh = self.shell(draft="printf 'echo drafted \"a b\" $((1+2))' >&3\n", keymap=keymap)
        self.ask(sh)
        sh.send("\r")
        text = sh.expect("drafted a b 3")
        sh.sync()
        self.assertEqual(sh.argv()[0], "query --draft-fd 3 -")
        self.assertEqual((sh.bin / "stdin.last").read_text(), "make something")
        hist = sh.history_text()
        self.assertIn("echo drafted", hist)
        self.assertNotIn("make something", hist)

    def test_draft_runs_only_on_enter_vi(self):
        self.check_run("viins")

    def test_draft_runs_only_on_enter_emacs(self):
        self.check_run("emacs")

    def check_escape(self, keymap):
        sh = self.shell(draft="printf 'touch SENTINEL_FILE' >&3\n", keymap=keymap)
        self.ask(sh)
        sh.read(0.5)
        self.assertFalse((sh.work / "SENTINEL_FILE").exists())
        sh.send("\x1b")
        sh.read(1.0)
        sh.line("echo empty-ok")
        sh.expect("empty-ok")
        sh.sync()
        self.assertFalse((sh.work / "SENTINEL_FILE").exists())
        self.assertNotIn("SENTINEL_FILE", sh.history_text())
        self.assertIn("echo empty-ok", sh.history_text())
        self.assertNotIn("emptyok", sh.history_text())

    def test_escape_clears_vi(self):
        self.check_escape("viins")

    def test_escape_clears_emacs(self):
        self.check_escape("emacs")

    def test_enter_creates_file_only_then(self):
        sh = self.shell(draft="printf 'touch SENTINEL_FILE' >&3\n")
        self.ask(sh)
        self.assertFalse((sh.work / "SENTINEL_FILE").exists())
        sh.send("\r")
        sh.sync()
        self.assertTrue((sh.work / "SENTINEL_FILE").exists())

    def test_edit_before_enter(self):
        sh = self.shell(draft="printf 'echo one' >&3\n")
        self.ask(sh)
        sh.send(" two\r")
        sh.expect("one two")

    def test_ctrl_c_clears_pending(self):
        sh = self.shell(draft="printf 'touch SENTINEL_FILE' >&3\n")
        self.ask(sh)
        sh.send("\x03")
        sh.read(0.5)
        sh.run("echo clean-$((3+4))")
        self.assertFalse((sh.work / "SENTINEL_FILE").exists())

    def test_ctrl_n_does_nothing_special(self):
        sh = self.shell(draft="printf 'echo kept' >&3\n")
        self.ask(sh)
        sh.send("\x0e")
        sh.read(0.4)
        sh.send("\r")
        sh.expect("kept")

    def test_hostile_drafts_are_ignored(self):
        for body in ("printf 'echo a\\nrm -rf x' >&3", "printf 'echo \\033[31m' >&3",
                     "printf 'echo \\001x' >&3", "python3 -c \"print('echo ' + 'a' * 400, end='', file=open(3, 'w'))\""):
            with self.subTest(body=body):
                sh = self.shell(draft=body + "\n")
                self.ask(sh, hint=False)
                sh.read(0.4)
                self.assertNotIn("Enter runs", sh.out.decode("utf-8", "replace"))
                sh.line("echo empty-ok")
                sh.expect("empty-ok")
                sh.sync()
                self.assertNotIn("rm -rf", sh.history_text())

    def test_no_draft_is_as_before(self):
        sh = self.shell()
        self.ask(sh, hint=False)
        sh.run("echo next-ok")
        out = sh.out.decode("utf-8", "replace")
        self.assertNotIn("Enter runs", out)
        self.assertNotIn("make something", sh.history_text())

    def test_stdout_stays_a_terminal(self):
        sh = self.shell()
        self.ask(sh, hint=False)
        self.assertIn("TTY-YES", sh.out.decode("utf-8", "replace"))
        self.assertNotIn("TTY-NO", sh.out.decode("utf-8", "replace"))

    def test_old_wi_rejecting_flag_breaks_nothing(self):
        sh = self.shell()
        (sh.bin / "wi").write_text("#!/bin/sh\ncat >/dev/null\necho 'usage: unrecognised' >&2\nexit 2\n")
        sh.line("?? hello")
        sh.expect("unrecognised")
        sh.read(0.3)
        sh.run("echo prompt-ok")
        self.assertNotIn("Enter runs", sh.out.decode("utf-8", "replace"))


class Missing(Base):
    def shell(self, **kw):
        sh = super().shell(missing=True, **kw)
        (sh.bin / "missing.out").write_text(PROTOCOL)
        return sh

    def test_suggestion_runs_with_arguments_intact(self):
        sh = self.shell()
        sh.line("""zzcheck "my file.sh" 'a b' --flag=x""")
        sh.expect("Esc restore")
        self.assertEqual(sh.argv(), ["missing --zsh -- zzcheck"])
        sh.send("\r")
        sh.expect("NIX-RAN")
        sh.sync()
        args = (sh.bin / "nix.argv").read_text().splitlines()
        self.assertEqual(args, ["shell", "nixpkgs#zzcheck", "--command", "zzcheck", "my file.sh", "a b", "--flag=x"])

    def test_next_cycles_with_wraparound(self):
        sh = self.shell()
        sh.line("zzcheck x")
        sh.expect("Esc restore")
        for _ in range(3):   # second candidate, the temporary shell, then back to the first
            sh.send("\x0e")
            sh.read(0.4)
        sh.send("\r")
        sh.expect("NIX-RAN")
        sh.sync()
        args = (sh.bin / "nix.argv").read_text().splitlines()
        self.assertEqual(args[:3], ["shell", "nixpkgs#zzcheck", "--command"])

    def test_escape_restores_and_next_enter_passes_through(self):
        sh = self.shell()
        sh.line("zzcheck 'a b'")
        sh.expect("Esc restore")
        sh.send("\x1b")
        sh.read(1.0)
        sh.send("\r")
        text = sh.expect("not found")
        sh.sync()
        self.assertEqual(sh.argv(), ["missing --zsh -- zzcheck"])
        self.assertFalse((sh.bin / "nix.argv").exists())
        self.assertIn("zzcheck", text)
        sh.send("\x1b")
        sh.read(0.6)
        sh.run("echo vi-still-fine")

    def test_edit_then_enter_runs_edited_line(self):
        sh = self.shell()
        sh.line("zzcheck a")
        sh.expect("Esc restore")
        sh.send(" b\r")
        sh.expect("NIX-RAN")
        sh.sync()
        self.assertEqual((sh.bin / "nix.argv").read_text().splitlines()[-2:], ["a", "b"])

    def test_ctrl_c_clears_pending(self):
        sh = self.shell()
        sh.line("zzcheck a")
        sh.expect("Esc restore")
        sh.send("\x03")
        sh.read(0.5)
        sh.run("echo clean-$((3+4))")
        sh.line("zzcheck again")
        sh.expect("Esc restore")
        self.assertEqual(sh.argv(), ["missing --zsh -- zzcheck"] * 2)

    def test_typo_replaces_only_first_word(self):
        sh = self.shell()
        (sh.bin / "missing.out").write_text("typo\tgit | did you mean this?\tgit\n")
        sh.line("gti  commit -m 'a  b'")
        sh.expect("Esc restore")
        sh.send("\r")
        sh.expect("G[a  b]")

    def test_never_intercepted(self):
        sh = self.shell()
        for line in ("zzcheck | cat", "zzcheck > out", "zzcheck x; true", "zzcheck x && true",
                     "sudo zzcheck", "FOO=1 zzcheck", "./zzcheck", "x/zzcheck", "zzcheck $(true)",
                     "zzcheck `true`", "(zzcheck)", "{ zzcheck; }", "zzcheck &", "time zzcheck",
                     "zzcheck 2>/dev/null", "zzcheck <(true)", "command zzcheck"):
            sh.line(line)
            sh.sync()
        self.assertEqual(sh.argv(), [])

    def test_alias_function_builtin_are_not_intercepted(self):
        sh = self.shell(extra="alias zzcheck='echo ALIASED'\nsc2() { echo FUNC }\n")
        sh.run("zzcheck")
        sh.run("sc2")
        sh.run("cd /")
        sh.run("echo hi")
        self.assertEqual(sh.argv(), [])

    def test_directory_names_with_autocd_pass_through(self):
        sh = self.shell(extra="setopt AUTO_CD\n")
        (sh.work / "zzcheck").mkdir()
        sh.run("zzcheck")
        self.assertEqual(sh.argv(), [])

    def test_no_candidates_keeps_zsh_behaviour(self):
        sh = self.shell(extra="command_not_found_handler() { print CNF-HANDLER $1; return 127 }\n")
        (sh.bin / "missing.out").write_text("")
        sh.line("nothing-here a b")
        sh.expect("CNF-HANDLER nothing-here")
        sh.sync()
        self.assertEqual(sh.argv(), ["missing --zsh -- nothing-here"])

    def test_hostile_protocol_is_ignored(self):
        sh = self.shell()
        (sh.bin / "missing.out").write_text("run\tx\tnix shell nixpkgs#a;touch PWNED --command\n"
                                            "run\tx\t$(touch PWNED)\nweird\tx\ty\n")
        sh.line("zzcheck a")
        sh.expect("not found")
        sh.sync()
        self.assertFalse((sh.work / "PWNED").exists())

    def test_disabled_by_default(self):
        sh = super(Missing, self).shell()
        (sh.bin / "missing.out").write_text(PROTOCOL)
        sh.line("zzcheck a")
        sh.expect("not found")
        sh.sync()
        self.assertEqual(sh.argv(), [])


class Prefill(Base):
    """WI_PREFILL puts a command from another program on the first prompt for review. Nothing runs it but Enter."""

    def test_shown_not_run_until_enter(self):
        sh = self.shell(prefill="touch PREFILLED && echo ran-$((1+2))")
        sh.expect("Suggested command · Enter runs · Esc clears")
        sh.read(0.5)
        self.assertIn("touch PREFILLED", sh.out.decode("utf-8", "replace"))
        self.assertFalse((sh.work / "PREFILLED").exists())
        sh.send("\r")
        sh.expect("ran-3")
        self.assertTrue((sh.work / "PREFILLED").exists())
        self.assertIn("touch PREFILLED", sh.history_text())

    def test_escape_clears(self):
        sh = self.shell(prefill="touch PREFILLED")
        sh.expect("Esc clears")
        sh.read(0.3)
        sh.send("\x1b")
        sh.read(1.0)
        sh.line("echo empty-ok")
        sh.expect("empty-ok")
        sh.sync()
        self.assertFalse((sh.work / "PREFILLED").exists())
        self.assertNotIn("PREFILLED", sh.history_text())

    def test_hostile_values_are_ignored(self):
        for value in ("touch PREFILLED\ntouch PREFILLED2", "echo \x1b[31mred", "x" * 401):
            sh = self.shell(prefill=value)
            sh.sync()
            sh.line("echo ${#BUFFER}-ok")
            sh.expect("0-ok")
            self.assertNotIn(b"Enter runs", sh.out)
            self.assertFalse((sh.work / "PREFILLED").exists())
            self.assertFalse((sh.work / "PREFILLED2").exists())

    def test_variable_is_gone_afterwards(self):
        sh = self.shell(prefill="echo hello")
        sh.expect("Esc clears")
        sh.send("\x1b")
        sh.read(0.5)
        sh.line("echo ${WI_PREFILL-unset}; sh -c 'echo child-${WI_PREFILL-unset}'")
        sh.expect("child-unset")
        self.assertIn("unset\r\nchild-unset", sh.out.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
