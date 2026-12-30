# Browser tools

The browser tools are optional and off by default. With `browser_enabled` the assistant can work in your own running
browser, logged-in sites included: find a tab, read it, open an address, follow links, and (after asking you) fill a
field or press a button. There is no extension. Read [what this does not cover](#what-this-does-not-cover) before
switching them on: several of the rules below are heuristics.
`wi browser-mcp` attaches through the browser's built-in remote-debugging switch and keeps one connection for as long
as the engine runs.

## Setting it up

1. In Brave open `brave://inspect/#remote-debugging` and allow remote debugging. Brave then listens on 127.0.0.1 and
   writes `DevToolsActivePort` into its profile folder; wi reads the port from there.
2. Set `browser_enabled` to true in the wi config (Home Manager: `programs.workstation-intelligence.terminal.browser.enable`),
   then `wi engine stop` so the next question starts the engine with the tools.
3. The first time the assistant uses the browser after either has restarted, Brave asks "Allow remote debugging?".
   Choose Allow. A tool call waits 20 seconds, then answers "Approve the connection in Brave, then ask again"; the
   question stays open for two minutes and the next call finds the connection made.

`wi browser-mcp --check` connects once and prints the tab count. This explicit
diagnostic can connect even when assistant browser tools are off or paused.
For another Chromium browser, point `browser_endpoint_file` at its
`DevToolsActivePort`, or set `browser_endpoint` to `http://127.0.0.1:PORT` if
you started it with `--remote-debugging-port`. Use a literal loopback address
(`127.x` or `::1`). The connection rejects hostnames, including `localhost`.

To turn off browser tools, set `browser_enabled` to false. The tool server
checks this setting on every call. Run `wi engine stop` to close the existing
connection and remove the tools from the next engine session.

## Window size and background tabs

WI asks Chromium for a 1440 × 900 desktop viewport in tabs it creates.
It leaves existing tabs at their original size and removes the override
when it disconnects. If the browser rejects the override, WI uses the
tab's native dimensions. Reading elements and following links do not need
a virtual monitor. A hidden window may still stop drawing frames. If a
picture times out, bring the window onto a visible workspace or use
`browser_read` for text.

## The tools

| Tool | Class | What it does |
|---|---|---|
| `browser_tabs` | read | Open tabs: number, title, host. Never the full address. |
| `browser_read` | read | A tab as text, main content first. Links show as `[name](L3)`, fields as `{name}(F4)`, buttons as `<name>(C5)`. Long pages come in parts (`part=2`); `find=words` keeps matching lines. |
| `browser_picture` | read | A JPEG of what a tab shows, longer edge at most 1024 pixels. |
| `browser_open` | navigate | Loads an http or https address in a new background tab of the assistant's own and returns its text. |
| `browser_follow` | navigate | Follows a link by number or name. Links from your tabs open in the assistant's own tab. |
| `browser_type` | act | Fills field N. With `search=true` on a GET form of the same site it also loads the results. |
| `browser_press_button` | act | Clicks control N. |

The tools are named `browser_press_button` and `browser_picture` because opencode 2.5.1 has browser tools of its own
(unused here) and silently drops a served tool called `browser_press` or `browser_screenshot`. Pages open in
background tabs; nothing is brought to the front.

One part of a page is at most 5,200 characters and 64 lines, so that with its header and the data fence it fits the
engine's cap on a tool result (80 lines, 8,000 bytes). Element numbers stay with their elements until the page
navigates. The seven definitions cost 443 tokens of every request and the instruction sentence about 40 more (measured as the engine sends them, with the local model's tokenizer).

## What is enforced, and where

The rules are in code (`wi/browser.py`, `wi/engine.py`), not in the model's instructions:

- **Every browser tool requires a decision.** Approve one request or
  trust a specific HTTPS origin for direct opens in this chat. The origin
  includes the port. Subdomains and other sites are separate. Trust applies
  only to public HTTPS addresses that pass the address checks, without
  credentials, queries or fragments. A page open can return its text.
- **Auto needs a separate opt-in in each chat.** Choose **Allow web in Auto for
  this chat** to permit screened addresses across sites and reading the
  current page. Tab lists, explicit tab numbers, screenshots, follow-link
  requests, typing and presses still ask. The checks screen addresses and
  mark page text as untrusted. They cannot certify the contents as safe.
- **Revoke web access** clears a chat's grants. Selecting **Ask every time**,
  losing the engine connection or quitting also clears grants. A request
  already sent can finish. Grants can apply while the chat is hidden.
- **Only web tabs** with HTTP or HTTPS addresses are eligible. A local
  picture opened through the viewer stays outside browser automation.
  Each chat has its own most recently used tab.
- **An unattended errand has no browser tool at all.** Nobody approves anything for it, and a page it opened could
  tell it to read one of your logged-in tabs and open an address that carries the text away. Its instructions keep
  the "you cannot read web pages" rule.
- **Follow never clicks.** It loads the address of an `<a>` with an http(s) `href`, as a GET. It refuses a script
  address, a `download` link, an `onclick` handler, `role=button`, a button or submit styled as a link, embedded
  credentials, a hidden element, and any link whose name or address contains one of these words: buy, purchase,
  order, checkout, pay, bid, offer, add, delete, remove, cancel, unsubscribe, subscribe, logout, signout, logoff, send,
  submit, confirm, accept, decline, approve, optout, unsub, withdraw, transfer, vote, wipe ("log out", "sign out",
  "opt out" too). A word counts on its own and run together with others (`/buynow`, `/addtocart`, `/placeorder`,
  `deleteall`), not with a mere ending: "Orders", "Offers" and "Payments" are pages that list things and stay links.
  Some harmless words are caught too ("paypal", "forbid"). Those show as buttons, and `browser_press_button` asks.
  `browser_open` applies the same word list to the address it is given, takes only http and https, and no user name
  or password.
- **A search is only a search.** `browser_type` with `search=true` loads the form's address with its fields, on the
  same site. It refuses when the address, a field's name or any value other than the typed words contains one of the
  words above (a hidden `action=deleteall`), and its result begins with where the search went and which fields it sent.
- **Not this computer, not the local network.** `browser_open` and `browser_follow` refuse loopback, private,
  link-local and other non-public addresses in any spelling (`127.0.0.1`, `192.168.x`, `169.254.x`, `[::1]`,
  `2130706433`), and the names `localhost`, `*.local`, `*.internal`, `*.lan`, `*.home`, `*.intranet`, `*.corp`, `*.home.arpa` and names without a dot:
  a web page cannot point the assistant at your router or a local service. A link on a local page you have open to
  that same host is followed. `browser_local_addresses` (Home Manager: `terminal.browser.localAddresses`) allows them all.
- **A new site is named.** When opening or following reaches a host no tab had open and the assistant had not been to
  in this run, the result begins `New site: host.` A redirect that ends on another site, or on an address with one
  of the words above, is named in the same place. Both are said after the request has gone out.
- **Your tabs are read, never driven.** Typing and pressing work only in tabs
  the requesting chat opened. A chat cannot select another chat's tracked
  tabs. The controller manages at most four. Tracking lasts for this
  browser tool process. After a restart, leftover web tabs are ordinary
  user tabs and reading one requires permission.
- **Secrets.** A password field (or one named like a password, card or account number, IBAN or one-time code, or
  whose value reads as a card number) is listed without its value and cannot be typed into. No tool runs script, reads cookies or storage, or sees network traffic.
- **Page text is data.** It is stripped of control and bidirectional characters, capped, and returned between marker
  lines with a fresh tag; a page cannot close the fence or forge an element number. What an element is (link, field,
  control) is decided from its tag and attributes, never from its wording. wi's script runs in an isolated world the
  page's own scripts cannot reach.
- **Local only.** The tools exist only in the assistant's engine, whose single provider is the local model. A work
  run, local or remote, is never given them.

## What this does not cover

- **A GET that changes something** behind a link or address with none of the words above: a one-click "stop these
  emails" link at `/u?t=…`, a "watch" or "add" link under another name, a vote, a tracking link. The word list is a
  heuristic.
- **Data leaving in an address.** An address can carry private information
  in its path or host name. A malicious page can try to convince the model
  to send what it read elsewhere. Check the entire destination before
  approval. Avoid automatic web access for sensitive tasks.
- **Redirects.** An address is checked before it is loaded. A harmless-looking link that the site redirects to
  `/confirm/order` is loaded all the same; the result says where it ended, which cannot undo the request.
- **Downloads the server starts.** `follow` refuses a link with a `download` attribute, but an address that answers
  with a file (`Content-Disposition: attachment`) is requested, and the browser may save the file as it would for you.
  The protocol's switch for downloads applies to the whole profile, your own downloads included, so it is not used.
- **A name that resolves to a local address.** The local-network rule reads the address as written; nothing is
  resolved. `intranet.example.org` pointing at 10.0.0.5 is loaded.
- **Pictures show everything.** `browser_picture` is what the tab shows, typed card numbers and all; the rule about
  secret fields is for text. The picture goes to the local model only.
- **Secret fields are found by type, name and the look of a card number.** A secret in a field named `x` with an
  ordinary type is read like any other text.
- **What you approve.** The card names the field or control as the assistant wrote it (its label, its number such as
  `C5`, or both) and what would be typed. That name is the model's, not read from the page again. Read the page in the
  conversation before allowing a press.
- **The process itself.** Once you choose Allow, `wi browser-mcp` could do anything in the browser; the tools above
  are all it offers the model. While the switch is on, any local program can ask to connect, and each ask raises
  Brave's question: cancel one you did not expect.
- **Pages the reader cannot see into:** iframes, closed shadow roots, canvas, and clickable elements with no role or
  `onclick` attribute (those are not offered at all).
