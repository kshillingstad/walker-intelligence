"""The assistant's own workspace, against a fake hyprctl and a fake browser on PATH: where an open lands, the one
exception for a launcher errand, taking windows back, sending one over, and the record."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from wi import asks, config, desk, deskwork, launcher, mcp
from wi.cli import main
from wi.commands import chat

HOSTILE = "$(touch pwned) `id`\nsecond\x1b]0;title\x07\x1b[31mred <b>bold</b> "
WORK, NEW = "assistant-work", "0x5500cc0000"
HYPRCTL = """import json, os, sys
args, path = sys.argv[1:], os.environ["FAKE_STATE"]
state = json.load(open(path))
if args[0] == "dispatch":
    open(os.environ["FAKE_LOG"], "a").write(json.dumps(args[1:]) + "\\n")
    if args[1] in ("movetoworkspacesilent", "movetoworkspace"):
        where, address = args[2].rsplit(",address:", 1)
        for c in state["clients"]:
            if c["address"] == address:
                c["workspace"] = {"id": int(where) if where.isdigit() else -1337, "name": where.removeprefix("name:")}
    elif args[1] == "closewindow":
        state["clients"] = [c for c in state["clients"] if "address:" + c["address"] != args[2]]
    if args[1] in ("focuswindow", "movetoworkspace") and not os.path.exists(path + ".nofocus"):
        state["activewindow"] = {"address": args[2].rsplit("address:", 1)[1]}
    json.dump(state, open(path + ".new", "w"))
    os.replace(path + ".new", path)
    print("ok")
else:
    print(json.dumps(state[args[0]]))
"""
BROWSER = """import json, os, sys
path = os.environ["FAKE_STATE"]
state = json.load(open(path))
open(os.environ["FAKE_LOG"], "a").write(json.dumps(["browser", *sys.argv[1:]]) + "\\n")
state["clients"].append({"address": "%s%%02x" %% len(state["clients"]), "class": "Browser", "title": os.environ.get("FAKE_TITLE") or sys.argv[-1],
                         "workspace": state["activeworkspace"], "monitor": 0, "mapped": True, "at": [0, 0], "size": [800, 600]})
