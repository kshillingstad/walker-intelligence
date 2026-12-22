"""Small, local, non-generative workflows for a Walker dmenu adapter."""
import re
import subprocess
import time
from actions.hyprland import focus

SIGNAL = re.compile(r"\b(error|fatal|failure|failed|denied|exception|panic|timeout|missing|warning)\b", re.I)


def excerpt(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return next((line for line in lines if SIGNAL.search(line)), lines[0] if lines else "")[:180]


def choose(command, prompt, labels):
    rows = [" ".join(label.replace("\0", "").split()) for label in labels]
    if not rows:
        command("notify-send", "Intelligence", "No matching items")
        return
    try:
        choice = command("walker", "-d", "-i", "-p", prompt,
                         data=("\n".join(rows) + "\n").encode(), timeout=None).strip()
    except subprocess.CalledProcessError:
        return
    if choice.isdigit() and int(choice) < len(rows):
        return int(choice)


class Flows:
    def __init__(self, command, clients, active, read, records, search, save, menu, ready, allow_read=lambda: True, present=None):
        self.allow_read = allow_read
        self.present = present
        self.command, self.clients, self.active = command, clients, active
        self.read, self.records, self.search = read, records, search
        self.save, self.menu, self.ready = save, menu, ready

    def pick(self, title, labels):
        index = choose(self.command, title, labels)
        if self.ready():
            return index

    def notify(self, message):
        self.command("notify-send", "Intelligence", message)

    def review(self, text, can_save, app=""):
        if not text:
            return self.notify("No readable text or capture cancelled")
        if self.present:
            if self.ready():
                return self.present(text, app, self.save if can_save else None, self.search, self.ready)
            return
        signal = excerpt(text)
        related = [r for r in self.search(signal) if r[3] != text][:5]
        options = [f"Copy full text · {signal}"]
        if can_save:
            options.append("Save to window captures")
        start = len(options)
        for _, kind, key, body, _ in related:
            options.append(f"Copy related · {key if kind == 'file' else kind} · {excerpt(body)}")
        i = self.pick("Review · " + signal[:64], options)
        if i is None:
            return
        if i == 0:
            self.command("wl-copy", data=text.encode())
        elif i < start:
            self.notify("Window text saved" if self.save(text) else "Could not save text")
        else:
            self.command("wl-copy", data=related[i-start][3].encode())

    def run(self, name):
        if name == "flows":
            choices = ["understand", "resume", "screenshots", "search"]
            labels = ["Understand a window", "Resume work", "Review screenshots", "Search memory"]
            if not self.allow_read():
                choices, labels = choices[1:], labels[1:]
            i = self.pick("Run a flow", labels)
            if i is None:
                return
            name = choices[i]
        if name == "understand" and not self.allow_read():
            return self.notify("OCR disabled")
        if name == "search":
            return self.menu()
        wins = [] if name == "screenshots" else self.clients()
        rows = [] if name == "understand" else [
            r for r in self.records() if r[0] == "screenshot" or
            (name == "resume" and r[0] in ("screen", "error"))][:40]
        labels = [f"{time.strftime('%a %H:%M', time.localtime(stamp))} · {kind} · {excerpt(body)}"
                  for kind, _, body, stamp in rows]
        labels.extend(f"{'Focus' if name == 'resume' else 'Read'} · {w['class']} · {w.get('title', '')}"
                      for w in wins)
        i = self.pick({"understand": "Understand which window?", "resume": "Resume work",
                       "screenshots": "Review screenshots"}[name], labels)
        if i is None:
            return
        if i < len(rows):
            return self.review(rows[i][2], rows[i][0] == "screenshot", rows[i][0])
        win = wins[i - len(rows)]
        if not focus(win, self.clients, self.active, self.command):
            return self.notify("Window changed or closed")
        if name == "understand" and self.ready() and self.allow_read():
            self.review(self.read(win), True, win["class"])
