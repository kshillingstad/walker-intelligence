"""Push to talk: record while a key is held, transcribe locally, then ask, type, copy or print the words.

Nothing listens until `start`. The audio is one 0600 file in $XDG_RUNTIME_DIR/wi (tmpfs), deleted right after
transcription, on cancel, on any error, after a killed `stop`, and (left by a crash) at the next start. voice.json
beside it holds the state for the bar: starting, listening, transcribing, then for a moment a fixed note saying how it
ended. The transcript is never written there. The recorder, transcriber and typing program are configured argv lists;
the transcript is data, never a command.
"""
import fcntl
import json
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
import unicodedata
from array import array
from collections import deque
from operator import mul

from wi import asks, config, render
from wi.result import FAILURE, NO_ANSWER, UNAVAILABLE, WiError

MAX_TEXT, MAX_OUTPUT, GRACE, TAP = 500, 65536, 3.0, 1.0
# A WAV header is 44 bytes: a file larger than that holds sound. The recorder has SETTLE seconds to get there.
HEADER, SETTLE, POLL, NOTE = 44, 3.0, 0.05, 2.5
MODES = ("ask", "type", "copy", "print")
ACTIVE = ("starting", "listening", "transcribing")
HEARD_NOTHING, CANCELLED, TOO_LONG, NO_MICROPHONE = "Heard nothing", "Cancelled", "Too long, discarded", "The microphone did not start"
FAILED, PAUSED, OFF = "Could not transcribe", "Intelligence is paused", "Voice is off"
NOTES = (HEARD_NOTHING, "Sent", "Typed", "Copied", CANCELLED, TOO_LONG, NO_MICROPHONE, FAILED, PAUSED, OFF)
# What whisper prints for sound that is not speech: [BLANK_AUDIO], (silence), [ Music ], ♪.
MARKERS = re.compile(r"\[[^\]\[]{0,40}\]|\([^)(]{0,40}\)|[♪♫*]+")
clock = time.time


def started_at(pid):
    """The kernel's start time of a live process, or None. A pid alone can be reused; pid and start time cannot."""
    try:
        with open(f"/proc/{int(pid)}/stat") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return None if fields[0] in "ZX" else int(fields[19])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def alive(pid, start):
    return isinstance(pid, int) and pid > 1 and isinstance(start, int) and started_at(pid) == start


def read(base):
    """The state on disk when it is ours and well formed, else {}."""
    try:
        target = base / "voice.json"
        info = target.lstat()
        if info.st_uid != os.getuid() or info.st_size > 4096 or not target.is_file():
            return {}
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("state") == "idle":                      # no recording: only the note the last one left
        return data if data.get("note") in NOTES and asks.number(data.get("until")) else {}
    ok = (data.get("state") in ACTIVE and asks.ID.fullmatch(str(data.get("id"))) and asks.number(data.get("since"))
          and data.get("mode") in MODES)
    return data if ok else {}


def current(base):
    """The state when its process (the recorder, or the `stop` that is transcribing) is still that process, else {}."""
    data = read(base) if base else {}
    return data if data and alive(data.get("pid"), data.get("start")) else {}


def note_of(data):
    """The outcome to show, until it expires."""
    return data["note"] if data.get("state") == "idle" and clock() < data["until"] <= clock() + NOTE else ""