json.dump(state, open(path + ".new", "w"))
os.replace(path + ".new", path)
""" % NEW


def client(address, app, title, workspace):
    return {"address": address, "class": app, "title": title, "workspace": {"id": workspace if isinstance(workspace, int) else -1337, "name": str(workspace)},
            "monitor": 0, "mapped": True, "at": [0, 0], "size": [800, 600]}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        (self.tmp / "bin").mkdir()
        (self.tmp / "run").mkdir(mode=0o700)
        for name, body in (("hyprctl", HYPRCTL), ("browser", BROWSER)):
            (self.tmp / "bin" / name).write_text(f"#!{sys.executable}\n{body}")
            (self.tmp / "bin" / name).chmod(0o755)
        self.state = {"clients": [client("0x5500aa000001", "Terminal", "shell", 1), client("0x5500aa000002", "Editor", "notes", 2)],
                      "monitors": [{"id": 0, "name": "DP-9", "focused": True, "activeWorkspace": {"id": 1, "name": "1"}}],
                      "workspaces": [{"id": 1, "name": "1", "monitor": "DP-9", "windows": 1}],
                      "activewindow": {"address": "0x5500aa000001"}, "activeworkspace": {"id": 1, "name": "1"}}
        self.save()
        self.configure()
        self.env = {"HOME": str(self.tmp), "XDG_RUNTIME_DIR": str(self.tmp / "run"), "WI_CONFIG": str(self.tmp / "config.json"),
                    "PATH": str(self.tmp / "bin"), "HYPRLAND_INSTANCE_SIGNATURE": "synthetic",
                    "FAKE_STATE": str(self.tmp / "state.json"), "FAKE_LOG": str(self.tmp / "log")}
        # The browser is run to its end instead of detached, so its window is there at the first look.
        for p in (mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(desk, "OPEN_WAIT", 0.0), mock.patch.object(deskwork, "SETTLE", (0, 0)),
                  mock.patch.object(desk, "launch", lambda argv: subprocess.run(argv, check=True))):
            p.start()
            self.addCleanup(p.stop)

    def configure(self, **keys):
        (self.tmp / "config.json").write_text(json.dumps({"desk_browser": ["browser"], "desk_browser_new_window": ["browser", "--new-window"], **keys}))

    def save(self):
        (self.tmp / "state.json").write_text(json.dumps(self.state))

    def live(self):
        self.state = json.loads((self.tmp / "state.json").read_text())
        return {c["address"]: c["workspace"]["name"] for c in self.state["clients"]}

    def edit(self, change):
        self.live()
        change(self.state)
        self.save()

    def log(self, clear=True):
        path = self.tmp / "log"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        if clear:
            path.unlink(missing_ok=True)
        return lines

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = main(["desk", *argv])
        return code, out.getvalue(), err.getvalue()

    def tool(self, arguments, session=None, server=None):
        params = {"name": "desk_act", "arguments": arguments, **({"_meta": {deskwork.META: session}} if session else {})}
        reply = (server or mcp.Server()).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})["result"]
        return reply["isError"], reply["content"][0]["text"]

    def open(self, title=None, session=None, at=None):
        """One page opened by the assistant; returns the new window's address."""
        before = set(self.live())
        with mock.patch.dict(os.environ, {"FAKE_TITLE": title} if title else {}), mock.patch.object(deskwork, "clock", lambda: at or 1000.0 + len(before)):
            failed, text = self.tool({"action": "open", "url": "https://example.org/page"}, session)
        self.assertFalse(failed, text)
        (address,) = set(self.live()) - before
        self.log()
        return address


class Placement(Base):
    def test_an_open_always_lands_on_the_work_workspace_whatever_the_model_passes(self):
        for n, extra in enumerate(({}, {"workspace": "1"}, {"workspace": 1, "follow": True}, {"monitor": "DP-9", "follow": True})):
            failed, text = self.tool({"action": "open", "url": f"https://example.org/{n}", **extra}, "ses_a1")
            self.assertFalse(failed, text)
            self.assertIn(f"moved its window to the {WORK} workspace", text)
            self.assertEqual(self.log(), [["browser", "--new-window", f"https://example.org/{n}"],
                                          ["movetoworkspacesilent", f"name:{WORK},address:{NEW}{n + 2:02x}"]])       # no focus, no switch
        self.assertEqual(self.live()["0x5500aa000001"], "1")
        self.assertEqual(self.state["activewindow"], {"address": "0x5500aa000001"})
        self.assertEqual([(w["session"], w["sent"]) for w in deskwork.entries()], [("ses_a1", False)] * 4)

    def test_the_schema_no_longer_offers_placement_for_an_open(self):
        tool = next(t for t in mcp.Server().listing() if t["name"] == "desk_act")
        self.assertEqual(mcp.DESK_FIELDS["open"], ("url",))
        self.assertNotIn("new_window", tool["inputSchema"]["properties"])
        self.assertIn("url only", tool["description"])
        failed, text = self.tool({"action": "open", "url": "https://example.org/", "new_window": False})
        self.assertTrue(failed)
        self.assertIn("Unknown argument", text)
        self.assertEqual(self.log(), [])

    def test_the_command_line_keeps_its_flags_and_background_means_the_work_workspace(self):
        self.assertEqual(self.cli("open", "https://example.org/a", "--background")[0], 0)
        self.assertEqual(self.cli("open", "https://example.org/b", "--workspace", "4", "--new-window", "--follow")[0], 0)
        self.assertEqual([c[:2] for c in self.log() if c[0] != "browser"], [["movetoworkspacesilent", f"name:{WORK},address:{NEW}02"],
                                                                           ["movetoworkspace", f"4,address:{NEW}03"]])
        self.assertEqual([w["address"] for w in deskwork.entries()], [NEW + "02"])          # only the assistant's workspace is recorded

    def test_workspace_names_are_validated_before_anything_starts(self):
        for name, arg in (("special:quiet", "special:quiet"), ("7", "7"), ("side_desk", "name:side_desk")):
            self.assertEqual(desk.background_arg({"desk_work_workspace": name})[0], arg)
        self.assertEqual(desk.background_arg({})[0], "name:" + WORK)
        for bad in ("a,address:0x1", "a b", "special:", "x" * 33, "a;b", "name:x", "$(id)", ["x"], ""):
            self.configure(desk_work_workspace=bad)
            self.assertEqual(config.load()["desk_work_workspace"], WORK, bad)
        for bad in ("a,address:0x1", "a b", "name:x", 7):
            for act in (lambda d: deskwork.open_page(d, "https://example.org/"), deskwork.send, deskwork.steal):
                with self.assertRaises(desk.WiError, msg=bad) as cm:
                    act(desk.Desk(cfg={"desk_work_workspace": bad}))
                self.assertEqual(cm.exception.code, "invalid_config")
        self.assertEqual(self.log(), [])


