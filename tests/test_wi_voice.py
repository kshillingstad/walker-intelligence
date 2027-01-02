import fcntl
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from wi import asks, cli, config, launcher, voice
from wi.result import FAILURE, NO_ANSWER, OK, UNAVAILABLE, WiError

HOSTILE = "$(touch pwned) `touch pwned`; touch pwned | \"q\" 'q'\nsecond\x1b]0;title\x07\x1b[31mred\r\n" + "word " * 1000
HEAD = "RIFF" + "h" * 40                                              # a WAV header's 44 bytes: no sound yet
ASK = launcher.ask              # Base replaces it; one test lets the real one run as far as the front door
RECORDER = """#!{python}
import signal, sys, time
out, d = sys.argv[-1], {dir!r}
def done(*_):
    open(out, "ab").write(b"END")
    sys.exit(0)
signal.signal(signal.SIGINT, done)
open(out, "wb").write(b"RIFF" + b"h" * 40)
open(d + "/recorder.argv", "w").write("\\n".join(sys.argv[1:]))
open(d + "/recorders", "a").write("x")
mic = float(open(d + "/mic").read())                                 # seconds until sound arrives; negative: never
if mic >= 0:
    time.sleep(mic)
    open(out, "ab").write(b"DATA")
time.sleep(60)
"""
TRANSCRIBER = """#!{python}
import json, os, sys, time
d = {dir!r}
wav = [a for a in sys.argv if a.endswith(".wav")]
json.dump({{"argv": sys.argv[1:], "driver": os.environ.get("VK_DRIVER_FILES"),
           "audio": open(wav[0], "rb").read().decode() if wav else None}}, open(d + "/transcriber.json", "w"))
time.sleep(float(open(d + "/delay").read()))
sys.stdout.buffer.write(open(d + "/transcript", "rb").read())
sys.exit(int(open(d + "/rc").read()))
"""
COPY = "#!{python}\nimport sys\nopen({dir!r} + '/copied', 'wb').write(sys.stdin.buffer.read())\n"
IDLE = "#!{python}\nimport time\ntime.sleep(60)\n"
TYPE = "#!{python}\nimport json, sys\njson.dump(sys.argv[1:], open({dir!r} + '/typed.json', 'w'))\nsys.exit(int(open({dir!r} + '/type-rc').read()))\n"
SPOKEN = "open the garden notes"


