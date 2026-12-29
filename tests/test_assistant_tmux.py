"""The model never selects the scope of a tmux connection."""
import unittest

from panel import assistant_model as model


def build(chat="ses_one", session="$1:0000000000000001", ref="%1:1111111111111111", command="make test"):
    args = {"ref": ref, "command": command}
    return {"tool": "tmux_build", "args": args, "id": "per_build", "session": chat, "state": "waiting",
            "tmux": {**args, "session_ref": session, "name": "ws-1", "cwd": "/project", "pane": ref.partition(":")[0]}}


class TmuxApprovals(unittest.TestCase):
    def setUp(self):
        self.links = model.TmuxLinks()

    def connect(self, request):
        self.links.begin(request)
        self.links.finish(request, True)

    def decide(self, request, mode="all"):
        return model.decide(request, mode, always={("ses_one", "tmux.build")}, tmux_links=self.links)

    def test_only_an_explicit_connection_can_authorize_the_exact_chat_and_session(self):
        request = build()
        self.assertEqual(model.class_of(request), ("tmux.build", False))
        for mode in model.APPROVALS:
            self.assertEqual(self.decide(request, mode), "")
        self.connect(request)
        another_pane = build(ref="%8:abababababababab", command="nix build")
        self.assertEqual(self.decide(another_pane), "tmux")
        self.assertEqual(self.decide(build(chat="ses_two")), "")
        self.assertEqual(self.decide(build(session="$2:0000000000000002")), "")
        self.assertEqual(self.decide(build(session="$1:0000000000000002")), "")  # restarted server
        self.links.disconnect("ses_one")
        self.assertEqual(self.decide(request), "")

    def test_invalid_requests_are_never_trusted(self):
        self.connect(build())
        for request in (dict(build(), tmux=None), dict(build(), tmux={}), build(chat=""),
                        dict(build(), args={"ref": "%1", "command": "make test"}), build(command=""),
                        build(command="make\nclean"), build(command="make\u202etest"), build(command="x" * 2001),
                        build(session="ws-1"), build(ref="%1"), build(ref="invalid")):
            with self.subTest(request=request):
                self.assertIsNone(model.tmux_target(request))
                self.assertEqual(self.decide(request), "")
        for key, value in (("name", " "), ("ref", None), ("cwd", ""), ("cwd", "relative"),
                           ("command", "changed"), ("session_ref", ""), ("pane", "%2")):
            request = build()
            request["tmux"][key] = value
            with self.subTest(key=key):
                self.assertIsNone(model.tmux_target(request))
                self.assertEqual(self.decide(request), "")

    def test_replaced_target_in_an_engine_update_invalidates_the_visible_card(self):
        p = model.Permissions()
        request = build()
        p.add(request)
        p.sync([build(command="make changed")])
        self.assertIsNone(model.tmux_target(p.items[request["id"]]))
        p.add(request)
        self.assertIsNone(model.tmux_target(p.items[request["id"]]))

    def test_failed_or_late_reply_cannot_restore_connections(self):
        for clear in (self.links.clear, lambda: self.links.disconnect("ses_one")):
            request = build()
            self.links.begin(request)
            self.assertEqual(self.decide(request), "")
            clear()
            self.links.finish(request, True)
            self.assertEqual(self.decide(request), "")
            self.links.begin(request)
            self.links.finish(request, False)
            self.assertEqual(self.decide(request), "")

    def test_one_connection_per_chat_and_revocation_is_local(self):
        first, other, second = build(), build(chat="ses_two"), build(session="$2:0000000000000002")
        self.connect(first)
        self.connect(other)
        self.connect(second)
        self.assertFalse(self.links.allows(first))
        self.assertTrue(self.links.allows(other))
        self.assertTrue(self.links.allows(second))
        self.links.disconnect("ses_one")
        self.assertTrue(self.links.allows(other))
        self.assertFalse(self.links.allows(second))
        self.links.clear()
        self.assertFalse(self.links.allows(other))

    def test_card_preserves_literal_command_and_capabilities_explain_the_scope(self):
        command = "printf  '<b>literal</b>  &  text'  " + "w" * 500
        card, = model.view_items([], [build(command=command)])
        self.assertEqual(card["tmux"]["command"], command)
        self.assertIn("ws-1", card["text"])
        for tool in ("tmux_list", "tmux_search", "tmux_read", "tmux_build"):
            self.assertEqual(model.tool_group(tool), "Uses tmux")
            self.assertIn("tmux", model.tool_label(tool))
        self.assertIn("connect", model.tool_runs("tmux_build", "ask", "all"))
        caps = {"tools": [{"name": "tmux_build", "effect": "ask", "about": "Run a command"}]}
        privacy = " ".join(dict(model.capability_page(caps, "all"))["What stays on this device"])
        self.assertIn("network", privacy)
        self.assertNotIn("nothing can leave", privacy)
