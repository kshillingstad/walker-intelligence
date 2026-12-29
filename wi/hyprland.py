"""Window identities are data, never shell commands."""
import re
import time

PRIVATE = re.compile(r"incognito|private (window|browsing)|inprivate|password|bitwarden|1password|keepass", re.I)


def eligible(win, allowed):
    return (win.get("mapped", True) and not win.get("hidden") and
            bool(re.fullmatch(r"0x[0-9a-fA-F]+", win.get("address", ""))) and
            win.get("class", "").lower() in allowed and not PRIVATE.search(win.get("title", "")))


def same(a, b):
    return all(a.get(k) == b.get(k) for k in ("address", "pid", "class", "title"))


def focus(target, clients, active, command):
    if not any(same(target, w) for w in clients()):
        return False
    command("hyprctl", "dispatch", "focuswindow", "address:" + target["address"])
    for _ in range(25):
        time.sleep(.04)
        if same(target, active()):
            time.sleep(.18)
            return same(target, active())
    return False
