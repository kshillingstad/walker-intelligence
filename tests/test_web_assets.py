"""The browser page's static files: what they may load, how they may touch the page, and which API paths they use.
Plain text checks: no browser, display or server needed."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

import wi
from wi import engine

ROOT = Path(wi.__file__).resolve().parent.parent
WEB = ROOT / "web"                                   # where `wi web serve` looks for them
FILES = ("index.html", "app.css", "app.js", "vibes.js")
SCRIPTS = ("app.js", "vibes.js")


def routes():
    """(method, compiled path) for every row of the API table in docs/WEB.md."""
    found = re.findall(r"^\| `(GET|POST|DELETE) (/api/[^`\s?]*)[^`]*` \|", (ROOT / "docs/WEB.md").read_text(), re.M)
    return [(method, re.compile(re.sub(r"\\\{\w+\\\}", "[^/?]+", re.escape(path)))) for method, path in found]


def shape(literal):
    """A path as the script writes it, with each ${...} standing for one segment and the query left off."""
    return re.sub(r"\$\{[^}]*\}", "x", literal).split("?", 1)[0]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.scripts, self.styles, self.attrs, self.open_script = [], [], 0, [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.attrs += [(tag, name) for name in attrs]
        for name in ("src", "href"):
            if attrs.get(name) is not None:
                self.refs.append((tag, attrs.get("rel"), attrs[name]))
        if tag == "script":
            self.open_script = {"attrs": attrs, "body": ""}
            self.scripts.append(self.open_script)
        if tag == "style":
            self.styles += 1

    def handle_endtag(self, tag):
        if tag == "script":
            self.open_script = None

    def handle_data(self, data):
        if self.open_script is not None:
            self.open_script["body"] += data


class WebAssets(unittest.TestCase):
    def read(self, name):
        return (WEB / name).read_text()

    def page(self):
        page = Page()
        page.feed(self.read("index.html"))
        return page

    def test_the_four_files_are_packaged_beside_wi(self):
        for name in FILES:
            self.assertTrue((WEB / name).is_file(), name)

    def test_index_has_no_inline_script_or_style(self):
        page = self.page()
        self.assertTrue(page.scripts)
        for script in page.scripts:
            self.assertTrue(script["attrs"].get("src"), "every script is a file")
            self.assertEqual(script["body"].strip(), "")
        self.assertEqual(page.styles, 0)
        self.assertNotIn("style", [name for _, name in page.attrs])
        self.assertEqual([name for _, name in page.attrs if name.startswith("on")], [])
        self.assertNotIn("javascript:", self.read("index.html").lower())

    def test_index_loads_only_its_own_files(self):
        page = self.page()
        self.assertEqual({ref for _, _, ref in page.refs}, {"app.css", "app.js", "vibes.js"})
        self.assertIn(("link", "stylesheet", "app.css"), page.refs)
        script = next(s for s in page.scripts if s["attrs"].get("src") == "app.js")
        self.assertEqual(script["attrs"].get("type"), "module")

    def test_composer_keeps_the_engines_text_limit(self):
        # Longer text would pass the page and be refused by Client.send, after a new conversation had been made.
        self.assertRegex(self.read("index.html"), rf'<textarea[^>]*\bmaxlength="{engine.TEXT_LIMIT}"')
        self.assertIn(f"TEXT_LIMIT = {engine.TEXT_LIMIT};", self.read("app.js"))
        self.assertIn(f"{engine.TEXT_LIMIT:,}", (ROOT / "docs/WEB.md").read_text())

    def test_scripts_never_write_markup_or_run_strings(self):
        banned = [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\.write", r"\beval\s*\(",
                  r"\bnew\s+Function\b", r"\bFunction\s*\(", r"setAttribute\(\s*[\"'](?:style|on\w+)[\"']",
                  r"\bsetTimeout\(\s*[\"'`]", r"\bsetInterval\(\s*[\"'`]", r"javascript:", r"\bimport\s*\("]
        for name in SCRIPTS:
            text = self.read(name)
            for pattern in banned:
                self.assertIsNone(re.search(pattern, text), f"{name}: {pattern}")

    def test_scripts_import_only_each_other(self):
        self.assertEqual(re.findall(r"^\s*import\b.*?from\s+[\"']([^\"']+)[\"']", self.read("app.js"), re.M), ["./vibes.js"])
        self.assertEqual(re.findall(r"^\s*import\b", self.read("vibes.js"), re.M), [])

    def test_no_addresses_of_other_origins(self):
        for name in FILES:
            for url in re.findall(r"(?:https?:)?//[A-Za-z0-9.\[\]:-]+", self.read(name)):
                if url.startswith("//") and not name.endswith(".html"):
                    continue                             # a comment, not an address
                self.assertRegex(url, r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?$", f"{name}: {url}")
        self.assertNotIn("@import", self.read("app.css"))
        self.assertIsNone(re.search(r"url\(\s*[\"']?(?!data:)", self.read("app.css")))

    def test_every_api_path_is_a_documented_route(self):
        table = routes()
        self.assertGreaterEqual(len(table), 14)
        text = self.read("app.js")
        literals = re.findall(r"([\"'`])(/api/[^\"'`]*)\1", text)
        self.assertTrue(literals)
        for _, literal in literals:
            self.assertTrue(any(path.fullmatch(shape(literal)) for _, path in table), literal)
        calls = re.findall(r"\bapi\(\s*\"(GET|POST|DELETE)\",\s*([\"'`])(/api/[^\"'`]*)\2", text)
        for method, _, literal in calls:
            self.assertTrue(any(m == method and path.fullmatch(shape(literal)) for m, path in table), f"{method} {literal}")
        # The event stream is the one path read with fetch directly (it needs a reader); everything else goes through api().
        direct = [literal for _, literal in literals if literal not in {c[2] for c in calls}]
        self.assertEqual(direct, ["/api/events"])
        self.assertEqual(len(re.findall(r"\bfetch\(", text)), 2)

    def test_the_animation_layer_talks_to_nothing(self):
        text = self.read("vibes.js")
        for pattern in (r"\bfetch\(", r"XMLHttpRequest", r"WebSocket", r"EventSource", r"/api/", r"sessionStorage", r"localStorage"):
            self.assertIsNone(re.search(pattern, text), pattern)
        self.assertIn("prefers-reduced-motion", text)
        self.assertIn("document.hidden", text)
        self.assertIn("devicePixelRatio", text)

    def test_allow_needs_a_fresh_press_after_the_request_was_seen(self):
        text = self.read("app.js")
        self.assertIn("SEEN_MS = 600", text)
        self.assertIn("e.repeat", text)
        self.assertIn("document.hasFocus()", text)
        self.assertRegex(text, r"body\.digest = p\.digest")

    def test_a_covered_request_is_not_seen(self):
        # IntersectionObserver ignores what is drawn on top: the drawer and the error banner must be checked by hand,
        # and every change to them must wake the gates' check.
        text = self.read("app.js")
        ready = re.search(r"\n  ready\(\) \{\n(.*?)\n  \}", text, re.S)[1]
        self.assertRegex(ready.split("\n")[1], r"if \(covered\(\[this\.head, this\.detail\]\)\) return false;")
        for name in ("openDrawer", "closeDrawer", "showError", "clearError"):
            body = re.search(rf"\nfunction {name}\([^)]*\) \{{\n(.*?)\n\}}", text, re.S)[1]
            self.assertIn("recheck()", body, name)

    def test_the_server_decides_what_is_answered_in_the_window(self):
        text = self.read("app.js")
        self.assertIn("if (str(p.window)) return str(p.window);", text)
        self.assertIn("lockComposer()", text)

    def test_the_page_never_ends_a_recording_it_did_not_start(self):
        text = self.read("app.js")
        self.assertIn('v.startedHere = started.already !== true && str(started.mode) === "print";', text)
        self.assertRegex(text, r'Escape.*\n.*\n\s*else if \(state\.voice\.startedHere && ')
        self.assertIn("status.note", text)

    def test_a_refused_stream_says_why_and_waits(self):
        text = self.read("app.js")
        self.assertIn('code === "engine_stopped"', text)
        self.assertIn("wait = REFUSED_MS;", text)


if __name__ == "__main__":
    unittest.main()
