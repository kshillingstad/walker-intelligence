// The page: a thin client of `wi web` (docs/WEB.md). Everything the engine says is plain text and goes into the page
// with textContent or text nodes only. Approvals, privacy and the pause switch are decided by wi, not here.
import * as vibes from "./vibes.js";

const TEXT_LIMIT = 8000;                 // the engine's own limit (engine.TEXT_LIMIT)
const TOKEN_KEY = "wi-web-token";
const SEEN_MS = 600;                     // how long a whole request must have been on screen before Allow wakes
const VOICE_POLL_MS = 100;               // about ten level readings a second while listening
const STREAM_SILENCE_MS = 40000;         // the server sends a keepalive every 15 s; this long without bytes is a dead link
const STATUS_EVERY_MS = 20000;
const REFUSED_MS = 10000;                // how long to wait before asking again after the server refused the stream
const WORK_TOOL = "wi_work";

const $ = (id) => document.getElementById(id);
const ui = {
  scroller: $("scroller"), page: $("page"), messages: $("messages"), approvals: $("approvals"), welcome: $("welcome"),
  title: $("title"), text: $("text"), composer: $("composer"), send: $("send"), abort: $("abort"), count: $("count"),
  voice: $("voice"), voiceCancel: $("voice-cancel"), meter: $("meter-fill"), caption: $("voice-caption"),
  drawer: $("drawer"), drawerOpen: $("drawer-open"), drawerClose: $("drawer-close"), search: $("search"),
  sessions: $("sessions"), sessionsEmpty: $("sessions-empty"), newButton: $("new"),
  link: $("status-link"), model: $("status-model"), voiceStatus: $("status-voice"), elsewhere: $("elsewhere"), note: $("status-note"),
  error: $("error"), errorMessage: $("error-message"), errorHint: $("error-hint"), errorClose: $("error-close"),
};
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

const state = {
  token: "",
  current: null,                       // the open conversation's id, or null for a new one
  session: null,                       // the open conversation as the server lists it
  messages: [],
  slots: new Map(),                    // "message|kind|ordinal" -> index of the text part deltas go to
  said: null,                          // the user's own words, shown before the engine lists them
  running: new Set(),
  sessions: [],
  permissions: new Map(),              // request id -> card record
  loadSeq: 0,
  sending: false,
  stopOnPause: 0,
  answered: new Set(),                 // requests answered here: a list read a moment later may still name them
  voice: { state: "idle", mode: "", startedHere: false, polling: false, stopping: false },
  linked: null,                        // null until the first connection
};

// ---- small helpers

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

const str = (value) => (typeof value === "string" ? value : "");
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function ago(seconds) {
  if (!seconds) return "";
  const gone = Math.max(0, Date.now() / 1000 - seconds);
  if (gone < 60) return "just now";
  if (gone < 3600) return `${Math.floor(gone / 60)} min ago`;
  if (gone < 86400) return `${Math.floor(gone / 3600)} h ago`;
  if (gone < 86400 * 7) return `${Math.floor(gone / 86400)} d ago`;
  return new Date(seconds * 1000).toLocaleDateString();
}

let noteTimer = 0;
function note(text, ms = 6000) {
  ui.note.textContent = text;
  clearTimeout(noteTimer);
  if (text) noteTimer = setTimeout(() => { ui.note.textContent = ""; }, ms);
}

// ---- errors: {"error": {"code", "message", "hint"}} from the server, shown as they are

class ApiError extends Error {
  constructor(message, hint = "", code = "", status = 0) {
    super(message);
    this.hint = hint;
    this.code = code;
    this.status = status;
  }
}

const NO_KEY = new ApiError("This page has no valid key.", "Open it again with: wi web open  (or copy the address from: wi web url)", "unauthorized", 401);

function showError(error) {
  if (!error) return;
  const e = error instanceof ApiError ? error : new ApiError(str(error.message) || "Something went wrong.");
  ui.errorMessage.textContent = e.message;
  ui.errorHint.textContent = e.hint || "";
  ui.error.hidden = false;
  recheck();                           // the banner may now cover a request waiting for Allow
}

function clearError() {
  ui.error.hidden = true;
  recheck();
}

// ---- the key: moved from the address's fragment to this tab's sessionStorage, then taken out of the address

function takeToken() {
  const fragment = new URLSearchParams(location.hash.replace(/^#/, ""));
  const given = fragment.get("token");
  if (given) {
    try { sessionStorage.setItem(TOKEN_KEY, given); } catch { /* storage refused: keep it in memory for this page */ }
    history.replaceState(null, "", location.pathname + location.search);
    return given;
  }
  try { return sessionStorage.getItem(TOKEN_KEY) || ""; } catch { return ""; }
}

// ---- API

async function api(method, path, body) {
  if (!state.token) throw NO_KEY;
  const headers = { Authorization: `Bearer ${state.token}` };
  const init = { method, headers, cache: "no-store", credentials: "omit" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let reply;
  try {
    reply = await fetch(path, init);
  } catch {
    throw new ApiError("The page cannot reach wi web.", "Check the server: wi web status", "offline");
  }
  let data = null;
  try { data = await reply.json(); } catch { data = null; }
  if (!reply.ok) {
    const e = data && typeof data.error === "object" && data.error ? data.error : {};
    if (reply.status === 401) throw NO_KEY;
    throw new ApiError(str(e.message) || `The server answered ${reply.status}.`, str(e.hint), str(e.code), reply.status);
  }
  return data && typeof data === "object" ? data : {};
}

// ---- the event stream: fetch with a reader, because EventSource cannot send the key

// Sending words may start a stopped engine; the stream then comes back at once instead of after its wait.
let wakeStream = () => {};
function nap(ms) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    wakeStream = () => { clearTimeout(timer); resolve(); };
  });
}

