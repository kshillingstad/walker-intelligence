# Notification digest and catch-up

`workstation-intelligence` groups [Mako](https://github.com/emersion/mako)
notifications into menus for [Walker](https://github.com/abenz1267/walker)
and [Elephant](https://github.com/abenz1267/elephant). It runs independently
of the `wi` assistant. Scan critical alerts first, then open a group to see
the original messages. The digest uses rules and excerpts, with optional
[embedding ranking](#the-optional-ranker).

```text
Intelligence
  Alert digest · 7 alerts in 3 groups
    Critical · Monitor · Failures  ×3
      Build failed — Timeout · repeated 3 times
    Calendar · Reminders  ×2
      Review meeting — In 10 minutes  /  Planning meeting — Tomorrow
    Forge · Replies  ×2
      Alex replied — Fixed in the next release  /  Sam replied — Reproduced
```

The menu reads Mako's current notifications and retained history. It never
dismisses a message or opens a link. Select an original and press Enter to
copy it (your clipboard manager may keep a copy).

## Setting it up

You need a running Mako, and Walker and Elephant with the menus provider
enabled.

```nix
{
  imports = [inputs.workstation-intelligence.homeManagerModules.default];
  programs.workstation-intelligence.enable = true;
  wayland.windowManager.hyprland.extraConfig = ''
    bind = SUPER, N, exec, walker -m menus:intelligence
  '';
}
```

Apply the configuration and restart Elephant and Walker if they were running.
Running `workstation-intelligence` with no arguments opens the same menu. To hang
the menu under an existing Elephant menu, set
`programs.workstation-intelligence.parent = "hub";` and add an entry there with
`submenu = "intelligence"`.

For a one-column layout and Escape to go back, merge these into Walker's
`config.toml`, keeping your existing sections:

```toml
[columns]
"menus:intelligence" = 1
"menus:alert-groups" = 1
"menus:alert-messages" = 1
"menus:catchup-groups" = 1
"menus:catchup-messages" = 1

[providers.actions]
"menus:alert-groups" = [
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
"menus:alert-messages" = [
  { action = "copy", label = "copy", default = true, bind = "Return", after = "Close" },
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
"menus:catchup-groups" = [
  { action = "mark", label = "mark reviewed", bind = "Return", after = "Close" },
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
"menus:catchup-messages" = [
  { action = "copy", label = "copy", default = true, bind = "Return", after = "Close" },
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
```

The digest as text, without the menu:

```sh
workstation-intelligence digest
nix run github:kshillingstad/workstation-intelligence -- digest     # without installing
```

## Catch up

After time away, `workstation-intelligence catchup` lists what is new since you
last marked the history as reviewed: per source and event type the count, an
example and the last event, critical groups first. A recovery is paired with a
failure only when the application and the title, minus failure words, agree.
The first entry in the Intelligence menu opens the same groups, with the
original messages one level down and a **Mark as reviewed** row. It appears
only when something is new.

```sh
workstation-intelligence catchup [--json] [--all] [--since 2h] [--from export.json]
workstation-intelligence catchup --mark
```

Mako records no times, so the briefing orders events by notification ID.
`--since` filters only events with timestamps, such as those in an export.
The briefing keeps undated events and warns that it could not check their
times. It also reports missing IDs, trimmed history and daemon restarts
that make the review marker stale. Viewing never dismisses
anything or changes Do Not Disturb. `--mark` stores only the highest id, the
daemon token and the time in
`$XDG_STATE_HOME/workstation-intelligence/reviewed.json` (mode 0600).

## How grouping works

- Groups are keyed by critical urgency, application and event type. English
  patterns identify failures, recoveries, reminders, replies and other events;
  the fallback is the notification's category or general activity. Unrelated
  notifications can share a group, especially from browsers and chat
  applications.
- The digest collapses duplicates and shows short excerpts: the latest event
  and a distinct example. It writes no new text of its own.

## The optional ranker

With `programs.workstation-intelligence.embeddingSocket` set to a llama.cpp
embedding server's Unix socket (a path relative to `$XDG_RUNTIME_DIR`), a user
service, `workstation-intelligence.service`, picks a more representative second
excerpt for each group: the one nearest the group's centre, from up to 12
distinct excerpts. The menu works without it.

The ranker polls every 15 seconds while the socket exists. It keeps excerpts
and vectors in process memory and writes only hashed selections to the user
runtime directory. [examples/README.md](../examples/README.md) shows one way
to run an embedding server on an integrated GPU.

Mako owns the notification history; this program stores none of it. Menus and
previews show notification text to the launcher on this machine, and nothing
is sent anywhere else.

Tested with Elephant 2.22 and Walker 2.17.
