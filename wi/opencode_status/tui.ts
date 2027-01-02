import { Plugin } from "@opencode/plugin/tui"
import { spawnSync } from "node:child_process"

// TUI only. Read the visible session's cached status, never its messages.
export default Plugin.define({
  id: "wi.agent-status",
  setup({ options, data, location, ui }) {
    const { TMUX, TMUX_PANE } = process.env
    if (options.pid !== process.pid || !TMUX || !/^%[0-9]+$/.test(TMUX_PANE ?? "")) return

    let previous = ""
    function publish(state) {
      if (state === previous) return
      const result = spawnSync(options.tmux, ["-N", "set-option", "-pt", TMUX_PANE, "@wi_agent_state", state],
        { stdio: "ignore", timeout: 500, env: { TMUX } })
      if (result.status === 0) previous = state
    }

    let completed
    const current = () => {
      const route = ui.router.current()
      return route.type === "session" ? route.sessionID : undefined
    }
    const succeeded = data.on("session.execution.succeeded", ({data}) => {
      if (data.sessionID === current()) completed = data.sessionID
    })
    const started = data.on("session.execution.started", ({data}) => {
      if (data.sessionID === completed) completed = undefined
    })
    const timer = setInterval(() => {
      try {
        const id = current()
        if (id !== completed) completed = undefined
        if (!id) return publish("")
        const { session } = data
        const waiting = session.permission.list(id)?.length ||
          session.form.list(id, location ?? data.location.default())?.length
        const status = session.status(id)
        publish(waiting ? "waiting" : status === "busy" || status === "retry" ? "working" :
          status === "idle" && completed === id ? "done" : "")
      } catch {
        publish("")
      }
    }, 500)
    return () => {
      clearInterval(timer)
      started()
      succeeded()
      publish("")
    }
  },
})
