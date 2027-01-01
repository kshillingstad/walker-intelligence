# Web front end

`wi web` serves an optional browser page for the assistant: the same conversations, models, tool approvals and voice
as the [assistant window](ASSISTANT.md), drawn with web technology so a full-screen, animated interface needs no second
desktop toolkit. It is **off unless `web_enabled` is true** (Home Manager: `programs.workstation-intelligence.web.enable`).

The page is a thin client. Conversations, tools, approvals, privacy rules and the pause switch stay in `wi`: the server
calls the same [`engine.Client`](../wi/engine.py) the assistant window uses and the same [`voice`](../wi/voice.py)
functions the push-to-talk keys use. Nothing in [`web/`](../web/) talks to the engine, Ollama or the network directly.

Like the window, the page **attaches** to a running engine and never starts one by reading: opening the page, reading
conversations or reconnecting the event stream answers `503 engine_stopped` while the engine is stopped, so
`wi engine stop` and `wi release` stay in force while a tab is open. Only sending words (`POST /api/sessions`,
`POST /api/sessions/{id}/messages`) starts it, as the window's Send does.

## Phases

| Phase | Scope |
|---|---|
| 1 (this document) | Loopback only. Full-screen page on the desktop. From another machine: `ssh -L 7760:127.0.0.1:7760 host`. |
| 2 | Remote use through a private network, with a login and a reduced capability tier. Not implemented. |

## Configuration

| Key | Default | Meaning |
|---|---|---|
| `web_enabled` | `false` | Every `wi web` command refuses while false. |
| `web_port` | `7760` | Port on 127.0.0.1. There is no setting for another address. |
| `web_open` | `["xdg-open", "{url}"]` | How `wi web open` shows the page. `{url}` may be a whole argument or part of one, for example `["brave", "--app={url}", "--start-fullscreen"]`. |
| `voice_stop_on_pause` | `0` (off) | Seconds of quiet after speech (0.5–10) after which the page stops a recording it started. |

## Commands

- `wi web serve`: run the server in the foreground (what the user service runs). Writes `$XDG_RUNTIME_DIR/wi/web.json`
  (`{"port", "token", "pid", "start"}`, mode 0600) and removes it on exit. A second server refuses while one is alive.
  Right after taking `web.lock` it removes any `web.json` a killed server left, so the record only ever describes the
  lock holder. `wi web status` probes the lock by taking it for a moment, so a starting server tries it for up to 0.5 s.
- `wi web open`: start the user service (or, without one, a detached server), wait for `web.json`, then run `web_open`.
- `wi web url`: print the page address with its token, for `ssh -L` use.
- `wi web status`: JSON `{"running", "port", "pid"}`. Never prints the token.
- `wi web stop`: stop a detached server, or the user service.

The Home Manager unit `wi-web.service` is part of `graphical-session.target` (started after it, so the engine it starts
inherits `WAYLAND_DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE`), uses `KillMode=process` (the engine and recorders it
starts are shared with the window and the keys, and outlive it as they would outlive a terminal), and does not restart
after exit status 3 (not enabled, port busy, already running), which a restart cannot fix.
- `wi web serve --demo`: from a source checkout only, serve the [demo backend](../panel/assistant_demo.py) instead of
  the engine, to try the page without a model.

## Security rules

1. Listen on 127.0.0.1 only.
2. **Owner only.** Every local account can reach a loopback port, and a browser keeps the page address (with the token)
   in its command line, which every account can read. On Linux the server therefore looks up the connecting socket in
   `/proc/net/tcp` (and `tcp6` for a mapped address) and refuses (`403 forbidden`) any connection whose owner is not its
   own user, before anything else. A copied token is of no use to another account. (`ssh -L` works: the forwarding `sshd`
   runs as the user.) What this cannot prevent: another account binding the port while the server is down, so that an
   open tab sends it the token and what is typed next. That window is a crash and restart; the token it gets is useless
   against the real server.
3. **Token.** A fresh random token (32 bytes, URL-safe) per server start. The page address carries it in the fragment
   (`http://127.0.0.1:7760/#token=…`), which browsers never send to the server. The page moves it to `sessionStorage`,
   clears the fragment and sends `Authorization: Bearer <token>` on every API call. Static files need no token; every
   `/api/` path does, compared in constant time.
4. **Host and Origin.** Reject any request whose `Host` is not `127.0.0.1:<port>` or `localhost:<port>` (DNS
   rebinding). Reject any `/api/` request that has an `Origin` header other than `http://127.0.0.1:<port>` or
   `http://localhost:<port>`. Send no CORS headers.
