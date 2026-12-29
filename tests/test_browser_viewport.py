"""Viewport overrides are per new WI tab and never window management commands."""
import unittest
from unittest.mock import Mock

from wi import browser
from wi.result import WiError


class ViewportTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.target = "new"
        self.failure = None
        self.client = browser.Browser(Mock(cmd=self.cmd, patience=1), settle=0, pause=0)

    def cmd(self, cfg, method, params=None, session=None, timeout=None):
        self.calls.append((method, params, session))
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "original", "type": "page"}]}
        if method == "Target.createTarget":
            self.assertEqual(params, {"background": True, "url": "about:blank"})
            return {"targetId": self.target}
        if method == "Target.attachToTarget":
            return {"sessionId": "session-" + params["targetId"]}
        if method.startswith("Emulation.") and self.failure:
            raise self.failure
        return {}

    def test_only_fresh_background_tab_has_desktop_size_before_navigation(self):
        self.client.session("original")
        self.client.fresh("https://example.org")
        self.client.load("new", "https://example.org/next")
        self.client.close()
        self.assertEqual((self.client.own, self.client.sessions), ([], {}))
        methods = [m for m, _, _ in self.calls]
        self.assertLess(methods.index("Emulation.setDeviceMetricsOverride"), methods.index("Page.navigate"))
        self.assertEqual([call for call in self.calls if call[0].startswith("Emulation.")], [
            ("Emulation.setDeviceMetricsOverride",
             {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, "session-new"),
            ("Emulation.clearDeviceMetricsOverride", None, "session-new"),
        ])
        self.assertFalse(any(m.startswith("Browser.") or m == "Target.activateTarget" for m in methods))

    def test_user_tab_last_used_is_never_resized_even_at_exit(self):
        self.client.fresh("https://example.org")
        self.client.last = "original"
        self.client.session("original")
        self.client.close()
        self.assertFalse(any(session == "session-original" for _, _, session in self.calls))

    def test_no_takeover_if_browser_returns_existing_tab_id(self):
        self.target = "original"
        with self.assertRaises(WiError):
            self.client.fresh("https://example.org")
        self.assertEqual(self.client.own, [])
        self.assertEqual([m for m, _, _ in self.calls], ["Target.getTargets", "Target.createTarget"])

    def test_missing_or_slow_emulation_still_loads_and_disconnects(self):
        for failure in (browser.Slow, browser.Refused):
            with self.subTest(failure=failure):
                self.failure = failure()
                self.calls.clear()
                self.client.link.drop.reset_mock()
                self.target += "1"
                self.client.fresh("https://example.org")
                self.client.close()
                self.assertEqual([m for m, _, _ in self.calls].count("Page.navigate"), 1)
                self.client.link.drop.assert_called_once()