class Foreground(Base):
    def test_only_a_marked_errand_opens_in_front_and_only_while_the_config_allows(self):
        self.assertTrue(deskwork.allow_front("ses_errand1"))
        failed, text = self.tool({"action": "open", "url": "https://example.org/feed", "workspace": "9"}, "ses_errand1")
        self.assertEqual((failed, "in front of the user" in text), (False, True))
        self.assertEqual(self.log(), [["browser", "--new-window", "https://example.org/feed"], ["focuswindow", f"address:{NEW}02"]])
        self.assertEqual((self.live()[NEW + "02"], deskwork.entries()), ("1", []))          # where the user is; theirs, so not recorded
        for session in ("ses_other", None):                                                 # another conversation, or none named
            self.tool({"action": "open", "url": "https://example.org/x"}, session)
            self.assertEqual(self.log()[-1][0], "movetoworkspacesilent")
        self.configure(desk_foreground_errands=False)
        self.tool({"action": "open", "url": "https://example.org/y"}, "ses_errand1")
        self.assertEqual(self.log()[-1][0], "movetoworkspacesilent")

    def test_the_note_is_spent_by_a_few_opens_and_then_pages_go_to_the_work_workspace(self):
        self.assertTrue(deskwork.allow_front("ses_errand1"))
        for n in range(deskwork.FRONT_OPENS):
            self.assertIn("in front of the user", self.tool({"action": "open", "url": f"https://example.org/{n}"}, "ses_errand1")[1])
        self.assertEqual(json.loads((self.tmp / "run" / "wi" / deskwork.FRONT).read_text()), {})
        self.log()
        self.assertNotIn("in front", self.tool({"action": "open", "url": "https://example.org/more"}, "ses_errand1")[1])
        self.assertEqual(self.log()[-1][0], "movetoworkspacesilent")
        path = self.tmp / "run" / "wi" / deskwork.FRONT
        with mock.patch.object(deskwork, "clock", lambda: 1000.0):
            for value in ([1060.0, 99], [1060.0, 0], [1060.0, True], [1060.0, 1.5], [1060.0], 1060.0):      # a count nobody wrote
                path.write_text(json.dumps({"ses_x1": value}))
                self.assertFalse(deskwork.take_front("ses_x1", config.load()), value)

    def test_the_note_expires_and_is_bounded_and_private(self):
        with mock.patch.object(deskwork, "clock", lambda: 1000.0):
            for n in range(12):
                deskwork.allow_front(f"ses_{n}")
            self.assertTrue(deskwork.may_front("ses_11", config.load()))
        path = self.tmp / "run" / "wi" / deskwork.FRONT
        self.assertEqual((len(json.loads(path.read_text())), path.stat().st_mode & 0o777), (deskwork.MAX_FRONT, 0o600))
        with mock.patch.object(deskwork, "clock", lambda: 1000.0 + deskwork.FRONT_SECONDS + 1):
            self.assertFalse(deskwork.may_front("ses_11", config.load()))
        for bad in ("", "../x", "ses_a b", None, "x" * 200):
            self.assertFalse(deskwork.allow_front(bad))
        path.write_text(json.dumps({"ses_far": [9e18, 1], "ses_text": ["soon", 1], "ses_nan": [float("nan"), 1]}))
        for session in ("ses_far", "ses_text", "ses_nan"):
            self.assertFalse(deskwork.may_front(session, config.load()))
        self.assertEqual(deskwork.session_of({deskwork.META: "ses_ok1"}), "ses_ok1")
        for meta in (None, [], {}, {deskwork.META: 7}, {deskwork.META: "ses_a\nb"}, {"sessionID": "ses_ok1"}):
            self.assertEqual(deskwork.session_of(meta), "")

    def test_which_words_ask_to_see_something(self):
        for text in ("bring up my video feed", "Open the acme-api pull requests", "show me the weather page", "please pull up the docs",
                     "can you open example.org", "go to example.org", "Hey, show the dashboard"):
            self.assertTrue(deskwork.wants_front(text), text)
        for text in ("tile my windows", "move the terminal to workspace 3", "find the manual and open it in the background", "open the page in the background",
                     "reopen nothing", "showcase", "", "look up the opening hours"):
            self.assertFalse(deskwork.wants_front(text), text)

    def front(self, text, label="act", **keys):
        self.configure(**keys)
        client = mock.Mock()
        client.create.return_value = {"id": "ses_made1", "title": text}
        # A tool can run as soon as the engine receives the prompt, before send() returns.
        seen = []
        client.send.side_effect = lambda sid, *_: seen.append(deskwork.may_front(sid, config.load()))
        with mock.patch.object(chat.engine, "connect", return_value=client), mock.patch.object(chat, "detach") as opened:
            out = launcher.front(text, dict(os.environ), config.load(), router=lambda *a: {"route": label})
        self.assertEqual(out["session"], "ses_made1")
        self.assertEqual(opened.called, label == "chat")
        path = self.tmp / "run" / "wi" / deskwork.FRONT
        found = json.loads(path.read_text()) if path.exists() else {}
        path.unlink(missing_ok=True)
        self.assertEqual(seen, [bool(found)])
        return list(found)

    def test_the_launcher_marks_only_an_errand_that_asks_to_see_something(self):
        self.assertEqual(self.front("bring up my video feed"), ["ses_made1"])
        self.assertEqual(self.front("open the video feed in the background"), [])
        self.assertEqual(self.front("tile my windows"), [])                                 # an errand, but nothing to look at
        self.assertEqual(self.front("show me how much memory is free", "chat"), [])        # a conversation: read in the assistant
        self.assertEqual(self.front("bring up my video feed", desk_foreground_errands=False), [])
        self.assertTrue(config.load({"WI_CONFIG": "/nonexistent"})["desk_foreground_errands"])


