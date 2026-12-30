"""Direct image generation is activity even before a prompt reaches the engine."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from wi import asks, config, direct_activity, engine


class DirectActivity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"HOME": tmp.name, "XDG_RUNTIME_DIR": tmp.name, "WI_CONFIG": tmp.name + "/none"}
        self.base = Path(tmp.name) / "wi"
        self.client = engine.Client({}, config.load(self.env), self.env)
        self.events = []
        hook = mock.patch.object(asks, "changed", side_effect=lambda env: self.events.append(direct_activity.sessions(env)))
        hook.start()
        self.addCleanup(hook.stop)

    def test_turn_covers_generation_recording_and_check(self):
        def observe(*args, **kwargs):
            self.assertEqual(direct_activity.sessions(self.env), {"ses_test"})
            return {}

        with mock.patch("wi.image.generate", side_effect=observe), mock.patch.object(self.client, "record", side_effect=observe), \
                mock.patch.object(self.client, "check", side_effect=observe) as check:
            self.client.image_turn("ses_test", "a cube")
            self.client.image_turn("ses_test", "a sphere", check=False)
            check.assert_called_once_with("ses_test", "a cube", confirmed_host=None, expected_model=None)
        self.assertEqual(self.events, [{"ses_test"}, set()] * 2)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_generation_failure_clears_activity_and_preserves_the_error(self):
        with mock.patch("wi.image.generate", side_effect=OSError("no space")):
            with self.assertRaisesRegex(OSError, "no space"):
                self.client.image_turn("ses_test", "a cube")
        self.assertEqual(self.events, [{"ses_test"}, set()])

    def test_overlap_is_counted_once_and_no_prompt_is_stored(self):
        with direct_activity.track("ses_a.1", self.env), direct_activity.track("ses_b", self.env):
            with direct_activity.track("ses_a.1", self.env):
                for path in self.base.iterdir():
                    self.assertEqual((path.stat().st_mode & 0o777, path.read_bytes()), (0o600, b""))
            self.assertEqual(direct_activity.sessions(self.env), {"ses_a.1", "ses_b"})
        self.assertEqual(direct_activity.sessions(self.env), set())

    def test_crash_leaves_no_active_session(self):
        program = """import os
from wi import direct_activity
with direct_activity.track('ses_crash'):
    os._exit(0)
"""
        subprocess.run([sys.executable, "-B", "-c", program], env=self.env, check=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(len(list(self.base.iterdir())), 1)
        self.assertEqual(direct_activity.sessions(self.env), set())
        self.assertEqual(list(self.base.iterdir()), [])

    def test_missing_runtime_and_lock_failure_do_not_block_a_turn(self):
        with direct_activity.track("ses_test", {}):
            self.assertEqual(direct_activity.sessions({}), set())
        with mock.patch.object(direct_activity.fcntl, "flock", side_effect=OSError):
            with direct_activity.track("ses_test", self.env):
                self.assertEqual(list(self.base.iterdir()), [])
        self.assertEqual(self.events, [])