5. **Headers on every response:** `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self';
   img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`,
   `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on `/api/`.
6. **Static files** come only from the packaged `web/` directory, by an explicit allow-list of file names. No directory
   listing, no path traversal.
7. **Requests:** JSON bodies only (`Content-Type: application/json`), at most 64 KiB. Identifiers are checked against
   the engine's own patterns before use. Errors are `{"error": {"code", "message", "hint"}}` with the `WiError` text;
   never a traceback.
8. **Approvals must be seen.** See below.
9. Text from the engine is already plain text (never markup). The page inserts it with `textContent`, never `innerHTML`.

## API

All paths are under `/api/`, all bodies and replies are JSON, and every call needs the token.

| Method and path | Body | Reply |
|---|---|---|
| `GET /api/status` | | `{"version", "engine": engine.status(), "model": {"name", "label"} or null, "voice": voice.status(), "stop_on_pause": seconds, "paused": bool}` |
| `GET /api/sessions?search=` | | `{"sessions": Client.sessions(limit=50, search)}`, each with `host` (below) |
| `POST /api/sessions` | `{"text"}` | `{"session": Client.create(text)}` after `Client.send(id, text)`; if the send is refused the new conversation is deleted again. Starts the engine. |
| `GET /api/sessions/{id}` | | `{"session": Client.get(id) with host, "messages": Client.messages(id), "permissions": [...]}` |
| `POST /api/sessions/{id}/messages` | `{"text"}` | `{}` after `Client.send(id, text)`; `409 host_only` on a host model. Starts the engine. |
| `POST /api/sessions/{id}/abort` | `{}` | `{}` |
| `DELETE /api/sessions/{id}` | | `{}` |
| `GET /api/events` | | A stream (`text/event-stream`, `data: <json>\n\n` per event) of `Client.events` events, starting with `sync`, plus a `: keepalive` comment every 15 s. |
| `GET /api/permissions` | | `{"permissions": [...]}`: `Client.permissions()`, each with `digest` and `window` added |
| `POST /api/permissions/{request}` | `{"session", "allow": bool, "digest", "message"?}` | `{}` |
| `GET /api/voice` | | `voice.status()` with `level` and `quiet` (below) |
| `POST /api/voice/start` | `{}` | `voice.start(then="print")` |
| `POST /api/voice/stop` | `{}` | `{"text", "note", "cancelled"}` from `voice.finish()`: the words go into the page's text box, never sent by themselves |
| `POST /api/voice/cancel` | `{}` | `{}` |

`POST /api/voice/stop` and `/api/voice/cancel` refuse (`409 not_ours`) while a push-to-talk recording (mode `ask`,
`type` or `copy`) is running: it belongs to its key.

Text fields are limited to 8,000 characters, the engine's own `engine.TEXT_LIMIT`. Because `EventSource` cannot send
headers, the page reads `/api/events` with `fetch` and a stream reader. When the server refuses the stream it reads the
`{"error"}` body, shows it once (a stopped engine only in the status line) and asks again every 10 s, or at once after
the page sent words.

A conversation's `host` is true when it is on a model on another host (`engine_hosts`). The engine sends to such a
model, and answers its requests, only with the connection the window confirms (`confirmed_host`), so the page leaves
those conversations to the window: its composer is disabled, and a request there can only be denied without a reason.

### Approvals

Every permission the API returns carries `digest`: the SHA-256 (hex) of the canonical JSON of the fields the page
shows (`tool`, `input`, `args`, `work`, `tmux`). `POST /api/permissions/{request}` with `allow: true` must send that
digest. The server fetches the pending requests again and refuses (`409 changed`) if the request is gone or its digest
differs, so a request cannot change between being shown and being allowed. Refusing needs no digest.

Every permission also carries `window`: why it can be allowed only in the assistant window, or `""`. The server refuses
an allow of such a request (`409 window_only`) whatever the page does. The reasons:

- a tmux build confirmation, or work sent off the device (`work.remote`): the window has its own confirmation;
- the conversation is on a host model (above);
- `args` is null while `input` is not: the arguments are over `engine.ARGS_BYTES` or not an object, and `input` is only
  a summary cut at 160 characters, so the page cannot show what would run;
- `wi_desk_act` whose arguments the tool itself would not accept (the window's "could not be verified" check).

The page enables **Allow** only after the whole request has been on screen: the detail box has been scrolled to its end
(or fits), the card is not covered by the conversation list or the error banner (which are drawn above the
conversation, and which IntersectionObserver does not see), the page is visible and focused, and at least 600 ms have
passed since then. Holding Enter cannot allow: the key must go down after the button became enabled. A request with a
`window` reason shows that reason and only **Deny**.

### Voice level

While a recording is `listening`, `voice.status()` also returns `level` (0–1, the RMS of the last ~200 ms of the
recording) and `quiet` (seconds since the level last exceeded the speech threshold, counted only after speech was
heard). The values come from the WAV file `wi voice` is already writing; no second recorder runs. A 20 ms window is
loud above 150 and three times the noise floor; the floor follows quiet windows and, once 2 s are measured, is at least
the quietest window of the last 2 s, so steady noise louder than the first threshold (a fan, a busy room) stops
counting as speech. With `stop_on_pause` above zero, the page calls `/api/voice/stop` once `quiet` reaches it.

The page treats a recording as its own only when its `/api/voice/start` began it (`already` absent, mode `print`).
Only its own recording is stopped on a pause or cancelled with Esc; a push-to-talk recording shows as such and cannot be
stopped or cancelled from the page. When its own recording ends without the page stopping it (the longest recording
reached, no microphone, the recorder failed), the page shows `voice.status()`'s `note`. Push-to-talk keys are
unaffected.

## Page

[`web/`](../web/) holds plain HTML, CSS and JavaScript modules: no build step and no third-party code.

- `index.html`, `app.css`: full-screen layout. Conversation on the left two thirds, composer at the bottom, a slide-out
  list of conversations, status line with model and voice state.
- `app.js`: API client, stream reader, conversation rendering (text, reasoning, tool parts, errors), composer (Enter
  sends, Shift+Enter adds a line), approvals, voice button with level meter.
- `vibes.js`: the animation layer on a full-screen canvas behind the text: a perimeter light that breathes while the
  assistant works, a filament orb that follows the microphone level while listening, and a dissolve when a
  conversation closes. It follows `prefers-reduced-motion` and pauses when the page is hidden.

Markdown is rendered as text with code blocks in `<pre>`. Rich rendering can come later; it must never use `innerHTML`.

## Not in phase 1

Remote access beyond `ssh -L`, attachments and pictures, model switching, spoken replies, desktop changes started from
the page, and notifications.