class Lock:
    """Serialise state changes. Held only for short steps, never while transcribing."""

    def __init__(self, base):
        self.base = base

    def __enter__(self):
        self.fd = os.open(self.base / "voice.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def __exit__(self, *_):
        os.close(self.fd)


def put(base, data):
    asks.write(base / "voice.json", json.dumps(data))


def audio(base, ident):
    return base / f"voice-{ident}.wav"


def detached(work):
    """Run work() in a detached grandchild that holds none of our files and always exits."""
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        return
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        os.closerange(3, 4096)
        work()
    except BaseException:
        pass
    finally:
        os._exit(0)


def sweep(base, note="", env=None):
    """Under the lock: delete every recording and the state, leaving only `note` (a fixed phrase) for the bar."""
    for old in base.glob("voice-*.wav"):
        old.unlink(missing_ok=True)
    if not note:
        return (base / "voice.json").unlink(missing_ok=True)
    until = clock() + NOTE
    put(base, {"state": "idle", "note": note, "until": until})

    def expire():                                        # one short sleeper per note: it clears the note and tells the bar
        time.sleep(NOTE)
        with Lock(base):
            mine = read(base).get("until") == until
            if mine:
                (base / "voice.json").unlink(missing_ok=True)
        if mine:
            asks.changed(env)
    detached(expire)


def halt(pid, start, sig=signal.SIGINT):
    """Stop a process group we started, only while pid and start time still match. SIGINT lets a recorder finish its file."""
    for step in (sig, signal.SIGTERM, signal.SIGKILL):
        if not alive(pid, start):
            return
        try:
            os.killpg(pid, step) if os.getpgid(pid) == pid else os.kill(pid, step)
        except OSError:
            return
        deadline = time.monotonic() + GRACE
        while alive(pid, start) and time.monotonic() < deadline:
            time.sleep(0.02)


def require_enabled(cfg):
    if not cfg["voice_enabled"]:
        raise WiError("disabled", "Voice is not enabled.", "Set voice_enabled in wi's config.json.", UNAVAILABLE)


def ready(env, stopping=False):
    env = os.environ if env is None else env
    cfg = config.load(env)
    if stopping and not cfg["voice_enabled"]:
        cancel(env)                                      # disabled while the key was down: still stop the microphone
    require_enabled(cfg)
    base = asks.folder(env, True)
    if not base:
        raise WiError("unavailable", "Voice needs a runtime directory.", "XDG_RUNTIME_DIR is not set or not private.", UNAVAILABLE)
    return env, cfg, base


def refuse(env, note):
    """Leave the reason a key press did nothing, unless a recording is running or the bar already shows it."""
    base = asks.folder(env, True)
    if not base:
        return
    with Lock(base):
        told = not current(base) and note_of(read(base)) != note
        if told:
            sweep(base, note, env)
    if told:
        asks.changed(env)


def supervise(base, ident, pid, start, limit, env):
    """A detached child: says "listening" once sound is really being written, ends a recording nobody stopped, and
    cleans up after a `stop` that was killed while transcribing."""
    path, began = audio(base, ident), time.monotonic()

    def end(note):
        with Lock(base):
            data = read(base)
            mine = data.get("id") == ident and data.get("state") in ("starting", "listening")
            if mine:
                halt(pid, start)
                sweep(base, note, env)
        if mine:
            asks.changed(env)

    def size():
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def orphan():
        """Until the `stop` that is transcribing has finished: if it was killed, nobody else would delete the audio."""
        while True:
            with Lock(base):
                data = read(base)
                if data.get("id") != ident or data.get("state") != "transcribing":
                    return
                if not alive(data.get("pid"), data.get("start")):
                    sweep(base, FAILED, env)
                    break
            time.sleep(0.2)
        asks.changed(env)

    def work():
        while size() <= HEADER:                          # no sound yet
            if not alive(pid, start) or time.monotonic() - began >= SETTLE:
                return end(NO_MICROPHONE)
            time.sleep(POLL)
        with Lock(base):
            data = read(base)
            mine = data.get("id") == ident and data.get("state") == "starting"
            if mine:
                put(base, {**data, "state": "listening", "since": clock()})
                asks.changed(env)
        if not mine:                                     # stopped or cancelled while starting
            return
        while time.monotonic() - began < limit:
            if not alive(pid, start):                    # it died, or `stop` ended it (then this changes nothing)
                end(FAILED)
                return orphan()
            time.sleep(0.2)
        end(TOO_LONG)
    detached(work)


def start(env=None, then=None):
    """Begin recording and return at once: "starting" now, "listening" when sound arrives. A repeat changes nothing."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    if not cfg["voice_enabled"] or config.paused(cfg):   # the key still gets an answer in the bar
        refuse(env, PAUSED if cfg["voice_enabled"] else OFF)
    env, cfg, base = ready(env)
    config.refuse_if_paused(cfg)
    mode = then if then in MODES else cfg["voice_then"]
    with Lock(base):
        if now := current(base):
            if now["state"] == "transcribing":
                raise WiError("busy", "Still transcribing.", "", UNAVAILABLE)
            return {"state": now["state"], "mode": now["mode"], "max_seconds": cfg["voice_max_seconds"], "already": True, "id": now["id"]}
        sweep(base)                                      # whatever a crash left behind
        ident = os.urandom(4).hex()
        path = audio(base, ident)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        try:
            proc = subprocess.Popen([*cfg["voice_record"], str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True, env=env)
            begun = started_at(proc.pid)
            if begun is None:
                raise OSError("it stopped at once")
        except OSError as error:
            sweep(base, NO_MICROPHONE, env)
            asks.changed(env)
            raise WiError("record_failed", f"Could not record: {render.clean(error.strerror or error, True)[:80]}.",
                          "Check voice_record and the microphone.", UNAVAILABLE) from None
        put(base, {"state": "starting", "id": ident, "pid": proc.pid, "start": begun, "since": clock(), "mode": mode})
        # Dispatch the desktop update before a queued release can claim the
        # recorder. The hook runs detached, so we never wait for the desktop.
        asks.changed(env)
    proc.returncode = 0                                  # it outlives this command on purpose: no warning when collected
    supervise(base, ident, proc.pid, begun, cfg["voice_max_seconds"], env)
    return {"state": "starting", "mode": mode, "max_seconds": cfg["voice_max_seconds"], "id": ident}


def cancel(env=None, ident=None):
    """Stop and discard. Works while paused or disabled, so switching Intelligence off can call it. With the id start
    returned, only that recording: whoever started it never discards one started since by someone else."""
    base = asks.folder(os.environ if env is None else env)
    if not base:
        return {"state": "idle", "cancelled": False}
    with Lock(base):
        data = read(base)
        if ident is not None and data.get("id") != ident:
            return {"state": "idle", "cancelled": False}
        busy = data.get("state") in ACTIVE
        if data.get("state") in ("starting", "listening"):
            halt(data.get("pid"), data.get("start"))
        if busy or not data:                             # a `stop` that is transcribing sees its id gone and drops the text
            sweep(base, CANCELLED if busy else "", env)
    if busy:
        asks.changed(env)
    return {"state": "idle", "cancelled": busy}


def command(cfg, path):
    """The transcriber's argv and environment. Placeholders are whole arguments, so no value is ever split or joined."""
    model, device = cfg["voice_model"], cfg["voice_device"]
    argv = []
    for item in cfg["voice_transcribe"]:
        if item == "{model}" and not model:
            raise WiError("not_configured", "No speech model is set.", "Set voice_model to a ggml model file.", UNAVAILABLE)
        argv += {"{model}": [model], "{file}": [str(path)], "{device}": ["-ng"] if device == "cpu" else ["-dev", device]}.get(item, [item])
    if "{file}" not in cfg["voice_transcribe"]:
        argv.append(str(path))
    # Only this Vulkan driver is loaded, so a second graphics card is never opened, whatever its index.
    extra = {"VK_DRIVER_FILES": cfg["voice_driver"], "VK_ICD_FILENAMES": cfg["voice_driver"]} if cfg["voice_driver"] else {}
    return argv, extra


def transcribe(cfg, path, env):
    argv, extra = command(cfg, path)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True, env={**env, **extra})
    except OSError as error:
        raise WiError("unavailable", f"Could not start the transcriber: {render.clean(error.strerror or error, True)[:80]}.",
                      "Check voice_transcribe.", UNAVAILABLE) from None
    try:
        out, _ = proc.communicate(timeout=cfg["voice_timeout"])
    except subprocess.TimeoutExpired:
        raise WiError("timeout", f"Transcribing took longer than {cfg['voice_timeout']} s.", "", FAILURE) from None
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.communicate()
    if proc.returncode:
        raise WiError("transcribe_failed", f"The transcriber failed (exit {proc.returncode}).", "Check voice_model and voice_transcribe.", FAILURE)
    return out[:MAX_OUTPUT].decode("utf-8", "replace")