async function stream() {
  let failures = 0, refusedWith = "";
  for (;;) {
    let wait = 0;
    const control = new AbortController();
    let heard = Date.now();
    const watchdog = setInterval(() => { if (Date.now() - heard > STREAM_SILENCE_MS) control.abort(); }, 5000);
    try {
      const reply = await fetch("/api/events", {
        headers: { Authorization: `Bearer ${state.token}`, Accept: "text/event-stream" },
        cache: "no-store", credentials: "omit", signal: control.signal,
      });
      if (reply.status === 401) {
        ui.link.textContent = "Not connected";
        ui.link.className = "item live away";
        showError(NO_KEY);
        return;                                       // a new key means a new page address: retrying cannot help
      }
      if (!reply.ok) {
        // The server says why: the engine is stopped (the page never starts it by itself), paused, outdated, or too
        // many tabs are open. Say it once and ask again slowly; retrying fast cannot change any of these.
        let e = {};
        try { const data = await reply.json(); if (data && typeof data.error === "object" && data.error) e = data.error; } catch { /* not JSON */ }
        const code = str(e.code) || String(reply.status);
        wait = REFUSED_MS;
        if (code === "engine_stopped") {
          linked(false, "Engine stopped");
        } else if (code !== refusedWith) {
          showError(new ApiError(str(e.message) || `The server answered ${reply.status}.`, str(e.hint), code, reply.status));
        }
        refusedWith = code;
        throw new Error("refused");
      }
      if (!reply.body) throw new Error("refused");
      const reader = reply.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        heard = Date.now();
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n?/g, "\n");
        let end;
        while ((end = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, end);
          buffer = buffer.slice(end + 2);
          const data = block.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).replace(/^ /, "")).join("\n");
          if (!data) continue;                        // a keepalive comment
          let event;
          try { event = JSON.parse(data); } catch { continue; }
          if (event && typeof event === "object") {
            failures = 0;
            refusedWith = "";
            if (state.linked !== true) linked(true);
            try { handle(event); } catch (error) { console.error(error); }
          }
        }
        if (buffer.length > 32 * 1024 * 1024) buffer = "";
      }
    } catch {
      /* dropped: reconnect below */
    } finally {
      clearInterval(watchdog);
    }
    if (!wait) linked(false);
    failures += 1;
    await nap(wait || Math.min(250 * 2 ** failures, 5000));
  }
}

function linked(on, why = "") {
  ui.link.textContent = on ? "Live" : why || (state.linked === null ? "Connecting…" : "Reconnecting…");
  if (on || state.linked !== null) state.linked = on;
  ui.link.className = on ? "item live" : "item live away";
}

// ---- events

function handle(event) {
  const mine = event.session && event.session === state.current;
  switch (event.type) {
    case "sync":
      state.running = new Set(Array.isArray(event.running) ? event.running : []);
      working();
      refreshPermissions();
      refreshSessionsSoon();
      refreshStatus();
      if (state.current) reloadSoon();
      break;
    case "delta":
    case "part":
    case "step":
      if (event.session) state.running.add(event.session);
      working();
      if (mine) apply(event);
      break;
    case "running":
      state.running.add(event.session);
      working();
      markSessions();
      break;
    case "idle":
      state.running.delete(event.session);
      working();
      markSessions();
      if (mine) {
        if (event.outcome === "failed" && event.error) showError(new ApiError(event.error));
        reloadSoon();
      }
      refreshSessionsSoon();
      break;
    case "retry":
      if (mine) note(`Retrying (attempt ${Number(event.attempt) || 1})${event.error ? `: ${event.error}` : ""}`, 10000);
      break;
    case "permission":
      refreshPermissions();                           // the list also says which conversations are on a host
      break;
    case "permission_replied":
      replied(str(event.id), event.allowed === true);
      break;
    case "session":
      if (mine && event.what === "deleted") closeConversation(false);
      else if (mine && ["prompt", "compacted", "changed", "renamed"].includes(event.what)) reloadSoon();
      refreshSessionsSoon();
      break;
    case "down":
      // Stopped on purpose (wi engine stop, wi release) or gone: the page does not bring it back by itself.
      note(str(event.error) || "The assistant engine stopped. Sending a message starts it again.", 15000);
      break;
    default:
      break;
  }
}

// Only a change in whether the open conversation works redraws it (the "working" cursor); streaming must stay cheap.
let wasBusy = null;
function working() {
  vibes.setWorking(state.running.size > 0 || state.sending);
  const busy = Boolean(state.current && state.running.has(state.current));
  ui.abort.hidden = !busy;
  if (busy !== wasBusy) {
    wasBusy = busy;
    render();
  }
}

// ---- the open conversation: the last full read plus what the stream added since (as panel/assistant_model.py does)

function findMessage(id) {
  for (let i = state.messages.length - 1; i >= 0; i--) {
    const m = state.messages[i];
    if (m.role === "assistant" && (m.id === id || !id)) return m;
  }
  const made = { id: id || `live-${performance.now()}`, role: "assistant", time: Date.now() / 1000, parts: [] };
  state.messages.push(made);
  render();
  return made;
}

function slot(message, kind, ordinal) {
  const key = `${message.id}|${kind}|${ordinal}`;
  const parts = message.parts;
  if (!state.slots.has(key)) {
    const taken = new Set([...state.slots].filter(([k]) => k.startsWith(`${message.id}|`)).map(([, v]) => v));
    const last = parts.length - 1;
    if (!(message.read && parts.length && parts[last].type === kind && !taken.has(last))) parts.push({ type: kind, text: "" });
    state.slots.set(key, parts.length - 1);
  }
  return parts[state.slots.get(key)];
}

function apply(event) {
  if (event.type === "step") {
    findMessage(str(event.message));
    return;
  }
  if (event.type === "delta" && event.text) {
    const part = slot(findMessage(str(event.message)), event.kind === "reasoning" ? "reasoning" : "text", Number(event.ordinal) || 0);
    part.text = (part.text + event.text).slice(0, 200000);
    touch(part);
    return;
  }
  const part = event.part && typeof event.part === "object" ? event.part : null;
  if (!part) return;
  if (part.type === "text" || part.type === "reasoning") {
    const target = slot(findMessage(str(event.message)), part.type, Number(event.ordinal) || 0);
    target.text = str(part.text);
    touch(target);
  } else if (part.type === "tool") {
    for (let i = state.messages.length - 1; i >= 0; i--) {
      const old = (state.messages[i].parts || []).find((p) => p.type === "tool" && p.id === part.id);
      if (old) {
        for (const [k, v] of Object.entries(part)) if (!(k === "name" && v === "tool")) old[k] = v;
        touch(old);
        return;
      }
    }
    findMessage(str(event.message)).parts.push({ input: "", output: "", error: "", ...part });
    render();
  } else if (part.type === "image") {
    findMessage(str(event.message)).parts.push({ ...part });
    render();
  }
}

