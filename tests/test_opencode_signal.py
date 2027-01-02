"""OpenCode turn status with synthetic UI metadata, no server or user profile."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from wi import opencode_signal


class OpenCodeSignal(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / "tmux").touch(mode=0o700)
        self.env = dict(HOME=str(self.home), PATH=str(self.home), TMUX="socket,1,0", TMUX_PANE="%1")
        self.key = "OPENCODE_CLI_CONFIG_CONTENT"

    def test_inline_cli_only_for_this_launch(self):
        before = self.env.copy()
        opencode_signal.configure(self.env)
        config = json.loads(self.env.pop(self.key))
        self.assertEqual(self.env, before)
        plugin, = config["plugins"]
        self.assertTrue((Path(plugin["package"]) / "tui.ts").is_file())
        self.assertEqual(plugin["options"], {"tmux": str(self.home / "tmux"), "pid": os.getpid()})
        self.assertFalse((self.home / ".config").exists())

    def test_preserves_user_configuration_and_skips_unverified_launches(self):
        for var, value in ((self.key, '{"plugins":["./custom"]}'), ("OPENCODE_CONFIG_DIR", "/other"),
                           ("TMUX", ""), ("TMUX_PANE", "%1;"), ("PATH", ""), ("XDG_CONFIG_HOME", ".")):
            env = {**self.env, var: value}
            opencode_signal.configure(env)
            self.assertEqual(env, {**self.env, var: value})
        for base in (self.home / ".config", self.home / "custom"):
            folder = base / "opencode"
            folder.mkdir(parents=True)
            for name in ("cli.json", "cli.jsonc", "tui.json"):
                # Even an unreadable file must prevent an inline override.
                (folder / name).symlink_to(self.home / "missing")
                opencode_signal.configure(self.env)
                self.assertNotIn(self.key, self.env)
                (folder / name).unlink()
            self.env["XDG_CONFIG_HOME"] = str(self.home / "custom")

    @unittest.skipUnless(shutil.which("node"), "optional JS test runner unavailable")
    def test_visible_session_only_and_no_messages(self):
        opencode_signal.configure(self.env)
        plugin, = json.loads(self.env[self.key])["plugins"]
        source = (Path(plugin["package"]) / "tui.ts").read_text()
        # Replace just the host bindings. No real timer or command is run.
        script = """
          const Plugin = {define: p => p}, events = {}, writes = []
          let tick, id = "a", status = "idle", permission = [], forms = []
          const setInterval = fn => {tick = fn}, clearInterval = () => {}
          function spawnSync(binary, args, options) {
            writes.push([binary, args, Object.keys(options.env)])
            return {status: 0}
          }
        """ + source[source.index("export default"):].replace("export default", "const plugin =") + """
          const ctx = {
            options: {pid: process.pid + 1, tmux: "/fake/tmux"},
            ui: {router: {current: () => id ? {type: "session", sessionID: id} : {type: "home"}}},
            location: {},
            data: {
              on: (kind, fn) => {events[kind] = fn; return () => {}},
              session: {status: () => status, permission: {list: () => permission}, form: {list: () => forms}}
            }
          }
          plugin.setup(ctx)
          if (tick) throw Error("nested CLI inherited plugin")
          ctx.options.pid = process.pid
          const stop = plugin.setup(ctx)
          const notify = (event, sessionID = id) => events["session.execution." + event]({data: {sessionID}})
          tick()
          notify("succeeded", "b"); tick()
          status = "busy"; tick(); tick()
          permission = [{}]; tick()
          permission = []; forms = [{}]; tick()
          forms = []; status = "retry"; tick()
          status = "idle"; tick()
          notify("succeeded"); tick()
          notify("started"); tick()
          notify("succeeded"); tick()
          id = "b"; tick()
          id = "a"; tick()
          status = "unknown"; tick()
          status = "busy"; tick()
          stop()
          console.log(JSON.stringify(writes))
        """
        result = subprocess.run([shutil.which("node"), "-"], input=script, env=self.env,
                                capture_output=True, text=True, timeout=5, check=True)
        self.assertEqual(json.loads(result.stdout), [
            ["/fake/tmux", ["-N", "set-option", "-pt", "%1", "@wi_agent_state", state], ["TMUX"]]
            for state in ("working", "waiting", "working", "", "done", "", "done", "", "working", "")
        ])