def tidy(text):
    """One safe line of speech: printable characters only (nothing that could press Enter or a chord, nothing no key
    types), no non-speech markers, at most 500 characters."""
    line = render.clean(MARKERS.sub(" ", render.clean(text)), True)
    return "".join(c for c in line if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))[:MAX_TEXT].strip()


def keys(text, space=False):
    """What is typed for the words: the safe line, and a space after it so dictations do not run together."""
    line = tidy(text)
    return line + " " if line and space else line


def copy(text, env):
    try:
        subprocess.run(["wl-copy"], input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=True, env=env)
    except (OSError, subprocess.SubprocessError):
        raise WiError("unavailable", "Could not copy: wl-copy is not available.", "", UNAVAILABLE) from None
    return "Copied"


def type_out(text, cfg, env):
    """Type the words into the focused window as one argument; when that fails, copy them instead. The note says which."""
    try:
        subprocess.run([*cfg["voice_type"], keys(text, cfg["voice_type_space"])], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10, check=True, env=env)
        return "Typed"
    except (OSError, subprocess.SubprocessError):
        return copy(keys(text), env)


def claim(base, cfg, env):
    """Under the lock: end the recorder and take over the state. (the state found, note), or None when not recording.
    A note means it ended here: a tap shorter than the start-up, a pause, or a recorder that had already stopped."""
    with Lock(base):
        data = read(base)
        if data.get("state") not in ("starting", "listening"):
            return None
        ran = alive(data.get("pid"), data.get("start"))
        halt(data.get("pid"), data.get("start"))
        note = PAUSED if config.paused(cfg) else NO_MICROPHONE if not ran and data["state"] == "starting" else \
            HEARD_NOTHING if data["state"] == "starting" else "" if ran else FAILED
        if note:
            sweep(base, note, env)
        else:
            put(base, {**data, "state": "transcribing", "pid": os.getpid(), "start": started_at(os.getpid()), "since": clock()})
        return data, note


