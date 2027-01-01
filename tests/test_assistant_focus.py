"""Focus mode's plumbing: --listen, the listen step, Alt+S, the engine's voice status and focus settings, and the fake
recording the self-test drives (docs/ASSISTANT.md#focus-mode)."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from panel import assistant_demo as demo
from panel import assistant_model as m
from wi import config


class Listen(unittest.TestCase):
    def test_listen_goes_alone_or_with_toggle_or_new(self):
        self.assertFalse(m.parse_args([])["listen"])
        for argv, action in ((["--listen"], "show"), (["--toggle", "--listen"], "toggle"), (["--listen", "--new"], "new"),
                             (["--listen", "--toggle", "--snapshot", "/tmp/example/w.png"], "toggle")):
            self.assertEqual((m.parse_args(argv)["action"], m.parse_args(argv)["listen"]), (action, True), argv)
        for bad in (["--listen", "--quit"], ["--quit", "--listen"], ["--listen", "--session", "ses_abc123"], ["--image=a fox", "--listen"],
                    ["--listen", "--image", "a fox"], ["--listen", "--help"], ["--version", "--listen"]):
            with self.assertRaises(ValueError, msg=bad):
                m.parse_args(bad)
        self.assertIn("--listen", m.USAGE_TEXT)

    def test_the_window_listens_after_it_is_shown_and_never_when_a_toggle_hides_it(self):
        steps = lambda argv, visible=True, active=True: m.steps_for(m.parse_args(argv), visible, active)
        self.assertEqual(steps(["--listen"], False, False), ["present", "listen"])
        self.assertEqual(steps(["--listen", "--new"]), ["present", "new", "listen"])
        self.assertEqual(steps(["--toggle", "--listen"], False, False), ["present", "listen"])
        self.assertEqual(steps(["--toggle", "--listen"], True, False), ["raise", "listen"])
        self.assertEqual(steps(["--toggle", "--listen"], True, True), ["hide"])
        self.assertEqual(steps(["--listen", "--snapshot", "/tmp/example/w.png"]), ["present", "listen", "snapshot"])
        self.assertEqual(steps(["--toggle", "--listen", "--snapshot", "/tmp/example/w.png"]), ["hide"])
        self.assertEqual(m.steps_for({"action": "quit", "session": None, "snapshot": None, "listen": True}), ["quit"])
        self.assertEqual(m.steps_for({"action": "show", "session": None, "snapshot": None}), ["present"])     # a caller without the key

    def test_alt_s_speaks_from_anywhere_in_the_window(self):
        self.assertIn(("Alt+S", "speak", "Start or stop speaking into the input", "Window"), m.KEYS)
        self.assertEqual((m.key_action("s", {"Alt"}), m.key_action("S", {"Alt"})), (("speak", None), ("speak", None)))
        self.assertIsNone(m.key_action("s", {"Alt", "Ctrl"}))


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"HOME": self.tmp.name, "WI_CONFIG": str(Path(self.tmp.name) / "config.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, **data):
        Path(self.env["WI_CONFIG"]).write_text(json.dumps(data))

    def test_config_reads_focus_and_stop_on_pause_strictly(self):
        cfg = config.load(self.env)
        self.assertEqual((cfg["assistant_focus"], cfg["voice_stop_on_pause"]), (False, 0.0))
        self.write(assistant_focus=True, voice_stop_on_pause=1.5)
        self.assertEqual((config.load(self.env)["assistant_focus"], config.load(self.env)["voice_stop_on_pause"]), (True, 1.5))
        self.write(voice_stop_on_pause=10)
        self.assertEqual(config.load(self.env)["voice_stop_on_pause"], 10.0)
        for focus, pause in (("yes", 0.4), (1, 11), ("true", "1.5"), (None, True), ([], None)):
            self.write(assistant_focus=focus, voice_stop_on_pause=pause)
            self.assertEqual((config.load(self.env)["assistant_focus"], config.load(self.env)["voice_stop_on_pause"]), (False, 0.0), (focus, pause))

    def test_the_engine_hands_them_to_the_window(self):
        with mock.patch.dict(m.PLACES), mock.patch.object(m, "COMFY", False):
            backend = m.Engine(self.env)
            self.assertEqual(backend.focus_settings(), {"focus": False, "stop_on_pause": 0.0})
            self.write(assistant_focus=True, voice_stop_on_pause=2)
            self.assertEqual(backend.focus_settings(), {"focus": True, "stop_on_pause": 2.0})
            with mock.patch.object(m.config, "load", return_value={}):                  # an older wi without either key
                self.assertEqual(backend.focus_settings(), {"focus": False, "stop_on_pause": 0.0})

    def test_voice_status_is_wi_voice_status(self):
        from wi import voice
        with mock.patch.dict(m.PLACES), mock.patch.object(m, "COMFY", False):
            backend = m.Engine(self.env)
            self.assertEqual(backend.voice("status")["state"], "off")                   # voice is off unless configured
            with mock.patch.object(voice, "status", return_value={"state": "listening", "level": 0.4, "quiet": 0.0}) as status:
                self.assertEqual(backend.voice("status"), {"state": "listening", "level": 0.4, "quiet": 0.0})
            status.assert_called_once_with(backend.env)


class FakeRecording(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        with mock.patch.dict(m.PLACES):
            self.fake = demo.FakeEngine(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_recording_speaks_then_goes_quiet_and_stop_brings_the_words(self):
        fake = self.fake
        self.assertEqual(fake.voice("status"), {"state": "idle", "mode": "", "seconds": 0, "note": ""})
        started = fake.voice("start")
        self.assertEqual(started, {"state": "starting", "mode": "print", "max_seconds": 30, "id": fake.recording["id"]})
        self.assertRegex(started["id"], r"^[0-9a-f]{8}$")
        self.assertEqual(fake.voice("status")["state"], "starting")
        states, begun = [], time.monotonic()
        while time.monotonic() - begun < 2.5:
            now = fake.voice("status")
            states.append(now)
            if now.get("quiet", 0) >= 0.5:
                break
            time.sleep(0.05)
        heard = [s for s in states if s["state"] == "listening"]
        self.assertTrue(heard and all(0 <= s["level"] <= 1 for s in heard))
        self.assertTrue(any(s["quiet"] == 0 and s["level"] > 0.3 for s in heard))          # speech first
        self.assertGreaterEqual(heard[-1]["quiet"], 0.5)                                    # then quiet, within about two seconds
        self.assertLess(heard[-1]["level"], 0.1)
        self.assertEqual(fake.voice("stop"), {"text": "what is on workspace two", "then": "print", "cancelled": False, "note": ""})
        self.assertEqual(fake.voice("status")["state"], "idle")
        self.assertEqual(fake.heard, ["start", "stop"])                                     # polling is not recorded

    def test_cancel_elsewhere_and_a_recording_that_ends_by_itself(self):
        fake = self.fake
        fake.voice("start")
        self.assertEqual(fake.voice("cancel"), {"state": "idle", "cancelled": True})
        self.assertEqual((fake.voice("status")["state"], fake.voice("cancel")), ("idle", {"state": "idle", "cancelled": False}))
        fake.elsewhere = "type"
        theirs = fake.voice("start")
        self.assertEqual(theirs, {"state": "listening", "mode": "type", "max_seconds": 30, "already": True, "id": fake.recording["id"]})
        self.assertEqual(fake.voice("start")["id"], theirs["id"])                           # a repeat names the running one
        self.assertEqual((fake.voice("status")["state"], fake.voice("status")["mode"]), ("listening", "type"))
        self.assertEqual(fake.voice("stop")["then"], "type")
        fake.elsewhere, fake.ends = None, "The recording reached its time limit and was discarded."
        fake.voice("start")
        self.assertEqual(fake.voice("status"), {"state": "idle", "mode": "", "seconds": 0, "note": fake.ends})
        self.assertEqual(fake.voice("status")["note"], fake.ends)                           # the reason stays, as wi.voice's does
        fake.ends = None
        fake.voice("start")
        self.assertEqual(fake.voice("status")["note"], "")

    def test_a_cancel_with_an_id_ends_only_that_recording(self):
        fake = self.fake
        old = fake.voice("start")["id"]
        fake.voice("cancel", old)
        new = fake.voice("start")["id"]
        self.assertEqual((fake.voice("cancel", old), fake.named, fake.recording["id"]), ({"state": "idle", "cancelled": False}, old, new))
        self.assertEqual((fake.voice("cancel", new), fake.recording), ({"state": "idle", "cancelled": True}, None))

    def test_status_names_the_current_recording_as_wi_voice_does(self):
        fake = self.fake
        own = fake.voice("start")["id"]
        self.assertEqual(fake.voice("status")["id"], own)
        fake.voice("cancel", own)
        self.assertNotIn("id", fake.voice("status"))
        fake.elsewhere = "type"
        theirs = fake.voice("start")["id"]
        self.assertEqual((fake.voice("status")["id"], fake.voice("status")["mode"]), (theirs, "type"))

    def test_focus_settings_are_what_the_self_test_sets(self):
        self.assertEqual(self.fake.focus_settings(), {"focus": False, "stop_on_pause": 0.0})
        self.fake.focus, self.fake.stop_on_pause = True, 0.5
        self.assertEqual(self.fake.focus_settings(), {"focus": True, "stop_on_pause": 0.5})


if __name__ == "__main__":
    unittest.main()
