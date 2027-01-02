import json
import math
import os
import random
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wi import voice

RATE = 16000


def header(rate=RATE, channels=1, bits=16, tag=1, riff=None, data=None, extensible=False, extra=b""):
    """A WAV header. riff/data: the sizes to claim; pw-record leaves placeholders there while it records."""
    align = channels * bits // 8
    if extensible:
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * align, align, bits, 22, bits, 0) + \
            struct.pack("<H", tag) + b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
    else:
        fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * align, align, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + extra + b"data" + struct.pack("<I", 0 if data is None else data)
    return b"RIFF" + struct.pack("<I", 0xFFFFFFFF if riff is None else riff) + body


def tone(seconds, amplitude=3000, channels=1, rate=RATE):
    """A 220 Hz sine: loud enough to be speech to the endpointer. RMS is amplitude / sqrt(2)."""
    count = int(seconds * rate)
    return b"".join(struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 220 * i / rate))) * channels for i in range(count))


def silence(seconds, channels=1, rate=RATE):
    return b"\x00\x00" * channels * int(seconds * rate)


def noise(seconds, rms, seed=1, rate=RATE):
    """Steady Gaussian noise (a fan, a busy room) of about this RMS."""
    rng = random.Random(seed)
    return b"".join(struct.pack("<h", max(-32768, min(32767, int(rng.gauss(0, rms))))) for _ in range(int(seconds * rate)))


