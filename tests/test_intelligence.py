import unittest
from ambient.intelligence import rows, groups, summarize
from ambient.rank import rank


def alert(i, title="Build failed", body="Retry the job", app="CI", urgency=1):
    return {"id": i, "app-name": app, "summary": title, "body": body, "urgency": urgency}


class DigestTests(unittest.TestCase):
    def test_priority_source_and_recovery(self):
        items = [alert(1, urgency=2), alert(2), alert(3, app="Tasks"), alert(4, "Recovered")]
        grouped = groups(items)
        self.assertEqual(len(grouped), 4)
        self.assertEqual(grouped[0][0], (True, "CI", "Failures"))
        self.assertEqual(grouped[1][0][2], "Recoveries")

    def test_duplicate_and_action(self):
        item = alert(1, body="Hello. Action required: retry.")
        self.assertIn("Action required", summarize([item]))
        self.assertIn("repeated 2 times", summarize([item, item]))

    def test_drill_down(self):
        body = "$(do-not-run)\n\t'sample'"
        items = [alert(1, body=body), alert(2)]
        group, = rows("host", items, "alert-groups")
        self.assertRegex(group["Value"], "^[a-f0-9]{24}$")
        a, b = rows("host", items, "alert-messages", group["Value"])
        self.assertTrue(b["Preview"].endswith(body))
        self.assertEqual(b["PreviewType"], "text")
        self.assertNotIn("Actions", b)
        self.assertFalse(rows("new-owner", items, "alert-messages", group["Value"]))

    def test_ranking_cache_and_fallback(self):
        items = [alert(1, body="first"), alert(2, body="second"), alert(3, body="latest")]
        cache = {}
        scores = rank("host", items, cache, lambda s: [0, 1] if "second" in s else [1, 0])
        self.assertEqual(scores, rank("host", items, cache, lambda s: self.fail()))
        group, = rows("host", items, "alert-groups", scores=scores)
        self.assertIn("first", group["Subtext"])
        self.assertIn("latest", group["Subtext"])
        self.assertNotIn("second", group["Subtext"])
        self.assertIn("second", rows("host", items, "alert-groups")[0]["Subtext"])

    def test_empty(self):
        self.assertFalse(groups([]))
        self.assertIn("No recent", rows("host", [], "intelligence")[0]["Subtext"])


if __name__ == "__main__":
    unittest.main()
