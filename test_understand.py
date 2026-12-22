import unittest

from core.understand import summarize


class UnderstandTest(unittest.TestCase):
    def test_nix(self):
        text = "File Edit View Help\n  error: builder for '/nix/store/package.drv' failed with exit code 1;\n"
        result = summarize(text, "Alacritty")
        self.assertEqual(result["title"], "Nix build failed")
        self.assertIn("nix log", result["next_step"])
        self.assertIn(result["evidence"], text)

    def test_prioritizes_cause_and_location(self):
        text = "error: failed to build\n   Permission denied opening cache\n at ./project.nix:23:8"
        result = summarize(text)
        self.assertEqual(result["title"], "Access denied")
        self.assertIn("project.nix:23:8", result["next_step"])
        for line in result["evidence"].splitlines():
            self.assertIn(line, text.splitlines())
        self.assertIn("Permission denied", result["query"])

    def test_browser_docs(self):
        text = "Back Forward Reload\nhttps://example.test\nHow to use profiles\nProfiles keep separate sets of packages for each user."
        result = summarize(text, "Firefox")
        self.assertEqual(result["title"], "How to use profiles")
        self.assertIn("separate sets", result["summary"])
        self.assertIn("profiles", result["next_step"])

    def test_no_false_failure(self):
        self.assertEqual(summarize("0 failed, 2 passed")["title"], "Successful result")
        self.assertNotEqual("Error reported", summarize("Error handling in Python\nThis section discusses exception handling patterns.")["title"])

    def test_intents(self):
        for text, expected in (("Can we switch the port?", "Question"), ("TODO: review tests", "Open task"),
                               ("Decision: defer the rollout", "Decision"), ("warning: stale inputs", "Warning"),
                               ("def rank(items):", "Source code"), ("building '/nix/store/test.drv'...", "Nix build output")):
            with self.subTest(text=text):
                result = summarize(text)
                self.assertTrue(result["title"].startswith(expected), result)
                self.assertTrue(result["query"])
                self.assertTrue(result["next_step"])

    def test_empty_and_noise(self):
        for text in ("", "| .  |\nFile Edit View Help\n ../", "https://example.test"):
            result = summarize(text)
            self.assertFalse(result["evidence"])
            self.assertEqual(set(result), {"title", "summary", "next_step", "evidence", "query"})
            self.assertTrue(all(isinstance(value, str) for value in result.values()))