class Spy:
    """A file handle that records how much each read asked for."""

    def __init__(self, handle, reads):
        self.handle, self.reads = handle, reads

    def read(self, size=-1):
        self.reads.append(size)
        return self.handle.read(size)

    def __getattr__(self, name):
        return getattr(self.handle, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.handle.close()


class Level(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "voice-0badc0de.wav"
        voice._measured.clear()
        self.addCleanup(voice._measured.clear)

    def write(self, *parts):
        self.path.write_bytes(b"".join(parts))

    def append(self, *parts):
        with open(self.path, "ab") as handle:
            handle.write(b"".join(parts))

    def measure(self, ident="0badc0de"):
        return voice._level(self.path, ident)

    def test_silence_is_no_level_and_no_quiet(self):
        self.write(header(), silence(2))
        self.assertEqual(self.measure(), {"level": 0.0, "quiet": 0.0})

    def test_an_empty_recording_is_silence(self):
        self.write(header())
        self.assertEqual(self.measure(), {"level": 0.0, "quiet": 0.0})

    def test_speech_then_silence_counts_the_quiet(self):
        self.write(header(), silence(0.5), tone(1), silence(2))
        got = self.measure()
        self.assertEqual(got["level"], 0.0)
        self.assertAlmostEqual(got["quiet"], 2.0, delta=0.05)

    def test_while_speaking_the_level_follows_the_last_200_ms(self):
        self.write(header(), silence(1), tone(1))
        got = self.measure()
        self.assertAlmostEqual(got["level"], 3000 / math.sqrt(2) / voice.FULL, delta=0.01)
        self.assertLess(got["quiet"], 0.05)
        self.write(header(), tone(1), silence(0.1))                  # half of the last 200 ms is quiet: RMS halves in power
        self.assertAlmostEqual(self.measure()["level"], 3000 / 2 / voice.FULL, delta=0.01)

    def test_the_level_is_at_most_one(self):
        self.write(header(), tone(0.5, amplitude=30000))
        self.assertEqual(self.measure()["level"], 1.0)

    def test_a_click_is_not_speech(self):
        self.write(header(), silence(1), tone(0.04, amplitude=20000), silence(2))
        got = self.measure()
        self.assertEqual(got["quiet"], 0.0)
        self.assertGreater(voice._measured["now"]["floor"], 0)

    def test_quiet_noise_below_the_threshold_is_not_speech(self):
        self.write(header(), tone(3, amplitude=150))                 # RMS about 106
        got = self.measure()
        self.assertGreater(got["level"], 0)
        self.assertEqual(got["quiet"], 0.0)

    def test_steady_noise_louder_than_the_first_threshold_still_lets_a_pause_be_heard(self):
        # Above max(LOUD, 3 * FLOOR) every window is loud at first; the floor must catch up or quiet never counts.
        for rms in (400, 800):
            voice._measured.clear()
            self.write(header(), noise(1, rms), tone(1), noise(3, rms, seed=2))
            got = self.measure()
            self.assertAlmostEqual(got["quiet"], 3.0, delta=0.1, msg=rms)

    def test_noise_that_starts_while_recording_stops_counting_as_speech(self):
        self.write(header(), silence(0.5), tone(1), noise(4, 600))
        self.assertGreaterEqual(self.measure()["quiet"], 2.5)

    def test_placeholder_sizes_are_ignored(self):
        audio = silence(0.5) + tone(1) + silence(1.5)
        results = []
        for riff, data in ((None, 0), (0xFFFFFFFF, 0xFFFFFFFF), (36, 0), (36 + len(audio), len(audio)), (4, 2)):
            voice._measured.clear()
            self.write(header(riff=riff, data=data), audio)
            results.append(self.measure())
        self.assertEqual(len({json.dumps(r) for r in results}), 1, results)
        self.assertAlmostEqual(results[0]["quiet"], 1.5, delta=0.05)

    def test_other_chunks_before_the_sound(self):
        listing = b"LIST" + struct.pack("<I", 5) + b"INFOx" + b"\x00"   # odd size: a pad byte follows
        self.write(header(extra=listing), tone(1), silence(1))
        self.assertAlmostEqual(self.measure()["quiet"], 1.0, delta=0.05)

    def test_extensible_pcm_and_stereo(self):
        self.write(header(channels=2, extensible=True, rate=48000), tone(1, channels=2, rate=48000), silence(0.75, 2, 48000))
        got = self.measure()
        self.assertEqual(got["level"], 0.0)
        self.assertAlmostEqual(got["quiet"], 0.75, delta=0.05)

    def test_a_partial_frame_at_the_end_is_ignored(self):
        self.write(header(channels=2), tone(1, channels=2), silence(1, 2), b"\x01\x02\x03")
        self.assertAlmostEqual(self.measure()["quiet"], 1.0, delta=0.05)

    def test_unsupported_or_damaged_files_give_nothing(self):
        sound = tone(0.5)
        for data in (header(bits=8) + sound, header(bits=32) + sound, header(tag=3, bits=32) + sound,
                     header(extensible=True, tag=3) + sound, header(channels=0) + sound, header(rate=10) + sound,
                     header()[:20], header()[:40], b"", b"RIFF" + b"h" * 40 + b"DATA",
                     b"RIFX" + header()[4:] + sound,
                     b"RIFF\xff\xff\xff\xffWAVEdata\x00\x00\x00\x00" + sound,          # no format before the sound
                     b"RIFF\xff\xff\xff\xffWAVEJUNK\xff\xff\xff\xff" + sound):        # a chunk that runs past the header
            self.write(data)
            self.assertEqual(self.measure(), {}, data[:60])

    def test_a_missing_file_or_a_link_gives_nothing(self):
        self.assertEqual(self.measure(), {})
        target = self.path.with_name("real.wav")
        target.write_bytes(header() + tone(1))
        self.path.symlink_to(target)
        self.assertEqual(self.measure(), {})

    def test_speech_is_remembered_while_the_file_grows(self):
        self.write(header(), silence(0.5), tone(1))
        self.assertLess(self.measure()["quiet"], 0.05)
        for seconds in (3, 6, 9):                                   # polled: each call reads only what is new
            self.append(silence(3))
            self.assertAlmostEqual(self.measure()["quiet"], seconds, delta=0.05)
        self.append(silence(4))                                     # now 13 s of quiet, more than is read back
        self.assertAlmostEqual(self.measure()["quiet"], 13, delta=0.05)
        self.append(tone(0.5))
        self.assertLess(self.measure()["quiet"], 0.05)

    def test_speech_older_than_the_lookback_is_unknown_to_a_fresh_reader(self):
        self.write(header(), tone(1), silence(12))
        self.assertEqual(self.measure(), {"level": 0.0, "quiet": 0.0})

    def test_a_new_recording_starts_unheard(self):
        self.write(header(), tone(1), silence(1))
        self.assertAlmostEqual(self.measure()["quiet"], 1.0, delta=0.05)
        self.write(header(), silence(2))
        self.assertEqual(self.measure("0ddba11s"), {"level": 0.0, "quiet": 0.0})

    def test_a_file_that_shrank_is_measured_again(self):
        self.write(header(), tone(1), silence(3))
        self.measure()
        self.write(header(), silence(1))
        self.assertEqual(self.measure(), {"level": 0.0, "quiet": 0.0})

    def test_a_huge_file_is_read_only_near_its_end(self):
        with open(self.path, "wb") as handle:                      # about 17 hours of sparse silence, then speech
            handle.write(header())
            handle.truncate(2 ** 31)
            handle.seek(0, os.SEEK_END)
            handle.write(tone(1) + silence(0.5))
        reads, real = [], os.fdopen
        with mock.patch.object(voice.os, "fdopen", lambda fd, mode: Spy(real(fd, mode), reads)):
            got = self.measure()
            self.append(silence(0.5))
            again = self.measure()
        self.assertAlmostEqual(got["quiet"], 0.5, delta=0.05)
        self.assertAlmostEqual(again["quiet"], 1.0, delta=0.05)
        self.assertLessEqual(max(reads), voice.LOOKBACK * RATE * 2 + 4096, reads)
        self.assertLessEqual(reads[-1], 0.5 * RATE * 2, reads)       # the second poll reads only the new half second


class Status(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"XDG_RUNTIME_DIR": tmp.name, "WI_CONFIG": tmp.name + "/config.json", "HOME": tmp.name, "PATH": "/nonexistent"}
        Path(self.env["WI_CONFIG"]).write_text(json.dumps({"voice_enabled": True, "pause_file": tmp.name + "/paused"}))
        self.base = Path(tmp.name) / "wi"
        self.base.mkdir(mode=0o700)
        voice._measured.clear()
        self.addCleanup(voice._measured.clear)

    def recording(self, state, audio):
        (self.base / "voice-0badc0de.wav").write_bytes(audio)
        data = {"state": state, "id": "0badc0de", "pid": 2, "start": 1, "since": voice.clock() - 3, "mode": "print"}
        return mock.patch.object(voice, "current", lambda base: data if base == self.base else {})

    def test_listening_adds_level_and_quiet(self):
        with self.recording("listening", header() + tone(1) + silence(1.5)):
            got = voice.status(self.env)
        self.assertEqual({k: got[k] for k in ("state", "mode", "seconds", "note", "id", "level")},
                         {"state": "listening", "mode": "print", "seconds": 3, "note": "", "id": "0badc0de", "level": 0.0})
        self.assertAlmostEqual(got["quiet"], 1.5, delta=0.05)

    def test_other_states_and_unreadable_audio_add_nothing(self):
        for state, audio in (("starting", header() + tone(1)), ("transcribing", header() + tone(1)),
                             ("listening", b"RIFF" + b"h" * 40 + b"DATA"), ("listening", header(bits=8) + tone(1))):
            with self.recording(state, audio):
                self.assertEqual(voice.status(self.env), {"state": state, "mode": "print", "seconds": 3, "note": "", "id": "0badc0de"})

    def test_a_failing_measure_never_raises(self):
        with self.recording("listening", header() + tone(1)), mock.patch.object(voice, "_layout", side_effect=MemoryError):
            self.assertEqual(voice.status(self.env), {"state": "listening", "mode": "print", "seconds": 3, "note": "", "id": "0badc0de"})

    def test_the_current_recording_is_named_and_no_recording_names_none(self):
        # The window tells its own recording from one started since by this id (docs/VOICE.md#level-and-end-of-speech).
        with self.recording("starting", header()):
            self.assertEqual(voice.status(self.env)["id"], "0badc0de")
        with mock.patch.object(voice, "current", lambda base: {}):
            self.assertNotIn("id", voice.status(self.env))

    def test_paused_or_off_is_unchanged(self):
        Path(self.env["WI_CONFIG"]).write_text(json.dumps({"voice_enabled": False}))
        with self.recording("listening", header() + tone(1)):
            self.assertEqual(voice.status(self.env)["state"], "off")
            self.assertNotIn("level", voice.status(self.env))
            self.assertNotIn("id", voice.status(self.env))


if __name__ == "__main__":
    unittest.main()
