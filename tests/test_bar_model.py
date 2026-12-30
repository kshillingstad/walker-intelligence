"""Exercise the bar without GTK, a running engine or a live desktop."""
import json
import subprocess
import unittest
from unittest.mock import patch

from panel import bar_model as bar


def reply(data):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(data).encode())


class BarActivity(unittest.TestCase):
    def test_popup_places_agents_before_recent_chats_and_ignores_untrusted_titles(self):
        ref = "%3:" + "a" * 16
        item = {"provider": "claude", "ref": ref, "state": "alert", "title": "private"}
        data = {"agents": [item, None, dict(item, ref="--version"), dict(item, provider="shell")],
                "items": [{"state": "recent", "session": "ses_a"}, {"state": "waiting", "session": "ses_b"}]}
        self.assertEqual(list(bar.activity_rows(data)), [
            ("waiting", "Chat", "session", "ses_b"),
            ("alert", "Claude Code · Pane %3", "agent", ref),
            ("recent", "Chat", "session", "ses_a")])

    def test_terminal_bells_and_failed_exits_are_not_chat_approvals(self):
        rows = [{"state": state} for state in ("open", "alert", "failed", "exited")]
        with patch.object(bar.tmux_agents, "activity", return_value=rows) as query:
            result = bar.snapshot({"LD_PRELOAD": "bar-only"})
        query.assert_called_once_with({})
        self.assertEqual((result["agent_count"], result["agent_alerts"]), (3, 2))
        self.assertEqual((result["active"], result["running"], result["waiting"]), ([], 0, 0))

    def test_idle_without_hyprland_or_engine(self):
        with patch.object(subprocess, "Popen") as spawn:
            self.assertEqual(bar.snapshot({}), {"active": [], "running": 0, "waiting": 0, "more": 0,
                                                "workspace": False, "windows": 0})
            spawn.assert_not_called()

    def test_only_live_session_links_with_approval_first_and_overflow(self):
        data = {"/api/permission/request": [{"id": "per_y", "sessionID": "ses_4"}],
                "/api/session?order=desc&limit=12": [
                    {"id": f"ses_{i}", "title": f"Job {i}", "time": {"updated": i * 1000}} for i in range(6)
                ]}

        def probe(env, wait, collect):
            collect(lambda path, kind: data[path], {"ses_1", "ses_2", "ses_3", "ses_4"})

        with patch.object(bar.asks, "_probe_engine", probe), patch.object(bar.asks, "running", return_value=1):
            result = bar.snapshot({})
        self.assertEqual(result["active"], [
            {"session": "ses_4", "state": "waiting", "title": "Job 4", "kind": "chat"},
            {"session": "ses_3", "state": "running", "title": "Job 3", "kind": "chat"},
            {"session": "ses_2", "state": "running", "title": "Job 2", "kind": "chat"},
        ])
        self.assertEqual((result["waiting"], result["running"], result["more"]), (1, 4, 2))

    def test_recent_chat_does_not_replace_an_active_errand(self):
        job = {"session": "ses_job", "kind": "errand", "title": "Check calendar", "state": "running"}
        old = dict(job, session="ses_old", state="recent")
        with patch.object(bar.asks, "engine_activity", return_value=(1, 0, [job, old])):
            self.assertEqual(bar.snapshot({})["active"], [job])

    def test_workspace_uses_focused_workspace_and_mapped_clients(self):
        env = {"HYPRLAND_INSTANCE_SIGNATURE": "mock", "WI_WORKSPACE": "tasks", "LD_PRELOAD": "bar-only"}
        task = {"workspace": {"name": "tasks"}, "mapped": True}
        clients = [task, dict(task, mapped=False), {"workspace": {"name": "other"}}, None, {"workspace": None}]
        with patch.object(subprocess, "run", side_effect=[reply({"name": "tasks"}), reply(clients)]) as query:
            result = bar.snapshot(env)
        self.assertEqual((result["workspace"], result["windows"]), (True, 1))
        for call, command in zip(query.call_args_list, ("activeworkspace", "clients"), strict=True):
            self.assertEqual(call.args[0], ["hyprctl", "-j", command])
            self.assertLessEqual(call.kwargs["timeout"], 0.5)
            self.assertNotIn("LD_PRELOAD", call.kwargs["env"])

    def test_missing_or_stalled_hyprland_preserves_available_data(self):
        env = {"HYPRLAND_INSTANCE_SIGNATURE": "mock"}
        with patch.object(subprocess, "run", side_effect=[reply({"name": "assistant-work"}),
                                                         subprocess.TimeoutExpired("hyprctl", 0.25)]):
            result = bar.snapshot(env)
            self.assertEqual((result["workspace"], result["windows"]), (True, 0))
        with patch.object(subprocess, "run", side_effect=[FileNotFoundError(), reply({})]):
            self.assertEqual(bar.snapshot(env), bar.snapshot({}))