async function reload() {
  if (!state.current) return;
  const id = state.current, seq = ++state.loadSeq;
  try {
    const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}`);
    if (seq !== state.loadSeq || id !== state.current) return;
    state.session = data.session || state.session;
    load(Array.isArray(data.messages) ? data.messages : []);
    if (Array.isArray(data.permissions)) mergePermissions(data.permissions, id);
    showTitle();
  } catch (error) {
    if (seq !== state.loadSeq) return;
    if (error.status === 404) closeConversation(false);
    showError(error);
  }
}

let reloadTimer = 0;
function reloadSoon() {
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(reload, 150);
}

function load(messages) {
  state.messages = messages.filter((m) => m && typeof m === "object").map((m) => ({ ...m, parts: Array.isArray(m.parts) ? m.parts : [], read: true }));
  state.slots = new Map();
  if (state.said) {
    const users = state.messages.filter((m) => m.role === "user" && !m.check);
    const last = users[users.length - 1];
    if (last && plainText(last).trim() === plainText(state.said).trim()) state.said = null;
    else state.messages.push(state.said);
  }
  render(true);
}

const plainText = (m) => (m.parts || []).filter((p) => p.type === "text").map((p) => str(p.text)).join("\n");

function showTitle() {
  const title = state.session ? str(state.session.title) || "New conversation" : "New conversation";
  ui.title.textContent = title;
  document.title = `${title} · Workstation Intelligence`;
  lockComposer();
}

// The engine sends to a host model only with the connection the window confirms, so the page does not offer to.
function lockComposer() {
  const host = Boolean(state.current && onHost(state.current));
  ui.text.disabled = host;
  ui.send.disabled = host || state.sending;
  ui.text.placeholder = host ? "This conversation is on a model on another host: continue it in the assistant window" : "Ask anything";
}

// ---- drawing the conversation: a whole redraw for changes of shape, one part at a time while words stream in

const views = new WeakMap();           // part -> its element
const keyOf = new WeakMap();           // part -> "message id:index", so an opened detail stays open across redraws
const opened = new Set();
const dirty = new Set();
let whole = false, frame = 0, stick = true;

function touch(part) {
  const view = views.get(part);
  if (view && view.isConnected) dirty.add(part);
  else whole = true;
  schedule();
}

function render(force = false) {
  whole = true;
  if (force) stick = true;
  schedule();
}

function schedule() {
  if (!frame) frame = requestAnimationFrame(flush);
}

function flush() {
  frame = 0;
  const box = ui.scroller;
  const atEnd = stick || box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  stick = false;
  if (whole) {
    whole = false;
    dirty.clear();
    ui.messages.replaceChildren(...state.messages.map(messageView).filter(Boolean));
    ui.welcome.hidden = state.messages.length > 0 || state.current !== null;
  } else {
    for (const part of dirty) {
      const old = views.get(part);
      if (!old || !old.isConnected) continue;
      old.replaceWith(partView(part, old.classList.contains("cursor")));
    }
    dirty.clear();
  }
  if (atEnd) box.scrollTop = box.scrollHeight;
}

function messageView(m) {
  if (m.role === "user" && m.check) return null;      // the app's own question about a picture it made
  const item = el("li", { class: `msg ${m.role === "user" || m.role === "summary" ? m.role : "assistant"}${m.pending ? " pending" : ""}` });
  if (m.queued) item.append(el("span", { class: "tag", text: "Waiting for the current answer" }));
  if (m.role === "summary") {
    const d = el("details", { class: "summary-text" }, el("summary", { text: "Earlier messages, summarized" }));
    d.append(richText(plainText(m)));
    item.append(d);
    return item;
  }
  const live = m.role === "assistant" && state.running.has(state.current) && m === lastAssistant();
  const parts = m.parts || [];
  parts.forEach((part, i) => {
    keyOf.set(part, `${m.id}:${i}`);
    const view = partView(part, live && i === parts.length - 1 && part.type === "text");
    if (view) item.append(view);
  });
  if (!parts.length && live) item.append(el("p", { class: "muted cursor", text: "Working" }));
  return item;
}

function lastAssistant() {
  for (let i = state.messages.length - 1; i >= 0; i--) if (state.messages[i].role === "assistant") return state.messages[i];
  return null;
}

function partView(part, streaming = false) {
  let view = null;
  switch (part.type) {
    case "text":
      view = richText(str(part.text));
      if (streaming) view.classList.add("cursor");
      break;
    case "reasoning": {
      view = el("details", { class: "reasoning" }, el("summary", { text: "Reasoning" }));
      view.append(richText(str(part.text)));
      break;
    }
    case "tool":
      view = toolView(part);
      break;
    case "image":
      view = el("p", { class: "picture", text: `Picture${part.name ? `: ${part.name}` : ""}${part.reason ? ` (${part.reason})` : ""}. Pictures show in the assistant window.` });
      break;
    case "error":
      view = el("div", { class: "part-error", text: str(part.text) || "The answer stopped with an error." });
      break;
    default:
      return null;
  }
  const key = keyOf.get(part);
  if (view.tagName === "DETAILS" && key) {
    view.open = opened.has(key);
    view.addEventListener("toggle", () => { if (view.open) opened.add(key); else opened.delete(key); });
  }
  views.set(part, view);
  return view;
}

// Markdown as text: paragraphs keep their line breaks, fenced code goes into <pre>, `code` and **bold** inline.
function richText(text) {
  const box = el("div", { class: "text" });
  const lines = text.split("\n");
  let prose = [], code = null;
  const flushProse = () => {
    if (!prose.length) return;
    const joined = prose.join("\n");
    const heading = /^#{1,6}\s+/.exec(joined);
    const p = el("p", heading && !joined.includes("\n") ? { class: "heading" } : {});
    inline(p, heading && !joined.includes("\n") ? joined.slice(heading[0].length) : joined);
    box.append(p);
    prose = [];
  };
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (code === null) { flushProse(); code = []; }
      else { box.append(el("pre", {}, el("code", { text: code.join("\n") }))); code = null; }
    } else if (code !== null) code.push(line);
    else if (!line.trim()) flushProse();
    else prose.push(line);
  }
  flushProse();
  if (code !== null) box.append(el("pre", {}, el("code", { text: code.join("\n") })));   // still being written
  return box;
}

function inline(node, text) {
  for (const piece of text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
    if (!piece) continue;
    if (piece.length > 2 && piece.startsWith("`") && piece.endsWith("`")) node.append(el("code", { text: piece.slice(1, -1) }));
    else if (piece.length > 4 && piece.startsWith("**") && piece.endsWith("**")) node.append(el("strong", { text: piece.slice(2, -2) }));
    else node.append(piece);
  }
}

function toolLabel(part) {
  const name = str(part.name);
  const short = name.startsWith("wi_") ? name.slice(3) : name;
  const done = part.status !== "running";
  const given = Object.fromEntries([...str(part.input).matchAll(/(\w+)=([^,]*)/g)].map((m) => [m[1], m[2].trim()]));
  const words = {
    desk_list: [`Looked at ${given.what || "the desktop"}`, `Looking at ${given.what || "the desktop"}`],
    query: [`Ran query ${given.operation || ""}`, `Running query ${given.operation || ""}`],
    memory_search: ["Searched memory", "Searching memory"],
    tmux_list: ["Listed tmux panes", "Listing tmux panes"],
    tmux_read: ["Read tmux output", "Reading tmux output"],
    tmux_search: ["Searched tmux output", "Searching tmux output"],
    tmux_build: ["Started a tmux command", "Starting a tmux command"],
    projects: ["Looked up projects", "Looking up projects"],
    desk_act: [`Changed the desktop: ${given.action || ""}`, `Changing the desktop: ${given.action || ""}`],
    image: ["Made an image", "Making an image"],
    work: ["Did work in the sandbox", "Working in the sandbox"],
  }[short] || [`Used ${short || "a tool"}`, `Using ${short || "a tool"}`];
  let text = words[done ? 0 : 1].trim().replace(/:$/, "");
  if (part.remote) text += ` · REMOTE${part.remote_label ? `: ${part.remote_label}` : ""}`;
  if (part.status === "error") text += /declin|reject/i.test(str(part.error)) ? "  (not allowed)" : "  (failed)";
  return done ? text : `${text}…`;
}

function toolView(part) {
  const status = ["running", "completed", "error"].includes(part.status) ? part.status : "completed";
  const view = el("details", { class: `tool ${status}` }, el("summary", {}, el("span", { class: "dot" }), toolLabel(part)));
  const body = el("div", { class: "body" });
  for (const [label, value] of [["Input", part.input], ["Output", part.output], ["Error", part.error]]) {
    if (!str(value)) continue;
    body.append(el("div", { class: "label", text: label }), el("pre", { class: "block", text: str(value) }));
  }
  if (!body.childElementCount) body.append(el("div", { class: "label", text: "Nothing more to show." }));
  view.append(body);
  return view;
}

// ---- conversations

async function openConversation(id) {
  if (id === state.current) { closeDrawer(); return; }
  state.current = id;
  state.session = state.sessions.find((s) => s.id === id) || null;
  state.messages = [];
  state.said = null;
  state.slots = new Map();
  showTitle();
  showApprovals();
  markSessions();
  working();
  closeDrawer();
  render(true);
  await reload();
}

// Closing swaps to a new, empty conversation; the old one blows away behind the page.
function closeConversation(animate = true) {
  const rects = animate && state.messages.length ? [...ui.messages.children].map((node) => node.getBoundingClientRect()) : [];
  const reset = () => {
    state.current = null;
    state.session = null;
    state.messages = [];
    state.said = null;
    state.slots = new Map();
    state.loadSeq += 1;
    showTitle();
    showApprovals();
    markSessions();
    working();
    render(true);
    ui.text.focus();
  };
  if (!rects.length || reducedMotion.matches) { reset(); return; }
  vibes.dissolve(rects);
  ui.page.classList.add("dissolving");
  setTimeout(() => { reset(); ui.page.classList.remove("dissolving"); }, 560);
}

let searchTimer = 0, listSeq = 0;
async function refreshSessions() {
  const seq = ++listSeq;
  try {
    const data = await api("GET", `/api/sessions?search=${encodeURIComponent(ui.search.value.trim().slice(0, 200))}`);
    if (seq !== listSeq) return;
    state.sessions = Array.isArray(data.sessions) ? data.sessions.filter((s) => s && typeof s.id === "string") : [];
    const mine = state.sessions.find((s) => s.id === state.current);
    if (mine) { state.session = { ...state.session, ...mine }; showTitle(); }
    drawSessions();
  } catch (error) {
    if (seq === listSeq && error.status === 401) showError(error);
  }
}

let listTimer = 0;
function refreshSessionsSoon() {
  clearTimeout(listTimer);
  listTimer = setTimeout(refreshSessions, 400);
}

function drawSessions() {
  ui.sessions.replaceChildren(...state.sessions.map((s) => {
    const running = state.running.has(s.id) || s.running === true;
    const open = el("button", { type: "button", class: "open", onclick: () => openConversation(s.id) },
      el("span", { class: "row-title" }, running ? el("span", { class: "running-dot", title: "Working" }) : null, str(s.title) || "New conversation"),
      el("span", { class: "row-meta", text: [ago(s.updated), str(s.model_label), s.remote ? "used a remote model" : ""].filter(Boolean).join(" · ") }),
      str(s.preview) ? el("span", { class: "row-preview", text: s.preview }) : null);
    const remove = el("button", { type: "button", class: "flat delete", text: "Delete", "aria-label": `Delete ${str(s.title)}` });
    remove.addEventListener("click", () => deleteConversation(s.id, remove));
    return el("li", { class: s.id === state.current ? "current" : "" }, open, remove);
  }));
  ui.sessionsEmpty.hidden = state.sessions.length > 0;
}

function markSessions() {
  if (!ui.drawer.classList.contains("open")) return;
  drawSessions();
}

// Two clicks: the first arms the button for a few seconds.
async function deleteConversation(id, button) {
  if (!button.classList.contains("confirm")) {
    button.classList.add("confirm");
    button.textContent = "Delete?";
    setTimeout(() => { button.classList.remove("confirm"); button.textContent = "Delete"; }, 4000);
    return;
  }
  button.disabled = true;
  try {
    await api("DELETE", `/api/sessions/${encodeURIComponent(id)}`);
    if (id === state.current) closeConversation(true);
    refreshSessions();
  } catch (error) {
    button.disabled = false;
    showError(error);
  }
}

function openDrawer() {
  ui.drawer.inert = false;
  ui.drawer.classList.add("open");
  ui.drawerOpen.setAttribute("aria-expanded", "true");
  drawSessions();
  refreshSessions();
  ui.search.focus();
  recheck();
}

function closeDrawer() {
  if (!ui.drawer.classList.contains("open")) return;
  ui.drawer.classList.remove("open");
  ui.drawer.inert = true;
  ui.drawerOpen.setAttribute("aria-expanded", "false");
  recheck();
  setTimeout(recheck, 300);            // after it has slid away (0.22 s), in case no transitionend comes
}

// ---- composer

async function send() {
  const text = ui.text.value.replace(/\s+$/, "");
  if (!text.trim() || state.sending || ui.text.disabled) return;
  if (text.length > TEXT_LIMIT) {
    showError(new ApiError(`The message is ${text.length} characters long.`, `Keep it under ${TEXT_LIMIT.toLocaleString()} characters.`));
    return;
  }
  state.sending = true;
  ui.send.disabled = true;
  working();
  const said = { id: `said-${performance.now()}`, role: "user", time: Date.now() / 1000, pending: true, parts: [{ type: "text", text }] };
  state.said = said;
  state.messages.push(said);
  render(true);
  try {
    if (state.current) {
      await api("POST", `/api/sessions/${encodeURIComponent(state.current)}/messages`, { text });
    } else {
      const data = await api("POST", "/api/sessions", { text });
      const session = data.session;
      if (!session || typeof session.id !== "string") throw new ApiError("The server started no conversation.");
      state.current = session.id;
      state.session = session;
      showTitle();
      showApprovals();
      refreshSessionsSoon();
    }
    ui.text.value = "";
    grow();
    clearError();
    reloadSoon();
    wakeStream();                      // the engine may have just started
  } catch (error) {
    // The words stay in the box to try again; the unsent bubble goes.
    state.messages = state.messages.filter((m) => m !== said);
    if (state.said === said) state.said = null;
    render();
    showError(error);
  } finally {
    state.sending = false;
    lockComposer();
    working();
  }
}

function grow() {
  ui.text.style.height = "auto";
  ui.text.style.height = `${Math.min(ui.text.scrollHeight, window.innerHeight * 0.4)}px`;
  const n = ui.text.value.length;
  ui.count.textContent = n > TEXT_LIMIT * 0.8 ? `${n.toLocaleString()} / ${TEXT_LIMIT.toLocaleString()}` : "";
}

async function abort() {
  if (!state.current) return;
  try {
    await api("POST", `/api/sessions/${encodeURIComponent(state.current)}/abort`, {});
  } catch (error) {
    showError(error);
  }
}

// ---- approvals (docs/WEB.md "Approvals")
//
// Allow wakes only when the whole request has been on screen: the detail box scrolled to its end (or fitting), the card
// fully in view, the page visible and focused, and all of that for SEEN_MS without a break. A key held down from before
// cannot press it: the press must start after the button woke.

const gates = new Set();

// Why a request is answered only in the assistant window, or "". The server decides (wi/web.py window_reason: tmux
// builds, work sent off the device, host conversations, arguments too large to show whole or that cannot be verified)
// and refuses an allow for them anyway; the local tests only cover a copy that came without its reason.
function inWindow(p) {
  if (str(p.window)) return str(p.window);
  if (p.tool === "tmux_build" || "tmux" in p) return "Tmux builds are confirmed in the assistant window.";
  if (p.work && typeof p.work === "object" && p.work.remote) return "Work sent off this device is confirmed in the assistant window.";
  if (onHost(p.session)) return "This conversation is on a model on another host. Answer it in the assistant window.";
  if ((p.args === null || p.args === undefined) && str(p.input)) return "This request is too large to show here in full. Answer it in the assistant window.";
  return "";
}

// A conversation on a model on another host: the engine wants the window's confirmed connection to send or allow.
function onHost(id) {
  if (state.session && state.session.id === id) return state.session.host === true;
  const listed = state.sessions.find((s) => s.id === id);
  return Boolean(listed && listed.host === true);
}

function describe(p) {
  const w = p.work && typeof p.work === "object" ? p.work : null;
  if (p.tool === WORK_TOOL && w) {
    const label = str(w.label) || str(w.model) || "an unknown model";
    return w.remote ? `Send a task off this device, to ${label}` : `Run a task on this device with ${label}`;
  }
  if (p.tool === "tmux_build") {
    const name = p.tmux && typeof p.tmux === "object" ? str(p.tmux.name) : "";
    return name ? `Run a command in a new window in tmux session “${name}”` : "Run a command in a new tmux window";
  }
  return `Use the tool ${str(p.tool) || "(unnamed)"}${str(p.input) ? ` with ${p.input}` : ""}`;
}

// Every field the digest covers (tool, input, args, work, tmux) is shown, whole.
function detailLines(box, p) {
  const add = (key, value, remote = false) => {
    if (value === undefined || value === null || value === "") return;
    const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    box.append(el("span", { class: "key", text: `${key}: ` }), el("span", { class: remote ? "remote" : "", text }), "\n");
  };
  add("Tool", str(p.tool));
  const w = p.work && typeof p.work === "object" ? p.work : null;
  if (w) {
    add("Where", `${str(w.label) || str(w.model) || "unknown model"}: ${w.remote ? "REMOTE, off this device" : "LOCAL, on this device"}`, w.remote === true);
    add("Task", str(w.task));
    add("Folder", str(w.directory));
    if (Array.isArray(w.files) && w.files.length) add("Files", w.files.map(str).join("\n"));
    add("Model", str(w.model));
    const rest = Object.fromEntries(Object.entries(w).filter(([k]) => !["task", "directory", "files", "model", "label", "remote"].includes(k)));
    if (Object.keys(rest).length) add("Work", rest);
  }
  if (p.tmux !== undefined && p.tmux !== null) add("Tmux", p.tmux);
  add("Input", str(p.input));
  if (p.args !== undefined && p.args !== null) add("Arguments", p.args);
}

// IntersectionObserver sees scrolling, not what is drawn on top: the drawer and the error banner are fixed above the
// conversation, so a card under them is in view without being seen. An open drawer counts where it ends up, even while
// it slides in; a closed one where it is drawn, so one still sliding away covers too (closed, it is off screen).
function covered(nodes) {
  const drawer = ui.drawer.classList.contains("open") ? { left: 0, right: ui.drawer.offsetWidth, top: 0, bottom: innerHeight } : ui.drawer.getBoundingClientRect();
  const over = [drawer, ...(ui.error.hidden ? [] : [ui.error.getBoundingClientRect()])];
  return nodes.some((node) => {
    const r = node.getBoundingClientRect();
    return over.some((e) => r.left < e.right && e.left < r.right && r.top < e.bottom && e.top < r.bottom);
  });
}

class Gate {
  constructor(card, head, detail, button) {
    Object.assign(this, { card, head, detail, button, ended: false, headSeen: false, headInView: false, inView: false, timer: 0, wokeAt: 0, fresh: false });
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const whole = entry.isIntersecting && entry.intersectionRatio >= 0.99;
        if (entry.target === head) this.headInView = whole;
        if (entry.target === detail) this.inView = whole;
      }
      this.check();
    }, { threshold: [0, 0.5, 0.99, 1] });
    this.observer.observe(head);
    this.observer.observe(detail);
    this.resize = new ResizeObserver(() => this.check());
    this.resize.observe(detail);
    detail.addEventListener("scroll", () => this.check(), { passive: true });
    button.addEventListener("keydown", (e) => {
      if (e.repeat) { e.preventDefault(); return; }       // a held key never counts
      if (e.isTrusted && (e.key === "Enter" || e.key === " ") && !button.disabled && performance.now() > this.wokeAt) this.fresh = true;
    });
    button.addEventListener("pointerdown", (e) => {
      if (e.isTrusted && !button.disabled && performance.now() > this.wokeAt) this.fresh = true;
    });
    gates.add(this);
    this.check();
  }

  ready() {
    // Nothing counts as seen while it is covered, not even for the parts remembered once seen (header, end of detail).
    if (covered([this.head, this.detail])) return false;
    if (this.headInView) this.headSeen = true;
    if (!this.ended && this.detail.scrollHeight - this.detail.scrollTop - this.detail.clientHeight <= 2) this.ended = true;
    return this.ended && this.headSeen && this.inView && document.visibilityState === "visible" && document.hasFocus();
  }

  check() {
    if (!this.card.isConnected) return;
    if (!this.ready()) {
      clearTimeout(this.timer);
      this.timer = 0;
      this.sleep();
      return;
    }
    if (!this.button.disabled || this.timer) return;
    this.timer = setTimeout(() => {
      this.timer = 0;
      if (this.ready()) this.wake(); else this.check();
    }, SEEN_MS);
  }

  wake() {
    this.button.disabled = false;
    this.wokeAt = performance.now();
    this.fresh = false;
    this.card.querySelector(".hint.seen")?.remove();
  }

  sleep() {
    this.button.disabled = true;
    this.fresh = false;
  }

  // True once, for a trusted press that began after the button woke.
  take(event) {
    const ok = event.isTrusted && !this.button.disabled && this.fresh;
    this.fresh = false;
    return ok;
  }

  destroy() {
    clearTimeout(this.timer);
    this.observer.disconnect();
    this.resize.disconnect();
    gates.delete(this);
  }
}

const recheck = () => { for (const gate of gates) gate.check(); };
window.addEventListener("focus", recheck);
window.addEventListener("resize", recheck);
window.addEventListener("blur", recheck);
document.addEventListener("visibilitychange", recheck);

function card(record) {
  const p = record.p;
  const why = inWindow(p);
  const head = el("div", {}, el("h3", { text: why ? "Waiting for an answer" : "Allow this?" }), el("p", { class: "what", text: describe(p) }));
  const detail = el("div", { class: "detail", tabindex: "0", "aria-label": "The whole request" });
  detailLines(detail, p);
  const view = el("article", { class: "approval", "data-request": p.id }, head, detail);
  const deny = el("button", { type: "button", text: "Deny" });
  const reason = el("input", { type: "text", class: "reason", maxlength: "400", placeholder: "Why not (optional: lets the assistant carry on)", "aria-label": "Reason for denying" });
  deny.addEventListener("click", () => answer(record, false, reason.value));
  if (why) {
    // On a host model even a refusal with a reason needs the window's connection; a plain Deny still works here.
    view.append(el("p", { class: "hint window", text: `${why} It cannot be allowed from the page.` }),
      el("div", { class: "actions" }, onHost(p.session) ? null : reason, deny));
    record.gate = null;
  } else {
    const allow = el("button", { type: "button", class: "primary", text: "Allow", disabled: true });
    view.append(el("p", { class: "hint seen", text: "Allow wakes once the whole request has been on screen." }), el("div", { class: "actions" }, reason, deny, allow));
    record.gate = new Gate(view, head, detail, allow);
    allow.addEventListener("click", (e) => {
      if (!record.gate.take(e)) { e.preventDefault(); return; }
      answer(record, true, "");
    });
    if (!str(p.digest)) {
      allow.title = "Waiting for the request's fingerprint";
      refreshPermissions();
    }
  }
  record.view = view;
  return view;
}

function dropCard(record) {
  record.gate?.destroy();
  record.gate = null;
  record.view?.remove();
  record.view = null;
}

function showApprovals() {
  for (const record of state.permissions.values()) if (record.view && record.p.session !== state.current) dropCard(record);
  for (const record of state.permissions.values()) {
    if (record.p.session === state.current && !record.view && record.state === "waiting") {
      ui.approvals.append(card(record));
      requestAnimationFrame(() => record.view?.scrollIntoView({ block: "nearest", behavior: reducedMotion.matches ? "auto" : "smooth" }));
    }
  }
  const others = [...state.permissions.values()].filter((r) => r.state === "waiting" && r.p.session !== state.current);
  ui.elsewhere.hidden = !others.length;
  ui.elsewhere.textContent = others.length === 1 ? "1 request waiting in another conversation" : `${others.length} requests waiting in other conversations`;
  ui.elsewhere.onclick = others.length ? () => openConversation(others[0].p.session) : null;
}

// `scope`: the list covers one conversation only, so only its requests can be found gone.
function mergePermissions(list, scope = null) {
  const listed = new Set();
  for (const p of list) {
    if (!p || typeof p.id !== "string" || typeof p.session !== "string" || state.answered.has(p.id)) continue;
    listed.add(p.id);
    const old = state.permissions.get(p.id);
    if (!old) state.permissions.set(p.id, { p, state: "waiting", view: null, gate: null });
    else if (str(p.digest) && str(old.p.digest) !== str(p.digest)) {
      // A changed request is a new request: it has to be read again from the start. (A copy without a digest,
      // as events carry, changes nothing.)
      dropCard(old);
      old.p = p;
      old.state = "waiting";
    }
  }
  for (const [id, record] of state.permissions) {
    if (listed.has(id) || (scope && record.p.session !== scope)) continue;
    if (record.state === "waiting" || record.state === "sending") { dropCard(record); state.permissions.delete(id); }
  }
  showApprovals();
}

let permissionTimer = 0;
function refreshPermissions() {
  clearTimeout(permissionTimer);
  permissionTimer = setTimeout(async () => {
    try {
      const data = await api("GET", "/api/permissions");
      mergePermissions(Array.isArray(data.permissions) ? data.permissions : []);
    } catch (error) {
      showError(error);
    }
  }, 80);
}

async function answer(record, allow, reason) {
  if (record.state !== "waiting") return;
  const p = record.p;
  if (allow && !str(p.digest)) { refreshPermissions(); return; }
  record.state = "sending";
  record.view?.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  const body = { session: p.session, allow };
  if (allow) body.digest = p.digest;
  else if (reason.trim()) body.message = reason.trim().slice(0, 400);
  try {
    await api("POST", `/api/permissions/${encodeURIComponent(p.id)}`, body);
    settle(record, allow ? "Allowed" : "Denied");
  } catch (error) {
    record.state = "waiting";
    dropCard(record);
    showApprovals();
    showError(error);
    if (error.status === 409) refreshPermissions();
  }
}

function settle(record, word) {
  record.state = "done";
  record.gate?.destroy();
  record.gate = null;
  if (record.view) {
    record.view.classList.add("answered");
    record.view.querySelector(".actions")?.replaceChildren(el("span", { class: "muted", text: word }));
    const view = record.view;
    setTimeout(() => view.remove(), 2500);
  }
  record.view = null;
  const id = record.p.id;
  state.permissions.delete(id);
  state.answered.add(id);
  setTimeout(() => state.answered.delete(id), 60000);
  showApprovals();
}

function replied(id, allowed) {
  const record = state.permissions.get(id);
  if (record) settle(record, allowed ? "Allowed" : "Denied");
}

// ---- voice (docs/WEB.md "Voice level"): the words go into the text box and are never sent by themselves

function voiceShow(status) {
  const v = state.voice;
  v.state = str(status.state) || "idle";
  if ("mode" in status) v.mode = str(status.mode);
  const recording = v.state === "starting" || v.state === "listening";
  // A push-to-talk recording (ask, type, copy) belongs to its key: the server refuses to stop or cancel it from here.
  const key = recording && Boolean(v.mode) && v.mode !== "print";
  ui.voice.setAttribute("aria-pressed", recording ? "true" : "false");
  ui.voice.textContent = key ? "Key recording" : recording ? "Done" : v.state === "transcribing" ? "Writing…" : "Speak";
  ui.voice.disabled = v.state === "off" || v.state === "transcribing" || v.stopping || key;
  ui.voice.title = v.state === "off" ? "Voice is off, or Intelligence is paused" : key ? "The push-to-talk key is recording; release it to finish"
    : recording ? "Stop and write the words into the text box" : "Speak (the words go into the text box)";
  ui.voiceCancel.hidden = !recording || key;
  const level = recording && typeof status.level === "number" ? Math.min(1, Math.max(0, status.level)) : 0;
  ui.meter.parentElement.classList.toggle("live", recording);
  ui.meter.style.transform = `scaleX(${Math.min(1, level * 2.2).toFixed(3)})`;
  vibes.setLevel(Math.min(1, level * 2.2));
  vibes.setVoice(recording ? "listening" : v.state === "transcribing" ? "thinking" : "off");
  const words = { starting: "Starting the microphone…", listening: `Listening${status.seconds ? ` · ${status.seconds} s` : ""}`, transcribing: "Writing down what you said…", off: "Voice off" };
  ui.voiceStatus.textContent = words[v.state] || "";
  ui.caption.textContent = recording || v.state === "transcribing" ? words[v.state] : "";
}

async function voiceToggle() {
  const v = state.voice;
  if (v.stopping) return;
  if (v.state === "starting" || v.state === "listening") { await voiceStop(); return; }
  if (v.state === "transcribing" || v.state === "off") return;
  try {
    const started = await api("POST", "/api/voice/start", {});
    // A recording that was already running (the key, another tab, wi voice start) is not this page's to end on a pause.
    v.startedHere = started.already !== true && str(started.mode) === "print";
    if (started.already === true) note(str(started.mode) === "print" ? "A recording was already running: Done finishes it." : "The push-to-talk key is recording.");
    voiceShow(started);
    pollVoice();
  } catch (error) {
    showError(error);
    vibes.setVoice("off");
  }
}

async function pollVoice() {
  const v = state.voice;
  if (v.polling) return;
  v.polling = true;
  try {
    // Transcribing too: someone else may have stopped it, and the button should come back when that is done.
    while ((v.state === "starting" || v.state === "listening" || v.state === "transcribing") && !v.stopping) {
      let status;
      try {
        status = await api("GET", "/api/voice");
      } catch (error) {
        showError(error);
        break;
      }
      if (v.stopping) break;
      voiceShow(status);
      if (v.state === "idle" || v.state === "off") {
        // It ended without this page stopping it: the longest recording was reached, the microphone did not start, or
        // the recorder failed. The words are gone, so say why.
        if (v.startedHere) showError(new ApiError(str(status.note) || "The recording ended.", "Nothing was written into the text box."));
        v.startedHere = false;
        break;
      }
      const quiet = typeof status.quiet === "number" ? status.quiet : 0;
      if (v.startedHere && state.stopOnPause > 0 && status.state === "listening" && quiet >= state.stopOnPause) {
        voiceStop();
        break;
      }
      await sleep(VOICE_POLL_MS);
    }
  } finally {
    v.polling = false;
  }
}

async function voiceStop() {
  const v = state.voice;
  if (v.stopping) return;
  v.stopping = true;
  voiceShow({ state: "transcribing" });
  try {
    const result = await api("POST", "/api/voice/stop", {});
    if (str(result.text)) insertText(result.text);
    else if (result.cancelled) note("Recording cancelled.");
    if (str(result.note)) note(result.note);
    else if (!str(result.text) && !result.cancelled) note("Nothing was heard.");
  } catch (error) {
    showError(error);
  } finally {
    v.stopping = false;
    v.startedHere = false;
    voiceShow({ state: "idle" });
    refreshVoice();
  }
}

async function voiceCancel() {
  const v = state.voice;
  v.stopping = true;
  try {
    await api("POST", "/api/voice/cancel", {});
    note("Recording cancelled.");
  } catch (error) {
    showError(error);
  } finally {
    v.stopping = false;
    v.startedHere = false;
    voiceShow({ state: "idle" });
    refreshVoice();
  }
}

async function refreshVoice() {
  try {
    voiceShow(await api("GET", "/api/voice"));
    if (state.voice.state === "starting" || state.voice.state === "listening") pollVoice();
  } catch { /* the status line already says what it can */ }
}

// At the cursor, spaced from what is around it, and within the box's limit.
function insertText(words) {
  const box = ui.text;
  const start = box.selectionStart ?? box.value.length, end = box.selectionEnd ?? box.value.length;
  const before = box.value.slice(0, start), after = box.value.slice(end);
  let text = `${before && !/\s$/.test(before) ? " " : ""}${words.trim()}${after && !/^\s/.test(after) ? " " : ""}`;
  const room = TEXT_LIMIT - before.length - after.length;
  if (text.length > room) {
    text = text.slice(0, Math.max(0, room));
    note("The box is full: the end of what you said was left out.", 10000);
  }
  box.setRangeText(text, start, end, "end");
  grow();
  box.focus();
}

// ---- status line

async function refreshStatus() {
  try {
    const s = await api("GET", "/api/status");
    state.stopOnPause = typeof s.stop_on_pause === "number" && s.stop_on_pause > 0 ? s.stop_on_pause : 0;
    const engine = s.engine && typeof s.engine === "object" ? s.engine : {};
    const model = s.model && typeof s.model === "object" ? str(s.model.label) || str(s.model.name) : "";
    const parts = [model ? `Model: ${model}` : "No model", engine.state === "running" ? "" : "engine stopped"];
    if (s.paused) parts.unshift("Intelligence is paused");
    ui.model.textContent = parts.filter(Boolean).join(" · ");
    ui.model.classList.toggle("bad", Boolean(s.paused));
    if (s.voice && typeof s.voice === "object" && !state.voice.stopping && !state.voice.polling) {
      voiceShow(s.voice);
      if (["starting", "listening", "transcribing"].includes(state.voice.state)) pollVoice();
    }
  } catch (error) {
    if (error.status === 401) showError(error);
  }
}

// ---- wiring

function keys(e) {
  if (e.key === "Escape") {
    if (ui.drawer.classList.contains("open")) { closeDrawer(); ui.text.focus(); e.preventDefault(); }
    else if (state.voice.startedHere && (state.voice.state === "starting" || state.voice.state === "listening")) { voiceCancel(); e.preventDefault(); }
    else if (!ui.error.hidden) clearError();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if (ui.drawer.classList.contains("open")) closeDrawer(); else openDrawer();
  }
}

function wire() {
  ui.composer.addEventListener("submit", (e) => { e.preventDefault(); send(); });
  ui.text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !e.altKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      send();
    }
  });
  ui.text.addEventListener("input", grow);
  ui.abort.addEventListener("click", abort);
  ui.voice.addEventListener("click", voiceToggle);
  ui.voiceCancel.addEventListener("click", voiceCancel);
  ui.newButton.addEventListener("click", () => { closeDrawer(); if (state.current || state.messages.length) closeConversation(true); else ui.text.focus(); });
  ui.drawerOpen.addEventListener("click", openDrawer);
  ui.drawerClose.addEventListener("click", closeDrawer);
  ui.drawer.addEventListener("transitionend", recheck);
  ui.search.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(refreshSessions, 250); });
  ui.errorClose.addEventListener("click", clearError);
  ui.scroller.addEventListener("scroll", () => {
    stick = ui.scroller.scrollHeight - ui.scroller.scrollTop - ui.scroller.clientHeight < 80;
  }, { passive: true });
  document.addEventListener("keydown", keys);
  // A new address pasted into this tab changes only the fragment, which reloads nothing: start again with its key.
  window.addEventListener("hashchange", () => {
    if (!new URLSearchParams(location.hash.replace(/^#/, "")).get("token")) return;
    if (takeToken() !== state.token) location.reload();
  });
}

function main() {
  vibes.start(document.getElementById("vibes"), document.getElementById("orb"));
  wire();
  grow();
  showTitle();
  linked(false);
  state.token = takeToken();
  if (!state.token) {
    ui.link.textContent = "";
    showError(NO_KEY);
    return;
  }
  refreshStatus();
  refreshSessions();
  refreshVoice();
  setInterval(refreshStatus, STATUS_EVERY_MS);
  stream();
  ui.text.focus();
}

main();