class Taking(Base):
    def test_steal_walks_back_from_the_newest_and_the_record_shrinks(self):
        first, second, third = self.open(), self.open(session="ses_b2"), self.open()
        code, out, _ = self.cli("opened", "--json")
        rows = json.loads(out)["result"]["windows"]
        self.assertEqual([(r["address"], r["conversation"], r["workspace"], r["class"]) for r in rows],
                         [(third, "", WORK, "Browser"), (second, "ses_b2", WORK, "Browser"), (first, "", WORK, "Browser")])
        self.assertTrue(all(r["opened"] > 0 and r["title"] for r in rows))
        for address, left in ((third, [second, first]), (second, [first]), (first, [])):
            code, out, _ = self.cli("steal", "--json")
            self.assertEqual((code, [w["address"] for w in json.loads(out)["result"]["taken"]]), (0, [address]))
            self.assertEqual(self.log(), [["movetoworkspace", f"1,address:{address}"]])
            self.assertEqual([w["address"] for w in deskwork.entries()][::-1], left)
            self.assertEqual((self.live()[address], self.state["activewindow"]), ("1", {"address": address}))
        self.assertEqual(self.cli("steal"), (0, "The assistant has no windows to bring over\n", ""))
        self.assertEqual(self.log(), [])
        self.assertEqual(self.cli("close-opened")[1], "No windows opened by asks are open\n")      # what was taken is no longer closed
        self.assertEqual(self.log(), [])

    def test_focus_is_asked_for_again_when_the_move_did_not_keep_it(self):
        address = self.open()
        (self.tmp / "state.json.nofocus").touch()                                           # the window under the pointer keeps the focus
        self.assertEqual(self.cli("steal")[0], 0)
        self.assertEqual(self.log(), [["movetoworkspace", f"1,address:{address}"]] + [["focuswindow", "address:" + address]] * 2)

    def test_steal_one_window_by_address(self):
        first, second = self.open(), self.open()
        self.edit(lambda s: s["clients"].append(client("0x5500ee000001", "Viewer", "dragged over by hand", WORK)))
        for address in (first, "0x5500ee000001"):
            self.assertEqual(self.cli("steal", address)[0], 0)
            self.assertEqual(self.log(), [["movetoworkspace", f"1,address:{address}"]])
        self.assertEqual([w["address"] for w in deskwork.entries()], [second])
        self.assertEqual(self.cli("steal", "0x5500aa000002")[1], "The assistant has no windows to bring over\n")     # not the assistant's: left alone
        for bad in ("0x5500aa000002,1", "title:x", "$(id)"):
            self.assertEqual(self.cli("steal", bad)[0], 2)
        self.assertEqual(self.log(), [])

    def test_steal_all_brings_everything_and_focuses_the_newest(self):
        first, second = self.open(), self.open()
        self.edit(lambda s: s["clients"].append(client("0x5500ee000001", "Viewer", "dragged over by hand", WORK)))
        code, out, _ = self.cli("steal", "--all")
        self.assertEqual((code, out), (0, "Brought 3 windows to workspace 1\n"))
        self.assertEqual(self.log(), [["movetoworkspacesilent", f"1,address:{a}"] for a in (first, "0x5500ee000001")] + [["movetoworkspace", f"1,address:{second}"]])
        self.assertEqual(deskwork.entries(), [])

    def test_a_window_that_is_gone_or_whose_address_was_reused_is_skipped_and_forgotten(self):
        gone, reused, good = self.open(), self.open(), self.open(at=1.0)                    # the good one is the oldest
        def change(state):
            state["clients"] = [dict(c, **{"class": "Editor"}) if c["address"] == reused else c for c in state["clients"] if c["address"] != gone]
            state["clients"] = [dict(c, workspace={"id": 2, "name": "2"}) if c["address"] == reused else c for c in state["clients"]]
        self.edit(change)
        code, out, _ = self.cli("steal")
        self.assertEqual(code, 0)
        self.assertEqual(self.log(), [["movetoworkspace", f"1,address:{good}"]])
        self.assertEqual((deskwork.entries(), self.live()[reused]), ([], "2"))             # the other application's window never moved

    def test_a_window_the_user_moved_away_is_theirs_and_is_neither_pulled_back_nor_closed(self):
        moved, kept = self.open(), self.open(at=1.0)
        self.edit(lambda s: [c.update(workspace={"id": 3, "name": "3"}) for c in s["clients"] if c["address"] == moved])
        self.assertEqual(self.cli("steal", moved)[1], "The assistant has no windows to bring over\n")       # the dock's click names one
        self.assertEqual((self.log(), self.live()[moved], [w["address"] for w in deskwork.entries()]), ([], "3", [kept]))
        self.edit(lambda s: [c.update(workspace={"id": 3, "name": "3"}) for c in s["clients"] if c["address"] == kept])
        self.assertEqual(self.cli("close-opened")[1], "No windows opened by asks are open\n")
        self.assertEqual((self.log(), deskwork.entries(), sorted(self.live())[-2:]), ([], [], sorted([moved, kept])))

    def test_a_recycled_address_of_the_same_application_is_told_apart_by_place_and_process(self):
        def put(workspace, pid):
            self.edit(lambda s: s.update(clients=[c for c in s["clients"] if c["address"] != NEW + "09"] + [dict(client(NEW + "09", "Browser", "other", workspace), pid=pid)]))
        row = {"address": NEW + "09", "class": "Browser", "title": "page", "pid": 4141}
        deskwork.record(row)
        self.assertEqual(deskwork.entries()[0]["pid"], 4141)
        put(2, 4242)                                                                        # the same class, elsewhere: somebody else's window
        self.assertEqual(self.cli("steal")[1], "The assistant has no windows to bring over\n")
        self.assertEqual((self.log(), deskwork.entries(), self.live()[NEW + "09"]), ([], [], "2"))
        deskwork.record(row)
        put(WORK, 4242)                                                                     # on the assistant's workspace, another process
        code, out, _ = self.cli("close-opened", "--json")
        self.assertEqual(([w["address"] for w in json.loads(out)["result"]["skipped"]], self.log(), deskwork.entries()), ([NEW + "09"], [], []))
        ident = asks.begin("find the manual", "launcher")                                   # an ask may open on any workspace: the process decides
        for pid, moves in ((4242, []), (4141, [["movetoworkspace", f"1,address:{NEW}09"]])):
            put(2, pid)
            self.assertTrue(asks.add_window(ident, row))
            self.assertEqual(self.cli("steal")[0], 0)
            self.assertEqual(self.log(), moves)
            self.assertNotIn("windows", asks.entries()[0])
        put(2, 4141)
        self.assertTrue(asks.add_window(ident, dict(row, pid=None)))                        # no process recorded: nothing proves it
        self.assertEqual((self.cli("steal")[0], self.log()), (0, []))

    def test_send_leaves_the_assistant_app_and_hidden_workspaces_alone(self):
        for app, workspace in (("wi-assistant", "special:assistant"), ("wi-assistant", 1), ("Terminal", "special:scratch")):
            def change(s):
                s["clients"].append(client("0x5500ff000001", app, "t", workspace))
                s["activewindow"] = {"address": "0x5500ff000001"}
            self.edit(change)
            code, _, err = self.cli("send")
            self.assertEqual((code, "stay where they are" in err, self.log(), deskwork.entries()), (1, True, [], []), (app, workspace))
            self.edit(lambda s: s["clients"].pop())

    def test_a_window_already_on_this_workspace_is_dropped_without_moving(self):
        address = self.open()
        self.edit(lambda s: [c.update(workspace=s["activeworkspace"]) for c in s["clients"] if c["address"] == address])
        self.assertEqual(self.cli("steal")[1], "The assistant has no windows to bring over\n")
        self.assertEqual((self.log(), deskwork.entries()), ([], []))

    def test_steal_from_the_work_workspace_itself_and_from_a_named_one(self):
        address = self.open()
        self.edit(lambda s: s.update(activeworkspace={"id": -1337, "name": WORK}))
        code, _, err = self.cli("steal")
        self.assertEqual((code, "already here" in err, self.log()), (1, True, []))
        self.edit(lambda s: s.update(activeworkspace={"id": -1338, "name": "side_desk"}))
        self.assertEqual(self.cli("steal")[0], 0)
        self.assertEqual(self.log()[0], ["movetoworkspace", f"name:side_desk,address:{address}"])
        self.open()
        self.edit(lambda s: s.update(activeworkspace={"id": -1339, "name": "x,address:0x1"}))
        code, _, err = self.cli("steal")
        self.assertEqual((code, "cannot be named" in err, self.log()), (1, True, []))

    def test_an_ask_window_is_taken_too_and_leaves_the_ask(self):
        ident = asks.begin("find the manual", "launcher")
        with mock.patch.dict(os.environ, {"WI_ASK_ID": ident}):
            self.assertEqual(self.cli("open", "https://example.org/m", "--background")[0], 0)
        self.assertEqual((len(asks.entries()[0]["windows"]), deskwork.entries()), (1, []))
        self.assertEqual(self.cli("steal")[0], 0)
        self.assertNotIn("windows", asks.entries()[0])

    def test_send_parks_the_focused_window_silently_and_it_comes_back_first_but_is_never_closed(self):
        opened = self.open()
        code, out, _ = self.cli("send")
        self.assertEqual((code, out), (0, f"Sent Terminal · “shell” to the {WORK} workspace\n"))
        self.assertEqual(self.log(), [["movetoworkspacesilent", f"name:{WORK},address:0x5500aa000001"]])
        self.assertEqual([(w["address"], w["sent"]) for w in deskwork.entries()], [(opened, False), ("0x5500aa000001", True)])
        code, _, err = self.cli("send")
        self.assertEqual((code, "already on" in err, self.log()), (1, True, []))
        code, out, _ = self.cli("close-opened", "--json")
        self.assertEqual([w["address"] for w in json.loads(out)["result"]["closed"]], [opened])
        self.assertEqual(self.log(), [["closewindow", "address:" + opened]])
        self.assertEqual([w["address"] for w in deskwork.entries()], ["0x5500aa000001"])
        self.assertEqual(self.cli("steal")[1], "Brought Terminal · “shell” to workspace 1\n")
        self.edit(lambda s: s.update(activewindow={}))
        code, _, err = self.cli("send")
        self.assertEqual((code, "No window is focused" in err), (1, True))


