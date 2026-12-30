import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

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
        self.assertEqual(ask_text.meta_line(r, "Draft 4B"), "Draft 4B · 1024×768 · seed 123456 · 4.2 s")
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
            gi.require_version("Gdk", "4.0")
            from gi.repository import Gdk, Gtk
            if not Gtk.init_check() or not Gdk.Display.get_default():
                raise ImportError
            from panel import ask
        except (ImportError, ValueError):
            self.skipTest("no GTK display")
        self.ask, self.Gtk = ask, Gtk
        self.home = self.enterContext(tempfile.TemporaryDirectory())

    def panel(self, settings):
        cfg = Path(self.home) / "config.json"
        cfg.write_text(json.dumps(settings))
        env = {"HOME": self.home, "WI_CONFIG": str(cfg), "WI_ASK_FAKE_IMAGE": "1"}
        panel = self.ask.Panel(None, env)
        self.addCleanup(panel.win.destroy)
        panel.set_mode("image")
        return panel

    def test_runner_uses_the_configured_models_and_passes_the_preset_key_to_the_fake(self):
        panel = self.panel({"image_runner": "/test/sd-cli",
                            "image_runner_presets": {"detail": ["--diffusion-model", "/models/flux-3-image-klein-Q8_0.gguf"],
                                                     "fast": ["-m", "/models/draft.gguf"]},
                            "image_runner_options": {"fast": {"label": "Draft 4B"}}})
        self.assertEqual(panel.picker.get_selected_item().get_string(), "Draft 4B")
        panel.picker.set_selected(0)
        self.assertEqual(panel.picker.get_selected_item().get_string(), "FLUX 3 Klein · Detail")
        panel.size_buttons["wide"].set_active(True)
        with mock.patch.object(tempfile, "mkdtemp", return_value=self.home):
            panel.generate("x", seed=5)
            deadline = time.monotonic() + 5
            while panel.busy and time.monotonic() < deadline:
                self.ask.GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
        self.assertFalse(panel.busy)
        r = panel.last_image
        self.assertEqual((r["preset"], r["seed"], r["size"], r["width"]), ("detail", 5, "wide", 1344))
        self.assertIn("FLUX 3 Klein · Detail", panel.content.get_first_child().get_next_sibling().get_text())

    def test_custom_default_and_empty_runner_do_not_offer_comfyui_presets(self):
        runner = {"image_runner": "/test/sd-cli"}
        panel = self.panel({**runner, "image_runner_presets": {"poster": ["-m", "/models/poster.gguf"]}})
        self.assertEqual(panel.picker.get_selected_item().get_string(), "poster")
        self.assertEqual(panel.picker.get_model().get_n_items(), 1)
        empty = self.panel(runner)
        self.assertFalse(empty.picker.get_sensitive())
        empty.submit("Draw a fox")
        self.assertIn("No image preset", empty.report)
        self.assertFalse(empty.busy)

    def test_copy_image_offers_png_and_never_falls_back_to_the_path(self):
        panel = self.panel({})
        path = Path(self.home) / "picture.png"
        self.ask.png(path)
        panel.render_image({"path": str(path), "preset": "fast", "width": 256, "height": 256,
                            "seconds": 1, "seed": 42, "prompt": "test"})
        clipboard = panel.image_clipboard.clipboard = mock.Mock()

        def click():
            panel.w["copy-image"].emit("clicked")
            deadline = time.monotonic() + 5
            while panel.image_clipboard.pending and time.monotonic() < deadline:
                self.ask.GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            self.assertIsNone(panel.image_clipboard.pending)

        with mock.patch.object(panel, "copy") as copy_text:
            click()
            provider = clipboard.set_content.call_args.args[0]
            self.assertEqual(list(provider.ref_formats().get_mime_types()), ["image/png"])
            self.assertEqual(panel.status.get_text(), "Image copied")
            clipboard.set_content.return_value = False
            click()
            self.assertIn("Could not copy", panel.status.get_text())
            path.unlink()
            click()
            self.assertIn("missing", panel.status.get_text())
            self.assertEqual(clipboard.set_content.call_count, 2)
            copy_text.assert_not_called()

    def test_comfyui_keeps_both_models(self):
        panel = self.panel({})
        self.assertEqual(panel.presets, ["fast", "quality"])
        self.assertEqual(panel.picker.get_selected_item().get_string(), "FLUX.1 Schnell · Fast")

    def test_fake_agent_matches_interface(self):
        events = []
        r = self.ask.FakeAgent.run("q", progress=events.append, delay=0)
        self.assertEqual(self.ask.FakeAgent.available()["state"], "ready")
        self.assertEqual([e["kind"] for e in events], ["command"] * 3 + ["text"])
        self.assertEqual(set(r), {"answer", "steps", "seconds", "session", "model"})


if __name__ == "__main__":
    unittest.main()
