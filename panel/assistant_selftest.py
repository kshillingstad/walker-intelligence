"""Drive the GTK window with the demo backend. Run with WI_ASSISTANT_SELFTEST=1 or hidden."""
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

from gi.repository import Gdk, GLib, Gtk

from panel import assistant_demo as demo
from panel import assistant_model as model
from wi.result import WiError


def selftest(app, win, backend, shot):
    """Each `yield condition, name` waits until the condition holds; a check that fails ends the run with exit 1."""
    count = [0]

    def check(ok, what):
        count[0] += 1
        if not ok:
            raise AssertionError(what)

    def kinds():
        return [item["kind"] for item, _ in win.drawn]

    def drawn(kind, n=0):
        return [w for item, w in win.drawn if item["kind"] == kind][n]

    def calls(name):
        return [c for c in backend.client.calls if c[0] == name]

    def refuse(*_):
        raise WiError("engine_busy", "The engine is busy.")

    def widgets():
        return {item["key"]: w for item, w in win.drawn}

    def kept(before):
        """Every widget that was drawn before is still the same widget: nothing was made again."""
        now = widgets()
        return all(now.get(key) is w for key, w in before.items())

    def later(seconds=0.25):
        began = []
        return lambda: time.monotonic() - began[0] > seconds if began else began.append(time.monotonic())

    def ask(tool, **args):
        return backend.client.ask(win.current, tool, args)

    def completed_step(request):
        # The banner and busy flag update on engine events. The corresponding
        # row can arrive on the next redraw, after a concurrent denial.
        p = win.perms.items.get(request)
        if p:
            step = widgets().get(f"{p['message']}:tool:{p['call']}")
            if step and step.item["status"] == "completed" and kinds()[-1] == "again":
                return step

    class Absent:                                             # a card that is not drawn yet: nothing of it is visible
        row = card = line = always = property(lambda self: self)
        state = ""

        def get_visible(self):
            return False

    def card_of(request):
        return next((w for item, w in win.drawn if item["kind"] == "permission" and item["id"] == request), Absent())

    def focused_on(card):
        return win.win.get_focus() in (card.deny, card.allow, card.always)

    def script():
        yield lambda: win.state == "down" and win.start.get_visible(), "the engine is shown as stopped"
        check(win.pages.get_visible_child_name() == "empty", "the blank pane comes first")
        agents = win.agents
        yield lambda: agents.toggle.get_sensitive(), "the agent preference is ready"
        check(not agents.toggle.get_active() and "list-agents" not in backend.heard,
              "the sidebar does not discover agents until enabled")
        agents.toggle.set_active(True)
        yield lambda: backend.agents_enabled and agents.rows and agents.rows[0], "shows third-party agents separately"
        agents.list.get_first_child().emit("clicked")
        yield lambda: ("open-agent", backend.agents[0]["ref"]) in backend.heard and not agents.opening, "opens the chosen pane"
        view = agents.central
        check(win.workspace.get_visible_child_name() == "agent" and view.badge.get_text() == "Needs input"
              and win.list.is_ancestor(agents.section.get_next_sibling()), "the chosen terminal opens above the composer")
        check(not win.key(None, Gdk.KEY_a, 0, Gdk.ModifierType.ALT_MASK), "terminal keystrokes never approve hidden requests")
        view.hide.emit("clicked")
        check(not view.bar.get_visible() and view.restore.get_visible(), "the terminal toolbar folds away")
        view.restore.emit("clicked")
        view.pop.emit("clicked")
        check(agents.windows[view.ref] is view and not agents.active and win.workspace.get_visible_child_name() == "chat",
              "a separate terminal window leaves the chat usable")
        agents.add.emit("clicked")
        launch = agents.dialog
        yield lambda: launch and len(launch.folders) == 3, "loads local projects on demand"
        check(not launch.start.get_sensitive(), "no implicit project handoff")
        launch.projects.set_selected(2)
        launch.provider.set_selected(2)
        check(launch.path.get_text() == "/work/website" and launch.start.get_sensitive(), "shows the exact project path")
        launch.start.emit("clicked")
        yield lambda: ("open-agent", "%9:" + "a" * 16) in backend.heard, "opens the newly launched agent"
        check(("start-agent", "claude", "/work/website") in backend.heard and not agents.dialog and not win.current,
              "the CLI starts in its own folder and does not create a WI chat")
        yield lambda: not agents.opening, "the terminal was focused"
        agents.add.emit("clicked")
        launch = agents.dialog
        check("saved-agents" not in backend.heard, "the new chat form does not read session history")
        launch.pages.set_visible_child_name("resume")
        saved = launch.saved
        yield lambda: len(saved.items) == 3, "the Resume tab finds local Codex and Claude sessions"
        check(not launch.start.get_sensitive(), "the picker needs an explicit choice")
        saved.results.select_row(saved.results.get_row_at_index(0))
        saved.search.set_text("no match")
        check(not saved.selection() and not launch.start.get_sensitive(), "filtering clears a hidden selection")
        saved.search.set_text("EXAMPLE")
        saved.providers.set_selected(2)
        check(saved.results.get_row_at_index(1) is None, "project and provider filters combine")
        saved.results.select_row(saved.results.get_row_at_index(0))
        check(launch.directory == "/work/example" and launch.start.get_label() == "Resume session",
              "resume uses the selected session's own directory")
        launch.start.emit("clicked")
        yield lambda: ("open-agent", "%10:" + "b" * 16) in backend.heard, "opens the resumed terminal"
        check(("resume-agent", "claude", "00000002-1234-4000-8000-000000000002", "/work/example") in backend.heard
              and not agents.dialog and not win.current, "resumes only the requested session and leaves WI chat alone")
        yield lambda: not agents.opening, "the resumed terminal is ready"
        agents.add.emit("clicked")
        launch = agents.dialog
        check(not launch.archive.get_visible(), "New does not offer an archive action")
        launch.pages.set_visible_child_name("resume")
        saved = launch.saved
        yield lambda: len(saved.items) == 3, "Resume still lists the local sessions"
        check(launch.archive.get_visible() and not launch.archive.get_sensitive(), "archive requires a selection")
        saved.results.select_row(saved.results.get_row_at_index(0))
        item = saved.selection()
        target = (item["provider"], item["id"], item["directory"])
        launch.archive.emit("clicked")
        check(launch.archiving == target and "Codex" in launch.archive_heading.get_text()
              and item["title"] == launch.archive_target.get_text() and item["id"] in launch.archive_details.get_text()
              and item["directory"] in launch.archive_details.get_text() and "child" in launch.archive_scope.get_text(),
              "confirmation names the provider, session, project and child-thread scope")
        launch.keep.emit("clicked")
        check(not backend.archived_agents and not launch.archiving and launch.body.get_visible_child_name() == "picker",
              "canceling an archive keeps the original session")
        launch.archive.emit("clicked")
        launch.confirm.emit("clicked")
        yield lambda: len(saved.items) == 2, "confirmation refreshes the list after archiving"
        check(backend.archived_agents == {target} and ("archive-agent", *target) in backend.heard
              and item not in saved.items and not launch.archive.get_sensitive(),
              "only the confirmed agent was archived and no replacement was selected")
        launch.close()
        agents.toggle.set_active(False)
        yield lambda: not backend.agents_enabled and not agents.scroll.get_visible(), "agent list can be hidden"
        check(not agents.windows and not agents.active and not agents.section.get_visible(), "opt-out closes all terminal views")
        win.start.emit("clicked")
        yield lambda: win.state == "up" and len(win.rows()) == 6, "the list fills after Start"
        rows = win.rows()
        heads = [r.heading.get_label() for r in rows if getattr(r, "heading", None)]
        check(heads[:2] == ["Today", "Yesterday"] and "Previous 30 days" in heads and len(heads) == 5, f"date groups: {heads}")
        check(rows[0].spinning and not rows[1].spinning, "only the working conversation spins")
        check(rows[0].tags == ["asks"] and rows[1].tags == ["errand"] and rows[2].tags == [], "tags on rows")
        yield lambda: list(win.picks) == ["example:9b", "lab/other:9b", "absent:1b"], "the model menu lists the configured models"
        hostile = "Other <b>lab</b> model"
        check(win.picker.get_visible() and win.picker.get_label() == "Example", "the input row names the default model")
        check(win.picks["lab/other:9b"].get_label() == hostile, f"a model's label is shown literally: {win.picks['lab/other:9b'].get_label()!r}")
        check(win.picks["absent:1b"].get_label().endswith("not installed") and not win.picks["absent:1b"].get_sensitive()
              and win.picks["example:9b"].get_sensitive(), "a model that is not installed is greyed")
        yield lambda: win.rows()[3].tags == [hostile], "only a conversation on another model carries its tag"

        win.buffer.set_text("Main draft")
        win.actions(rows[2], rows[2].session)
        win.popup["detach"].emit("clicked")
        child = win.popouts[0]
        yield lambda: child.convo.loaded and child.settings_loaded, "new window loads one existing chat"
        child.buffer.set_text("Separate draft")
        settings_event = {"type": "part", "session": child.current, "message": "msg_settings",
                          "part": {"type": "tool", "id": "call_settings", "name": "wi_image_settings",
                                   "status": "completed", "settings": {"preset": "fast", "size": "ultrawide", "seed": 0,
                                                                        "lora": "a" * 16, "lora_strength": 0.65,
                                                                        "steps": 7, "enhance": False, "local_check": False,
                                                                        "prompt_model": "example:9b"}}}
        win.event(settings_event, win.client)
        check(child.shape == "ultrawide" and child.preset == "fast" and child.steps.get_value_as_int() == 7
              and child.keep.get_active() and child.keep.get_sensitive() and child.seed == 0
              and not child.local_check and child.prompt.model == "example:9b"
              and child.style.recipe() == {"lora": "a" * 16, "lora_strength": 0.65} and not child.prompt.enabled,
              "chat tools change the live image controls, including seed zero")
        note = child.extra([])
        check('"size":"ultrawide"' in note and '"steps":7' in note and model.split_sent("Go" + note)[0] == "Go"
              and "ultrawide" not in win.extra([]) and win.shape != child.shape, "settings follow the owning chat only")
        win.event({**settings_event, "part": {**settings_event["part"], "settings": {"reset": True}}}, win.client)
        check(not child.keep.get_active() and not child.style.recipe() and child.shape != "ultrawide"
              and child.text() == "Separate draft", "chat reset preserves the draft and restores local defaults")
        check(child.current == rows[2].session["id"] and not child.sidebar.get_visible()
              and win.text() == "Main draft" and child.perms is win.perms and child.client is win.client,
              "independent drafts share a single engine and approval queue")
        win.open(child.current)
        check(not win.current and len(win.popouts) == 1 and child.text() == "Separate draft",
              "selecting a detached chat raises the existing window")
        child.key(None, Gdk.KEY_F11, 0, Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        check(not child.header.get_visible() and win.header.get_visible(), "toolbar is local to a window")
        child.show_header.emit("clicked")
        child.win.close()
        yield lambda: not win.popouts and child.closed, "closing a chat window leaves the engine running"
        check(win.client is backend.client and not win.closed and win.text() == "Main draft", "main draft survives closing a chat")
        win.buffer.set_text("")
        win.key(None, Gdk.KEY_N, 0, Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        check(len(win.popouts) == 1 and not win.popouts[0].current, "a second blank window opens without creating a session")
        win.popouts[0].win.close()
        win.open(rows[0].session["id"])
        yield lambda: win.pending, "the current chat has a request before moving"
        win.buffer.set_text("Move my draft")
        win.pop_out(rows[0].session)
        moved = win.popouts[0]
        yield lambda: moved.pending and moved.settings_loaded, "the approval stays with the moved chat"
        check(not win.pending and not win.text() and not win.current and moved.text() == "Move my draft",
              "the active draft and card have only one owner")
        win.answer(moved.pending.ident, True)
        check(win.perms.items[moved.pending.ident]["state"] == "waiting", "the wrong window cannot approve a request")
        moved.key_toolbar()
        check(moved.pending and moved.pending.row.get_visible(), "hiding the toolbar keeps the request accessible")
        moved.win.close()
        yield lambda: not win.popouts, "the original window can reopen a chat with an unanswered request"
        win.list.select_row(rows[0])
        yield lambda: kinds().count("user") == 3 and "permission" in kinds(), "the conversation opens"
        check(kinds() == ["user", "tool", "text", "again", "user", "tool", "image", "text", "again", "user", "tool", "permission"], f"items: {kinds()}")
        check(list(drawn("again").buttons) == ["lab/other:9b"], "ask again offers the other installed model only")
        answer = drawn("text")
        check([s["kind"] for s, _ in answer.drawn] == ["text", "code"], "an answer is text and a code block")
        shown = answer.drawn[0][1].get_text()
        check("<b>not bold</b>" in shown and "</span>" in shown and "**" not in shown and "ports & one" in shown, f"hostile text is shown literally: {shown!r}")
        block = answer.drawn[1][1]
        block.copy.emit("clicked")
        check(win.copied == block.full and win.copied.startswith("docker ps"), "Copy takes the code block")
        footer = drawn("again")
        footer.copy.emit("clicked")
        check(win.copied == demo.ANSWER and win.copy_notice.get_visible(), "Copy Markdown keeps the original formatting and fences")
        footer.code_rows.get_last_child().emit("clicked")
        check(win.copied == "cache", "the inline code menu copies the selected snippet without backticks")
        original = footer.item
        footer.update(dict(original, choices=[], stronger=None, markdown="Run `make check` now."))
        footer.code.emit("clicked")
        check(win.copied == "make check" and not footer.menu.get_visible(), "one snippet copies directly even with no other models")
        footer.update(original)
        tool = drawn("tool")
        check(tool.root.get_label() == "Ran query docker.ports" and tool.detail is None, "a tool is one line until opened")
        tool.root.set_expanded(True)
        check("8080" in tool.got.get_text() and "docker.ports" in tool.asked.get_text(), "an opened tool shows input and output")
        yield lambda: drawn("image").buttons, "the picture is decoded off the main loop and then shown"
        picture = drawn("image")
        check(list(picture.buttons) == ["folder", "path", "viewer", "comfy"], "picture buttons")
        before_picture = picture.item
        picture.update(dict(before_picture, prompt="", rendered_prompt="", details=""))
        check(not picture.run.get_visible(), "a picture without a recorded prompt has no empty expander")
        picture.update(dict(picture.item, prompt="Lighthouse <b>at dusk</b>", details="FLUX.1 Schnell\nSeed 7"))
        picture.run.set_expanded(True)
        picture.copy_prompt.emit("clicked")
        check(picture.run.get_visible() and picture.run.get_label() == "Run details and prompt"
              and win.copied == "Lighthouse <b>at dusk</b>", "a late tool prompt is shown and copied as plain text")
        picture.update(dict(picture.item, rendered_prompt="Lighthouse\nDusk", details="Wide\nSeed 7"))
        picture.copy_prompt.emit("clicked")
        check(picture.run.get_expanded() and picture.run.get_label() == "Run details and enhanced prompt"
              and picture.details.get_text() == "Wide\nSeed 7" and win.copied == "Lighthouse\nDusk",
              "a late result refreshes the details and copied text without collapsing the prompt")
        picture.run.set_expanded(False)
        picture.update(before_picture)
        picture.enlarge.emit("clicked")
        yield lambda: win.preview.fit.get_paintable(), "a click opens the original on the same surface"
        check(not win.on_screen(win.current) and not win.over.get_child().get_sensitive(), "the chat under a preview is not actionable")
        win.key(None, Gdk.KEY_a, 0, Gdk.ModifierType.ALT_MASK)
        check(not calls("reply"), "an approval shortcut cannot answer a hidden card")
        win.preview.zoom.emit("clicked")
        check(win.preview.scroll.get_visible() and win.preview.zoom.get_label() == "Fit", "1:1 can scroll an image larger than the window")
        clipboard = win.entry.get_clipboard()

        def has_png():
            # A GTK-only texture can paste inside WI while other apps see an empty clipboard.
            return list(clipboard.get_formats().get_mime_types()) == ["image/png"]

        win.preview.copy.emit("clicked")
        yield lambda: has_png() and win.preview.status.get_text() == "Image copied", "Copy image offers PNG to desktop apps"
        win.copy("before shortcut")
        win.key(None, Gdk.KEY_c, 0, Gdk.ModifierType.CONTROL_MASK)
        yield has_png, "Ctrl+C replaces text with the same image format"
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(not win.preview.picture and win.preview.fit.get_paintable() is None and win.preview.actual.get_paintable() is None
              and win.over.get_child().get_sensitive(), "Escape releases both full-size views and returns to the chat")
        win.entry.emit("paste-clipboard")
        yield lambda: win.chips and not win.pasting, "the copied PNG pastes after the preview closes"
        check(model.picture_size(win.chips[0]["path"]) == (240, 160), "the pasted image keeps its original dimensions")
        win.unattach(win.chips[0])
        picture.copy_button.emit("clicked")
        win.copy("newer text")
        yield lambda: win.image_clipboard.pending is None, "a superseded image copy finishes"
        check(not has_png() and win.copied == "newer text", "a pending image cannot overwrite a newer copy")
        picture.copy_button.emit("clicked")
        yield lambda: has_png() and win.copy_notice.get_text() == "Image copied", "Copy image on the inline card"
        from panel import pictures
        selected, launched = [], []

        class Viewer:
            def launch(self, files, context):
                launched.append([f.get_path() for f in files])
                return True

        def lookup(mime, uris):
            selected.append((mime, uris))
            return Viewer()

        sample = backend.folder / "view #1 (test).png"
        demo.png(sample)
        replacement = backend.folder / "replaced.png"
        demo.png(replacement)
        for browser in (True, False):
            pictures.open_external({"saved": str(replacement), "path": str(sample)}, browser, lookup)
        check(selected == [("text/html", True), ("image/png", False)] and launched == [[str(sample)]] * 2,
              "the browser and viewer get the displayed file even when a different saved path exists")
        bad = sample.with_suffix(".html")
        demo.png(bad)
        try:
            pictures.open_external({"path": str(bad)}, True, lookup)
            check(False, "an HTML file with image bytes was launched")
        except WiError:
            check(len(launched) == 2, "reject a mismatched extension before handing off a file")
        check(picture.caption.get_text() == "fast preset" and picture.caption.get_visible(), "a picture the model made names its preset")
        picture.buttons["path"].emit("clicked")
        check(win.copied.endswith("made.png"), "Copy path")
        picture.buttons["comfy"].emit("clicked")
        yield lambda: "comfy" in backend.heard, "Open ComfyUI is asked of the backend"
        picture.buttons["folder"].emit("clicked")
        yield lambda: backend.heard[-1] == ("nautilus", "--select", str(backend.folder / "made.png")), "Open folder selects the picture in its folder"
        card = drawn("permission")
        check(card.what.get_text() == "Go to workspace 2" and card.row.get_visible(), "the request in plain words")
        check(drawn("tool", 2).root.get_label() == "Waiting for your answer" and win.stop.get_visible() and not calls("reply"), "nothing ran yet")
        yield later(), "the card has had its chance to take the focus"
        check(not focused_on(card), "a card never takes the focus")

        # What the user has open, typed, attached and selected survives a card that arrives in the middle, a streamed
        # chunk, a refresh of the list and the re-read when the turn ends.
        before, row, were = widgets(), win.list.get_selected_row(), win.rows()
        win.buffer.set_text("half a sentence")
        win.attach_file(str(backend.folder / "made.png"))
        yield lambda: [c["name"] for c in win.chips] == ["made.png"], "a picture is attached while a card waits"
        late = {"session": "ses_fake1", "tool": "wi_desk_act", "input": "action=focus, selector=app:example", "args": {"action": "focus", "selector": "app:example"}}
        win.event({"type": "permission", **late, "id": "per_late", "call": "call_1", "message": "msg_a1"}, win.client)     # about the first step: lands mid-way
        win.event({"type": "delta", "session": "ses_fake1", "message": "msg_a3", "ordinal": 0, "kind": "text", "text": "Going"}, win.client)
        win.refresh()
        yield lambda: kinds()[:3] == ["user", "tool", "permission"] and kinds()[-1] == "text", "a card arrives for an earlier step, and a chunk streams"
        yield later(), "the list is read again"
        check(kept(before) and len(win.drawn) == len(before) + 2, "nothing drawn before was made again")
        check(tool.root.get_expanded() and "8080" in tool.got.get_text(), "the opened step is still open")
        check(win.text() == "half a sentence" and [c["name"] for c in win.chips] == ["made.png"], "typed words and the attachment are still there")
        check(win.list.get_selected_row() is row and all(a is b for a, b in zip(were, win.rows())) and len(win.rows()) == len(were), "the list kept its rows and its selection")
        check(not focused_on(card) and not focused_on(card_of("per_late")), "typing keeps the focus")
        win.answer("per_late", True)                              # the fake engine never heard of it
        yield lambda: card_of("per_late").state == "gone", "a request the engine no longer knows stops asking"
        check(not card_of("per_late").row.get_visible() and len(win.perms.waiting()) == 1, "its buttons are gone")

        check(win.key(None, Gdk.KEY_a, 0, Gdk.ModifierType.ALT_MASK) is True, "Alt+A allows the waiting card from the input")
        yield lambda: card.state == "allowed" and not win.busy(), "the request is allowed"
        check(calls("reply") == [("reply", "per_late", True), ("reply", "per_fake1", True)], "one answer was sent for it")
        check(drawn("tool", 2).root.get_label() == "Changed the desktop: go" and not card.row.get_visible() and not win.stop.get_visible(), "the outcome shows")
        yield lambda: win.rows()[0].tags == [] and not win.rows()[0].spinning, "the row is quiet again"
        yield lambda: all(m.get("read") for m in win.convo.messages), "the conversation is read again when the turn ends"
        check(kept({k: w for k, w in before.items()}) and tool.root.get_expanded(), "the turn's end made nothing again and closed nothing")
        check(win.text() == "half a sentence" and len(win.chips) == 1 and win.list.get_selected_row() is row, "and the input and the selection held")
        win.buffer.set_text("")
        win.unattach(win.chips[0])

        win.search.set_text("fan")
        yield lambda: [r.session["id"] for r in win.rows()] == ["ses_fake3"], "search filters the list"
        backend.client.find("ses_fake7").update(backend.client.chosen("lab/other:9b"))
        win.search.set_text("docker")
        yield lambda: [r.session["id"] for r in win.rows()] == ["ses_fake7"], "the engine's search adds what is not listed"
        win.list.select_row(win.rows()[0])
        yield lambda: win.current == "ses_fake7" and win.convo.loaded, "an older search result opens"
        win.search.set_text("")
        yield lambda: len(win.rows()) == 6, "clearing the search brings the list back"
        win.refresh()
        yield lambda: not win.listing, "refresh the recent list without the older chat"
        check(win.title.get_text() == "Docker volumes from last year" and win.picker.get_label() == hostile
              and win.check_picker.get_label() == hostile, "the older chat keeps its title, chat model and check model")

        check(win.key(None, Gdk.KEY_n, 0, Gdk.ModifierType.CONTROL_MASK), "Ctrl+N")
        check(win.current is None and win.pages.get_visible_child_name() == "empty" and not win.drawn, "a new conversation is blank")
        check(win.typed(None, Gdk.KEY_Return, 0, Gdk.ModifierType.SHIFT_MASK) is False, "Shift+Enter is a new line")
        win.buffer.set_text("hello there")
        check(win.typed(None, Gdk.KEY_Return, 0, 0) is True and kinds()[0] == "user" and not win.text(), "Enter sends and shows the words at once")
        full = "You said hello there.\n\n 1.  First\n 2.  Second"
        yield lambda: "text" in kinds() and 0 < len(drawn("text").drawn[0][1].get_text()) < len(full) and win.stop.get_visible(), "the answer streams in pieces"
        yield lambda: not win.busy() and "text" in kinds() and drawn("text").drawn[0][1].get_text() == full, "the answer completes"
        check(kinds() == ["user", "text", "again"] and win.current == "ses_made1" and win.first_text is not None, f"the new conversation: {kinds()}")
        yield lambda: len(win.rows()) == 7 and win.rows()[0].session["title"] == "hello there" and win.rows()[0].is_selected(), "it is listed and selected"
        check(win.go.get_visible() and not win.stop.get_visible(), "Send returns when the answer is done")
        win.buffer.set_text("look around")
        win.send()
        yield lambda: kinds().count("tool") == 1 and win.busy(), "a step shows while the answer is being written"
        bubble, step = drawn("user", 1), drawn("tool")
        step.root.set_expanded(True)
        yield lambda: not win.busy() and all(m.get("read") for m in win.convo.messages) and kinds()[-3:] == ["tool", "text", "again"], "the turn ends and is read again"
        check(drawn("user", 1) is bubble and drawn("tool") is step and step.root.get_expanded() and "example" in step.got.get_text(),
              "the bubble and the opened step are the same widgets after the turn's end")
        real, backend.client.send = backend.client.send, refuse
        win.buffer.set_text("lost words")
        win.send()
        yield lambda: "busy" in win.note.get_text() and not win.busy(), "a send the engine refuses leaves the conversation free"
        check(win.text() == "lost words" and win.go.get_visible() and not win.running and not win.rows()[0].spinning, "the words come back and Send stays")
        backend.client.send = real
        win.buffer.set_text("")

        win.speak()
        yield lambda: win.voice == "listening", "the microphone listens"
        win.speak()
        yield lambda: win.voice == "idle" and win.text() == "what is on workspace two", "spoken words land in the entry, unsent"
        check(len(calls("send")) == 2, "voice sends nothing by itself")
        win.buffer.set_text("")
        yield from focus_mode()
        clipboard.set_content(Gdk.ContentProvider.new_for_value("Describe this"))
        win.entry.emit("paste-clipboard")
        yield lambda: win.text() == "Describe this", "the composer still pastes ordinary text"
        png = GLib.Bytes.new((backend.folder / "made.png").read_bytes())
        clipboard.set_content(Gdk.ContentProvider.new_union([Gdk.ContentProvider.new_for_bytes("image/png", png),
                                                             Gdk.ContentProvider.new_for_value("https://example.com/image.png")]))
        win.entry.emit("paste-clipboard")
        win.send()
        check(not win.go.get_sensitive() and len(calls("send")) == 2, "Enter cannot race ahead of the clipboard image")
        yield lambda: len(win.chips) == 1 and not win.pasting, "pasting a picture attaches it"
        pasted = Path(win.chips[0]["path"])
        check(win.text() == "Describe this" and win.chips[0]["ours"] and pasted.read_bytes() == png.get_data()
              and pasted.stat().st_mode & 0o777 == 0o600, "image bytes win over a browser URL and stay private")
        win.unattach(win.chips[0])
        check(not pasted.exists(), "removing a pasted picture removes its temporary file")
        clipboard.set_content(Gdk.ContentProvider.new_for_bytes("image/png", GLib.Bytes.new(b"not an image")))
        win.entry.emit("paste-clipboard")
        yield lambda: not win.pasting and "unreadable" in win.note.get_text(), "invalid image bytes are never attached as text"
        clipboard.set_content(Gdk.ContentProvider.new_for_bytes("image/png", png))
        backend.limit = lambda: 32
        win.paste_image()
        yield lambda: not win.pasting and "larger" in win.note.get_text(), "Paste image respects the attachment limit"
        del backend.limit
        win.paste_image()
        win.set_image_mode(True)
        yield lambda: not win.pasting and "mode changed" in win.note.get_text(), "a late paste cannot land in a different mode"
        win.set_image_mode(False)
        check(not win.chips and not list(pasted.parent.iterdir()) and win.text() == "Describe this", "failed pastes leave no files or chips and preserve the draft")
        gif = GLib.Bytes.new(bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"))
        clipboard.set_content(Gdk.ContentProvider.new_for_bytes("image/gif", gif))
        win.entry.emit("paste-clipboard")
        yield lambda: len(win.chips) == 1 and win.chips[0]["mime"] == "image/gif", "a GIF can be pasted into chat"
        win.imaging.set_active(True)
        check(not win.image_mode and not win.imaging.get_active() and win.note.get_text() == model.GIF_REFERENCE
              and len(win.chips) == 1 and Path(win.chips[0]["path"]).is_file(), "a GIF stays attached to chat when image mode is refused")
        win.unattach(win.chips[0])
        mislabeled = backend.folder / "animation.png"
        mislabeled.write_bytes(gif.get_data())
        win.say()
        win.use_reference(str(mislabeled))
        yield lambda: win.note.get_text() == model.GIF_REFERENCE, "Use as reference checks the bytes before switching modes"
        check(not win.image_mode and not win.chips and win.text() == "Describe this", "an invalid reference leaves the draft in chat")
        win.buffer.set_text("")
        win.attach_file(str(backend.folder / "made.png"))
        yield lambda: [c["name"] for c in win.chips] == ["made.png"], "a picture becomes a chip"
        win.unattach(win.chips[0])
        (backend.folder / "blob.png").write_bytes(bytes(range(256)) * 4)
        win.attach_file(str(backend.folder / "blob.png"))
        yield lambda: "is not text" in win.note.get_text(), "a file that is neither a picture nor a document is refused, whatever its name"
        check(not win.chips and not win.chipbox.get_visible(), "no chip is left")

        win.actions(win.rows()[0], win.rows()[0].session)
        win.popup["rename"].emit("clicked")
        win.popup["name"].set_text("Greeting <b>")
        win.popup["name"].emit("activate")
        yield lambda: win.rows()[0].session["title"] == "Greeting <b>" and win.title.get_text() == "Greeting <b>", "rename"
        win.actions(win.rows()[0], win.rows()[0].session)
        win.popup["delete"].emit("clicked")
        check(not calls("delete"), "Delete asks first")
        win.popup["confirm"].emit("clicked")
        yield lambda: len(win.rows()) == 6 and win.current is None and win.pages.get_visible_child_name() == "empty", "delete"
        check(calls("delete") == [("delete", "ses_made1")], "one conversation was deleted")

        # Image mode has its own local helper. A preview never sends a chat or starts a render.
        yield lambda: win.presets["names"] == ["fast", "quality", "sketch"], "the image presets are read"
        check(not win.imagerow.get_visible() and not win.preset_menu.get_visible() and win.placeholder.get_text() == model.ASK, "image mode starts off")
        win.imaging.set_active(True)
        names = [win.preset_menu.get_model().get_string(n) for n in range(3)]
        check(win.image_mode and win.placeholder.get_text() == model.DESCRIBE and win.imagerow.get_visible() and win.preset_menu.get_visible(), "the toggle turns it on")
        check(not win.picker.get_visible() and not win.worker.get_visible() and win.picker.get_parent() == win.preset_menu.get_parent(),
              "the image picker takes the place of the chat and work models")
        check(names == ["FLUX.1 Schnell · Fast", "FLUX.1 Dev · Quality", "sketch"] and win.preset_menu.get_selected() == 0 and win.preset == "fast",
              f"the presets are listed by label, the default chosen: {names}")
        check(not win.refrow.get_visible(), "no strength without a reference")
        check(win.prompt.toggle.get_active() and win.prompt.effective == "example:9b" and not win.effort.get_visible(),
              "on-device enhancement is on by default, independent of chat effort")
        win.gear.popup()
        check(win.gear.get_active() and win.scope.get_text() == "New chat" and win.imagerow.get_visible()
              and not win.chat_options.get_visible(), "the composer gear opens settings for this chat only")
        check(win.style.root.get_visible() and not win.style.recipe(), "compatible styles are opt-in")
        win.style.restore({"lora": "b" * 16, "lora_strength": 1})
        win.controls()
        check(win.style.missing and not win.go.get_sensitive() and not win.save_defaults.get_sensitive(),
              "a missing style cannot silently draw or be saved")
        win.style.picker.set_selected(1)
        check(win.style.row.get_visible() and win.style.scale.get_value() == 0.8 and "ink lines" in win.style.hint.get_text()
              and win.go.get_sensitive(), "choosing a style shows its default influence and trigger")
        win.style.scale.set_value(0.65)
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(not win.gear.get_active() and not win.closed, "Escape closes chat settings first")
        win.prompt.picker.set_selected(2)
        check(win.prompt.effective == "lab/other:9b" and win.chat_model(None)["name"] == "example:9b", "changing helper leaves chat alone")
        win.buffer.set_text("a red cube")
        win.prompt.preview.emit("clicked")
        yield lambda: win.prompt.original is not None, "a local preview is ready"
        check(not calls("image") and win.text() == "a red cube\nSoft side lighting." and not win.prompt.toggle.get_active(),
              "the preview is editable and will not be enhanced twice")
        win.new()
        check(not win.style.recipe(), "a new chat does not inherit the last style")
        win.style.picker.set_selected(1)
        win.style.scale.set_value(0.65)
        check(win.prompt.model is None and win.prompt.original == "a red cube" and not win.prompt.toggle.get_active(),
              "a new chat gets the default helper and keeps the previewed draft literal")
        win.prompt.preview.emit("clicked")
        check(win.text() == "a red cube" and win.prompt.toggle.get_active(), "Undo restores the exact draft and automatic mode")
        win.prompt.picker.set_selected(2)
        win.prompt.preview.emit("clicked")
        win.buffer.set_text("a different draft")
        yield lambda: not win.prompt.pending, "a changed draft cancels a pending preview"
        check(win.text() == "a different draft" and win.prompt.original is None, "a late preview never replaces new words")
        win.buffer.set_text("")
        check(win.check_result.get_active() and win.check_picker.get_visible()
              and win.check_picker.get_popover() is win.model_menu, "image checks expose the chat model without leaving Image")
        check(win.go.get_label() == "Generate" and win.steps.get_value_as_int() == 4, "the action and sampling default are explicit")
        win.steps.set_value(9)
        check(win.reset_steps.get_sensitive(), "custom steps are resettable")
        win.reset_steps.emit("clicked")
        check(win.steps.get_value_as_int() == 4 and not win.reset_steps.get_sensitive(), "reset restores this preset")
        win.check_result.set_active(False)
        check(not win.check_picker.get_visible(), "a direct image needs no check model")
        win.check_result.set_active(True)
        clipboard.set_content(Gdk.ContentProvider.new_for_value(Gdk.Texture.new_from_bytes(png)))
        win.paste_image()
        yield lambda: len(win.chips) == 1 and win.refrow.get_visible(), "a GTK clipboard texture works as an image-mode reference"
        check(win.steps.get_value_as_int() == 8 and win.go.get_label() == "Vary image", "a variation has its own action and step count")
        previous = win.chips[0]
        clipboard.set_content(Gdk.ContentProvider.new_for_bytes("image/gif", gif))
        win.entry.emit("paste-clipboard")
        yield lambda: not win.pasting and win.note.get_text() == model.GIF_REFERENCE, "image mode refuses GIF paste"
        win.say()
        win.attach_files([str(mislabeled)])
        yield lambda: win.note.get_text() == model.GIF_REFERENCE, "a dropped GIF with a PNG name is refused"
        check(win.chips == [previous] and Path(previous["path"]).is_file(), "invalid replacements preserve the reference and its file")
        win.unattach(win.chips[0])
        sends = len(calls("send"))
        win.buffer.set_text("a red cube on a white table")
        win.send()
        check(kinds()[0] == "user" and win.making and win.stop.get_visible() and not win.text(), "the request shows at once and can be stopped")
        yield lambda: any(i["kind"] == "working" and i["text"].startswith("Step") for i, _ in win.drawn), "the program's progress shows"
        yield lambda: not win.busy() and kinds() == ["user", "image", "check"] and drawn("check").words.get_text() == "Matches the request", "the picture and its check"
        check(calls("image") == [("image", win.current, "a red cube on a white table", "fast", None, None, None)] and len(calls("send")) == sends,
              "the original request is preserved without a chat turn")
        check(calls("enhance") == [("enhance", "lab/other:9b", "a red cube on a white table")]
              and drawn("image").item["rendered_prompt"].endswith("Soft side lighting."), "the actual enhanced text is shown")
        win.prompt.toggle.set_active(False)
        win.prompt.picker.set_selected(0)
        yield lambda: drawn("image").buttons, "the made picture is shown"
        check(calls("lora") == [("lora", "a" * 16, 0.65)] and drawn("check").item["request"]["lora_strength"] == 0.65,
              "the exact style and strength reach the runner and the retry recipe")
        result = drawn("image")
        check("FLUX.1 Schnell" in result.caption.get_text() and "0.4 s" in result.caption.get_text()
              and list(result.buttons) == ["folder", "path", "viewer"], "its caption identifies the model and render time")
        check(result.run.get_visible() and result.run.get_label() == "Run details and enhanced prompt"
              and "Ink × 0.65" in result.details.get_text() and result.prompt.get_text() == result.item["rendered_prompt"],
              "run details show the applied style, weight and actual enhanced prompt")
        first = widgets()
        win.buffer.set_text("a slow picture")
        win.send()
        win.stop.emit("clicked")
        yield lambda: "stopped" in win.note.get_text() and not win.busy(), "Stop ends the picture"
        check(win.text() == "a slow picture" and kinds() == ["user", "image", "check"] and kept(first), "the words come back and nothing else changed")
        win.buffer.set_text("")
        drawn("check").use.emit("clicked")
        yield lambda: len(win.chips) == 1 and win.refrow.get_visible(), "Use as reference attaches the picture"
        check(win.image_mode and win.strength.get_value() == 0.75 and os.path.basename(win.chips[0]["path"]).startswith("direct"), "with the preset's strength")
        win.preset_menu.set_selected(2)
        check(win.preset == "sketch" and not win.refrow.get_visible(), "a preset that takes no reference shows no strength")
        check(not win.style.recipe() and not win.style.root.get_visible(), "changing generators clears an incompatible style")
        win.preset_menu.set_selected(1)
        check(win.preset == "quality" and win.refrow.get_visible() and win.strength.get_value() == 0.8, "each preset has its own")
        win.strength.set_value(0.6)
        win.steps.set_value(17)
        reference = win.chips[0]["path"]
        win.buffer.set_text("a blue cube on a white table")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "image", "check"] * 2 and drawn("check", 1).words.get_text().startswith("Does not match: nothing"), "a picture that does not match says so"
        check(calls("image")[-1][3:] == ("quality", None, reference, 0.6) and len(drawn("user", 1).pictures) == 1, "the reference and strength went along, and the bubble shows the reference")
        check(calls("image_options")[-1][1:] == (True, 17) and "17 steps" in drawn("image", 1).caption.get_text(),
              "steps are captured before clearing the reference and shown under the result")
        check(win.image_mode and win.preset == "quality" and not win.chips and kept(first), "image mode and the preset stay; the first picture was not made again")
        original = drawn("user", 1).pictures[0]
        yield lambda: "reference" in original.buttons, "an earlier attachment can be used again"
        win.set_image_mode(False)
        win.buffer.set_text("keep this draft")
        original.buttons["reference"].emit("clicked")
        yield lambda: win.image_mode and len(win.chips) == 1, "Use as reference opens image mode from an attachment"
        check(win.chips[0]["path"] == reference and win.text() == "keep this draft", "the same file is selected and the draft survives")
        win.unattach(win.chips[0])
        win.buffer.set_text("")
        drawn("check", 1).again.emit("clicked")
        yield lambda: not win.busy() and kinds() == ["user", "image", "check"] * 3, "Try again makes another"
        check(calls("image_options")[-1][2] == 17, "retry keeps the original step override")
        check(calls("image")[-1][:4] + calls("image")[-1][5:] == calls("image")[-2][:4] + calls("image")[-2][5:] and calls("image")[-1][4] == "square"
              and len(calls("image")) == 4, "with the same words, preset, shape, reference and strength")
        # A picture takes a while: it holds up its own conversation, not the one looked at meanwhile.
        win.buffer.set_text("")
        making, backend.client.delay = win.current, backend.client.delay * 10
        win.post("a picture made out of sight", [], picture={"preset": "fast", "size": None, "strength": None})
        yield lambda: win.making and win.progress, "a picture is being made"
        win.open("ses_fake3")
        yield lambda: win.convo.loaded, "another conversation is opened meanwhile"
        check(win.go.get_visible() and not win.stop.get_visible() and not win.busy() and not win.making and "working" not in kinds(),
              "it is not busy: Send is there, nothing says Working")
        win.open(making)
        yield lambda: win.convo.loaded, "back in the conversation of the picture"
        check(win.busy() and win.making and win.stop.get_visible() and "working" in kinds(), "it is still being made there, and can be stopped there")
        win.open("ses_fake3")
        backend.client.delay /= 10
        yield lambda: len(calls("image")) == 5 and not win.jobs, "the picture ends while the other conversation is shown"
        check(not win.busy() and win.go.get_visible() and "working" not in kinds() and making not in win.running, "which is still not busy")
        win.open(making)
        yield lambda: win.convo.loaded and kinds() == ["user", "image", "check"] * 4 and not win.busy(), "and the picture is in its own conversation"
        win.preset_menu.set_selected(1)
        win.buffer.set_text("keep this draft")
        backend.presets = lambda: {"names": ["fast", "draft"], "default": "fast", "strength": {"fast": 0.75, "draft": None}}
        win.load_settings(mode=False)
        yield lambda: win.missing_preset == "quality" and not win.preset, "a removed model needs a replacement"
        win.send()
        check(not win.busy() and win.text() == "keep this draft" and win.image_notice.get_visible(),
              "a folder change never sends the draft to another generator")
        del backend.presets
        win.load_settings(mode=False)
        yield lambda: win.preset == "quality", "restoring a model remembers the selection"
        win.buffer.set_text("")
        backend.presets = lambda: {"names": ["fast", "draft"], "default": "fast", "strength": {"fast": 0.75, "draft": None}}
        win.imaging.set_active(False)
        win.imaging.set_active(True)
        yield lambda: win.presets["names"] == ["fast", "draft"] and not win.preset, "presets changed in the configuration show when image mode is switched on"
        win.preset_menu.set_selected(0)
        check(win.preset == "fast" and not win.missing_preset and win.preset_menu.get_model().get_n_items() == 2,
              "a replacement can be chosen")
        del backend.presets
        win.imaging.set_active(False)
        win.imaging.set_active(True)
        yield lambda: win.presets["names"] == ["fast", "quality", "sketch"] and win.preset == "fast", "each time"
        grabbed = backend.folder / "shot.png"
        demo.png(grabbed)
        win.attach_file(str(grabbed), ours=True)
        yield lambda: len(win.chips) == 1, "a screenshot is the reference"
        win.buffer.set_text("a cube like the screenshot")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "image", "check"] * 5, "of a picture"
        check(grabbed.is_file() and win.shots == [str(grabbed)], "and is kept for Try again until the window closes")
        win.imaging.set_active(False)
        check(not win.image_mode and win.placeholder.get_text() == model.ASK and not win.imagerow.get_visible()
              and win.picker.get_visible() and not win.preset_menu.get_visible(), "leaving image mode restores the chat picker")
        made = win.current
        for step_ in model.steps_for(model.parse_args(["--image=a green ball"]))[1:]:
            win.do(step_, {"image": "a green ball"})
        yield lambda: win.current not in (None, made) and not win.busy() and kinds() == ["user", "image", "check"], "the launcher's image: makes a picture in a new conversation"
        check(win.image_mode and calls("image")[-1][2] == "a green ball" and calls("enhance")[-1][2] == "a green ball",
              "the new chat gets the default enhancement")
        fresh = win.current
        win.open(made)
        check(not win.prompt.toggle.get_active() and backend.image_options["image_enhance"], "an existing chat kept its own preference")
        win.open(fresh)
        check(win.prompt.toggle.get_active(), "returning to another chat restores its own image preferences")
        yield lambda: win.convo.loaded, "the launcher conversation loaded again"
        win.imaging.set_active(False)
        for ident in (win.current, made):
            win.delete(ident)
        yield lambda: len(win.rows()) == 6 and win.current is None, "the picture conversations are deleted again"

        notes = lambda: [item["text"] for item, _ in win.drawn if item["kind"] == "note"]
        check(len(calls("enhance")) == 2, "turning off enhancement preserves subsequent requests in that conversation")
        win.picks["lab/other:9b"].emit("clicked")
        check(win.picker.get_label() == hostile and not calls("switch"), "a model chosen with no conversation open is for the next one")
        check(win.effort.get_visible() and set(win.effort_picks) == {"", "low", "medium", "high"}, "model-specific effort choices")
        win.gear.popup()
        check(win.chat_options.get_visible() and not win.imagerow.get_visible(), "in chat the gear holds effort and work settings")
        win.gear.popdown()
        win.effort_picks["high"].emit("clicked")
        check(win.effort_picks["high"].get_active() and not calls("effort"), "a blank chat remembers its draft effort")
        win.buffer.set_text("second opinion")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again"], "the new conversation is answered"
        check(calls("create")[-1] == ("create", "second opinion", "lab/other:9b"), "it was created on the chosen model")
        first = win.current
        check(backend.client.find(first)["effort"] == "high", "effort is applied from the first turn")
        win.effort_picks[""].emit("clicked")
        yield lambda: not win.switching and win.effort_picks[""].get_active(), "restore the configured effort"
        win.effort_picks["low"].emit("clicked")
        yield lambda: not win.switching and win.effort_picks["low"].get_active(), "change effort in the same chat"
        check(calls("effort") == [("effort", first, ""), ("effort", first, "low")], "only the selected session was changed")
        check(win.rows()[0].tags == [hostile] and list(drawn("again").buttons) == ["example:9b"] and not notes(), "its row is tagged")
        win.pick("absent:1b")
        check(win.choice == "lab/other:9b" and not calls("switch"), "a model that is not installed cannot be chosen")
        win.picks["example:9b"].emit("clicked")
        win.buffer.set_text("too soon")
        win.send()
        check(win.switching and win.text() == "too soon" and calls("send")[-1][2] == "second opinion", "nothing is sent while the model is changing")
        win.buffer.set_text("")
        yield lambda: notes() == ["Switched to Example"], "switching says so in the conversation"
        check(set(win.effort_picks) == {"", "none", "medium"} and win.effort_picks[""].get_active()
              and win.effort_picks["medium"].get_label() == "On",
              "changing models resets the override and shows just Off and On for binary thinking")
        check(calls("switch") == [("switch", first, "example:9b")] and win.picker.get_label() == "Example" and win.rows()[0].tags == []
              and kinds()[-1] == "note" and list(drawn("again").buttons) == ["example:9b"], "the conversation is on the default model now")
        win.buffer.set_text("and again")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again", "note", "user", "text", "again"], "the note stays where the model changed"
        check(notes() == ["Switched to Example"] and list(drawn("again", 1).buttons) == ["lab/other:9b"], "the next answer came from the new model")
        drawn("again", 1).buttons["lab/other:9b"].emit("clicked")
        yield lambda: win.current not in (None, first) and not win.busy() and kinds() == ["user", "text", "again"], "ask again opens a second conversation"
        check(calls("create")[-1] == ("create", "second opinion", "lab/other:9b") and calls("send")[-1][1:3] == (win.current, "and again"),
              "it has the first one's title, the other model and the same words")
        check([r.session["title"] for r in win.rows()[:2]] == ["second opinion"] * 2 and win.rows()[0].is_selected()
              and win.rows()[0].tags == [hostile] and win.rows()[1].tags == [], "both are listed to compare, the new one selected")
        backend.client.offered[2].update(available=True, note="")
        win.picker.set_active(True)
        yield lambda: win.picks["absent:1b"].get_sensitive() and win.picks["absent:1b"].get_label() == "absent:1b", "opening the menu sees a model installed since"
        win.picker.set_active(False)
        for ident in (win.current, first):
            win.delete(ident)
        yield lambda: len(win.rows()) == 6 and win.current is None, "the two are deleted again"

        backend.is_paused = True
        win.watch_pause()
        yield lambda: win.state == "paused" and not win.entry.get_sensitive() and win.banner.get_visible(), "paused is said and sending is off"
        check(not any(w.get_sensitive() for w in (win.go, win.attach, win.imaging, win.mic, win.worker, win.requests)),
              "pausing disables input controls and the approval tray")
        backend.is_paused = False
        win.watch_pause()
        yield lambda: win.state == "up" and win.entry.get_sensitive() and len(win.rows()) == 6, "back on"
        backend.up = False
        backend.client.queue.put({"type": "down"})
        yield lambda: win.state == "down" and win.client is None, "an engine that stopped is shown as stopped"
        win.retry_at = 0
        win.watch_pause()
        yield lambda: win.wait == 4 and win.retry_at > time.monotonic(), "it is looked for again, less often each time"
        probes = backend.probes
        win.watch_pause()
        yield later(), "a look before its time"
        check(backend.probes == probes and win.state == "down", "asks nothing of the engine")
        backend.up, win.retry_at = True, 0
        win.watch_pause()
        yield lambda: win.state == "up" and len(win.rows()) == 6 and win.wait == 2, "an engine started elsewhere is found without pressing Start"
        yield lambda: win.note.get_text() == "Reconnected", "and a short line says so"

        win.step(1)
        yield lambda: win.current == "ses_fake1" and "permission" in kinds(), "Ctrl+Down opens the first conversation"
        # Approvals: smart answers the safe kinds itself and says so in one line; the rest keep their cards.
        check(win.approval == "ask" and win.approve.get_label() == "Asks first", "the stand-in engine starts by asking")
        replies = lambda: [c[1:] for c in calls("reply")[2:]] or [None]
        one = ask("wi_desk_act", action="go", workspace="3")
        yield lambda: card_of(one).row.get_visible(), "asking every time shows a card for a safe request too"
        check(replies() == [None], "and sends nothing")
        win.modes["smart"].emit("clicked")
        yield lambda: card_of(one).state == "allowed" and replies() == [(one, True)], "switching to smart answers the safe request that was waiting"
        check(win.approval == "smart" and win.approve.get_label() == "Smart" and card_of(one).words.get_text() == "Allowed automatically: went to workspace 3"
              and not card_of(one).card.get_visible(), "in one line, not a card")
        yield lambda: ("approval", "smart") in backend.heard and not win.busy(), "the choice is kept"
        first_page = ask("wi_desk_act", action="open", url="https://example.org/docs")
        yield lambda: win.pending is card_of(first_page), "Smart asks before opening a web page"
        check(win.pending.site == "https://example.org" and win.pending.allow.get_label() == "Allow once" and replies()[-1] == (one, True),
              "the card offers one permission and names the exact site")
        win.pending.always.emit("clicked")
        yield lambda: win.web_banner.get_visible() and not win.busy(), "the site grant is visible in this chat"
        check("https://example.org" in win.web_name.get_text() and "web" in win.rows()[0].tags, "trusted site and sidebar indicator")
        two = ask("browser_open", url="https://example.org/help")
        yield lambda: card_of(two).state == "allowed" and replies()[-1] == (two, True) and card_of(two).words.get_text() == "Allowed automatically: opened example.org" and not win.busy(), "the exact trusted site can be opened again"
        win.revoke_web.emit("clicked")
        check(not win.web_banner.get_visible() and not win.web_links.sites, "site trust can be revoked")
        three = ask("wi_desk_act", action="open", url="https://good.example@evil.example/")
        yield lambda: card_of(three).row.get_visible() and card_of(three).card.get_visible(), "an address with a name before the host is a card"
        yield later(), "and stays one"
        check(replies()[-1] == (two, True) and not card_of(three).always.get_visible() and win.rows()[0].tags == ["asks"], "nothing was sent for it, and it cannot be allowed always")
        card_of(three).allow.emit("clicked")
        yield lambda: replies()[-1] == (three, True) and not win.busy(), "Allow answers it"
        four = ask("wi_desk_act", action="open", url="http://localhost:631/admin?op=x")
        yield lambda: card_of(four).row.get_visible() and not card_of(four).always.get_visible(), "a page on this computer, or one with a question in its address, is a card each time"
        yield later(), "and stays one"
        check(replies()[-1] == (three, True), "nothing was sent for it")
        card_of(four).deny.emit("clicked")
        yield lambda: replies()[-1] == (four, False) and not win.busy(), "Deny"
        away = backend.client.ask("ses_fake2", "wi_desk_act", {"action": "go", "workspace": "4"})
        yield later(), "a conversation out of sight asks to change the desktop"
        check(replies()[-1] == (four, False) and any("asks" in r.tags and r.session["id"] == "ses_fake2" for r in win.rows()), "it waits, marked in the list")
        here = win.current
        win.open("ses_fake2")
        yield lambda: replies()[-1] == (away, True) and card_of(away).line.get_visible(), "and runs once its conversation is opened"
        win.open(here)
        yield lambda: win.convo.loaded and not win.busy(), "back"
        five = ask("wi_shell", command="true")
        yield lambda: card_of(five).row.get_visible(), "a tool that is not known is always a card"
        check(not card_of(five).always.get_visible() and replies()[-1] == (away, True), "with no always for it")
        card_of(five).deny.emit("clicked")
        yield lambda: replies()[-1] == (five, False) and not win.busy(), "Deny"
        card_of(two).ask.emit("clicked")
        check(win.approval == "ask" and not win.always and win.approve.get_label() == "Asks first", "Ask next time goes back to asking")
        six = ask("wi_image", prompt="a fox")
        yield lambda: card_of(six).row.get_visible(), "so the next request is a card again"
        check(card_of(six).always.get_visible(), "one of a kind that can be allowed always")
        card_of(six).always.emit("clicked")
        yield lambda: replies()[-1] == (six, True) and not win.busy(), "Allow always answers it"
        again = ask("wi_image", prompt="a fox in a hat")
        yield lambda: replies()[-1] == (again, True) and card_of(again).line.get_visible() and not win.busy(), "and the next of its kind in this conversation"
        win.always.clear()
        six = ask("wi_image", prompt="a cat")
        yield lambda: card_of(six).row.get_visible(), "until it is taken back"
        win.modes["all"].emit("clicked")
        yield lambda: replies()[-1] == (six, True) and not win.busy(), "Allow everything answers what waits here"
        check(win.mode_of(win.current) == "all" and win.mode_of("ses_fake2") == "ask" and win.approve.get_label() == "Allows all" and win.approval == "ask",
              "for this conversation only, and it is not kept")
        seven = ask("wi_shell", command="true")
        yield lambda: replies()[-1] == (seven, True) and not win.busy(), "even a tool that is not known"
        win.modes["ask"].emit("clicked")
        check(win.mode_of(win.current) == "ask", "and it can be taken back")

        # Keys: one table (model.KEYS) is what the window handles, what the sheet lists and what the document says.
        ctrl, shift, alt = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK, Gdk.ModifierType.ALT_MASK
        check(all(callable(getattr(win, "key_" + action, None)) for _, action, _, _ in model.KEYS), "every action in the keys table has a handler")
        order = [r.session["id"] for r in win.rows()]
        win.open(order[0])
        check(win.key(None, Gdk.KEY_Tab, 0, ctrl) is True and win.current == order[1], "Ctrl+Tab is the next conversation")
        check(win.key(None, Gdk.KEY_ISO_Left_Tab, 0, ctrl | shift) is True and win.current == order[0], "Ctrl+Shift+Tab the one before")
        win.key(None, Gdk.KEY_ISO_Left_Tab, 0, ctrl | shift)
        check(win.current == order[-1], "going round at the end")
        check(win.key(None, Gdk.KEY_3, 0, ctrl) is True and win.current == order[2], "Ctrl+3 is the third")
        check(win.key(None, Gdk.KEY_k, 0, ctrl) is True and win.switch.get_visible() and len(win.switch_rows()) == 6, "Ctrl+K opens the quick switcher")
        win.switch_entry.set_text("router admin")
        check([r.session["id"] for r in win.switch_rows()] == ["ses_fake6"], "which filters by title and preview")
        win.switch_entry.set_text("no such thing")
        check(not win.switch_rows() and win.switch_none.get_visible(), "and says when nothing matches")
        win.switch_entry.set_text("")
        win.move_switcher(1)
        win.move_switcher(1)
        win.move_switcher(-1)
        win.switch_entry.emit("activate")
        check(win.current == order[1] and not win.switch.get_visible(), "Down, Up and Enter jump to a conversation")
        win.key(None, Gdk.KEY_k, 0, ctrl)
        check(win.key(None, Gdk.KEY_Escape, 0, 0) is True and not win.switch.get_visible() and not win.closed, "Escape closes the switcher, not the window")
        win.key(None, Gdk.KEY_k, 0, ctrl)
        win.key(None, Gdk.KEY_k, 0, ctrl)
        focus = win.win.get_focus()
        check(not win.switch.get_visible() and focus is not None and (focus is win.entry or focus.is_ancestor(win.entry)), f"Ctrl+K again closes it and typing goes to the input: {focus}")
        check(win.key(None, Gdk.KEY_slash, 0, ctrl) is True and win.sheet.get_visible() and win.sheet_kind == "keys", "Ctrl+/ shows the keys")
        want = [f"{keys}  {label}" for _, entries in model.sheet() for keys, label in entries] + [model.GLOBAL_NOTE]
        check(win.sheet_lines == want and "Ctrl+J  " + model.KEYS[4][2] in want and "Super+I  Show or hide the assistant" in want, "the sheet is the keys table, then the desktop's keys")
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(not win.sheet.get_visible(), "Escape closes it")
        win.help.emit("clicked")
        check(win.sheet_kind == "keys", "the ? button shows it too")
        check(win.key(None, Gdk.KEY_F1, 0, 0) is True, "F1")
        yield lambda: win.sheet_kind == "capabilities" and len(win.sheet_lines) > 10, "F1 shows what the assistant can do"
        lines = win.sheet_lines
        check("Example  ·  default" in lines and "Strong <i>one</i>  ·  REMOTE: leaves this device, only when you click Send" in lines, f"models and work models, local or remote: {lines[:6]}")
        check("quality  ·  can start from a reference picture" in lines and "sketch" in lines, "presets and which take a reference")
        check("wi_query: Run a read-only system query  ·  runs by itself" in lines and "wi_work: Hand a task to a sandboxed coding agent  ·  asks every time; a remote model is always its own click" in lines
              and "browser_type: Fill a field  ·  asks every time" in lines and "wi_desk_act: Focus or move a window, or open <b>a page</b>  ·  asks first" in lines, "each tool, and whether it asks")
        check(any("Sending tasks and files to a remote work model (Strong <i>one</i>)" in line for line in lines)
              and any("Each chat needs its own web permission" in line for line in lines), "and what can leave this device")
        win.key(None, Gdk.KEY_Escape, 0, 0)

        # Ctrl+J: what needs the user. Waiting for approval, then finished out of sight, then still running.
        win.open("ses_fake3")
        yield lambda: win.convo.loaded, "a quiet conversation is open"
        backend.client.send("ses_fake5", "tidy again")
        yield lambda: "ses_fake5" in win.unseen and "ses_fake5" not in win.running, "a conversation finishes out of sight"
        yield lambda: next(r for r in win.rows() if r.session["id"] == "ses_fake5").unseen, "and carries a dot in the list"
        wants = backend.client.ask("ses_fake2", "wi_shell", {"command": "true"})
        backend.client.queue.put({"type": "running", "session": "ses_fake4"})
        yield lambda: "ses_fake4" in win.running and win.perms.waiting("ses_fake2"), "another asks, a third is still working"
        check(win.key(None, Gdk.KEY_j, 0, ctrl) is True and win.current == "ses_fake2", "Ctrl+J goes to the one waiting for approval first")
        win.key(None, Gdk.KEY_j, 0, ctrl)
        check(win.current == "ses_fake5" and "ses_fake5" not in win.unseen, "then to the one that finished unseen, which is now seen")
        win.key(None, Gdk.KEY_j, 0, ctrl)
        check(win.current == "ses_fake4", "then to the one still running")
        win.key(None, Gdk.KEY_j, 0, ctrl)
        check(win.current == "ses_fake2", "and round again")
        yield lambda: card_of(wants).row.get_visible(), "its card is there"
        card_of(wants).deny.emit("clicked")
        yield lambda: not win.perms.waiting() and "ses_fake2" not in win.running, "it is denied while it is looked at"
        win.open("ses_fake4")
        backend.client.queue.put({"type": "idle", "session": "ses_fake4", "outcome": "succeeded", "error": ""})
        yield lambda: not win.running and not win.perms.waiting(), "all three are settled"
        win.key(None, Gdk.KEY_j, 0, ctrl)
        check(win.note.get_text() == "Nothing else needs you." and win.current == "ses_fake4" and not win.unseen, "then Ctrl+J says nothing needs you")

        # The work tool. The work model is the conversation's; a remote one is only ever used by a click on its card.
        local, far_name, strong = demo.fake_work_models()[0]["name"], "cloud/strong-1", "Strong <i>one</i>"
        confirms = lambda: calls("confirm")
        yield lambda: list(win.work_picks) == [local, far_name], "the work model menu lists the work models"
        win.new()
        check(win.worker.get_visible() and win.worker.get_label() == "Work: Example" and not win.worker.has_css_class("remote"), "local is the default")
        sends = len(calls("send"))
        win.work_picks[far_name].emit("clicked")
        check(win.worker.get_label() == f"Work: {strong}  ·  remote" and win.worker.has_css_class("remote") and len(calls("send")) == sends and not confirms()
              and not win.remote.get_visible(), "choosing a remote work model sends nothing and shows no banner")
        win.buffer.set_text("sum the totals")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again"], "a message goes out"
        check(calls("extra")[-1] == ("extra", f"\n\n[work model: {far_name}]") and drawn("user").words.get_text() == "sum the totals",
              "the choice goes along in its fixed form, and is not drawn as the user's words")
        handing = win.current
        win.new()
        check(win.worker.get_label() == "Work: Example", "every new conversation hands off locally again")
        win.open(handing)
        yield lambda: win.convo.loaded, "back in the conversation"
        check(win.worker.get_label() == f"Work: {strong}  ·  remote", "which kept its choice")
        task = {"task": "sum the totals in the table", "files": [str(backend.folder / "made.png")]}
        far = ask("wi_work", model=far_name, **task)
        yield lambda: card_of(far).row.get_visible(), "a request for the remote model is a card"
        card = card_of(far)
        check(card.remote and card.card.has_css_class("leaving") and not card.card.has_css_class("permission") and not card.always.get_visible(), "a card of its own colour, never to be allowed always")
        check(card.what.get_text() == f"Send a task off this device, to {strong}" and [f.get_text() for f in card.facts] == [
            "sum the totals in the table", str(backend.folder / "made.png"), f"a new folder under {backend.folder / 'wi-work'}", f"{strong}: REMOTE, off this device"], "the task, the files, where results go, the model")
        check(card.leaves.get_text().startswith(f"This leaves this device: the task and the files it reads go to {far_name}."), "and that it leaves this device")
        check(card.send.get_label() == f"Send to {strong}" and card.local.get_label() == "Run locally instead", "two answers besides Deny")
        before = len(calls("reply"))
        win.modes["smart"].emit("clicked")
        win.modes["auto"].emit("clicked")
        win.modes["all"].emit("clicked")
        win.key(None, Gdk.KEY_a, 0, alt)
        win.answer(far, True)
        win.answer(far, True, auto="all")
        yield later(), "smart mode, allow everything, Alt+A and a plain Allow have had their chance"
        check(not confirms() and len(calls("reply")) == before and card.row.get_visible() and card.state == "waiting" and not win.remote.get_visible(), "none of them sends it")
        win.modes["ask"].emit("clicked")
        card.local.emit("clicked")
        yield lambda: len(calls("reply")) == before + 2 and not win.busy(), "Run locally instead refuses it, and the same task then runs here"
        again_ = backend.client.calls[-1]
        check(calls("reply")[before] == ("reply", far, False) and calls("note")[-1][1] == far and local in calls("note")[-1][2] and not confirms(), "nothing was confirmed or sent")
        yield lambda: completed_step(calls("reply")[-1][1]), "the local work result is drawn"
        check(calls("reply")[-1][2] is True and card_of(calls("reply")[-1][1]).words.get_text() == "You chose this device: ran the task on this device", f"the local run needed no second card: {again_}")
        step = completed_step(calls("reply")[-1][1])
        check(step.fold.get_label() == "Ran on Example (this device) in 2.5 s" and not step.tag.get_visible() and not win.remote.get_visible(), "the step says where it ran: here")
        step.fold.set_expanded(True)
        check(step.stepped.get_text() == "•  Wrote sum.py\n•  Ran python sum.py" and len(step.buttons) == 1, "its steps open, and the table it wrote is a row")
        wrote = Path(step.item["folder"])
        step.buttons[0][0].emit("clicked")
        yield lambda: backend.heard[-1] == ("xdg-open", str(wrote / "summary.csv")), "Open hands the file to the desktop"
        step.buttons[0][1].emit("clicked")
        yield lambda: backend.heard[-1] == ("nautilus", "--select", str(wrote / "summary.csv")), "Open folder selects it"
        check(kinds()[-5:] == ["work", "permission", "image", "text", "again"] and drawn("image", -1).item["saved"] == str(wrote / "chart.png"), f"the chart it wrote is a picture: {kinds()}")
        yield lambda: drawn("image", -1).buttons, "which is shown"
        drawn("image", -1).buttons["folder"].emit("clicked")
        yield lambda: backend.heard[-1] == ("nautilus", "--select", str(wrote / "chart.png")), "and its folder is where it was saved, not the engine's copy"
        check(drawn("again", -1).stronger.get_visible(), "a turn that stayed here offers a stronger model")
        far = ask("wi_work", model=far_name, **task)
        yield lambda: card_of(far).row.get_visible(), "asked for the remote model again"
        local_run = ask("wi_work", **task)
        yield lambda: card_of(local_run).row.get_visible(), "and for the local one beside it"
        check(not card_of(local_run).remote and card_of(local_run).allow.get_label() == "Run here" and card_of(local_run).facts[3].get_text() == "Example: LOCAL, on this device"
              and card_of(local_run).local is None, "a local request says LOCAL and has Run here")
        card_of(local_run).deny.emit("clicked")
        yield lambda: card_of(local_run).state == "denied", "it is denied"
        card_of(far).send.emit("clicked")
        check(win.remote.get_visible() and win.remote_text.get_text().startswith(f"REMOTE: a hand-off to {strong} is running."), "the banner is up the moment it is sent")
        yield lambda: confirms() == [("confirm", far)] and not win.busy(), "Send to … is the one thing that confirms"
        yield lambda: win.remote_text.get_text().startswith(f"REMOTE: this conversation has left this device. Work was sent to {strong}."), "then the banner is the engine's own record"
        yield lambda: completed_step(far), "the confirmed remote work result is drawn"
        step = completed_step(far)
        check(step.tag.get_visible() and step.fold.get_label() == f"Ran on {strong} (REMOTE: left this device) in 2.5 s", "the step is marked remote")
        check(not drawn("again", -1).stronger.get_visible(), "a turn that left offers no stronger model")
        yield lambda: next(r for r in win.rows() if r.session["id"] == handing).tags == ["remote"], "and the conversation is tagged in the list"
        check(win.back.get_visible(), "Back to local is offered")
        win.back.emit("clicked")
        check(win.worker.get_label() == "Work: Example" and not win.back.get_visible() and win.remote.get_visible()
              and win.remote_text.get_text().endswith("Hand-offs from here now use Example."), "it resets the work model; the banner stays, since the conversation did leave")
        win.new()
        check(not win.remote.get_visible(), "another conversation has no banner")
        win.buffer.set_text("what is in the table")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again"], "a question is answered here"
        sends = len(calls("send"))
        drawn("again").stronger.emit("clicked")
        yield lambda: len(calls("send")) == sends + 1 and any(i["kind"] == "permission" and i.get("work") for i, _ in win.drawn), "Try on a stronger model asks for a hand-off"
        asked = backend.client.asked[-1]
        check(calls("send")[-1][2] == model.HANDOFF.format(name=far_name) + "what is in the table" and calls("extra")[-1][1] == f"\n\n[work model: {far_name}]", "of the same question")
        check(card_of(asked["id"]).remote and card_of(asked["id"]).row.get_visible() and confirms() == [("confirm", far)] and not win.remote.get_visible()
              and win.worker.get_label() == f"Work: {strong}  ·  remote", "which is a remote card to click, not a send")
        card_of(asked["id"]).deny.emit("clicked")
        yield lambda: not win.busy() and confirms() == [("confirm", far)], "Deny leaves it unsent"
        failing = ask("wi_work", model=far_name, **task)
        yield lambda: card_of(failing).row.get_visible(), "a remote request once more"
        real, backend.client.reply_permission = backend.client.reply_permission, refuse
        card_of(failing).local.emit("clicked")
        yield lambda: card_of(failing).state == "waiting" and "busy" in win.note.get_text(), "Run locally instead that does not reach the engine"
        backend.client.reply_permission = real
        check(not win.local_ok, "leaves no permission behind")
        unasked = ask("wi_work", **task)
        yield lambda: card_of(unasked).row.get_visible() and card_of(unasked).state == "waiting", "so the same task for this device is a card"
        card_of(unasked).deny.emit("clicked")
        card_of(failing).deny.emit("clicked")
        yield lambda: not win.busy() and card_of(failing).state == "denied", "both denied"
        win.local_ok.add((win.current, model.work_key(task)))
        win.buffer.set_text("never mind")
        win.send()
        yield lambda: not win.busy(), "the next message"
        check(not win.local_ok, "ends a choice of this device that was never taken up")

        # Typing into a page and pressing a button there: a card in plain words, in every mode.
        backend.client.threads[win.current].append({"id": "msg_web", "role": "assistant", "time": time.time(), "finish": "", "tokens": {"input": 0, "output": 0}, "parts": [
            {"type": "tool", "id": "call_web", "name": "browser_open", "input": "url=https://shop.example.org/cart", "status": "completed", "output": "Cart", "error": ""}]})
        win.load()
        yield lambda: "msg_web:tool:call_web" in widgets(), "the assistant opened a page"
        win.modes["all"].emit("clicked")
        typing = ask("browser_type", field="Search (F4)", text="blue kettle", search=True)
        pressing = ask("browser_press_button", control="Buy now (C5)")
        yield lambda: card_of(typing).row.get_visible() and card_of(pressing).row.get_visible(), "typing and pressing are cards even under allow everything"
        check(win.pending is card_of(typing) and "1 of 2" in win.pending.heading.get_text(), "the oldest request is shown first")
        site_note = "\nLast requested site was shop.example.org. The current page may be different."
        check(card_of(typing).what.get_text() == "Type “blue kettle” into Search (F4) and run the search" + site_note
              and card_of(pressing).what.get_text() == "Press Buy now (C5)" + site_note and not card_of(pressing).always.get_visible(), "the requested site may have changed")
        win.modes["ask"].emit("clicked")
        win.pending.deny.emit("clicked")
        check(win.pending is card_of(pressing), "the next card takes its place without scrolling")
        win.pending.deny.emit("clicked")
        yield lambda: not win.perms.waiting() and not win.busy(), "both are denied"

        win.modes["auto"].emit("clicked")
        page = ask("browser_open", url="https://example.org/help")
        yield lambda: win.pending is card_of(page), "Auto alone does not enable the web"
        check(win.auto_web.get_visible() and not win.web_banner.get_visible(), "Auto presents an explicit chat opt-in")
        win.auto_web.emit("clicked")
        yield lambda: card_of(page).state == "allowed" and not win.busy() and win.web_banner.get_visible(), "Auto web enabled only here"
        reading = ask("browser_read", part=2)
        yield lambda: card_of(reading).state == "allowed" and not win.busy(), "Auto web can continue reading this page"
        tabs = ask("browser_tabs")
        yield lambda: win.pending is card_of(tabs), "listing open tabs is a separate decision"
        win.pending.deny.emit("clicked")
        yield lambda: not win.busy() and not win.perms.waiting(), "permission denied"
        win.revoke_web.emit("clicked")
        reading = ask("browser_read")
        yield lambda: win.pending is card_of(reading), "revocation restores requests immediately"
        win.pending.allow.emit("clicked")
        yield lambda: not win.busy() and not win.perms.waiting(), "allowing just once works"
        check(not win.web_banner.get_visible(), "allowing once never creates a web grant")

        # The stand-in knows one pane. No terminal commands are sent to the computer.
        win.modes["all"].emit("clicked")
        source = "%3:0123456789abcdef"
        first = ask("tmux_build", ref=source, command="make check")
        yield lambda: win.pending is card_of(first), "tmux needs its own Connect button under Allow everything"
        win.key(None, Gdk.KEY_a, 0, alt)
        win.answer(first, True)
        win.modes["auto"].emit("clicked")
        check(win.pending is card_of(first) and not calls("tmux") and not win.pending.always.get_visible(),
              "neither Auto, Alt+A nor ordinary Allow connects a terminal")
        check(win.pending.allow.get_label() == "Connect and run" and win.pending.target["command"] == "make check"
              and "ws-1" in win.pending.what.get_text(), "the card names the target and first command")
        win.pending.copy.emit("clicked")
        check(win.copied == "make check" and not calls("tmux") and win.pending.state == "waiting", "copying a command cannot run it")
        win.pending.allow.emit("clicked")
        yield lambda: win.tmux_banner.get_visible() and not win.busy(), "the connection is visible"
        check("ws-1" in win.tmux_name.get_text() and "tmux" in next(r for r in win.rows() if r.session["id"] == win.current).tags,
              "the connected session is named and tagged in the sidebar")
        second = ask("tmux_build", ref=source, command="make test")
        yield lambda: card_of(second).state == "allowed" and not win.busy(), "a second command in that session is approved"
        check(calls("tmux") == [("tmux", win.current, first), ("tmux", win.current, second)],
              "every command goes through the engine's tmux confirmation")
        win.disconnect.emit("clicked")
        check(not win.tmux_banner.get_visible(), "disconnect hides the banner")
        third = ask("tmux_build", ref=source, command="make")
        yield lambda: win.pending is card_of(third), "the next command needs a fresh connection"
        win.pending.deny.emit("clicked")
        stale = ask("tmux_build", ref="%8:0123456789abcdef", command="make")
        yield lambda: win.pending is card_of(stale), "a stale pane still has a Deny button"
        check(not win.pending.allow.get_sensitive(), "a stale target cannot be connected")
        win.pending.deny.emit("clicked")
        yield lambda: not win.perms.waiting() and not win.busy(), "the stale request is dismissed"
        failed = ask("tmux_build", ref=source, command="make test")
        yield lambda: win.pending is card_of(failed), "a fresh connection can be requested after a stale one"
        real, backend.client.confirm_tmux = backend.client.confirm_tmux, refuse
        win.pending.allow.emit("clicked")
        yield lambda: win.pending is card_of(failed) and win.pending.state == "waiting", "a failed confirmation restores the card"
        backend.client.confirm_tmux = real
        check(not win.tmux_links.active and not win.tmux_links.pending, "a failed confirmation cannot grant access")
        win.pending.deny.emit("clicked")
        yield lambda: not win.perms.waiting() and not win.busy(), "the failed request is dismissed"
        win.modes["ask"].emit("clicked")

        # Documents: a small text travels with the message, anything else is named for the work tool.
        win.new()
        notes, table, home = backend.folder / "notes.md", backend.folder / "table.csv", Path(os.path.realpath(backend.folder))
        notes.write_text("# Plan\n\nShip on Friday.\n")
        table.write_text("month,total\n" + "January,12\n" * 2000)
        win.attach_files([str(notes), str(table), str(backend.folder / "made.png")])
        yield lambda: [model.chip_text(c) for c in win.chips] == ["notes.md · 24 bytes", "table.csv · 21 KB", "made.png"], f"documents and a picture become chips: {[model.chip_text(c) for c in win.chips]}"
        check(win.chips[0]["inline"] == "# Plan\n\nShip on Friday.\n" and win.chips[1]["inline"] is None and win.chips[2]["kind"] == "image", "the small text is carried whole, the table is not")
        win.imaging.set_active(True)
        check(not win.image_mode and not win.imaging.get_active() and len(win.chips) == 3, "switching modes never discards a document")
        # The fake home and its sibling are both private fixtures, even inside a Nix build sandbox.
        with tempfile.TemporaryDirectory(dir=backend.folder.parent) as other:
            elsewhere = Path(other) / "elsewhere.csv"
            elsewhere.write_text("month,total\n" + "March,7\n" * 3000)
            link, blob = backend.folder / "link.txt", backend.folder / "blob.bin"
            link.symlink_to(elsewhere)
            blob.write_bytes(b"\0\1\2" * 300)
            for path, why in [(elsewhere, "is outside the folders work may read"),
                              (link, "is a link to somewhere outside your home folder"),
                              (blob, "is not text"), (backend.folder, "is not a file")]:
                win.attach_file(str(path))
                yield lambda: why in win.note.get_text(), f"refused: {why}"
        check(len(win.chips) == 3, "none of them was attached")
        clipboard.set_content(Gdk.ContentProvider.new_for_bytes("image/png", png))
        win.entry.emit("paste-clipboard")
        yield lambda: len(win.chips) == 4, "a clipboard picture joins the documents and picture"
        pasted = Path(win.chips[-1]["path"])
        win.buffer.set_text("what is the plan?")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "image", "text", "again"][:1] + ["text", "again"], "the question is answered"
        extra = calls("extra")[-1][1]
        check(calls("send")[-1][2:] == ("what is the plan?", (str(home / "made.png"), str(pasted))) and not pasted.exists(),
              "both pictures are sent and the clipboard file is removed")
        check(model.split_sent("x" + extra) == ("x", [{"path": str(home / "notes.md"), "name": "notes.md", "inline": True}, {"path": str(home / "table.csv"), "name": "table.csv", "inline": False}], "")
              and "\n# Plan\n\nShip on Friday.\n\n[end of attached document " in extra and "January" not in extra, "the documents follow in their fixed form: one as text, one as a path")
        check(drawn("user").words.get_text() == "what is the plan?" and [d.get_text() for d in drawn("user").docs] == ["notes.md  ·  sent as text", "table.csv  ·  for the work tool"],
              "the bubble shows the words and names the documents")

        # A picture the assistant asks to make: its words can be changed first, and are then the user's.
        win.modes["smart"].emit("clicked")
        fox = ask("wi_image", prompt="a fox")
        yield lambda: calls("reply")[-1] == ("reply", fox, True) and not win.busy(), "smart mode still makes a picture unasked"
        win.reviewing.set_active(True)
        check(win.review, "Review picture prompts is switched on")
        yield lambda: ("review", True) in backend.heard, "and kept"
        missing = ask("wi_image", prompt="a snowy pass", preset="removed")
        yield lambda: win.pending is card_of(missing), "a request for an unavailable model"
        check(not win.pending.allow.get_sensitive() and win.pending.edited()[1] is None, "review never substitutes a default model")
        win.pending.accept()
        check(win.pending.state == "waiting", "the keyboard cannot bypass an unavailable model")
        win.pending.preset.set_selected(0)
        check(win.pending.allow.get_sensitive() and win.pending.edited()[-1], "choosing a replacement is an explicit edit")
        win.pending.deny.emit("clicked")
        yield lambda: not win.busy(), "no substitute render"
        original = win.presets
        win.presets = {**original, "edits": ["quality"]}
        fox = ask("wi_image", prompt="a fox in a hat", reference=str(home / "made.png"))
        yield lambda: card_of(fox).row.get_visible(), "review an edit suggested by the chat model"
        card = card_of(fox)
        check(card.edited()[1:] == ("quality", "auto", False), "the approval previews the edit model without changing the request")
        card.deny.emit("clicked")
        yield lambda: calls("reply")[-1] == ("reply", fox, False) and not win.busy(), "the edit can be declined"
        win.presets = original
        fox = ask("wi_image", prompt="a fox in a hat", preset="quality")
        yield lambda: card_of(fox).row.get_visible(), "with it a picture request is a card"
        card = card_of(fox)
        words = lambda: card.prompt.get_buffer().get_text(card.prompt.get_buffer().get_start_iter(), card.prompt.get_buffer().get_end_iter(), False)
        check(words() == "a fox in a hat" and card.preset.get_selected() == 1 and card.shape.get_selected() == 0 and card.allow.get_label() == "Make it"
              and not card.always.get_visible(), "showing the words, the preset and the shape it would use")
        check(card.preset.get_selected_item().get_string() == "FLUX.1 Dev · Quality" and card.edited()[1] == "quality",
              "the approval shows the model and keeps its internal name")
        pictures = len(calls("image"))
        card.allow.emit("clicked")
        yield lambda: calls("reply")[-1] == ("reply", fox, True) and not win.busy(), "unchanged, Make it allows the request as it is"
        fox = ask("wi_image", prompt="a fox in a hat")
        yield lambda: card_of(fox).row.get_visible(), "asked again"
        card = card_of(fox)
        card.prompt.get_buffer().set_text("a red fox in a green hat")
        card.preset.set_selected(1)
        original = win.presets
        win.presets = {**original, "names": ["quality", "sketch", "fast"]}
        check(card.edited()[1] == "quality", "reloading the composer presets cannot retarget an open approval")
        win.presets = original
        card.shape.set_selected(2)
        win.key(None, Gdk.KEY_a, 0, alt)
        yield lambda: len(calls("image")) == pictures + 1 and not win.busy() and kinds()[-3:] == ["user", "image", "check"], "changed, the picture is made from the user's words"
        check(calls("reply")[-1] == ("reply", fox, False) and calls("image")[-1][2:5] == ("a red fox in a green hat", "quality", "wide")
              and not [c for c in calls("note") if c[1] == fox], "the model's own request was denied, and its words never reached the image program")
        check(drawn("user", -1).words.get_text() == "a red fox in a green hat", "they are in the conversation as the user's")
        win.reviewing.set_active(False)
        win.modes["ask"].emit("clicked")

        # The refine strip: every picture made here, to step through and change.
        win.imaging.set_active(True)
        for words_ in ("a cube, first try", "a cube, second try"):
            win.buffer.set_text(words_)
            win.send()
            yield lambda: not win.busy() and not win.text() and drawn("check", -1).words.get_text() == "Matches the request", f"a picture is made: {words_}"
        yield lambda: win.strip.get_visible() and len(win.thumbs) == 3, "the strip holds every picture made in the conversation"
        found = win.found_versions
        first_cube, second_cube = ("a cube, " + which + " try\nSoft side lighting." for which in ("first", "second"))
        check([v["prompt"] for v in found] == ["a red fox in a green hat", first_cube, second_cube]
              and all(win.thumbs[v["key"]].get_tooltip_text() == v["prompt"] for v in found),
              "oldest first, each with its words on hover")
        yield lambda: all(win.thumbs[v["key"]].get_child() is not None for v in found), "each a thumbnail"
        original = win.presets
        win.presets = {**original, "edits": ["quality"]}
        win.found_versions[1]["preset"] = "edit"
        win.thumbs[found[1]["key"]].emit("clicked")
        check(win.preset == "quality", "a saved edit selects the combined preset when the old entry is gone")
        win.presets = original
        win.thumbs[found[1]["key"]].emit("clicked")
        check(win.text() == first_cube and win.version == found[1]["key"] and win.seed == found[1]["seed"] and win.keep.get_visible()
              and win.keep.get_label() == f"Keep seed {found[1]['seed']}" and win.thumbs[found[1]["key"]].has_css_class("chosen"), "a click loads that picture's request back")
        win.prompt.preview.emit("clicked")
        win.prompt.preview.emit("clicked")
        check(win.text() == first_cube and not win.prompt.toggle.get_active(), "cancel on a saved version keeps its rendered text literal")
        win.prompt.preview.emit("clicked")
        yield lambda: win.prompt.original is not None, "preview on a previous version"
        win.prompt.preview.emit("clicked")
        check(win.text() == first_cube and not win.prompt.toggle.get_active(), "undo preserves the saved version without double enhancement")
        check(win.key(None, Gdk.KEY_Left, 0, alt) is True and win.version == found[0]["key"] and win.text() == "a red fox in a green hat" and win.shape == "wide", "Alt+Left steps to the one before, with its shape")
        win.newer.emit("clicked")
        win.key(None, Gdk.KEY_Right, 0, alt)
        win.key(None, Gdk.KEY_Right, 0, alt)
        check(win.version == found[2]["key"] and win.text() == second_cube, "the buttons and Alt+Right step forward, and stop at the newest")
        win.thumbs[found[1]["key"]].emit("clicked")
        win.keep.set_active(True)
        enhancements = len(calls("enhance"))
        win.buffer.set_text("a cube, first try, at night")
        win.send()
        yield lambda: not win.busy() and len(win.thumbs) == 4, "with Keep seed the changed words are made again"
        check(calls("seed")[-1] == ("seed", found[1]["seed"]) and calls("image")[-1][2] == "a cube, first try, at night" and win.found_versions[-1]["seed"] == found[1]["seed"], "from the same seed")
        seeds = len(calls("seed"))
        drawn("check", -1).again.emit("clicked")
        yield lambda: not win.busy() and len(win.thumbs) == 5, "Try again makes another"
        check(len(calls("seed")) == seeds and calls("image")[-1][2] == "a cube, first try, at night", "with the same words and a new seed")
        check(len(calls("enhance")) == enhancements, "saved versions and retries never enhance twice")
        win.thumbs[found[1]["key"]].emit("clicked")
        win.buffer.set_text("try again with more fog")
        win.send()
        yield lambda: not win.busy() and len(win.thumbs) == 6, "retry the selected thumbnail with a visual change"
        check(calls("image")[-1][2] == "a cube, first try\nmore fog", "a selected version keeps its own subject")
        win.buffer.set_text("")
        win.imaging.set_active(False)
        check(not win.strip.get_visible() and win.key(None, Gdk.KEY_Left, 0, alt) is False, "outside image mode there is no strip, and Alt+Left is the input's own")

        # The engine is restarted underneath the window (another process, another port): it attaches again by itself.
        win.open("ses_fake3")
        yield lambda: win.convo.loaded, "a conversation is open"
        win.buffer.set_text("typed before the restart")
        win.attach_file(str(backend.folder / "made.png"))
        yield lambda: len(win.chips) == 1, "with words typed and a picture attached"
        old = win.client
        backend.restart()
        win.watch_pause()
        yield lambda: win.client is backend.client and win.client is not old and win.state == "up" and any(r.session["id"] == "ses_fake8" for r in win.rows()), "what the new engine holds is listed without Start being pressed"
        check(win.note.get_text() == "Reconnected" and win.text() == "typed before the restart" and len(win.chips) == 1 and win.current == "ses_fake3"
              and not win.start.get_visible() and win.convo.loaded, "a short line says so, and nothing typed or attached is lost")
        yield lambda: old.live == 0 and backend.client.live == 1, "the old stream is let go: one reader, of the new engine"
        backend.client.queue.put({"type": "down"})
        yield lambda: win.state == "up" and win.client is backend.client and backend.client.live == 1 and win.note.get_text() == "Reconnected", "a stream that ends is opened again, once"
        win.buffer.set_text("")
        win.unattach(win.chips[0])
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(not win.win.get_visible() and not win.closed, "Escape hides the window; the program stays")
        if not app.hidden:
            win.do("present", {})

        # Scrolling: the pane follows the bottom only while the user is there. The window is laid out by hand here, so
        # this holds with no compositor frames too (a window that is hidden, or parked on a workspace out of sight).
        def lay(width=1080):
            root = win.win.get_child()
            root.measure(Gtk.Orientation.HORIZONTAL, -1)
            root.measure(Gtk.Orientation.VERTICAL, width)
            root.allocate(width, 740, -1, None)
            return True
        adj = win.scroller.get_vadjustment()
        bottom = lambda: adj.get_upper() - adj.get_page_size()

        def visible(widget, parent):
            ok, bounds = widget.compute_bounds(parent)
            return ok and bounds.get_height() > 0 and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= parent.get_height() + 1

        win.open("ses_fake6")
        yield lambda: kinds().count("user") == 12 and len(win.drawn) >= 24, "a long conversation opens"
        yield lambda: lay() and bottom() > 200 and adj.get_value() >= bottom() - 1, "it opens at its end"
        root = win.win.get_child()
        # A correct adjustment alone does not guarantee GTK actually painted the child in the viewport.
        yield lambda: lay() and visible(win.drawn[-1][1].root, win.scroller), "the last item is actually on screen"
        for n in range(2):
            request = ask("wi_image", prompt="A striped hot air balloon over the mountains. " * 12)
            yield lambda: win.pending is card_of(request) and lay() and visible(win.pending.allow, root), "the picture approval is reachable"
            check(win.pending.card.get_parent() is win.requests and visible(win.pending.deny, root), "both buttons stay outside the transcript")
            if n == 0:
                win.pending.prompt.get_buffer().set_text("Different words")
                check(not win.pending.always.get_visible(), "editing never grants the original request")
                win.modes["auto"].emit("clicked")
                check(win.pending is card_of(request) and win.pending.state == "waiting", "switching to Auto keeps an edited picture waiting")
                win.modes["ask"].emit("clicked")
                win.pending.deny.emit("clicked")
            else:
                win.pending.allow.emit("clicked")
            yield lambda: (not win.pending and not win.busy() and lay() and not win.scroll_pending
                           and visible(card_of(request).root, win.scroller) and adj.get_value() >= bottom() - 1), "receipt stays in view after layout settles"
            check(win.stick, "answering keeps the chat at the end")
        adj.set_value(0)
        check(not win.stick and win.latest.get_visible(), "scrolling up exposes Latest")
        win.buffer.set_text("typed while reading")
        opened = drawn("text", 3)
        pinned = ask("wi_shell", command="true")
        yield lambda: win.pending is card_of(pinned) and lay() and visible(win.pending.deny, root), "an approval is visible while reading older messages"
        height = adj.get_upper()
        win.event({"type": "delta", "session": "ses_fake6", "message": "msg_tail", "ordinal": 0, "kind": "text", "text": "A line that arrives.\n\n" * 8}, win.client)
        win.refresh()
        yield lambda: kinds()[-1] == "text", "and a chunk streams after it"
        yield lambda: lay() and adj.get_upper() > height, "the window lays them out"
        check(adj.get_value() == 0 and not win.stick and bottom() > 200, f"the place being read did not move: {adj.get_value()}")
        card_of(pinned).deny.emit("clicked")
        yield lambda: not win.busy() and all(m.get("read") for m in win.convo.messages) and "msg_tail:t0" not in widgets(), "the card is answered and the turn is read again"
        check(lay() and adj.get_value() == 0 and not win.stick and drawn("text", 3) is opened, f"nor when the turn ended: {adj.get_value()}")
        win.latest.emit("clicked")
        check(win.stick and not win.latest.get_visible(), "Latest follows the end again")
        height = adj.get_upper()
        win.event({"type": "delta", "session": "ses_fake6", "message": "msg_more", "ordinal": 0, "kind": "text", "text": "More lines.\n\n" * 8}, win.client)
        yield lambda: "msg_more:t0" in widgets() and lay() and adj.get_upper() > height and adj.get_value() >= bottom() - 1, "more arrives"
        check(adj.get_value() >= bottom() - 1, f"the end stays in view: {adj.get_value()} of {bottom()}")
        check(win.text() == "typed while reading", "and the typed words are still there")
        win.buffer.set_text("")
        win.modes["auto"].emit("clicked")
        win.reviewing.set_active(True)
        yield lambda: backend.mode == "auto" and backend.reviewing, "two quick settings changes persist together"
        check(win.approve.get_label() == "Auto", "Auto is visible on the current chat")
        away = backend.client.ask("ses_fake3", "wi_desk_act", {"action": "go", "workspace": "7"})
        yield lambda: ("reply", away, True) in calls("reply"), "Auto answers a background desktop request"
        local = backend.client.ask("ses_fake3", "wi_work", {"task": "add the totals"})
        yield lambda: ("reply", local, True) in calls("reply"), "Auto answers a local sandbox request"
        check(win.current == "ses_fake6" and win.pending is None, "background work stays in its own chat")
        last = ask("wi_image", prompt="A lighthouse at dusk")
        yield lambda: win.pending is card_of(last) and lay() and visible(win.pending.allow, root), "Auto respects picture review"
        if app.hidden:
            lay(1902)
            check(900 < win.scroller.get_width() <= 1040 and visible(win.pending.allow, root), "a wide window keeps the controls near the conversation")
            lay()
            check(win.scroller.get_width() < 800 and visible(win.pending.allow, root), "the pane fits again after resizing")
        win.modes["ask"].emit("clicked")
        win.reviewing.set_active(False)
        yield lambda: backend.mode == "ask" and not backend.reviewing, "both settings can be turned off again"
        if shot and win.win.get_mapped():
            yield lambda: time.monotonic() - began[0] > 0.6 if began else began.append(time.monotonic()), "the window settles"
            check(win.snapshot(shot) and open(shot, "rb").read(8) == b"\x89PNG\r\n\x1a\n", "the window's own picture is saved")

        win.new()
        win.settings_loaded = False
        backend.image_options.update(image_enhance=False, image_check=False, image_shape="tall", image_preset="fast")
        win.do("image", {"image": "a direct image without chat inference"})
        check(win.pending_image and not win.busy(), "the launcher waits for saved image settings")
        win.load_settings()
        yield lambda: not win.busy() and kinds() == ["user", "image", "check"], "direct picture without a check"
        check(calls("image_only") and calls("image")[-1][3:5] == ("fast", "tall")
              and calls("image_options")[-1][1] is False and drawn("check").words.get_text() == "Not checked",
              "an unchecked picture can start a chat without preparing the text model")
        win.shape_menu.set_selected(2)
        check(backend.image_options["image_shape"] == "tall", "shape stays in this chat")
        win.buffer.set_text("try again with the settings I toggled manually")
        win.send()
        yield lambda: not win.busy() and kinds().count("image") == 2, "the retry makes exactly one picture"
        check(calls("image")[-1][2:5] == ("a direct image without chat inference", "fast", "wide"),
              "a typed retry uses the original subject and the new shape")
        win.save_defaults.emit("clicked")
        yield lambda: backend.image_options["image_shape"] == "wide", "only explicit image defaults are saved"
        win.presets["edits"] = ["quality"]
        win.presets["strength"]["quality"] = None
        reference = [{"name": "boat.png", "path": "/example/boat.png", "kind": "image", "ours": False}]
        win.set_chips(reference)
        check(win.preset == "fast", "the saved choice wins when adding a reference")
        win.explicit_preset = False
        win.set_chips(reference)
        check(win.preset == "quality" and win.go.get_label() == "Edit image" and not win.refrow.get_visible(),
              "a first reference suggests an edit model without the variation slider")
        win.set_chips([])
        win.check_result.set_active(True)
        win.imaging.set_active(False)
        win.modes["auto"].emit("clicked")
        patch = {"preset": "fast", "size": "ultrawide", "seed": 0, "steps": 6,
                 "lora": "a" * 16, "lora_strength": 0.7, "local_check": False}
        win.event({**settings_event, "session": win.current,
                   "part": {**settings_event["part"], "settings": patch}}, win.client)
        request = ask("wi_image", prompt="Snowy ridgeline")
        yield lambda: win.pending and win.pending.ident == request, "Auto pauses when the model misses selected settings"
        check(win.pending.edited()[1:] == ("fast", "ultrawide", True) and not win.pending.always.get_visible(),
              "the review shows this chat’s canvas and model")
        win.pending.allow.emit("clicked")
        yield lambda: calls("image")[-1][2] == "Snowy ridgeline" and not win.busy(), "the reviewed settings reach one render"
        check(calls("image")[-1][3:5] == ("fast", "ultrawide") and calls("image_options")[-1][1:] == (False, 6)
              and calls("lora")[-1][1:] == ("a" * 16, 0.7) and calls("seed")[-1][1] == 0,
              "the review keeps the adapter weight, steps and seed zero")
        win.modes["ask"].emit("clicked")
        check(win.picker.get_popover() is win.model_menu, "the chat model menu returns to the chat toolbar")
        yield from private_hosts()

    def focus_mode():
        """Focus mode over the fake microphone (see FakeEngine.voice): --listen, Alt+S, stop-on-pause, Escape, recordings
        started elsewhere or ending by themselves, the orb's place and the edge light."""
        words, sent, starts = "what is on workspace two", len(calls("send")), backend.heard.count("start")
        alt_s = lambda: win.key(None, Gdk.KEY_s, 0, Gdk.ModifierType.ALT_MASK)

        def lay(width):
            root = win.win.get_child()
            root.measure(Gtk.Orientation.HORIZONTAL, -1)
            root.measure(Gtk.Orientation.VERTICAL, width)
            root.allocate(width, 740, -1, None)
            return True
        win.do("listen", {})
        yield lambda: win.voice == "listening" and win.mic.has_css_class("recording"), "--listen starts the window's own recording"
        check(backend.heard.count("start") == starts + 1 and win.meter.get_visible() and not win.orb.get_visible(), "the ordinary window shows a meter, not the orb")
        win.do("listen", {})
        check(backend.heard.count("start") == starts + 1 and win.voice == "listening", "--listen while it listens starts nothing")
        yield lambda: win.meter.level > 0.3, "the meter follows the voice"
        alt_s()
        yield lambda: win.voice == "idle" and win.text() == words, "Alt+S stops it: the words land in the input"
        check(len(calls("send")) == sent and backend.heard[-1] == "stop" and not win.meter.get_visible(), "nothing is sent by itself")
        win.buffer.set_text("")
        backend.stop_on_pause = 0.5
        win.load_focus()
        yield lambda: win.focus["stop_on_pause"] == 0.5, "stop-on-pause is read from the settings"
        alt_s()
        yield lambda: win.voice == "listening", "Alt+S starts a recording"
        yield lambda: win.voice == "idle" and win.text() == words, "a pause ends it by itself, the words in the input"
        check(len(calls("send")) == sent and backend.heard[-2:] == ["start", "stop"], "a pause sends nothing either")
        win.buffer.set_text("")
        shown, toggle = win.win.get_visible(), {"action": "toggle", "session": None, "snapshot": None}
        win.speak()
        yield lambda: win.voice == "listening", "the mic listens again"
        win.do("hide", {**toggle, "listen": True})
        check(win.voice == "transcribing" and win.win.get_visible() == shown, "the one hotkey pressed again stops the recording, not hiding the window")
        yield lambda: win.voice == "idle" and win.text() == words, "its words land in the input"
        check(backend.heard[-1] == "stop" and len(calls("send")) == sent, "and nothing is sent")
        win.buffer.set_text("")
        win.speak()
        yield lambda: win.voice == "listening", "the mic listens again"
        ident = backend.recording["id"]
        win.key(None, Gdk.KEY_Escape, 0, 0)
        yield lambda: backend.heard[-1] == "cancel" and backend.recording is None, "Escape cancels the window's own recording"
        check(win.voice == "idle" and win.win.get_visible() == shown and win.text() == "" and backend.named == ident, "by its id, and does nothing else")
        cancels = backend.heard.count("cancel")
        win.speak()
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(backend.heard.count("cancel") == cancels and win.voice == "idle", "Escape while it starts asks nothing yet: it may be someone else's")
        yield lambda: backend.heard.count("cancel") == cancels + 1 and backend.recording is None, "and cancels it once the reply shows it is the window's"
        check(win.voice == "idle" and not win.meter.get_visible() and win.begun is None and backend.named, "by its id; the mic is back at rest")
        win.speak()
        yield lambda: win.voice == "listening", "the mic listens once more"
        win.do("hide", toggle)
        check(win.voice == "transcribing" and not win.win.get_visible(), "a plain --toggle that hides ends the window's own recording first")
        yield lambda: win.voice == "idle" and win.text() == words, "its words land in the input of the hidden window"
        check(backend.heard[-1] == "stop" and backend.recording is None and len(calls("send")) == sent, "and nothing is sent")
        win.buffer.set_text("")
        if not app.hidden:
            win.do("present", {})
        win.speak()
        win.do("hide", toggle)
        check(win.voice == "idle" and not win.win.get_visible() and backend.heard[-1] == "start", "a plain --toggle while it starts hides and gives it up")
        yield lambda: win.begun is None and backend.recording is None and backend.heard[-1] == "cancel", "the hidden window never keeps it running"
        if not app.hidden:
            win.do("present", {})
        win.speak()
        yield lambda: win.voice == "listening", "the mic listens yet again"
        stops = backend.heard.count("stop")
        backend.recording = {"since": None, "mode": "type", "id": "0badc0de"}      # it ended elsewhere, and a key's runs now
        yield lambda: win.voice == "idle" and "Another one" in win.note.get_text(), "a status naming another recording ends the window's"
        check(backend.heard.count("stop") == stops and backend.heard[-1] == "start" and backend.recording["id"] == "0badc0de",
              "and that one is neither stopped nor cancelled")
        backend.recording = None
        backend.elsewhere = "type"
        alt_s()
        win.key(None, Gdk.KEY_Escape, 0, 0)
        yield lambda: win.begun is None, "a start given up at once is answered"
        check(backend.heard[-1] == "start" and backend.recording and backend.recording["since"] is None and win.voice == "idle",
              "Escape while it starts never cancels a recording someone else started")
        alt_s()
        yield lambda: win.voice == "idle" and "already running" in win.note.get_text(), "a recording someone else started is not taken over"
        check(win.orb.tone == "off" and not win.meter.get_visible(), "nothing of it is shown as the window's")
        win.do("hide", {**toggle, "listen": True})
        check(backend.heard[-1] == "start" and backend.recording and not win.win.get_visible(), "the hotkey leaves it alone and hides the window")
        if not app.hidden:
            win.do("present", {})
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(backend.heard[-1] == "start" and backend.recording and not win.win.get_visible(), "Escape neither stops nor cancels it, it hides the window")
        if not app.hidden:
            win.do("present", {})
        backend.elsewhere = backend.recording = None
        backend.ends = "The recording reached its time limit and was discarded."
        win.speak()
        yield lambda: win.voice == "idle" and win.note.get_text() == backend.ends, "a recording that ends by itself says why"
        backend.ends, real, backend.voice = None, backend.voice, refuse
        win.speak()
        yield lambda: win.voice == "idle" and "busy" in win.note.get_text() and win.orb.tone == "error", "a start that fails shows it"
        backend.voice = real
        yield lambda: win.orb.tone == "off", "briefly"

        full, asked = [False], []                             # the compositor's part: no window is ever full screen here
        win.full = lambda: full[0]
        win.win.present = lambda: asked.append("present") or app.hidden or Gtk.Window.present(win.win)
        win.win.fullscreen, win.win.unfullscreen = (lambda: asked.append("full")), (lambda: asked.append("leave"))
        backend.focus = True
        win.do("present", {})
        yield lambda: win.focus["focus"] and asked == ["present", "full"], "focus mode shows the window full screen"
        full[0] = True
        win.search.set_text("zz")
        win.searched()
        win.refit()
        check(not win.sidebar.get_visible(), "with the conversation list folded away")
        check(win.search.get_text() == "" and not win.query, "and no search left filtering it unseen")
        win.key(None, Gdk.KEY_f, 0, Gdk.ModifierType.CONTROL_MASK)
        check(win.switch.get_visible() and not ((f := win.win.get_focus()) and f.is_ancestor(win.sidebar)), "Ctrl+F opens the switcher instead of the hidden search")
        win.key(None, Gdk.KEY_f, 0, Gdk.ModifierType.CONTROL_MASK)
        check(win.switch.get_visible(), "and leaves it open")
        win.key_switcher()
        if app.hidden:
            lay(1902)
            yield lambda: win.orb.get_visible() and lay(1902), "a wide full-screen window has a place for the orb"
            (ok, place), column = win.orb.compute_bounds(win.frame), win.scroller.compute_bounds(win.frame)[1]
            check(ok and place.get_width() >= 120 and place.get_x() > column.get_x() + column.get_width() and place.get_x() + place.get_width() <= 1902,
                  f"right of the conversation column: {place.get_x()}+{place.get_width()}")
            lay(3440)
            (ok, place), side = win.orb.compute_bounds(win.frame), (3440 + 1040) // 2        # the column at its widest, centred
            check(ok and (place.get_width(), place.get_height()) == (420, 220) and place.get_x() - side == 3440 - place.get_x() - place.get_width(),
                  f"no bigger than the orb itself, centred in the space: {place.get_x()}+{place.get_width()}x{place.get_height()}")
            lay(1902)
            check(win.orb.tone == "off" and not win.orb.tick and not win.orb.fade, "an idle orb draws nothing")
        win.speak()
        yield lambda: win.voice == "listening" and win.orb.tone == "listening" and win.orb.level > 0.3, "the orb follows the voice"
        check(not app.hidden or not win.meter.get_visible(), "and the meter stays away")
        yield lambda: win.voice == "idle" and win.orb.tone == "off" and win.text() == words, "a pause ends it and the orb goes out"
        win.buffer.set_text("")
        win.event({"type": "running", "session": win.current}, win.client)
        check(win.current and win.win.has_css_class("working") and win.win.has_css_class("fullscreen"), "a running conversation lights the edge")
        win.event({"type": "idle", "session": win.current}, win.client)
        check(not win.win.has_css_class("working"), "and the light goes out when it ends")
        win.key(None, Gdk.KEY_Escape, 0, 0)
        check(not win.win.get_visible() and "leave" not in asked, "Escape hides a focus-mode window at once")
        # A login preload (--hidden, the first call only): built unseen, it starts the engine and reads focus mode.
        backend.up, full[0], win.focus = False, False, {"focus": False, "stop_on_pause": 0.0}
        backend.client.queue.put({"type": "down"})
        yield lambda: win.state == "down" and win.client is None and not win.connecting, "the engine has stopped"
        asked.clear()
        starts = backend.heard.count("start")
        win.do("preload", model.parse_args(["--hidden"]))
        yield lambda: win.state == "up" and win.client is backend.client and win.focus["focus"], "a preload starts the engine and reads focus mode"
        check(backend.up and not asked and not win.win.get_visible() and win.voice == "idle" and backend.heard.count("start") == starts,
              "without showing the window, going full screen or listening")
        for step in model.steps_for(model.parse_args(["--toggle"]), win.win.get_visible(), win.win.is_active()):
            win.do(step, model.parse_args(["--toggle"]))
        check(asked == ["present", "full"], "the next press shows the preloaded window full screen at once")
        full[0] = True
        yield lambda: not win.sidebar.get_visible() and win.win.has_css_class("fullscreen"), "with the conversation list folded away"

        class Handed:                                       # a later `wi-assistant --hidden`, as the session bus hands it over
            def get_arguments(self):
                return ["wi-assistant", "--hidden"]

            def printerr_literal(self, text):
                raise AssertionError(text)
        client, shown = win.client, win.win.get_visible()
        check(app.do_command_line(Handed()) == 0 and asked == ["present", "full"] and win.win.get_visible() == shown == (not app.hidden)
              and win.client is client and not win.connecting, "--hidden handed to the running window changes nothing")
        full[0], backend.focus, backend.stop_on_pause = False, False, 0.0
        win.load_focus()
        yield lambda: not win.focus["focus"] and win.sidebar.get_visible() and not win.win.has_css_class("fullscreen"), "out of full screen the list comes back"
        if app.hidden:
            lay(1080)
            yield lambda: not win.orb.get_visible(), "and the orb's place goes"
        del win.full, win.win.present, win.win.fullscreen, win.win.unfullscreen
        if not app.hidden:
            win.do("present", {})

    def private_hosts():
        # Use only the demo engine. Capture the binding exactly as the real client would receive it.
        client, routed = backend.client, []
        host = {"name": "home@gemma3:12b", "host": "home", "host_label": "Home", "port": 11436, "id": "gemma3:12b",
                "label": "Home · Gemma 3", "tools": False, "available": True, "default": False}
        name, grant = host["name"], (host["name"], host["port"], "ollama", False, host["label"])
        tools = {**host, "name": "home@demo:9b", "id": "demo:9b", "label": "Home · Demo", "tools": True}
        client.offered.extend([host, tools, {**host, "name": "away@demo", "host": "away", "host_label": "Away", "port": 11437,
                                            "id": "demo", "label": "Away · Demo", "available": False, "note": "host offline"}])

        def trace(method):
            original = getattr(client, method)

            def call(*args, **kwargs):
                routed.append((method, kwargs.pop("confirmed_host", None)))
                return original(*args, **kwargs)
            setattr(client, method, call)

        methods = ("switch_model", "create", "send", "image_turn", "reply_permission")
        for method in methods:
            trace(method)
        win.new()
        win.load_models()
        yield lambda: name in win.picks, "the picker lists configured hosts"
        check(not win.picks["away@demo"].get_sensitive() and "host offline" in win.picks["away@demo"].get_label()
              and "chat only" in win.picks[name].get_label(), "the picker distinguishes chat-only models and offline hosts")
        win.buffer.set_text("compare these")
        win.attach_file(str(backend.folder / "made.png"))
        yield lambda: len(win.chips) == 1, "a draft with a picture"
        win.picks[name].emit("clicked")
        yield lambda: win.host_dialog, "a host selection requires confirmation"
        check(win.host_dialog.get_modal() and win.host_dialog.get_focus() == win.host_dialog.cancel
              and win.host_dialog.confirm.get_label() == "Connect", "the host prompt defaults to Cancel and promises no send")
        win.host_dialog.cancel.emit("clicked")
        yield lambda: win.host_dialog is None, "the connection can be declined"
        check(not routed and not win.host_grants and win.text() == "compare these" and len(win.chips) == 1,
              "declining keeps the draft local and intact")
        win.picks[name].emit("clicked")
        host["port"] = 11438
        win.load_models()
        yield lambda: any(m.get("port") == 11438 for m in win.models), "the endpoint changed during confirmation"
        win.host_dialog.confirm.emit("clicked")
        check(not routed and not win.host_grants and not win.host_banner.get_visible(), "a stale prompt cannot connect to a different port")
        host["port"] = grant[1]
        win.load_models()
        yield lambda: any(m["name"] == name and m.get("port") == grant[1] for m in win.models), "the configured endpoint is back"
        win.picks[name].emit("clicked")
        win.host_dialog.confirm.emit("clicked")
        yield lambda: win.host_banner.get_visible(), "the selected host is visible"
        check(not win.effort.get_visible(), "local effort is hidden for a server")
        check("Home" in win.host_name.get_text() and not win.worker.get_visible() and not routed,
              "a chat-only host has no work picker and selection alone sends nothing")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again"], "the connected chat receives a reply"
        first = win.current
        check(routed == [("create", grant), ("send", grant)], f"new chat and send use the approved host and port: {routed}")
        check(win.host_grants == {first: grant} and calls("send")[-1][3],
              f"the attachment was sent and the grant belongs only to this chat: {first}, {win.host_grants}")
        win.imaging.set_active(True)
        check(win.host_banner.get_visible(), "image mode still shows where picture checks go")
        win.prompt.toggle.set_active(True)
        check(win.prompt.effective == "example:9b", "automatic enhancement stays on-device in a server chat")
        check(not win.check_result.get_active() and "server" in win.image_notice.get_text(), "local checks do not grant private checks")
        win.check_result.set_active(True)
        check(win.check_picker.get_label() == "Home · Gemma 3" and "Home" in win.image_notice.get_text(),
              "a private result check names its destination")
        win.buffer.set_text("a tall tree")
        win.send()
        yield lambda: not win.busy() and kinds()[-1:] == ["check"], "the picture is checked"
        check(calls("enhance")[-1] == ("enhance", "example:9b", "a tall tree"), "only the local helper prepared the prompt")
        check(routed[-1] == ("image_turn", grant) and calls("image_options")[-1][1] and calls("check_model")[-1][1] == name,
              "picture checks carry the selected model and approval")
        win.imaging.set_active(False)
        win.host_grants.clear()
        win.buffer.set_text("continue")
        win.send()
        yield lambda: win.host_dialog, "resuming a host chat requires a fresh connection"
        check(routed[-1][0] == "image_turn", "no text leaves before reconnecting")
        win.host_dialog.confirm.emit("clicked")
        yield lambda: not win.busy() and calls("send")[-1][2] == "continue", "reconnecting sends the pending draft"
        check(routed[-2:] == [("switch_model", grant), ("send", grant)], "reconnect reapplies the approved host's tool policy before sending")
        win.host_local.emit("clicked")
        yield lambda: not win.switching and not win.host_banner.get_visible(), "the conversation can return to this device"
        check(routed[-1] == ("switch_model", None) and first not in win.host_grants, "returning revokes the host grant")
        win.picks[name].emit("clicked")
        yield lambda: win.host_dialog, "switching an existing chat asks before sharing its history"
        win.host_dialog.confirm.emit("clicked")
        yield lambda: not win.switching and win.host_banner.get_visible(), "the host is selected for this conversation"
        check(routed[-1] == ("switch_model", grant), "the model switch names the approved host and port")
        win.new()
        check(not win.host_banner.get_visible() and win.worker.get_visible(), "new conversations start local")
        win.buffer.set_text("another opinion")
        win.send()
        yield lambda: not win.busy() and kinds() == ["user", "text", "again"], "the local conversation finishes"
        check(routed[-2:] == [("create", None), ("send", None)], "the other chat's grant cannot travel")
        before = win.current
        drawn("again").buttons[name].emit("clicked")
        yield lambda: win.host_dialog, "Ask again needs a separate connection"
        check(win.current == before and routed[-1] == ("send", None) and win.host_dialog.confirm.get_label() == "Connect and send",
              "Ask again discloses that approval will send, with the original still open")
        win.host_dialog.confirm.emit("clicked")
        yield lambda: win.current not in (None, before, first) and not win.busy(), "Ask again opens a new host chat"
        check(routed[-2:] == [("create", grant), ("send", grant)] and calls("send")[-1][2] == "another opinion",
              "only the approved request is retried on the host")
        win.picks[tools["name"]].emit("clicked")
        yield lambda: win.host_dialog, "enabling tools on the same host requires approval"
        win.host_dialog.confirm.emit("clicked")
        yield lambda: not win.switching and win.worker.get_visible(), "the connected model allows tools"
        win.host_grants.clear()
        win.modes["all"].emit("clicked")
        request = ask("wi_desk_act", action="go", workspace="3")
        yield lambda: win.pending is card_of(request) and win.host_connect.get_visible(), "Allow everything waits for reconnection"
        win.pending.allow.emit("clicked")
        check(win.pending.state == "waiting" and routed[-1][0] == "switch_model", "a click cannot bypass reconnection either")
        win.host_connect.emit("clicked")
        win.host_dialog.confirm.emit("clicked")
        yield lambda: ("reply", request, True) in calls("reply") and not win.busy(), "the selected tool policy resumes after connection"
        check(routed[-1] == ("reply_permission", (tools["name"], tools["port"], "ollama", True, tools["label"])),
              "approvals also carry the model, port and tool policy")
        win.invalidate_models()
        check(not win.picks and not win.host_grants and win.host_args(win.current) is None,
              "stale server choices and grants disappear immediately on refresh")
        for method in methods:
            delattr(client, method)

    began, steps, waiting = [], script(), {"for": None, "what": "", "since": 0}

    def end(code, line):
        print(line, file=sys.stderr if code else sys.stdout, flush=True)
        app.code = code
        os.kill(os.getpid(), signal.SIGTERM)                # as systemd stops the preload service: the window closes as Close does
        return False

    def tick():
        try:
            while True:
                if waiting["for"] is None:
                    condition, what = next(steps)
                    waiting.update({"for": condition, "what": what, "since": time.monotonic()})
                if waiting["for"]():
                    waiting["for"] = None
                elif time.monotonic() - waiting["since"] > 8:
                    return end(1, f"selftest FAILED waiting for: {waiting['what']} (note: {win.note.get_text()!r})")
                else:
                    return True
        except StopIteration:
            return end(0, f"selftest ok: {count[0]} checks")
        except Exception as error:
            return end(1, f"selftest FAILED: {type(error).__name__}: {error}")
    GLib.timeout_add(20, tick)