def finish(env=None):
    """Stop, transcribe and act on the recording's mode: what releasing the key does. The audio is deleted whatever
    happens, and the outcome is left as a note. Returns {"text": ... ("" when nothing was said), "then": mode, ...}."""
    env, cfg, base = ready(env, stopping=True)
    deadline = time.monotonic() + TAP
    while not (claimed := claim(base, cfg, env)):        # a quick tap: the release can arrive before `start` has begun
        if time.monotonic() >= deadline:
            raise WiError("not_listening", "Not listening.", "Start with wi voice start.", NO_ANSWER)
        time.sleep(0.03)
    data, note = claimed
    ident, mode = data["id"], data["mode"]
    if note:
        asks.changed(env)
        config.refuse_if_paused(cfg)
        if note == FAILED:
            raise WiError("record_failed", "The recording had already stopped.", "Check voice_record and the microphone.", FAILURE)
        return {"text": "", "cancelled": False, "then": mode, "note": note}
    from wi import launcher
    path, kept, note, text = audio(base, ident), False, FAILED, ""
    try:
        asks.changed(env)
        config.refuse_if_paused(cfg)
        text = tidy(transcribe(cfg, path, env))
        path.unlink(missing_ok=True)
        if text and read(base).get("id") == ident:
            # The user can turn voice or all Intelligence off while the transcriber is running.
            current_cfg = config.load(env)
            require_enabled(current_cfg)
            config.refuse_if_paused(current_cfg)
            note = ""                                    # transcribed: a hand-off that fails is not a transcription failure
            note = {"ask": lambda: "Sent", "print": lambda: "", "copy": lambda: copy(text, env),
                    "type": lambda: type_out(text, cfg, env)}[mode]()
        elif not text:
            note = HEARD_NOTHING
    except WiError as error:
        if error.code in ("paused", "disabled"):
            note = PAUSED if error.code == "paused" else OFF
        # Cancel can unlink the WAV between claiming it and the transcriber
        # opening it. Only a failure on our still-current recording is an error.
        if error.code != "transcribe_failed" or read(base).get("id") == ident:
            raise
    finally:
        with Lock(base):
            kept = read(base).get("id") == ident         # false after `wi voice cancel`
            path.unlink(missing_ok=True)
            if kept:
                sweep(base, note, env)
        asks.changed(env)
    if kept and text and mode == "ask":
        outcome = launcher.ask([text], env)              # the launcher's front door: a conversation in the app, or an errand
        if outcome is not None and outcome.get("kind") != "routed":     # only the older menu routes have something to open
            launcher.open_menu(env)
    return {"text": text if kept else "", "cancelled": not kept, "then": mode, "note": note if kept else CANCELLED}


def toggle(env=None, then=None):
    base = asks.folder(os.environ if env is None else env)
    return finish(env) if current(base).get("state") in ("starting", "listening") else start(env, then)


# The level meter and end of speech for the assistant window (docs/VOICE.md), measured on the WAV the recorder is writing: no
# second recorder. The speech test follows the earlier overlay's: a 20 ms window is loud when its RMS is above both 150 and
# three times the adaptive noise floor, and speech is heard after 0.1 s of loud windows, so a click is not speech.
# The floor follows quiet windows; noise that is loud from the start (or a fan that starts) would never be quiet, so
# once HISTORY seconds are measured the floor is also at least the quietest window among them: speech always dips.
WINDOW, SPAN, LOOKBACK, HISTORY = 0.02, 0.2, 10.0, 2.0  # LOOKBACK: the longest voice_stop_on_pause
LOUD, FLOOR, FULL, VOICED = 150, 80.0, 4000, 0.1
# One recording is measured at a time; callers may poll from several threads.
_measured, _measuring = {}, threading.Lock()


def _rms(samples):
    return (sum(map(mul, samples, samples)) / len(samples)) ** 0.5 if samples else 0.0


