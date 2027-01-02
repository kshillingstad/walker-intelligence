"""Offline demo conversations and a stand-in engine shared by unit tests and the optional GTK self-test."""
import math
import os
from pathlib import Path
import queue
import struct
import threading
import time
import zlib

from panel.assistant_model import HANDOFF, PLACES, folder_argv, one_line, open_argv, split_sent
from wi import engine
from wi.result import USAGE, WiError


def png(path, w=96, h=64):
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in (40 + x * 180 // w, 70 + y * 150 // h, 150)) for y in range(h))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


ANSWER = """Two containers publish ports & **one** is *local only*:

- `web` on 8080 <b>not bold</b>
- `cache` on 6379 </span>

```sh
docker ps --format '{{.Names}}  {{.Ports}}' | sort
```
"""


def fake_models():
    """Made-up models: a default, one whose label tries markup and control characters, and one that is not installed."""
    model = lambda name, label, **more: {"name": name, "id": name + "-32k", "label": label, "default": False, "available": True, "note": "", **more}
    return [model("example:9b", "Example", default=True, efforts=["none", "medium"]),
            model("lab/other:9b", "Other <b>lab</b>\x1b[31m\nmodel", efforts=["low", "medium", "high"]),
            model("absent:1b", "absent:1b", available=False, note="not installed")]


def fake_work_models():
    """Made-up work models: the local one, and a remote one whose label tries markup."""
    return [{"name": f"{engine.PROVIDER}/example:9b", "label": "Example", "remote": False, "default": True, "available": True},
            {"name": "cloud/strong-1", "label": "Strong <i>one</i>", "remote": True, "default": False, "available": True}]


def fake_work(args):
    """A work request as the engine describes one (see wi.engine.Client.permission), over the made-up work models."""
    args = args if isinstance(args, dict) else {}
    listed = fake_work_models()
    chosen = next((m for m in listed if args.get("model") in (None, "", m["name"])), {"name": str(args.get("model")), "label": "unknown model", "remote": True})
    return {"task": str(args.get("task") or ""), "directory": str(args.get("directory") or ""), "files": list(args.get("files") or []), "model": chosen["name"],
            "label": chosen["label"], "remote": chosen["remote"], "network": "open" if chosen["remote"] else "model", "hosts": [],
            "warning": "This run shares this computer's network." if chosen["remote"] else ""}


class FakeClient:
    """wi.engine.Client's surface over made-up conversations: for the self-test, and for looking at the window with no model."""

    def __init__(self, folder, now=None, delay=0.03):
        self.folder, self.delay, self.calls, self.queue, self.count = Path(folder), delay, [], queue.Queue(), 0
        self.generation, self.confirmed, self.live = 0, set(), 0       # which "server" this is; remote requests the owner confirmed; readers of the stream
        now = time.time() if now is None else now
        png(self.folder / "made.png", 240, 160)
        ago = lambda days: now - days * 86400 - 60

        self.offered = fake_models()
        first, other = self.offered[0], self.offered[1]

        def chat(n, title, days, preview, kind="chat", running=False, model=first):
            return {"id": f"ses_fake{n}", "title": title, "updated": ago(days), "preview": preview, "running": running, "directory": "/tmp/example", "kind": kind,
                    "model": model["name"], "model_label": model["label"], "remote": False}
        self.chat = chat
        self.listing = [chat(1, "Which containers publish ports", 0, "Two containers publish ports & one is local only", running=True),
                        chat(2, "Bring up the video feed", 0, "Opened the subscriptions page on the left monitor.", "errand"),
                        chat(3, "Why is the fan loud", 1, "The GPU is at 91% because a render is running."),
                        chat(4, "Read this screenshot", 3, "It shows a failed build: the linker could not find libexample.", model=other),
                        chat(5, "Tidy the workspaces", 20, "Moved the terminal to workspace 2.", "errand"),
                        chat(6, "Notes on the old router", 70, "The admin page is on port 8443.")]
        self.hidden = [chat(7, "Docker volumes from last year", 400, "Three volumes were unused.")]
        user = lambda n, text: {"id": f"msg_u{n}", "role": "user", "time": now, "parts": [{"type": "text", "text": text}]}
        said = lambda n: {"id": f"msg_r{n}", "role": "assistant", "time": now, "finish": "stop", "tokens": {"input": 9, "output": 9}, "model": "example:9b",
                          "model_label": "Example", "parts": [{"type": "text", "text": f"Note {n}: the admin page is on port {8440 + n}.\n\nIt answers only on the wired side."}]}
        tool = lambda ident, name, args, status="completed", output="": {"type": "tool", "id": ident, "name": name, "input": args, "status": status, "output": output, "error": ""}
        self.threads = {"ses_fake1": [
            user(1, "which containers publish ports?"),
            {"id": "msg_a1", "role": "assistant", "time": now, "finish": "stop", "tokens": {"input": 1040, "output": 80}, "model": "example:9b", "model_label": "Example", "parts": [
                tool("call_1", "wi_query", "operation=docker.ports", output="NAME   PORTS\nweb    0.0.0.0:8080->80/tcp\ncache  127.0.0.1:6379->6379/tcp"),
                {"type": "text", "text": ANSWER}]},
            user(2, "draw a lighthouse at dusk"),
            {"id": "msg_a2", "role": "assistant", "time": now, "finish": "stop", "tokens": {"input": 1300, "output": 20}, "model": "example:9b", "model_label": "Example", "parts": [
                tool("call_2", "wi_image", "prompt=a lighthouse at dusk", output="Saved made.png\nfast, 240×160, 6.1 s, seed 7"),
                {"type": "image", "path": str(self.folder / "made.png"), "mime": "image/png", "name": "made.png", "source": "tool", "reason": ""},
                {"type": "text", "text": "Here it is."}]},
            user(3, "now go to workspace 2"),
            {"id": "msg_a3", "role": "assistant", "time": now, "finish": "", "tokens": {"input": 0, "output": 0}, "model": "example:9b", "model_label": "Example", "parts": [
                tool("call_3", "wi_desk_act", "action=go, workspace=2", "running")]}]}
        self.threads["ses_fake6"] = [m for n in range(12) for m in (user(100 + n, f"router question {n}"), said(n))]       # long enough to scroll
        self.asked = [{"id": "per_fake1", "session": "ses_fake1", "tool": "wi_desk_act", "input": "action=go, workspace=2",
                       "args": {"action": "go", "workspace": "2"}, "call": "call_3", "message": "msg_a3"}]

    def find(self, ident):
        for s in self.listing + self.hidden:
            if s["id"] == ident:
                return s
        raise WiError("not_found", "That conversation no longer exists.", "", USAGE)

    def sessions(self, limit=50, search=""):
        self.calls.append(("sessions", search))
        pool = self.listing + self.hidden if search else self.listing
        return [dict(s) for s in sorted(pool, key=lambda s: -s["updated"]) if search.casefold() in s["title"].casefold()][:limit]

    def get(self, ident):
        return dict(self.find(ident))

    def running(self):
        return [s["id"] for s in self.listing if s["running"]]

    def messages(self, ident):
        self.find(ident)
        return [{**m, "parts": [dict(p) for p in m["parts"]]} for m in self.threads.get(ident, [])]

    def permissions(self, ident=None):
        return [dict(p) for p in self.asked if ident in (None, p["session"])]

    def models(self):
        return [dict(m) for m in self.offered]

    def chosen(self, name):
        found = next((m for m in self.offered if name in (None, m["name"])), None)
        if not found or not found["available"]:
            raise WiError("agent_unavailable", f"The model {name} is not installed.", "", USAGE)
        return {"model": found["name"], "model_label": found["label"]}

    def switch_model(self, ident, name):
        self.find(ident).update(self.chosen(name))
        self.find(ident).pop("effort", None)
        self.calls.append(("switch", ident, name))
        return self.chosen(name)

    def set_effort(self, ident, effort):
        self.find(ident)["effort"] = effort
        self.calls.append(("effort", ident, effort))
        return {"effort": effort}

    def create(self, text, agent="assistant", directory=None, kind="chat", model=None, *, image_only=False, effort=""):
        if image_only:
            self.calls.append(("image_only", True))
        self.count += 1
        made = {"id": f"ses_made{self.count}", "title": engine.title_of(text), "updated": time.time(), "preview": "", "running": False, "directory": "/tmp/example", "kind": kind,
                "remote": False, **self.chosen(model)}
        if effort:
            made["effort"] = effort
        self.listing.insert(0, made)
        self.threads[made["id"]] = []
        self.calls.append(("create", text, made["model"]))
        self.queue.put({"type": "session", "session": made["id"], "what": "created"})
        return dict(made)

    def send(self, ident, text, files=(), extra=""):
        """Answer in pieces, the way the engine streams: running, a step, deltas, the whole part, idle. Words in the
        hand-off form ("Use the work tool…") are answered as a model would: by asking to use the work tool."""
        session = self.find(ident)
        self.calls.append(("send", ident, text, tuple(files)))
        if extra:
            self.calls.append(("extra", extra))
        self.count += 1
        mid, reply = f"msg_made{self.count}", f"You said **{text}**.\n\n1. First\n2. Second"
        self.threads.setdefault(ident, []).append({"id": f"msg_said{self.count}", "role": "user", "time": time.time(), "parts": [{"type": "text", "text": text + extra}]})
        _, docs, name = split_sent(text + extra)
        if name and text.startswith(HANDOFF.format(name=name)):
            self.queue.put({"type": "session", "session": ident, "what": "prompt"})
            self.ask(ident, "wi_work", {"task": text[len(HANDOFF.format(name=name)):], "files": [d["path"] for d in docs if not d["inline"]], "model": name})
            return f"msg_said{self.count}"

        looked = {"type": "tool", "id": f"call_look{self.count}", "name": "wi_desk_list", "input": "what=windows", "status": "completed",
                  "output": "ADDRESS  CLASS\n0x1      example", "error": ""} if text.startswith("look") else None

        def work():
            session["running"] = True
            for event in [{"type": "session", "what": "prompt"}, {"type": "running"}, {"type": "step", "message": mid}]:
                self.queue.put({**event, "session": ident})
            if looked:                                          # a tool step first, as a real turn has: called, then done
                self.queue.put({"type": "part", "session": ident, "message": mid, "ordinal": None, "part": {**looked, "status": "running", "output": ""}})
                time.sleep(self.delay * 4)
                self.queue.put({"type": "part", "session": ident, "message": mid, "ordinal": None, "part": {k: v for k, v in looked.items() if k != "input"}})
            for at in range(0, len(reply), 6):
                time.sleep(self.delay)
                self.queue.put({"type": "delta", "session": ident, "message": mid, "ordinal": 0, "kind": "text", "text": reply[at:at + 6]})
            self.threads[ident].append({"id": mid, "role": "assistant", "time": time.time(), "finish": "stop", "tokens": {"input": 9, "output": 9},
                                        "model": session["model"], "model_label": session["model_label"],
                                        "parts": ([looked] if looked else []) + [{"type": "text", "text": reply}]})
            session.update(running=False, preview=engine.title_of(reply), updated=time.time())
            self.queue.put({"type": "part", "session": ident, "message": mid, "ordinal": 0, "part": {"type": "text", "text": reply}})
            self.queue.put({"type": "idle", "session": ident, "outcome": "succeeded", "error": ""})
        threading.Thread(target=work, daemon=True).start()
        return f"msg_said{self.count}"

    def ask(self, ident, tool, args):
        """The model asks to use a tool: a running step in a new answer, and a request that waits. Returns the request's id."""
        self.count += 1
        n, shown = self.count, engine.summary(args)
        self.threads.setdefault(ident, []).append({"id": f"msg_ask{n}", "role": "assistant", "time": time.time(), "finish": "", "tokens": {"input": 0, "output": 0},
                                    "model": self.find(ident)["model"], "model_label": self.find(ident)["model_label"],
                                    "parts": [{"type": "tool", "id": f"call_ask{n}", "name": tool, "input": shown, "status": "running", "output": "", "error": ""}]})
        asked = {"id": f"per_ask{n}", "session": ident, "tool": tool, "input": shown, "args": args, "call": f"call_ask{n}", "message": f"msg_ask{n}",
                 **({"work": fake_work(args)} if tool == engine.WORK_TOOL else {})}
        if tool == "tmux_build" and args.get("ref") == "%3:0123456789abcdef":
            asked["tmux"] = {**args, "session_ref": "$1:fedcba9876543210", "pane": "%3", "name": "ws-1", "cwd": "/work/example"}
        self.asked.append(asked)
        self.find(ident)["running"] = True
        for event in ({"type": "running"}, {"type": "part", "message": asked["message"], "ordinal": None, "part": dict(self.threads[ident][-1]["parts"][0])},
                      {"type": "permission", **asked}):
            self.queue.put({"session": ident, **event})
        return asked["id"]

    def reply_permission(self, ident, request, allow, message=""):
        """Answer a request. A work request that is allowed "runs": a remote one only when confirm_remote was called for
        it first (otherwise the tool refuses, as the real one does), and what it wrote is a chart and a table. A work
        request refused with a note is asked again for this device, as a model told to would."""
        self.calls.append(("reply", request, allow))
        if message:
            self.calls.append(("note", request, message))
        asked = next((p for p in self.asked if p["id"] == request), None)
        if not asked:
            raise WiError("not_found", "That request is no longer waiting.", "", USAGE)
        self.asked.remove(asked)
        message_, more = next(m for m in self.threads[ident] if any(p.get("id") == asked["call"] for p in m["parts"])), []
        part = next(p for p in message_["parts"] if p.get("id") == asked["call"])
        part.update(status="completed" if allow is True else "error", output="Switched to workspace 2" if allow is True else "",
                    error="" if allow is True else "The user declined this tool call")
        work = asked.get("work")
        if work and allow is True and work["remote"] and request not in self.confirmed:
            part.update(status="error", output="", error=f"Not sent: {work['label']} is a remote model, and sending this off this device needs the user's explicit confirmation.")
        elif work and allow is True:
            out = self.folder / "wi-work" / f"run{self.count}"
            out.mkdir(parents=True, exist_ok=True)
            png(out / "chart.png", 180, 120)
            (out / "summary.csv").write_text("month,total\nJanuary,12\nFebruary,30\n")
            part.update(output=f"Ran on {work['label']} ({'REMOTE: left this device' if work['remote'] else 'this device'}) in 2.5 s\nThe total is 42.",
                        ran=f"Ran on {work['label']} ({'REMOTE: left this device' if work['remote'] else 'this device'}) in 2.5 s", remote=work["remote"],
                        remote_label=work["label"] if work["remote"] else "", steps=["Wrote sum.py", "Ran python sum.py"], folder=str(out),
                        files=[str(out / "chart.png"), str(out / "summary.csv")])
            more = [{"type": "image", "path": str(self.folder / "made.png"), "mime": "image/png", "name": "chart.png", "source": "tool", "reason": ""},
                    {"type": "text", "text": "The total is **42**; the chart is in the output folder."}]
            message_["parts"] += more
            message_["finish"] = "stop"
            self.find(ident)["remote"] = self.find(ident)["remote"] or work["remote"]
        self.find(ident)["running"] = False
        self.queue.put({"type": "permission_replied", "session": ident, "id": request, "allowed": allow is True})
        for p in [part] + more:
            self.queue.put({"type": "part", "session": ident, "message": asked["message"], "ordinal": 0 if p["type"] == "text" else None,
                            "part": {k: v for k, v in p.items() if k != "input"}})
        if work and allow is not True and message:
            return self.ask(ident, "wi_work", {**asked["args"], "model": fake_work_models()[0]["name"]})
        self.queue.put({"type": "idle", "session": ident, "outcome": "succeeded" if allow is True else "interrupted", "error": ""})

    def confirm_tmux(self, ident, request, target, connected):
        if not connected() or not any(p["id"] == request and p["session"] == ident and p.get("tmux") == target for p in self.asked):
            raise WiError("not_found", "The request changed.")
        self.calls.append(("tmux", ident, request))
        self.reply_permission(ident, request, True)

    def confirm_remote(self, ident, request):
        """The owner's click on “Send to …”: recorded for this one request, which is then allowed."""
        self.calls.append(("confirm", request))
        asked = next((p for p in self.asked if p["id"] == request and p["tool"] == engine.WORK_TOOL), None)
        if not asked:
            raise WiError("invalid_argument", "That request is not waiting, or is not a work request.", "", USAGE)
        self.confirmed.add(request)
        self.reply_permission(ident, request, True)
        return dict(asked)

    def image_turn(self, ident, prompt, preset=None, size=None, ref=None, strength=None, check=None, progress=None,
                   seed=None, cancel=None, *, steps=None, check_model=None, enhance=False, prompt_model=None,
                   lora=None, lora_strength=None):
        """A picture made directly, the way the engine records one: the user's message with the picture, then wi's
        question and the model's verdict ("mismatch" when the words say blue: the stand-in picture never is)."""
        session, progress = self.find(ident), progress or (lambda text: None)
        self.calls.append(("image", ident, prompt, preset, size, ref, strength))
        self.calls.append(("image_options", check, steps))
        if enhance:
            self.calls.append(("enhance", prompt_model, prompt))
        if check:
            self.calls.append(("check_model", check_model))
        if seed is not None:
            self.calls.append(("seed", seed))
        for step in ("Loading the model…", "Step 1 of 2", "Step 2 of 2"):
            progress(step)
            if (cancel or threading.Event()).wait(self.delay * 4):
                raise WiError("image_failed", "The image was stopped before it was finished.")
        self.count += 1
        n, path = self.count, self.folder / f"direct{self.count}.png"
        png(path, 200, 200)
        direct = {"preset": preset or "fast", "size": size or "square", "seed": n if seed is None else seed, "seconds": 0.4, "strength": strength, "unused_words": None,
                  "path": str(path), "reference": ref or "", "had_reference": bool(ref)}
        if enhance:
            direct["rendered_prompt"] = prompt + "\nSoft side lighting."
        if lora:
            self.calls.append(("lora", lora, lora_strength))
            direct.update(lora=lora, lora_strength=lora_strength, lora_label="Ink")
        if steps is not None:
            direct["steps"] = steps
        self.threads[ident].append({"id": f"msg_pic{n}", "role": "user", "time": time.time(), "direct": direct, "parts": [
            {"type": "text", "text": prompt}, {"type": "image", "path": str(path), "mime": "image/png", "name": path.name, "source": "user", "reason": ""}]})
        self.queue.put({"type": "session", "session": ident, "what": "prompt"})
        out = {"session": ident, "path": str(path), "prompt": prompt, "preset": direct["preset"], "seed": direct["seed"], "check": None}
        if check is not False:
            progress("Checking the picture…")
            mid, said = f"msg_ver{n}", "VERDICT: " + ("mismatch - nothing in the picture is blue" if "blue" in prompt else "match - everything asked for is there")
            self.threads[ident].append({"id": f"msg_chk{n}", "role": "user", "time": time.time(), "check": True, "parts": [{"type": "text", "text": "Check the attached picture…"}]})
            session["running"] = True
            for event in ({"type": "running"}, {"type": "step", "message": mid}, {"type": "delta", "message": mid, "ordinal": 0, "kind": "text", "text": said[:12]}):
                self.queue.put({"session": ident, **event})
            time.sleep(self.delay * 4)
            self.threads[ident].append({"id": mid, "role": "assistant", "time": time.time(), "finish": "stop", "tokens": {"input": 9, "output": 9},
                                        "model": session["model"], "model_label": session["model_label"], "parts": [{"type": "text", "text": said}]})
            session.update(running=False, updated=time.time())
            self.queue.put({"type": "part", "session": ident, "message": mid, "ordinal": 0, "part": {"type": "text", "text": said}})
            self.queue.put({"type": "idle", "session": ident, "outcome": "succeeded", "error": ""})
            out["check"] = engine.verdict(said)
        return out

    def abort(self, ident):
        self.calls.append(("abort", ident))
        self.find(ident)["running"] = False
        self.queue.put({"type": "idle", "session": ident, "outcome": "interrupted", "error": ""})

    def rename(self, ident, title):
        self.calls.append(("rename", ident, title))
        self.find(ident)["title"] = engine.title_of(title)
        self.queue.put({"type": "session", "session": ident, "what": "renamed"})

    def delete(self, ident):
        self.calls.append(("delete", ident))
        self.listing.remove(self.find(ident))
        self.queue.put({"type": "session", "session": ident, "what": "deleted"})

    def events(self, callback):
        self.live += 1
        try:
            callback({"type": "sync", "running": self.running(), "permissions": self.permissions()})
            while (event := self.queue.get()) is not None:
                callback(event)
        finally:
            self.live -= 1

    def close(self):
        self.queue.put(None)


class FakeEngine:
    """Engine's surface with a FakeClient behind it. `up` False shows the window's "not running" state first."""

    def __init__(self, folder, up=True, approval="ask"):
        self.folder, self.up, self.client, self.is_paused, self.heard, self.mode = Path(folder), up, None, False, [], approval
        self.reviewing, self.probes = False, 0
        # Focus mode as config.load would give it, and the recording the fake microphone is making (see voice): the
        # self-test sets `elsewhere` to a mode for a recording someone else started, or `ends` to the note of one that
        # stops by itself.
        self.focus, self.stop_on_pause, self.elsewhere, self.ends, self.recording, self.note = False, 0.0, None, None, None, ""
        self.named = None
        self.agents_enabled = False
        self.archived_agents = set()
        self.agents = [{"title": "Claude Code", "detail": "Session 1 · Window 3 · %4", "state": "waiting", "ref": "%4:" + "a" * 16},
                       {"title": "Codex", "detail": "Session 2 · Window 1 · %7", "state": "working", "ref": "%7:" + "c" * 16}]
        self.image_options = {"image_check": True, "image_shape": "auto", "image_preset": None,
                              "image_enhance": True, "prompt_model": None}
        PLACES.update(work=str(self.folder / "wi-work"), pictures=str(self.folder))

    def show_agents(self):
        return self.agents_enabled

    def set_show_agents(self, on):
        self.agents_enabled = on
        return True

    def terminal_agents(self):
        self.heard.append("list-agents")
        return list(self.agents)

    def open_agent(self, ref):
        self.heard.append(("open-agent", ref))

    def attach_agent(self, ref):
        self.heard.append(("open-agent", ref))

    def agent_projects(self):
        return [("example", "/work/example"), ("website", "/work/website")]

    def start_agent(self, provider, directory):
        self.heard.append(("start-agent", provider, directory))
        return "%9:" + "a" * 16

    def agent_sessions(self):
        self.heard.append("saved-agents")
        sessions = [
            dict(provider="codex", title="Fix the preview build", directory="/work/website",
                 id="00000001-1234-4000-8000-000000000001", updated=1766085600),
            dict(provider="claude", title="Plan the desktop release", directory="/work/example",
                 id="00000002-1234-4000-8000-000000000002", updated=1765980000),
            dict(provider="codex", title="Add keyboard shortcuts", directory="/work/example",
                 id="00000003-1234-4000-8000-000000000003", updated=1765770000),
        ]
        return [s for s in sessions if (s["provider"], s["id"], s["directory"]) not in self.archived_agents]

    def archive_agent(self, provider, ident, directory):
        self.heard.append(("archive-agent", provider, ident, directory))
        self.archived_agents.add((provider, ident, directory))

    def resume_agent(self, provider, ident, directory):
        self.heard.append(("resume-agent", provider, ident, directory))
        return "%10:" + "b" * 16

    def paused(self):
        return self.is_paused

    def limit(self):
        return 4 * 1024 * 1024

    def running(self):
        self.probes += 1
        return self.up

    def connect(self, *, image_only=False):
        self.up = True
        self.client = self.client or FakeClient(self.folder)
        return self.client

    def cache(self):
        return self.folder

    def models(self):
        return fake_models()

    # The fake recording, in seconds since it began: starting until sound arrives, then speech, then quiet, so a
    # stop-on-pause of half a second ends it by about two seconds in.
    SOUND, SILENCE = 0.2, 1.0

    def voice(self, action, ident=None):
        """wi.voice's answers, shaped as start, finish, cancel and status give them (status names the current recording's
        id); a cancel with an id ends only that recording, and `named` keeps the last id asked for. "status" is polled
        several times a second, so it is not kept in `heard`."""
        idle = {"state": "idle", "mode": "", "seconds": 0, "note": ""}
        now, held = time.monotonic(), self.recording
        if action == "status":
            if not held:
                return {**idle, "note": self.note}                # as wi.voice, the reason stays until the next start
            if held["since"] is None:                           # someone else's recording: the fake only knows it runs
                return {**idle, "state": "listening", "mode": held["mode"], "id": held["id"]}
            if self.ends:                                       # it ended without the window (the time limit, no microphone)
                self.recording, self.note = None, self.ends
                return {**idle, "note": self.note}
            age = now - held["since"]
            if age < self.SOUND:
                return {**idle, "state": "starting", "mode": "print", "id": held["id"]}
            speech = age < self.SILENCE
            return {**idle, "state": "listening", "mode": "print", "seconds": int(age), "id": held["id"],
                    "level": round(0.35 + 0.3 * abs(math.sin(age * 9)), 3) if speech else 0.02,
                    "quiet": 0.0 if speech else round(age - self.SILENCE, 2)}
        self.heard.append(action)
        if action == "start":
            if held or self.elsewhere:
                self.recording = held or {"since": None, "mode": self.elsewhere, "id": os.urandom(4).hex()}
                return {"state": "listening", "mode": self.recording["mode"], "max_seconds": 30, "already": True, "id": self.recording["id"]}
            self.recording, self.note = {"since": now, "mode": "print", "id": os.urandom(4).hex()}, ""
            return {"state": "starting", "mode": "print", "max_seconds": 30, "id": self.recording["id"]}
        if action == "cancel":
            self.named = ident
            if ident is not None and (held or {}).get("id") != ident:
                return {"state": "idle", "cancelled": False}
        self.recording = None
        if action == "cancel":
            return {"state": "idle", "cancelled": held is not None}
        return {"text": "what is on workspace two", "then": held["mode"] if held else "print", "cancelled": False, "note": ""}

    def focus_settings(self):
        return {"focus": self.focus is True, "stop_on_pause": float(self.stop_on_pause)}

    def comfy(self):
        self.heard.append("comfy")
        return "ComfyUI is running."

    def presets(self):
        return {"names": ["fast", "quality", "sketch"], "default": "fast",
                "loras": {"fast": [{"id": "a" * 16, "label": "Ink", "strength": 0.8, "trigger": "ink lines"}]},
                "labels": {"fast": "FLUX.1 Schnell · Fast", "quality": "FLUX.1 Dev · Quality"},
                "steps": {"fast": 4, "quality": 20}, "reference_steps": {"fast": 8, "quality": 20},
                "strength": {"fast": 0.75, "quality": 0.8, "sketch": None}}

    def image_settings(self):
        return dict(self.image_options)

    def preview_prompt(self, text, preset, **options):
        self.heard.append(("preview", text, preset, options["model"], options["mode"]))
        return text + "\nSoft side lighting."

    def set_image_settings(self, changes):
        self.image_options.update(changes)
        return True

    def approval(self):
        return self.mode

    def set_approval(self, mode):
        self.heard.append(("approval", mode))
        self.mode = mode
        return True

    def review(self):
        return self.reviewing

    def set_review(self, on):
        self.heard.append(("review", on))
        self.reviewing = on is True
        return True

    def identity(self, client=None):
        """The made-up server `client` talks to, or the one on record (which need not be answering: see running)."""
        found = client or self.client
        return found.generation if found else None

    def restart(self):
        """The engine restarted by something else: the old stream just ends, and the new server holds one more conversation."""
        old, self.client = self.client, FakeClient(self.folder)
        self.client.generation = (old.generation if old else 0) + 1
        # The window retains resolved permissions across reconnects. Like the
        # real engine, never reuse their IDs for new requests.
        if old:
            self.client.count = old.count
        self.client.listing.insert(0, {**self.client.chat(8, "Asked while the window looked away", 0, "It was answered by the new engine."), "updated": time.time()})
        if old:
            old.queue.put(None)

    def work_models(self):
        return fake_work_models()

    def capabilities(self):
        return {"models": fake_models(), "work_models": fake_work_models(), "approval": self.mode, "browser": True,
                "presets": [{"name": n, "reference": v is not None, "default": n == "fast"} for n, v in self.presets()["strength"].items()],
                "tools": [{"name": "wi_query", "about": "Run a read-only system query", "effect": "allow"},
                          {"name": "wi_desk_act", "about": "Focus or move a window, or open <b>a page</b>", "effect": "ask"},
                          {"name": "wi_image", "about": "Generate an image and save it", "effect": "ask"},
                          {"name": "wi_work", "about": "Hand a task to a sandboxed coding agent", "effect": "ask"},
                          {"name": "browser_read", "about": "Text of a tab", "effect": "allow"}, {"name": "browser_type", "about": "Fill a field", "effect": "ask"}],
                "places": {"conversations": str(self.folder / "engine"), "pictures": str(self.folder), "work": str(self.folder / "wi-work")}}

    def home(self):
        return str(self.folder)

    def readable(self, path):
        if not path.startswith(str(self.folder) + "/"):
            raise ValueError(f"“{one_line(os.path.basename(path), 60)}” is outside the folders work may read.")
        return path

    def own_picture(self, path):
        return path

    def launch(self, kind, path):
        argv = open_argv(path) if kind == "open" else folder_argv(path)
        self.heard.append(tuple(argv))
        return argv