def wait(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        os.mkdir(self.dir + "/bin")
        for name, body in (("fake-record", RECORDER), ("fake-whisper", TRANSCRIBER), ("wl-copy", COPY), ("bystander", IDLE),
                           ("fake-type", TYPE)):
            path = f"{self.dir}/bin/{name}"
            Path(path).write_text(body.format(python=sys.executable, dir=self.dir))
            os.chmod(path, 0o700)
        self.env = {"XDG_RUNTIME_DIR": self.dir, "WI_CONFIG": self.dir + "/config.json", "HOME": self.dir, "PATH": self.dir + "/bin"}
        self.base = Path(self.dir) / "wi"
        self.configure()
        self.say(SPOKEN)
        self.mic(0)
        Path(self.dir, "type-rc").write_text("0")
        self.asked, self.menus = [], []
        # NOTE is short so the tests are; the hook writes a file because the detached children run it too.
        for p in (mock.patch.object(asks, "changed", self.hook), mock.patch.object(voice, "NOTE", 0.6),
                  mock.patch.object(launcher, "ask", lambda words, env=None, **k: self.asked.append(words) or {"kind": "result"}),
                  mock.patch.object(launcher, "open_menu", lambda env=None: self.menus.append(1))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.reap)

    def hook(self, env=None):
        """What the bar would see at each hook run, and the state file as it was then."""
        now = voice.status(self.env)
        try:
            raw = (self.base / "voice.json").read_text()
        except OSError:
            raw = ""
        with open(self.dir + "/hooks", "a") as handle:
            handle.write(f"{now['state']}:{now['note']}\n")
        with open(self.dir + "/files", "a") as handle:
            handle.write(raw + "\n")

    def hooks(self):
        return Path(self.dir, "hooks").read_text().splitlines() if Path(self.dir, "hooks").exists() else []

    def mic(self, seconds):
        Path(self.dir, "mic").write_text(str(seconds))

    def note(self):
        return voice.status(self.env)["note"]

    def reap(self):
        """End whatever a test left running (a recorder, a bystander)."""
        try:
            voice.cancel(self.env)
        except Exception:
            pass

    def configure(self, **extra):
        data = {"voice_enabled": True, "voice_record": ["fake-record", "--rate", "16000"], "voice_model": self.dir + "/model.bin",
                "voice_transcribe": ["fake-whisper", "-m", "{model}", "-f", "{file}", "-nt", "{device}"],
                "voice_type": ["fake-type", "--"],
                "pause_file": self.dir + "/paused", **extra}
        Path(self.env["WI_CONFIG"]).write_text(json.dumps(data))

    def say(self, text, rc=0, delay=0):
        for name, value in (("transcript", text), ("rc", str(rc)), ("delay", str(delay))):
            Path(self.dir, name).write_bytes(value.encode())

    def wavs(self):
        return sorted(self.base.glob("voice-*.wav"))

    def listen(self, then=None):
        """Start and wait until the fake recorder has written sound and the state says so."""
        result = voice.start(self.env, then)
        self.assertTrue(wait(lambda: voice.status(self.env)["state"] == "listening"), self.hooks())
        return result

    def recorder(self):
        return json.loads((self.base / "voice.json").read_text())["pid"]

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.dict(os.environ, self.env, clear=True):
            code = cli.main(["voice", *argv])
        return code, out.getvalue(), err.getvalue()

    def fails(self, call, code, exit):
        with self.assertRaises(WiError) as caught:
            call(self.env)
        self.assertEqual((caught.exception.code, caught.exception.exit), (code, exit))


class Flow(Base):
    def test_start_stop_hands_the_words_to_the_front_door(self):
        self.configure(voice_device=1, voice_driver="/drivers/only-this.json")
        started = self.listen()
        wav, pid = self.wavs()[0], self.recorder()
        self.assertEqual(started, {"state": "starting", "mode": "ask", "max_seconds": 30, "id": wav.name[6:-4]})
        self.assertRegex(wav.name, r"^voice-[0-9a-f]{8}\.wav$")
        self.assertEqual(Path(self.dir, "recorder.argv").read_text().splitlines(), ["--rate", "16000", str(wav)])
        for path, mode in ((wav, 0o600), (self.base / "voice.json", 0o600), (self.base, 0o700)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode, path)
        self.assertEqual(os.getpgid(pid), pid)                       # its own process group
        self.assertEqual(voice.status(self.env), {"state": "listening", "mode": "ask", "seconds": 0, "note": "", "id": started["id"]})

        result = voice.finish(self.env)
        self.assertEqual(result, {"text": SPOKEN, "cancelled": False, "then": "ask", "note": "Sent"})
        self.assertEqual((self.asked, self.menus), ([[SPOKEN]], [1]))
        ran = json.loads(Path(self.dir, "transcriber.json").read_text())
        self.assertEqual(ran["argv"], ["-m", self.dir + "/model.bin", "-f", str(wav), "-nt", "-dev", "1"])
        self.assertEqual((ran["driver"], ran["audio"]), ("/drivers/only-this.json", HEAD + "DATAEND"))   # stopped with SIGINT: finalised
        self.assertEqual(self.wavs(), [])
        self.assertIsNone(voice.started_at(pid))
        self.assertEqual(voice.status(self.env), {"state": "idle", "mode": "", "seconds": 0, "note": "Sent"})
        # The hook ran on each transition and once more when the note expired; the words were never in the state file.
        self.assertTrue(wait(lambda: not (self.base / "voice.json").exists()))
        time.sleep(0.3)
        self.assertEqual(self.hooks(), ["starting:", "listening:", "transcribing:", "idle:Sent", "idle:"])
        files = Path(self.dir, "files").read_text()
        self.assertEqual((files.count('"state"'), SPOKEN in files, "garden" in files), (4, False, False))
        self.assertEqual(voice.status(self.env), {"state": "idle", "mode": "", "seconds": 0, "note": ""})

    def test_routed_ask_opens_no_menu_and_cpu_is_the_default_device(self):
        with mock.patch.object(launcher, "ask", lambda words, env=None: {"kind": "routed", "route": "act"}):
            self.listen()
            voice.finish(self.env)
        self.assertEqual(self.menus, [])
        self.assertEqual(json.loads(Path(self.dir, "transcriber.json").read_text())["argv"][-1], "-ng")
        self.assertIsNone(json.loads(Path(self.dir, "transcriber.json").read_text())["driver"])

    def test_ask_is_the_launchers_front_door_so_talk_becomes_a_conversation_or_an_errand(self):
        seen = []

        def front(text, env, cfg, dry=False, router=None):
            seen.append((text, cfg["launcher_route"], dry))
            return {"kind": "routed", "route": "chat", "session": "ses_1", "opened": True}
        with mock.patch.object(launcher, "ask", ASK), mock.patch.object(launcher, "front", front), \
                mock.patch.object(launcher.asking, "answer", side_effect=AssertionError("no quick path")):
            self.listen()
            result = voice.finish(self.env)
        self.assertEqual((result["text"], result["note"], self.note()), (SPOKEN, "Sent", "Sent"))
        self.assertEqual((seen, self.menus), ([(SPOKEN, "chat", False)], []))

    def test_toggle(self):
        code, out, _ = self.cli("toggle", "--then", "copy")
        self.assertEqual((code, out), (OK, "Listening\n"))
        self.assertTrue(wait(lambda: voice.status(self.env)["state"] == "listening"))
        code, out, _ = self.cli("toggle", "--json")
        self.assertEqual((code, json.loads(out)["result"]), (OK, {"text": SPOKEN, "cancelled": False, "then": "copy", "note": "Copied"}))
        self.assertEqual((self.asked, self.wavs(), Path(self.dir, "copied").read_bytes()), ([], [], SPOKEN.encode()))

    def test_stop_when_idle(self):
        with mock.patch.object(voice, "TAP", 0.2):
            self.fails(voice.finish, "not_listening", NO_ANSWER)
        self.assertEqual(self.cli("cancel")[:2], (OK, "Nothing to cancel\n"))
        self.assertEqual((self.hooks(), self.note()), ([], ""))

    def test_a_repeated_start_changes_nothing(self):
        self.mic(0.5)
        first = voice.start(self.env, "type")
        for state in ("starting", "listening"):
            self.assertTrue(wait(lambda: voice.status(self.env)["state"] == state))
            # The recorder writes the state before its separate change hook finishes.
            self.assertTrue(wait(lambda: self.hooks()[-1:] == [state + ":"]))
            before, hooks = (self.base / "voice.json").read_bytes(), self.hooks()
            again = voice.start(self.env, "ask")                     # key repeat, whatever it asks for
            self.assertEqual(again, {**first, "state": state, "already": True})
            self.assertEqual(self.cli("start")[:2], (OK, ""))
            self.assertEqual(((self.base / "voice.json").read_bytes(), self.hooks(), len(self.wavs())), (before, hooks, 1))
        self.assertEqual(Path(self.dir, "recorders").read_text(), "x")
        self.assertEqual(voice.finish(self.env)["then"], "type")


class Modes(Base):
    def test_the_mode_is_per_recording_and_defaults_to_the_setting(self):
        self.configure(voice_then="copy")
        self.listen()
        self.assertEqual(self.cli("stop")[:2], (OK, f"Heard: {SPOKEN}\n"))
        self.assertEqual((Path(self.dir, "copied").read_bytes(), self.note()), (SPOKEN.encode(), "Copied"))
        self.listen("print")
        self.assertEqual(voice.status(self.env)["mode"], "print")
        self.configure(voice_then="ask")                             # the stored mode decides, not the setting at release
        self.assertEqual(self.cli("stop")[:2], (OK, SPOKEN + "\n"))
        self.assertEqual((self.asked, self.note()), ([], ""))
        with self.assertRaises(SystemExit):
            self.cli("start", "--then", "run")
        self.assertEqual(self.wavs(), [])

    def test_type_runs_the_typing_program_with_the_words_as_one_argument(self):
        self.listen("type")
        self.assertEqual(voice.finish(self.env), {"text": SPOKEN, "cancelled": False, "then": "type", "note": "Typed"})
        self.assertEqual(json.loads(Path(self.dir, "typed.json").read_text()), ["--", SPOKEN + " "])
        self.assertEqual((self.asked, self.wavs(), self.note(), Path(self.dir, "copied").exists()), ([], [], "Typed", False))
        self.configure(voice_type_space=False, voice_then="type")
        self.listen()
        voice.finish(self.env)
        self.assertEqual(json.loads(Path(self.dir, "typed.json").read_text()), ["--", SPOKEN])

    def test_typed_text_is_one_line_without_control_characters(self):
        self.say("-rf --help\n\tnext\r\nline \x1b[2J\x1b]0;t\x07 \x03\x04\x08\x7f\x85\x9b1m   ​‮ " + "word " * 1000)
        self.listen("type")
        voice.finish(self.env)
        argv = json.loads(Path(self.dir, "typed.json").read_text())
        self.assertEqual((len(argv), argv[0]), (2, "--"))
        text = argv[1]
        self.assertTrue(text.startswith("-rf --help next line 1m word word"), text[:60])
        self.assertEqual((len(text), text[-1]), (501, " "))          # 500 characters and the space between dictations
        self.assertEqual([c for c in text if ord(c) < 32 or 127 <= ord(c) < 160 or c in "  ​‮"], [])
        self.assertEqual(voice.keys("a\nb\tc\x1bd\x00 \x9d"), "a b cd")
        self.assertEqual(voice.keys("  ", True), "")

    def test_words_that_cannot_be_typed_are_nothing(self):
        Path(self.dir, "copied").write_text("OLD CLIPBOARD")
        for rc, mode in (("0", "type"), ("1", "type"), ("0", "copy"), ("0", "ask")):
            Path(self.dir, "type-rc").write_text(rc)
            self.say("\ue000 \U000f0000\u2028\u200b [BLANK_AUDIO]")     # private use, separators, zero width: no key for any
            self.listen(mode)
            self.assertEqual(voice.finish(self.env), {"text": "", "cancelled": False, "then": mode, "note": "Heard nothing"})
            self.assertEqual((Path(self.dir, "typed.json").exists(), Path(self.dir, "copied").read_text(), self.asked, self.wavs()),
                             (False, "OLD CLIPBOARD", [], []))
        self.assertEqual((voice.tidy("a\ue000b\u2029c"), voice.tidy(voice.tidy(" \ue000 x "))), ("ab c", "x"))

    def test_type_falls_back_to_the_clipboard(self):
        for broken in (lambda: Path(self.dir, "type-rc").write_text("1"), lambda: os.unlink(self.dir + "/bin/fake-type")):
            broken()
            self.listen("type")
            self.assertEqual(self.cli("stop")[:2], (OK, f"Heard: {SPOKEN}\n"))
            self.assertEqual((Path(self.dir, "copied").read_bytes(), self.note(), self.wavs()), (SPOKEN.encode(), "Copied", []))
            os.unlink(self.dir + "/copied")
        os.unlink(self.dir + "/bin/wl-copy")                         # neither works: an error, no note that claims otherwise
        self.listen("type")
        self.fails(voice.finish, "unavailable", UNAVAILABLE)
        self.assertEqual((self.wavs(), voice.status(self.env)), ([], {"state": "idle", "mode": "", "seconds": 0, "note": ""}))


class Honest(Base):
    def test_listening_only_once_the_file_grows(self):
        self.mic(0.7)
        began = time.monotonic()
        voice.start(self.env)
        self.assertTrue(wait(lambda: self.wavs() and self.wavs()[0].stat().st_size == 44))
        while time.monotonic() - began < 0.5:                        # a header and nothing more is not listening
            self.assertEqual((voice.status(self.env)["state"], self.hooks()), ("starting", ["starting:"]))
            time.sleep(0.05)
        self.assertTrue(wait(lambda: voice.status(self.env)["state"] == "listening"))
        self.assertGreater(self.wavs()[0].stat().st_size, 44)
        self.assertTrue(wait(lambda: self.hooks() == ["starting:", "listening:"]))

    def test_a_microphone_that_never_starts(self):
        self.mic(-1)
        with mock.patch.object(voice, "SETTLE", 0.4):
            voice.start(self.env)
            pid = self.recorder()
            self.assertTrue(wait(lambda: self.note() == "The microphone did not start"))
        self.assertEqual((self.wavs(), voice.started_at(pid), voice.status(self.env)["state"]), ([], None, "idle"))
        self.assertTrue(wait(lambda: self.hooks() == ["starting:", "idle:The microphone did not start"]), self.hooks())
        self.assertFalse(Path(self.dir, "transcriber.json").exists())

    def test_recorder_that_exits_at_once_or_is_missing(self):
        Path(self.dir, "bin", "fake-record").write_text(f"#!{sys.executable}\n")
        voice.start(self.env)
        self.assertTrue(wait(lambda: self.note() == "The microphone did not start"))
        self.assertEqual(self.wavs(), [])
        self.assertTrue(wait(lambda: not (self.base / "voice.json").exists()))
        self.configure(voice_record=["no-such-recorder"])
        self.fails(voice.start, "record_failed", UNAVAILABLE)
        self.assertEqual((self.wavs(), voice.status(self.env)["state"], self.note()), ([], "idle", "The microphone did not start"))

    def test_notes_expire(self):
        self.say("[BLANK_AUDIO]")
        self.listen()
        self.assertEqual(voice.finish(self.env)["note"], "Heard nothing")
        raw = json.loads((self.base / "voice.json").read_text())
        self.assertEqual((sorted(raw), raw["note"]), (["note", "state", "until"], "Heard nothing"))
        now = time.time()
        for ahead, note in ((0, "Heard nothing"), (0.5, "Heard nothing"), (0.7, ""), (99, ""), (-99, "")):
            with mock.patch.object(voice, "clock", lambda: now + ahead):
                self.assertEqual(voice.status(self.env), {"state": "idle", "mode": "", "seconds": 0, "note": note}, ahead)
                self.assertEqual(self.cli("status")[:2], (OK, (note or "idle") + "\n"))
        (self.base / "voice.json").write_text(json.dumps({"state": "idle", "note": "the words that were said", "until": now + 0.3}))
        self.assertEqual(self.note(), "")                            # only the fixed phrases are ever shown

    def test_a_note_is_cleared_by_one_sleeper_that_exits(self):
        self.listen()
        voice.cancel(self.env)
        self.assertEqual(self.note(), "Cancelled")
        self.assertTrue(wait(lambda: not (self.base / "voice.json").exists(), 3))
        time.sleep(0.3)
        self.assertEqual(self.hooks(), ["starting:", "listening:", "idle:Cancelled", "idle:"])
        self.listen()                                                # a sleeper whose note is gone changes nothing
        voice.cancel(self.env)
        self.listen()
        time.sleep(0.8)
        self.assertEqual((voice.status(self.env)["state"], self.hooks()[4:]), ("listening", ["starting:", "listening:", "idle:Cancelled", "starting:", "listening:"]))


class Tap(Base):
    def ended(self, pid, note="Heard nothing"):
        self.assertEqual((self.wavs(), voice.status(self.env)), ([], {"state": "idle", "mode": "", "seconds": 0, "note": note}))
        self.assertIsNone(voice.started_at(pid))                     # a real recorder ran, and is gone
        self.assertEqual((self.asked, Path(self.dir, "transcriber.json").exists()), ([], False))

    def test_a_release_during_start_up_stops_the_recorder(self):
        self.mic(2)
        voice.start(self.env)
        pid = self.recorder()
        self.assertTrue(wait(lambda: Path(self.dir, "recorders").exists()))
        began = time.monotonic()
        self.assertEqual(self.cli("stop")[:2], (OK, "Heard nothing\n"))
        self.assertLess(time.monotonic() - began, 1.5)
        self.ended(pid)
        self.assertEqual(self.hooks(), ["starting:", "idle:Heard nothing"])
        time.sleep(0.3)                                              # the supervisor saw it end: no late "listening"
        self.assertEqual(self.hooks()[:2], ["starting:", "idle:Heard nothing"])

    def test_a_release_that_beats_the_press_still_stops_the_recording(self):
        self.mic(2)
        result, spawned, popen = [], [], subprocess.Popen
        waiting = threading.Event()
        claim = voice.claim

        def observe_release(*args):
            data = claim(*args)
            if data is None:
                waiting.set()
            return data

        worker = threading.Thread(target=lambda: result.append(voice.finish(self.env)))
        with mock.patch.object(voice, "claim", observe_release):
            worker.start()
            self.assertTrue(waiting.wait(3))                         # stop has observed no recorder yet
            with mock.patch.object(subprocess, "Popen", lambda *a, **k: spawned.append(popen(*a, **k)) or spawned[-1]):
                voice.start(self.env)
        worker.join(10)
        self.assertEqual(result, [{"text": "", "cancelled": False, "then": "ask", "note": "Heard nothing"}])
        self.assertEqual([p.args[0] for p in spawned], ["fake-record"])
        self.ended(spawned[0].pid)
        self.assertEqual(self.hooks(), ["starting:", "idle:Heard nothing"])

    def test_release_cannot_claim_recorder_before_start_notification(self):
        self.mic(2)

        def notify(env):
            with (self.base / "voice.lock").open() as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.hook(env)

        with mock.patch.object(asks, "changed", notify):
            voice.start(self.env)
        self.assertEqual(self.hooks(), ["starting:"])

    def test_cancel_during_start_up(self):
        self.mic(2)
        voice.start(self.env)
        pid = self.recorder()
        self.assertTrue(wait(lambda: Path(self.dir, "recorders").exists()))
        self.assertEqual(self.cli("cancel")[:2], (OK, "Cancelled\n"))
        self.ended(pid, "Cancelled")


class Discard(Base):
    def test_cancel_deletes_the_audio(self):
        self.listen()
        pid = self.recorder()
        self.assertEqual(self.cli("cancel")[:2], (OK, "Cancelled\n"))
        self.assertEqual((self.wavs(), self.asked, voice.started_at(pid)), ([], [], None))
        self.assertFalse(Path(self.dir, "transcriber.json").exists())
        self.assertEqual((voice.status(self.env)["state"], self.note()), ("idle", "Cancelled"))

    def test_cancel_while_transcribing_drops_the_text(self):
        self.say("too late", delay=1.5)
        self.listen("type")
        result = []
        worker = threading.Thread(target=lambda: result.append(voice.finish(self.env)))
        worker.start()
        self.assertTrue(wait(lambda: voice.status(self.env)["state"] == "transcribing"))
        # Exercise cancellation after the transcriber has already read the audio.
        self.assertTrue(wait(lambda: Path(self.dir, "transcriber.json").exists()))
        self.assertEqual(voice.status(self.env)["mode"], "type")
        self.fails(voice.start, "busy", UNAVAILABLE)
        voice.cancel(self.env)
        self.assertEqual((self.wavs(), self.note()), ([], "Cancelled"))
        worker.join(10)
        self.assertEqual(result, [{"text": "", "cancelled": True, "then": "type", "note": "Cancelled"}])
        self.assertEqual((self.asked, Path(self.dir, "typed.json").exists()), ([], False))
        self.assertEqual(self.hooks()[2:5], ["transcribing:", "idle:Cancelled", "idle:"])

    def test_cancel_with_an_id_discards_only_that_recording(self):
        ident = self.listen("type")["id"]
        self.assertEqual(voice.cancel(self.env, "0123abcd" if ident != "0123abcd" else "4567ef01"), {"state": "idle", "cancelled": False})
        self.assertEqual((voice.status(self.env)["state"], len(self.wavs()), self.note()), ("listening", 1, ""))
        self.assertEqual(voice.start(self.env, "print")["id"], ident)              # a repeat names the running one
        self.assertEqual(voice.cancel(self.env, ident), {"state": "idle", "cancelled": True})
        self.assertEqual((self.wavs(), self.note()), ([], "Cancelled"))
        self.assertEqual(voice.cancel(self.env, ident), {"state": "idle", "cancelled": False})

    def test_cancel_before_the_transcriber_opens_the_audio(self):
        self.listen("type")
        transcribe = voice.transcribe

        def cancel_then_open(cfg, path, env):
            self.assertTrue(path.exists())
            self.assertTrue(voice.cancel(env)["cancelled"])
            self.assertFalse(path.exists())
            return transcribe(cfg, path, env)

        with mock.patch.object(voice, "transcribe", cancel_then_open):
            self.assertEqual(voice.finish(self.env), {"text": "", "cancelled": True, "then": "type", "note": "Cancelled"})
        self.assertEqual((self.wavs(), self.asked, self.note()), ([], [], "Cancelled"))
        self.assertFalse(Path(self.dir, "typed.json").exists())

    def test_audio_is_deleted_when_the_transcriber_fails(self):
        self.say("partial", rc=3)
        self.listen()
        code, out, err = self.cli("stop")
        self.assertEqual((code, out), (FAILURE, ""))
        self.assertIn("transcriber failed", err)
        self.assertEqual((self.wavs(), self.asked, voice.status(self.env)["state"], self.note()), ([], [], "idle", "Could not transcribe"))

    def test_audio_is_deleted_when_the_transcriber_times_out_or_is_missing(self):
        self.configure(voice_timeout=1)
        self.say("never", delay=30)
        self.listen()
        began = time.monotonic()
        self.fails(voice.finish, "timeout", FAILURE)
        self.assertLess(time.monotonic() - began, 8)
        self.assertEqual((self.wavs(), self.asked, voice.status(self.env)["state"]), ([], [], "idle"))
        self.configure(voice_transcribe=["no-such-program", "{file}"])
        self.listen()
        self.fails(voice.finish, "unavailable", UNAVAILABLE)
        self.assertEqual(self.wavs(), [])
        self.configure(voice_model="")
        self.listen()
        self.fails(voice.finish, "not_configured", UNAVAILABLE)
        self.assertEqual((self.wavs(), self.note()), ([], "Could not transcribe"))

    def test_watchdog_stops_and_discards_an_overlong_recording(self):
        self.configure(voice_max_seconds=1)
        self.listen()
        pid = self.recorder()
        self.assertTrue(wait(lambda: voice.started_at(pid) is None and not self.wavs(), 10))
        self.assertTrue(wait(lambda: self.hooks()[-1] == "idle:Too long, discarded"))
        self.assertEqual(voice.status(self.env)["state"], "idle")
        with mock.patch.object(voice, "TAP", 0.2):
            self.fails(voice.finish, "not_listening", NO_ANSWER)

    def test_a_recorder_that_dies_while_listening(self):
        self.listen()
        os.kill(self.recorder(), signal.SIGKILL)
        self.assertTrue(wait(lambda: self.note() == "Could not transcribe" and not self.wavs()))


class Stale(Base):
    def bystander(self):
        proc = subprocess.Popen([self.dir + "/bin/bystander"])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        return proc

    def forge(self, pid, start, state="listening"):
        self.base.mkdir(mode=0o700, exist_ok=True)
        (self.base / "voice-0badc0de.wav").write_bytes(b"old speech")
        (self.base / "voice.json").write_text(json.dumps({"state": state, "id": "0badc0de", "pid": pid, "start": start, "since": 5.0,
                                                          "mode": "ask"}))

    def test_state_of_a_dead_recorder_is_cleaned_at_the_next_start(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        for state in ("listening", "transcribing"):
            self.forge(gone.pid, 12345, state)
            self.assertEqual(voice.status(self.env), {"state": "idle", "mode": "", "seconds": 0, "note": ""})
            self.listen()
            self.assertEqual([w.name == "voice-0badc0de.wav" for w in self.wavs()], [False])
            voice.cancel(self.env)

    def test_a_stop_killed_while_transcribing_leaves_no_audio(self):
        self.listen()
        taker = self.bystander()                                     # stands in for the `wi voice stop` that took over
        with voice.Lock(self.base):
            data = voice.read(self.base)
            voice.halt(data["pid"], data["start"])
            voice.put(self.base, {**data, "state": "transcribing", "pid": taker.pid, "start": voice.started_at(taker.pid)})
        time.sleep(0.5)
        self.assertEqual((voice.status(self.env)["state"], len(self.wavs())), ("transcribing", 1))
        taker.kill()
        taker.wait()
        self.assertTrue(wait(lambda: self.hooks()[-1] == "idle:Could not transcribe"), self.hooks())
        self.assertEqual((self.wavs(), self.note()), ([], "Could not transcribe"))

    def test_a_pid_whose_start_time_differs_is_never_signalled(self):
        other, sent = self.bystander(), []
        kill, killpg = os.kill, os.killpg
        with mock.patch.object(os, "kill", lambda *a: sent.append(a) or kill(*a)), \
                mock.patch.object(os, "killpg", lambda *a: sent.append(a) or killpg(*a)):
            self.forge(other.pid, voice.started_at(other.pid) + 1)
            self.fails(voice.finish, "record_failed", FAILURE)
            self.assertEqual(self.wavs(), [])
            self.forge(other.pid, voice.started_at(other.pid) + 1)
            voice.cancel(self.env)
            self.forge(other.pid, voice.started_at(other.pid) + 1)
            self.listen()                                            # stale: swept, and a new recording starts
            voice.halt(other.pid, voice.started_at(other.pid) + 1)
        self.assertEqual([a for a in sent if a[0] == other.pid], [])
        self.assertIsNone(other.poll())
        self.assertFalse(Path(self.dir, "transcriber.json").exists())

    def test_damaged_or_foreign_state_is_idle(self):
        self.base.mkdir(mode=0o700)
        mine = {"pid": os.getpid(), "start": voice.started_at(os.getpid()), "since": 1}
        for text in ("{", "[]", json.dumps({"state": "listening", "id": "../../x", "mode": "ask", **mine}),
                     json.dumps({"state": "listening", "id": "0badc0de", "mode": "run", **mine}),
                     json.dumps({"state": "listening", "id": "0badc0de", **mine}),
                     json.dumps({"state": "idle", "note": "Sent", "until": "soon"}),
                     json.dumps({"state": "idle", "note": "Sent", "until": time.time() + 3600}),
                     json.dumps({"state": "listening", "id": "0badc0de", "mode": "ask", "pid": "1", "start": None, "since": float("nan")}),
                     json.dumps({"state": "listening", "id": "0badc0de", "mode": "ask", "pid": 1, "start": voice.started_at(1), "since": 1})):
            (self.base / "voice.json").write_text(text)
            self.assertEqual(self.cli("status", "--json")[:2], (OK, '{"state": "idle", "mode": "", "seconds": 0, "note": ""}\n'), text)
            with mock.patch.object(voice, "TAP", 0.1):
                self.fails(voice.finish, "not_listening", NO_ANSWER) if '"pid": 1,' not in text else None


class Refuse(Base):
    def test_disabled(self):
        self.configure(voice_enabled=False)
        for call in (voice.finish, voice.cancel):
            call(self.env) if call is voice.cancel else self.fails(call, "disabled", UNAVAILABLE)
        self.assertFalse(self.base.exists())
        for call in (voice.start, voice.toggle):                     # a key press always gets an answer in the bar
            self.fails(call, "disabled", UNAVAILABLE)
        self.assertEqual(self.cli("status", "--json")[:2], (OK, '{"state": "off", "mode": "", "seconds": 0, "note": "Voice is off"}\n'))
        self.assertEqual((self.wavs(), self.hooks()), ([], ["off:Voice is off"]))
        os.unlink(self.env["WI_CONFIG"])                             # nothing configured: off by default
        self.fails(voice.start, "disabled", UNAVAILABLE)

    def test_paused(self):
        Path(self.dir, "paused").touch()
        code, out, err = self.cli("start")
        self.assertEqual((code, out), (UNAVAILABLE, ""))
        self.assertIn("paused", err)
        self.assertEqual((self.wavs(), voice.status(self.env)), ([], {"state": "off", "mode": "", "seconds": 0, "note": "Intelligence is paused"}))
        before = (self.base / "voice.json").read_bytes()
        for _ in range(5):                                           # key repeat: the same note, no new sleepers
            self.fails(voice.start, "paused", UNAVAILABLE)
        self.assertEqual(((self.base / "voice.json").read_bytes(), self.hooks()), (before, ["off:Intelligence is paused"]))
        with mock.patch.object(voice, "TAP", 0.1):
            self.fails(voice.finish, "not_listening", NO_ANSWER)     # the release leaves the note alone
        self.assertEqual(self.note(), "Intelligence is paused")
        self.assertTrue(wait(lambda: self.hooks() == ["off:Intelligence is paused", "off:"], 3))
        self.assertFalse((self.base / "voice.json").exists())

    def test_a_refused_press_never_disturbs_a_recording(self):
        self.listen()
        pid = self.recorder()
        Path(self.dir, "paused").touch()
        self.fails(voice.start, "paused", UNAVAILABLE)
        self.assertEqual((voice.started_at(pid) is None, len(self.wavs()), self.recorder()), (False, 1, pid))

    def test_pausing_while_listening_discards_the_recording(self):
        self.listen()
        pid = self.recorder()
        Path(self.dir, "paused").touch()
        self.fails(voice.finish, "paused", UNAVAILABLE)
        self.assertEqual((self.wavs(), self.asked, voice.started_at(pid)), ([], [], None))
        self.assertFalse(Path(self.dir, "transcriber.json").exists())
        self.assertEqual(voice.status(self.env), {"state": "off", "mode": "", "seconds": 0, "note": "Intelligence is paused"})

    def test_disabling_voice_before_the_release_stops_the_recorder(self):
        self.listen()
        pid = self.recorder()
        self.configure(voice_enabled=False)
        self.fails(voice.finish, "disabled", UNAVAILABLE)
        self.assertEqual((self.wavs(), self.asked, voice.started_at(pid)), ([], [], None))
        self.assertFalse(Path(self.dir, "transcriber.json").exists())
        self.assertEqual(voice.status(self.env)["state"], "off")

    def test_switching_off_during_transcription_discards_all_output(self):
        marker = Path(self.dir, "paused")
        for code, note in (("paused", voice.PAUSED), ("disabled", voice.OFF)):
            for mode in voice.MODES:
                with self.subTest(code=code, mode=mode):
                    marker.unlink(missing_ok=True)
                    self.configure()
                    self.listen(mode)

                    def transcribe(*_):
                        if code == "paused":
                            marker.touch()
                        else:
                            self.configure(voice_enabled=False)
                        return SPOKEN

                    with mock.patch.object(voice, "transcribe", transcribe):
                        self.fails(voice.finish, code, UNAVAILABLE)
                    self.assertEqual((self.wavs(), self.asked, self.note()), ([], [], note))
                    for name in ("copied", "typed.json"):
                        self.assertFalse(Path(self.dir, name).exists())

    def test_pausing_after_the_recorder_stopped_still_deletes_the_audio(self):
        self.listen()
        refuse = mock.patch.object(config, "refuse_if_paused", side_effect=WiError("paused", "Intelligence is paused.", "", UNAVAILABLE))
        with refuse:                                                 # the pause file appears just after stop took the recording
            self.fails(voice.finish, "paused", UNAVAILABLE)
        self.assertEqual((self.wavs(), self.asked), ([], []))
        self.assertEqual(voice.status(self.env), {"state": "idle", "mode": "", "seconds": 0, "note": "Intelligence is paused"})
        self.assertEqual(self.hooks()[2:], ["transcribing:", "idle:Intelligence is paused"])
        self.assertFalse(Path(self.dir, "transcriber.json").exists())

    def test_no_runtime_directory(self):
        self.env["XDG_RUNTIME_DIR"] = self.dir + "/missing"
        self.fails(voice.start, "unavailable", UNAVAILABLE)
        self.assertEqual(self.cli("status")[:2], (OK, "idle\n"))


class Transcript(Base):
    def test_hostile_transcript_is_cleaned_capped_and_passed_as_data(self):
        self.say(HOSTILE)
        self.listen()
        code, out, _ = self.cli("stop")
        (words,) = self.asked
        self.assertEqual(len(words), 1)                              # one argument, whatever it contains
        text = words[0]
        self.assertTrue(text.startswith("$ `touch pwned`; touch pwned | \"q\" 'q' secondred word word"), text[:80])
        self.assertLessEqual(len(text), 500)
        self.assertFalse(any(c in text for c in "\x1b\x07\n\r"))
        self.assertEqual((code, out), (OK, f"Heard: {text}\n"))
        self.assertEqual([p.name for p in Path(self.dir).rglob("pwned")] + [p for p in os.listdir(".") if p == "pwned"], [])

    def test_non_speech_markers_are_nothing(self):
        for noise in ("[BLANK_AUDIO]\n", " (silence)\n [ Music ] ♪♪ *\n", "", " \n\t", "\x1b[2J"):
            self.say(noise)
            self.listen()
            self.assertEqual(self.cli("stop")[:2], (OK, "Heard nothing\n"), noise)
        self.assertEqual((self.asked, self.wavs()), ([], []))
        self.assertEqual(voice.tidy("[BLANK_AUDIO] turn it (laughs) up\n [noise]"), "turn it up")

    def test_output_is_bounded_and_bad_bytes_survive(self):
        Path(self.dir, "transcript").write_bytes(b"caf\xff " + b"x" * 200000)
        self.listen()
        self.assertEqual(len(voice.finish(self.env)["text"]), 500)


class Status(Base):
    def test_shape_and_seconds(self):
        idle = '{"state": "idle", "mode": "", "seconds": 0, "note": ""}\n'
        self.assertEqual(self.cli("status", "--json")[:2], (OK, idle))
        self.mic(0.4)
        ident = voice.start(self.env, "type")["id"]
        self.assertEqual(json.loads(self.cli("status", "--json")[1]), {"state": "starting", "mode": "type", "seconds": 0, "note": "", "id": ident})
        self.assertTrue(wait(lambda: voice.status(self.env)["state"] == "listening"))
        with mock.patch.object(voice, "clock", lambda: time.time() + 7):
            code, out, _ = self.cli("status", "--json")
            self.assertEqual((code, json.loads(out)), (OK, {"state": "listening", "mode": "type", "seconds": 7, "note": "", "id": ident}))
            self.assertEqual(self.cli("status")[:2], (OK, "listening 7 s\n"))
        with mock.patch.object(config, "load", side_effect=RuntimeError("boom")):
            self.assertEqual(self.cli("status", "--json")[:2], (OK, idle))

    def test_settings_are_validated(self):
        self.configure(voice_max_seconds=0, voice_timeout="9", voice_then="run", voice_device="1; rm", voice_driver="relative.json",
                       voice_record="pw-record", voice_transcribe=[1, ""], voice_type="wtype", voice_type_space="no")
        cfg = config.load(self.env)
        self.assertEqual([cfg[k] for k in ("voice_max_seconds", "voice_timeout", "voice_then", "voice_device", "voice_driver")],
                         [30, 60, "ask", "cpu", ""])
        self.assertEqual((cfg["voice_type"], cfg["voice_type_space"]), (["wtype", "--"], True))
        self.assertEqual(cfg["voice_record"], ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16"])
        self.assertEqual(cfg["voice_transcribe"], ["whisper-cli", "-m", "{model}", "-f", "{file}", "-nt", "-np", "{device}"])
        self.assertEqual(voice.command({**cfg, "voice_model": "/m.bin", "voice_device": "0", "voice_driver": "/d.json",
                                        "voice_transcribe": ["t", "{model}"]}, "/a.wav"),
                         (["t", "/m.bin", "/a.wav"], {"VK_DRIVER_FILES": "/d.json", "VK_ICD_FILENAMES": "/d.json"}))
        self.configure(voice_then="type", voice_type=["other-typer", "type", "--"], voice_type_space=False)
        cfg = config.load(self.env)
        self.assertEqual((cfg["voice_then"], cfg["voice_type"], cfg["voice_type_space"]), ("type", ["other-typer", "type", "--"], False))


if __name__ == "__main__":
    unittest.main()