def _layout(handle):
    """(offset of the sound, frames per second, channels) for 16-bit PCM, else None. While pw-record is writing, the
    RIFF and data sizes can be placeholders, so only the data chunk's position is used and the file size says how much
    sound there is."""
    head = handle.read(4096)
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    pos, fmt = 12, None
    while pos + 8 <= len(head):
        kind, size = head[pos:pos + 4], int.from_bytes(head[pos + 4:pos + 8], "little")
        if kind == b"data":
            return (pos + 8, *fmt) if fmt else None
        if kind == b"fmt ":
            body = head[pos + 8:pos + 8 + size]
            if len(body) < 16:
                return None
            tag, channels, rate, _, align, bits = struct.unpack("<HHIIHH", body[:16])
            if tag == 0xFFFE and len(body) >= 26:        # WAVE_FORMAT_EXTENSIBLE: the real format leads its sub-format GUID
                tag = int.from_bytes(body[24:26], "little")
            if tag != 1 or bits != 16 or align != 2 * channels or not 1 <= channels <= 8 or not 1000 <= rate <= 384000:
                return None
            fmt = (rate, channels)
        pos += 8 + size + (size & 1)
    return None


def _level(path, ident):
    """{"level", "quiet"} for the recording being written, or {} when it is not (yet) 16-bit PCM. Reads at most the last
    LOOKBACK seconds; whether speech was heard earlier is remembered between calls, so long silences are not re-read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return {}
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not (layout := _layout(handle)):
            return {}
        start, rate, channels = layout
        total = max(0, info.st_size - start) // (2 * channels)       # whole frames on disk; a partial one is still arriving
        window = max(1, round(rate * WINDOW))
        with _measuring:
            seen = _measured.get("now")
            if not seen or seen["key"] != (str(path), ident) or seen["done"] > total:
                seen = {"key": (str(path), ident), "done": 0, "floor": FLOOR, "voiced": 0.0, "last": None,
                        "recent": deque(maxlen=round(HISTORY / WINDOW))}
            # Sound nobody polled for more than LOOKBACK seconds is skipped; it can no longer end a pause in time.
            first = max(seen["done"], total - int(rate * LOOKBACK))
            begin = min(first, max(0, total - int(rate * SPAN)))
            handle.seek(start + begin * 2 * channels)
            samples = array("h")
            samples.frombytes(handle.read((total - begin) * 2 * channels))
            if sys.byteorder == "big":
                samples.byteswap()
            total = begin + len(samples) // channels    # the file can be cut short between fstat and read
            done = first
            while done + window <= total:
                loud = _rms(samples[(done - begin) * channels:(done + window - begin) * channels])
                recent = seen["recent"]
                recent.append(loud)
                floor = max(seen["floor"], min(recent)) if len(recent) == recent.maxlen else seen["floor"]
                if loud > max(LOUD, 3 * floor):
                    seen["voiced"] += window / rate
                    if seen["voiced"] >= VOICED or seen["last"] is not None:
                        seen["last"] = done + window
                else:
                    seen["voiced"] = max(0.0, seen["voiced"] - window / rate)
                    seen["floor"] = 0.96 * seen["floor"] + 0.04 * loud
                done += window
            seen["done"] = done
            _measured["now"] = seen
            quiet = (total - seen["last"]) / rate if seen["last"] is not None else 0.0
        level = _rms(samples[max(0, len(samples) - int(rate * SPAN) * channels):])
        return {"level": round(min(1.0, level / FULL), 3), "quiet": round(quiet, 2)}


def status(env=None):
    """{"state": off | idle | starting | listening | transcribing, "mode", "seconds", "note"} for the bar, with "id" while
    a recording is current (so a caller can tell whether it is the one it started; it only names the file in the private
    runtime folder), and while listening "level" (0..1) and "quiet" (seconds since speech; 0 until speech is heard) when
    the audio is readable. Never raises."""
    state = {"state": "idle", "mode": "", "seconds": 0, "note": ""}
    try:
        env = os.environ if env is None else env
        cfg = config.load(env)
        base = asks.folder(env)
        if not cfg["voice_enabled"] or config.paused(cfg):
            return {**state, "state": "off", "note": note_of(read(base)) if base else ""}
        if data := current(base):
            state = {**state, "state": data["state"], "mode": data["mode"], "seconds": int(min(max(0, clock() - data["since"]), 86400)),
                     "id": data["id"]}
            if data["state"] == "listening":
                state.update(_level(audio(base, data["id"]), data["id"]))
            return state
        state["note"] = note_of(read(base)) if base else ""
    except Exception:
        pass
    return state