class BarLaunch(unittest.TestCase):
    def test_helpers_use_only_fixed_arguments_and_their_own_gtk_environment(self):
        env = {"PATH": "/bin", "WI_ACTIVITY": "/path with spaces/popup", "LD_PRELOAD": "shim",
               "GI_TYPELIB_PATH": "bar", "PYTHONPATH": "bar", "WAYLAND_DISPLAY": "wayland-1"}
        with patch.object(subprocess, "Popen") as spawn, patch.object(bar, "Thread"):
            for action, session, argv in [
                ("activity", None, [env["WI_ACTIVITY"]]),
                ("workspace", None, ["assistant-work"]),
                ("chat", None, ["assistant-toggle"]),
                ("session", "ses_Foo.b-3", ["assistant-open", "ses_Foo.b-3"]),
                ("agent", "%3:abcdef0123456789", ["wi", "tmux", "open", "%3:abcdef0123456789"]),
            ]:
                self.assertTrue(bar.launch(action, session, env))
                self.assertEqual(spawn.call_args.args[0], argv)
                kwargs = spawn.call_args.kwargs
                self.assertEqual(kwargs["env"], {"PATH": "/bin", "WI_ACTIVITY": env["WI_ACTIVITY"],
                                                 "WAYLAND_DISPLAY": "wayland-1"})
                self.assertTrue(kwargs["start_new_session"])
                self.assertFalse(kwargs.get("shell"))
        self.assertIn("LD_PRELOAD", env)

    def test_only_the_activity_popup_receives_the_clicked_output(self):
        env = {"WI_ACTIVITY": "/bin/popup"}
        with patch.object(subprocess, "Popen") as spawn, patch.object(bar, "Thread"):
            self.assertTrue(bar.launch("activity", env=env, monitor="DP-2", inset=242))
            self.assertEqual(spawn.call_args.kwargs["env"]["WI_ACTIVITY_MONITOR"], "DP-2")
            self.assertEqual(spawn.call_args.kwargs["env"]["WI_ACTIVITY_INSET"], "242")
            self.assertTrue(bar.launch("workspace", env=env, monitor="DP-1"))
            self.assertNotIn("WI_ACTIVITY_MONITOR", spawn.call_args.kwargs["env"])
            self.assertNotIn("WI_ACTIVITY_MONITOR", env)

    def test_missing_or_relative_activity_path_opens_the_assistant(self):
        with patch.object(subprocess, "Popen") as spawn, patch.object(bar, "Thread"):
            for env in ({}, {"WI_ACTIVITY": "./popup; pwd"}):
                self.assertTrue(bar.launch("activity", env=env))
                self.assertEqual(spawn.call_args.args[0], ["assistant-open"])

    def test_invalid_links_and_unavailable_commands(self):
        with patch.object(subprocess, "Popen", side_effect=FileNotFoundError()) as spawn:
            for value in ("--image=foo", "ses_a; touch bad", "ses_a/../z", "ses" + "a" * 81, None, 7):
                self.assertFalse(bar.launch("session", value, {}))
                self.assertFalse(bar.launch("agent", value, {}))
            self.assertFalse(bar.launch("anything", env={}))
            spawn.assert_not_called()
            self.assertFalse(bar.launch("workspace", env={}))


if __name__ == "__main__":
    unittest.main()
