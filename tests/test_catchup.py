import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from ambient import catchup
from ambient import intelligence

FIXTURE = Path(__file__).parent / "fixtures" / "alerts" / "incident.json"
SENTINEL = "SENTINEL-7Q2X"


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        catchup.run(list(argv))
    return out.getvalue()


class CatchupTests(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.state.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.owner, self.items = catchup.load_fixture(FIXTURE)
        self.marker = Path(self.state.name) / "workstation-intelligence" / "reviewed.json"

    def brief(self, **kwargs):
        return catchup.build(self.owner, self.items, catchup.load_marker(), **kwargs)

    def test_groups_order_and_storm(self):
        groups = self.brief()["groups"]
        self.assertEqual([(g["app"], g["kind"], g["count"]) for g in groups],
                         [("Billing", "Failures", 1), ("Search", "Warnings", 1), ("Billing", "Recoveries", 1),
                          ("Search", "Recoveries", 1), ("Search", "Failures", 5)])
        self.assertTrue(groups[0]["critical"])
        self.assertEqual((groups[0]["app"], groups[0]["kind"]), ("Billing", "Failures"))
        storm = next(g for g in groups if g["app"] == "Search" and g["kind"] == "Failures")
        self.assertEqual(storm["count"], 5)
        self.assertIn("repeated 5 times", storm["example"])
        self.assertEqual(sum(g["count"] for g in groups), 9)

    def test_pairing_is_conservative(self):
        brief = self.brief()
        self.assertEqual([(p["app"], p["subject"], p["recovery_id"]) for p in brief["pairs"]],
                         [("Search", "index sync", 28)])
        storm = next(g for g in brief["groups"] if g["app"] == "Search" and g["kind"] == "Failures")
        self.assertEqual((storm["resolved"], storm["unresolved"]), (1, 0))
        billing = brief["groups"][0]
        self.assertEqual((billing["resolved"], billing["unresolved"]), (0, 1))
        for title in ("Failed", "Recovered", "Build failed and recovered"):
            self.assertIsNone(catchup.identity({"summary": title, "app-name": "X"}) if title != "Build failed and recovered"
                              else catchup.role({"summary": title}))
        other_app = [dict(i, **{"app-name": "Other"}) if i["id"] == 28 else i for i in self.items]
        self.assertFalse(catchup.build(self.owner, other_app)["pairs"])

    def test_times_are_never_invented(self):
        brief = self.brief()
        kinds = {g["kind"] for g in brief["gaps"]}
        self.assertIn("some-timestamps", kinds)
        billing = brief["groups"][0]
        self.assertEqual(billing["last_time"], 1700000000.0)
        storm = next(g for g in brief["groups"] if g["kind"] == "Failures" and g["app"] == "Search")
        self.assertIsNone(storm["last_time"])
        bare = [{k: v for k, v in i.items() if k != "timestamp"} for i in self.items]
        gaps = catchup.build(self.owner, bare)["gaps"]
        self.assertIn("no-timestamps", {g["kind"] for g in gaps})
        self.assertIn("Mako records none", next(g["message"] for g in gaps if g["kind"] == "no-timestamps"))
        self.assertIn("ordered by notification id", catchup.render(catchup.build(self.owner, bare)))

    def test_truncated_history_and_holes(self):
        gaps = {g["kind"]: g for g in self.brief()["gaps"]}
        self.assertEqual(gaps["history-start"]["count"], 20)
        self.assertEqual(gaps["missing-ids"]["count"], 1)
        self.assertIn("bounded-history", gaps)
        marker = dict(owner=self.owner, max_id=10, marked_at=1.0)
        gaps = {g["kind"]: g for g in catchup.build(self.owner, self.items, marker)["gaps"]}
        self.assertEqual(gaps["history-start"]["count"], 10)
        self.assertIn("since the last review", gaps["history-start"]["message"])

    def test_mark_then_new_items_and_staleness(self):
        self.assertEqual(self.brief()["total"], 9)
        self.assertIn("Marked 9 notifications", run("--mark", "--from", str(FIXTURE)))
        self.assertEqual(self.brief()["total"], 0)
        self.assertIn("Nothing new", run("--from", str(FIXTURE)))
        self.assertEqual(json.loads(run("--json", "--all", "--from", str(FIXTURE)))["total"], 9)
        later = self.items + [dict(self.items[0], id=31, summary="Disk almost full")]
        brief = catchup.build(self.owner, later, catchup.load_marker())
        self.assertEqual((brief["total"], brief["since"]["after_id"]), (1, 30))
        self.assertFalse(brief["reviewed"]["stale"])
        restarted = catchup.build(":1.99", self.items[:3], catchup.load_marker())
        self.assertTrue(restarted["reviewed"]["stale"])
        self.assertEqual(restarted["total"], 3)
        self.assertEqual(restarted["gaps"][0]["kind"], "marker-stale")
        self.assertIn("restarted", catchup.render(restarted))
        reset = catchup.build(self.owner, [dict(i, id=i["id"] - 20) for i in self.items], catchup.load_marker())
        self.assertTrue(reset["reviewed"]["stale"])

    def test_marker_file_holds_no_text_and_is_private(self):
        run("--mark", "--from", str(FIXTURE))
        text = self.marker.read_text()
        self.assertNotIn(SENTINEL, text)
        self.assertNotIn("failed", text.lower())
        self.assertEqual(set(json.loads(text)), {"version", "owner", "max_id", "marked_at"})
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.marker.parent.stat().st_mode), 0o700)
        self.assertEqual(list(self.marker.parent.iterdir()), [self.marker])

    def test_corrupt_marker_is_ignored(self):
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text('{"owner": 3, "max_id": "x"}')
        self.assertIsNone(catchup.load_marker())
        self.assertEqual(self.brief()["total"], 9)

    def test_text_and_json_parity(self):
        brief = json.loads(run("--json", "--from", str(FIXTURE)))
        self.assertEqual(set(brief), {"version", "since", "total", "groups", "pairs", "gaps", "reviewed"})
        text = run("--from", str(FIXTURE))
        self.assertIn(f"{len(brief['groups'])} groups · {brief['total']} notifications", text)
        for group in brief["groups"]:
            self.assertIn(f"{group['app']} · {group['kind']}  ×{group['count']}", text)
            self.assertIn(group["example"], text)
            self.assertIn(f"#{group['last_id']}", text)
        for gap in brief["gaps"]:
            self.assertIn(gap["message"], text)
        self.assertTrue(text.index("Critical · Billing") < text.index("Search · Failures"))

    def test_scores_pick_the_example_like_the_digest(self):
        items = [dict(self.items[1], id=n, body=b) for n, b in ((1, "first"), (2, "second"), (3, "latest"))]
        key = intelligence.token("o", False, "Search", "Failures")
        plain = catchup.build("o", items)["groups"][0]["example"]
        ranked = catchup.build("o", items, scores={key: intelligence.token(intelligence.excerpt(items[1]))})
        self.assertEqual(plain, intelligence.summarize(list(reversed(items))))
        self.assertIn("second", ranked["groups"][0]["example"])

    def test_time_range(self):
        brief = catchup.build(self.owner, self.items, window=3600, now=1700000000 + 7200)
        self.assertEqual(brief["total"], 7)
        self.assertIn("unverifiable-range", {g["kind"] for g in brief["gaps"]})
        self.assertEqual(catchup.duration("2h"), 7200)
        with self.assertRaises(ValueError):
            catchup.duration("soon")

    def test_menu_rows_reuse_the_drill_down(self):
        entry = catchup.entry(self.owner, self.items)
        self.assertEqual((entry["Text"], entry["SubMenu"]), ("Catch up", "catchup-groups"))
        self.assertIn("5 groups", entry["Subtext"])
        self.assertIn("1 critical", entry["Subtext"])
        rows = catchup.rows(self.owner, self.items, "catchup-groups")
        self.assertEqual(rows[-1]["Text"], "Mark as reviewed")
        self.assertEqual({r["SubMenu"] for r in rows[:-1]}, {"catchup-messages"})
        messages = catchup.rows(self.owner, self.items, "catchup-messages", rows[0]["Value"])
        self.assertIn(SENTINEL, messages[0]["Preview"])
        run("--mark", "--from", str(FIXTURE))
        self.assertIsNone(catchup.entry(self.owner, self.items))
        self.assertIn("Nothing new", catchup.rows(self.owner, self.items, "catchup-groups")[0]["Text"])

    def test_viewing_changes_nothing(self):
        with mock.patch("subprocess.run") as spawn:
            run("--from", str(FIXTURE))
            catchup.rows(self.owner, self.items, "catchup-groups")
        spawn.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_headless_error_path(self):
        with mock.patch.object(intelligence, "snapshot", side_effect=ImportError("gi")):
            with self.assertRaises(SystemExit) as raised:
                run()
        self.assertIn("Notification source unavailable", str(raised.exception))
        self.assertNotEqual(raised.exception.code, 0)
        with mock.patch.object(intelligence, "snapshot", side_effect=RuntimeError("Notification daemon changed")):
            with self.assertRaises(SystemExit):
                run("--json")
        bad = Path(self.state.name) / "bad.json"
        bad.write_text('{"items": [{"summary": "no id"}]}')
        with self.assertRaises(SystemExit) as raised:
            run("--from", str(bad))
        self.assertIn("Cannot read", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