class Record(Base):
    def test_hostile_titles_are_cleaned_in_the_record_the_listing_and_the_messages(self):
        address = self.open(title=HOSTILE * 9)
        (entry,) = deskwork.entries()
        self.assertTrue(len(entry["title"]) <= 120 and not any(c in entry["title"] for c in "\n\x1b\x07"))
        for argv in (("opened",), ("opened", "--json"), ("steal",)):
            code, out, err = self.cli(*argv)
            self.assertEqual(code, 0)
            self.assertFalse(any(c in out + err for c in "\x1b\x07"), argv)
        self.assertEqual(len(self.cli("steal", "--json")[1].splitlines()) > 0, True)
        self.assertEqual(self.log()[0], ["movetoworkspace", f"1,address:{address}"])
        self.assertFalse((Path.cwd() / "pwned").exists())

    def test_the_record_is_bounded_private_and_survives_damage(self):
        row = {"address": "0x1", "class": "Browser", "title": "t"}
        for n in range(deskwork.MAX_WINDOWS + 10):
            deskwork.record(dict(row, address=f"0x{n + 1:x}"), {"session": "ses_a1" if n % 2 else "../x"})
        found = deskwork.entries()
        self.assertEqual((len(found), found[-1]["address"], {w["session"] for w in found}), (deskwork.MAX_WINDOWS, "0x22", {"", "ses_a1"}))
        deskwork.record(dict(row, address="0x22"), None)                                   # again: once, as the newest
        self.assertEqual(len([w for w in deskwork.entries() if w["address"] == "0x22"]), 1)
        path = self.tmp / "run" / "wi" / deskwork.WINDOWS
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for damage in ("{", "[1, {\"address\": \"0x1; id\"}, {\"address\": 7}]", json.dumps({"address": "0x1"})):
            path.write_text(damage)
            self.assertEqual(deskwork.entries(), [])
        self.assertTrue(deskwork.record(row))
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/nonexistent"}):
            self.assertEqual((deskwork.record(row), deskwork.entries(), deskwork.allow_front("ses_a1")), (False, [], False))


if __name__ == "__main__":
    unittest.main()
