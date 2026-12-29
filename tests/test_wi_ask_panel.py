import unittest

from panel import ask_text

RESULT = {"heading": "Docker · local · 1 running container", "body": "NAME  STATUS\nweb   Up",
          "commands": [["docker", "ps", "--filter", "name=a b"], ["docker", "info"]]}


class Helpers(unittest.TestCase):
    def test_copy_and_commands(self):
        self.assertEqual(ask_text.plain_copy_text(RESULT), RESULT["heading"] + "\n" + RESULT["body"])
        self.assertEqual(ask_text.plain_copy_text({"heading": "H", "body": ""}), "H")
        self.assertEqual(ask_text.commands_text(RESULT), "docker ps --filter 'name=a b'\ndocker info")
        self.assertEqual(ask_text.commands_text({"commands": []}), "")

    def test_run_label(self):
        self.assertEqual(ask_text.run_label("change"), "Run (changes the system)")
        self.assertEqual(ask_text.run_label("read"), "Run")
        self.assertFalse(ask_text.is_primary("change"))
        self.assertTrue(ask_text.is_primary("unknown"))

    def test_output_text(self):
        self.assertEqual(ask_text.output_text(0, "ok"), "ok")
        self.assertEqual(ask_text.output_text(2, "bad"), "Exit status 2\nbad")

    def test_stale_guard(self):
        latest = ask_text.Latest()
        first, second = latest.next(), latest.next()
        self.assertFalse(latest.current(first))
        self.assertTrue(latest.current(second))

    def test_parse_mode(self):
        self.assertEqual(ask_text.parse_mode("image: a cat"), ("image", "a cat"))
        self.assertEqual(ask_text.parse_mode("/image a cat "), ("image", "a cat"))
        self.assertEqual(ask_text.parse_mode("Draw a cat"), ("image", "a cat"))
        self.assertEqual(ask_text.parse_mode("image:"), ("image", ""))
        self.assertEqual(ask_text.parse_mode("drawing tools installed?"), ("ask", "drawing tools installed?"))
        self.assertEqual(ask_text.parse_mode("what is up", "image"), ("image", "what is up"))

    def test_agent_prefixes(self):
        self.assertEqual(ask_text.parse_mode("agent: why is it slow"), ("agent", "why is it slow"))
        self.assertEqual(ask_text.parse_mode("/Agent  why "), ("agent", "why"))
        self.assertEqual(ask_text.parse_mode("agents of change"), ("ask", "agents of change"))
        self.assertEqual(ask_text.parse_mode("agent:"), ("agent", ""))

    def test_agent_formatting(self):
        self.assertEqual(ask_text.step_line({"kind": "command", "text": "docker  ps\n-a", "status": "completed"}), "$ docker ps -a")
        self.assertEqual(ask_text.step_line({"kind": "command", "text": "rm x", "status": "denied"}), "$ rm x  (not permitted)")
        self.assertEqual(ask_text.step_line({"kind": "command", "text": "df", "status": "error"}), "$ df  (failed)")
        events = [{"kind": "command", "text": "df", "status": "completed"}, {"kind": "text", "text": "done"}]
        self.assertEqual(ask_text.steps_text(events), "$ df")
        r = {"model": "m:9b", "seconds": 22.6, "steps": events}
        self.assertEqual(ask_text.agent_meta(r), "Agent · m:9b · 1 command · 23 s")
        self.assertEqual(ask_text.agent_meta({"model": "m", "seconds": 1, "steps": []}), "Agent · m · 0 commands · 1 s")

    def test_image_formatting(self):
        r = {"preset": "fast", "width": 1024, "height": 768, "seed": 123456, "seconds": 4.21}
        self.assertEqual(ask_text.meta_line(r), "Fast · 1024×768 · seed 123456 · 4.2 s")
        self.assertEqual(ask_text.option_label("extra_wide"), "Extra Wide")

    def test_steps(self):
        self.assertEqual(ask_text.parse_steps("ask:how many cores, wait ,run,"),
                         [("ask", "how many cores"), ("wait", ""), ("run", "")])


class Panel(unittest.TestCase):
    """Drives the real widgets; skipped without PyGObject or a display (the Nix sandbox has neither)."""

    def setUp(self):
        try:
            import gi
            gi.require_version("Gtk", "4.0")
            from gi.repository import Gdk, Gtk
            if not Gtk.init_check() or not Gdk.Display.get_default():
                raise ImportError
            from panel import ask
        except (ImportError, ValueError):
            self.skipTest("no GTK display")
        self.ask, self.Gtk = ask, Gtk

    def test_fake_image_matches_interface(self):
        fake = self.ask.FakeImage
        self.assertIn("fast", fake.PRESETS)
        self.assertEqual(set(fake.SIZES) >= {"square", "wide", "tall"}, True)
        r = fake.generate("x", "fast", "wide", seed=5)
        self.assertEqual((r["seed"], r["size"], r["width"]), (5, "wide", 1344))

    def test_fake_agent_matches_interface(self):
        events = []
        r = self.ask.FakeAgent.run("q", progress=events.append, delay=0)
        self.assertEqual(self.ask.FakeAgent.available()["state"], "ready")
        self.assertEqual([e["kind"] for e in events], ["command"] * 3 + ["text"])
        self.assertEqual(set(r), {"answer", "steps", "seconds", "session", "model"})


if __name__ == "__main__":
    unittest.main()
