"""Delete only synthetic WI data in a private temporary home. Never consult running services."""
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import asks, config, engine, indexing, launcher, privacy, work
from wi.result import WiError


class Privacy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.temp = self.home / "temporary"
        self.enterContext(patch.object(privacy, "gettempdir", return_value=str(self.temp)))
        self.env = {"HOME": tmp.name, "XDG_RUNTIME_DIR": str(self.home / "runtime")}
        self.runtime = self.home / "runtime/wi"
        self.base = self.home / ".local/share/wi/engine"
        self.images = self.home / "Pictures/wi"
        self.work = self.home / "Documents/wi-work"

    def test_indexing_is_independent_of_model_config_and_saved_data(self):
        env = dict(self.env, XDG_CONFIG_HOME=str(self.home / "prefs"), WI_CONFIG=str(self.home / "elsewhere.json"))
        saved = self.write(self.base / "data" / "saved")
        for key in indexing.SOURCES:
            self.assertTrue(indexing.enabled(key, env))
            indexing.set_enabled(key, False, env)
            indexing.set_enabled(key, False, env)
            self.assertFalse(indexing.enabled(key, env))
            self.assertEqual((self.home / "prefs/wi" / f"no-{key}-index").stat().st_mode & 0o777, 0o600)
        indexing.set_enabled("terminal", True, env)
        self.assertFalse(indexing.enabled("clipboard", env))
        self.assertTrue(indexing.enabled("terminal", env))
        self.assertEqual(saved.read_bytes(), b"text")

    def test_an_unexpected_marker_stays_off_and_is_never_removed(self):
        file = self.write(self.home / ".config/wi/no-terminal-index")
        link = file.with_name("no-clipboard-index")
        link.symlink_to(file)
        for key in indexing.SOURCES:
            self.assertFalse(indexing.enabled(key, self.env))
            with self.assertRaises(OSError):
                indexing.set_enabled(key, True, self.env)
        self.assertEqual(file.read_bytes(), b"text")
        self.assertTrue(link.is_symlink())

    @staticmethod
    def write(path, content=b"text"):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
        path.chmod(0o600)
        return path

    def preview(self):
        return privacy.preview(self.env)

    def delete(self, *keys, plan=None):
        return privacy.wipe(keys, (plan or self.preview())["token"], self.env)

    def pair(self, seed=7):
        stem = f"20261229-125809-{seed}"
        png = self.write(self.images / (stem + ".png"), b"\x89PNG\r\n\x1a\n")
        sidecar = self.write(self.images / (stem + ".json"),
                             {"prompt": "synthetic", "preset": "fast", "size": "wide", "seed": seed, "seconds": 4, "models": []})
        return png, sidecar

    def runner_pair(self, seed=7):
        png, sidecar = self.pair(seed)
        meta = json.loads(sidecar.read_text())
        self.write(sidecar, {**meta, "backend": "runner", "models": ["weights.gguf"]})
        return png, sidecar

    def test_preview_does_not_create_files_or_start_services(self):
        with patch.object(engine, "start", side_effect=AssertionError):
            self.assertTrue(all(not d["count"] for d in self.preview()["groups"].values()))
        self.assertEqual(list(self.home.iterdir()), [])

    def history(self):
        engine.prepare(config.load(self.env))
        return [self.write(self.base / name) for name in (
            "data/opencode/opencode.db", "data/opencode/opencode.db-wal", "data/opencode/log/log1.log", "serve.log",
            "cache/wi-images/ses_1/" + "a" * 32 + ".png", "cache/wi-attach/clipboard-110000-abcdef.png",
            "remote/ses_1.json")]

    def test_selective_history_preserves_settings_sources_models_and_outputs(self):
        chat = self.history()
        kept = [self.write(self.home / name) for name in (
            "models/image/model.gguf", ".local/state/desktop-memory/index.sqlite", "original.png",
            ".config/wi/assistant.json", ".local/share/wi/engine/notes.txt")]
        kept += [*self.pair(), self.write(self.runtime / "answer.json")]
        plan = self.preview()
        self.assertEqual(plan["groups"]["history"]["count"], len(chat))
        self.assertNotIn("synthetic", json.dumps(plan))
        self.assertEqual(self.delete("history", plan=plan)["removed"], {"history": len(chat)})
        self.assertTrue(all(p.exists() for p in kept))
        self.assertTrue(all(not p.exists() for p in chat))

    def test_all_groups_remove_known_outputs_only(self):
        files = [*self.history(), *self.pair(), self.write(self.runtime / "tmux-index.json"),
                 self.write(self.runtime / "tmux-agents.json"),
                 self.write(self.runtime / "desk-opened.json"), self.write(self.runtime / "voice-12345678.wav"),
                 self.write(self.runtime / "work-confirm/per_1.json"), self.write(self.runtime / ("f" * 20 + ".json"))]
        out = self.work / "20261229-125809"
        files.append(self.write(out / "sub/report.csv"))
        self.assertTrue(work.record_outputs(out))
        files.append(self.work / ".wi-20261229-125809.json")
        kept = [self.write(self.runtime / "notes.json"), self.write(self.work / "notes.txt")]
        result = self.delete(*privacy.GROUPS)
        self.assertEqual(sum(result["removed"].values()), len(files))
        self.assertFalse(result["warnings"])
        self.assertTrue(all(not p.exists() for p in files))
        self.assertFalse(out.exists())
        self.assertTrue(all(p.exists() for p in kept))

    def test_live_services_block_deletion_without_stopping_any_process(self):
        self.history()
        pid = os.getpid()
        start = asks.proc_stat(pid)[1]
        for name, data in (("voice.json", {"pid": pid, "start": start}), ("engine.json", {"pid": pid, "pid_start": start}),
                           ("work-abcdef01.json", {"pid": pid, "pid_start": start})):
            path = self.write(self.runtime / name, data)
            plan = self.preview()
            self.assertEqual(plan["running"], name == "engine.json")
            self.assertEqual(bool(plan["busy"]), name != "engine.json")
            with self.assertRaises(WiError) as problem:
                self.delete("history", "runtime", plan=plan)
            self.assertEqual(problem.exception.code, "privacy_busy")
            self.assertTrue((self.base / "serve.log").exists())
            path.unlink()

    def test_active_writer_and_changed_selection_fail_before_first_unlink(self):
        chat = self.history()
        png, side = self.pair()
        plan = self.preview()
        self.write(self.base / "serve.log", b"new")
        with self.assertRaises(WiError) as problem:
            self.delete("images", "history", plan=plan)
        self.assertEqual(problem.exception.code, "privacy_changed")
        self.assertTrue(all(p.exists() for p in [*chat, png, side]))
        fd = os.open(self.images, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(WiError) as busy:
                self.delete("images", plan=plan)
            self.assertEqual(busy.exception.code, "privacy_busy")
        finally:
            os.close(fd)
        self.assertEqual(self.delete("images", plan=plan)["removed"], {"images": 2})

    def test_no_selection_bad_token_and_nonexistent_group_never_delete(self):
        original = self.history()
        for groups, token in (([], "unused"), (["other"], self.preview()["token"]), (["history"], ""), (["runtime"], None)):
            with self.assertRaises(WiError):
                privacy.wipe(groups, token, self.env)
        self.assertTrue(all(p.exists() for p in original))

    def test_work_ignores_changed_untracked_or_forged_paths(self):
        out = self.work / "20261229-120000"
        known, changed = self.write(out / "keep.csv"), self.write(out / "sub/file")
        self.assertTrue(work.record_outputs(out))
        changed.write_text("mine")
        foreign = self.write(self.work / "20261229-110000/file")
        added = self.write(out / "added.csv")
        marker = self.work / ".wi-20261229-120000.json"
        data = json.loads(marker.read_text())
        data["files"]["../20261229-110000/file"] = work.output_signature(foreign.stat())
        self.write(marker, data)
        result = self.delete("work")
        self.assertFalse(known.exists())
        self.assertTrue(all(p.exists() for p in (foreign, changed, added)))
        self.assertTrue(result["warnings"])

    def test_output_names_are_not_proof_of_ownership(self):
        png, sidecar = self.pair()
        self.write(sidecar, {"seed": 7})
        missing, orphan = self.pair(8)
        missing.unlink()
        other = self.write(self.images / "sketch.png")
        self.assertTrue(self.delete("images")["warnings"])
        self.assertTrue(all(p.exists() for p in (png, sidecar, orphan, other)))

    def test_missing_runner_png_can_still_delete_private_prompt(self):
        png, side = self.runner_pair()
        png.unlink()
        self.assertEqual(self.preview()["groups"]["images"]["count"], 1)
        self.assertEqual(self.delete("images"), {"removed": {"images": 1}, "warnings": []})
        self.assertFalse(side.exists())

    def test_styled_image_prompts_remain_wipeable_without_the_png_or_model(self):
        style = {"lora": "a" * 16, "lora_label": "Ink", "lora_strength": 0.8}
        good, unknown = [], []
        for seed, extra in enumerate(({"steps": 12}, style, {**style, "steps": 24}, {"steps": True},
                                      {"lora": "b" * 16}, {**style, "lora": "../other"}, {**style, "lora_strength": 0})):
            png, side = self.runner_pair(seed)
            png.unlink()
            self.write(side, {**json.loads(side.read_text()), **extra})
            (good if seed < 3 else unknown).append(side)
        self.assertEqual(self.preview()["groups"]["images"]["count"], len(good))
        self.delete("images")
        self.assertTrue(all(p.exists() for p in unknown))
        self.assertFalse(any(p.exists() for p in good))

    def test_failed_sidecar_unlink_can_be_retried(self):
        png, side = self.runner_pair()
        unlink = os.unlink

        def fail_second(name, *, dir_fd):
            if name == side.name:
                raise PermissionError
            unlink(name, dir_fd=dir_fd)

        with patch("wi.privacy.os.unlink", side_effect=fail_second):
            result = self.delete("images")
        self.assertEqual(result["removed"]["images"], 1)
        self.assertTrue(any("prompt" in warning for warning in result["warnings"]))
        self.assertFalse(png.exists())
        self.assertTrue(side.exists())
        self.delete("images")
        self.assertFalse(side.exists())

    def test_unknown_or_changed_images_and_unverified_prompts_stay(self):
        held = []
        for seed, changes in enumerate([{"extra": "mine"}, {"seed": "1"}, {"models": {}}, {"backend": "other"}]):
            png, side = self.runner_pair(seed)
            png.unlink()
            held.append(self.write(side, {**json.loads(side.read_text()), **changes}))
        png, side = self.runner_pair(10)
        png.unlink()
        side.chmod(0o644)
        held.append(side)
        png, side = self.runner_pair(11)
        os.utime(png, (side.stat().st_mtime + 2,) * 2)
        held.extend([png, side])
        result = self.delete("images")
        self.assertTrue(any("prompt" in msg for msg in result["warnings"]))
        self.assertTrue(all(p.exists() for p in held))

    def test_fallback_launcher_answer_shows_both_locations_and_removes_only_its_own_answer(self):
        self.env.pop("XDG_RUNTIME_DIR")
        with patch.object(launcher.tempfile, "gettempdir", return_value=str(self.temp)):
            launcher.save({"kind": "message"}, "synthetic", self.env)
        folder = self.temp / f"wi-{os.getuid()}"
        answer = folder / "answer.json"
        other = self.write(folder / "notes.json")
        plan = self.preview()
        runtime = plan["groups"]["runtime"]
        self.assertIn(str(answer), runtime["path"])
        self.assertIn(str(self.base / "run"), runtime["path"])
        self.assertTrue(any("launcher" in msg for msg in runtime["warnings"]))
        self.assertEqual(self.delete("runtime", plan=plan)["removed"]["runtime"], 1)
        self.assertTrue(other.is_file())
        self.assertFalse(answer.exists())

    def test_unwritable_runtime_and_unverified_fallback_answer(self):
        self.runtime.parent.mkdir()
        fallback = self.write(self.temp / f"wi-{os.getuid()}/answer.json", {"other": "data"})
        with patch.object(privacy.os, "access", return_value=False):
            plan = self.preview()["groups"]["runtime"]
            self.assertEqual(plan["path"], str(self.base / "run"))
            self.assertEqual(plan["count"], 0)
            self.assertTrue(any("launcher" in msg for msg in plan["warnings"]))
            self.delete("runtime")
        self.assertTrue(fallback.exists())

    def sandbox_temp(self):
        folder = self.runtime / "work-1234abcd-ab_cdef1"
        folder.mkdir(mode=0o700, parents=True)
        self.runtime.chmod(0o700)
        cfg = work.opencode_config(config.load(self.env), {"name": "example/model", "remote": True}, "model", "/out")
        auth = self.write(folder / "auth.json", [{"integrationID": "example", "test": True}])
        source = self.write(folder / "opencode.json", cfg)
        os.utime(folder, (0, 0))
        return auth, source

    def test_crashed_work_login_and_config_are_included_without_opening_auth(self):
        auth, source = self.sandbox_temp()
        with patch.object(privacy, "_read", wraps=privacy._read) as reader:
            result = self.delete("runtime")
        self.assertTrue(all(c.args[1] != "auth.json" for c in reader.call_args_list))
        self.assertEqual(result["removed"]["runtime"], 2)
        self.assertFalse(auth.exists() or source.exists())
        self.assertFalse(self.preview()["groups"]["runtime"]["warnings"])

    def test_live_or_unverified_work_temp_data_are_never_removed(self):
        auth, source = self.sandbox_temp()
        pid = os.getpid()
        marker = self.write(self.runtime / "work-1234abcd.json", {"pid": pid, "pid_start": asks.proc_stat(pid)[1]})
        with self.assertRaises(WiError):
            self.delete("runtime")
        marker.unlink()
        self.write(source, {"default_agent": "work"})
        result = self.delete("runtime")
        self.assertTrue(any("login" in w for w in result["warnings"]))
        self.assertTrue(auth.exists() and source.exists())

    def test_recent_work_folder_retained_while_starting(self):
        auth, source = self.sandbox_temp()
        os.utime(auth.parent, None)
        result = self.delete("runtime")
        self.assertTrue(any("login" in w for w in result["warnings"]))
        self.assertTrue(auth.exists() and source.exists())

    def test_active_direct_request_lock_and_stale_marker(self):
        marker = self.write(self.runtime / ("direct-" + "e" * 16 + ".ses_1"), b"")
        with marker.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertTrue(self.preview()["busy"])
            with self.assertRaises(WiError):
                self.delete("runtime")
        self.assertFalse(self.preview()["busy"])
        self.assertEqual(self.delete("runtime")["removed"], {"runtime": 1})

    def test_custom_engine_with_valid_wi_configuration_and_fallback_runtime(self):
        custom = self.home / "custom"
        self.write(config.path(self.env), {"engine_home": "~/custom"})
        self.write(custom / "opencode.json", {"default_agent": "assistant", "share": "disabled", "mcp": {"servers": {"wi": {}}}})
        self.write(custom / "serve.log")
        runtime = self.write(custom / "run/answer.json")
        self.env.pop("XDG_RUNTIME_DIR")
        self.assertEqual(self.preview()["groups"]["runtime"]["path"], str(runtime.parent))
        self.assertEqual(self.delete("history", "runtime")["removed"], {"history": 2, "runtime": 1})
        self.assertTrue(config.path(self.env).is_file())

    def test_private_runtime_index_refresh_keeps_token_valid_and_reports_repopulation(self):
        self.write(config.path(self.env), {"tmux_enabled": True})
        snapshot = self.write(self.runtime / "tmux-index.json", {})
        plan = self.preview()
        self.write(snapshot, {"fake": {}})
        result = self.delete("runtime", plan=plan)
        self.assertFalse(snapshot.exists())
        self.assertTrue(any("refill" in text for text in result["warnings"]))

    def test_foreign_attachment_in_cache_stays(self):
        self.history()
        other = self.write(self.base / "cache/wi-attach/ses_1/my-picture.png")
        self.assertTrue(self.delete("history")["warnings"])
        self.assertTrue(other.exists())

    def test_nested_output_directory_is_not_part_of_chat_history(self):
        chat = self.history()
        self.images = self.base / "data/opencode/images"
        instructions = self.write(self.base / "data/opencode/my-instructions.md")
        self.write(config.path(self.env), {"image_dir": str(self.images), "instructions_file": str(instructions)})
        pair = self.pair()
        self.assertTrue(self.delete("history")["warnings"])
        self.assertTrue(all(not p.exists() for p in chat))
        self.assertTrue(all(p.exists() for p in [instructions, *pair]))

    def test_hardlinks_symlinks_and_fifo_never_followed(self):
        self.history()
        original = self.write(self.home / "other/file")
        root = self.base / "data/opencode"
        (root / "copy").symlink_to(original)
        (root / "dir").symlink_to(original.parent, target_is_directory=True)
        os.link(original, root / "hardlink")
        os.mkfifo(root / "pipe")
        result = self.delete("history")
        self.assertTrue(result["warnings"])
        self.assertTrue(all((root / name).exists() for name in ("dir", "hardlink", "pipe", "copy")))
        self.assertTrue(original.exists())

    def test_configured_custom_paths_need_proof_and_no_parent_links(self):
        parent = self.home / "real"
        parent.mkdir()
        (self.home / "link").symlink_to(parent, target_is_directory=True)
        self.write(config.path(self.env), {"engine_home": "~/other", "image_dir": "~/link/pictures"})
        fake = self.write(self.home / "other/serve.log")
        self.images = parent / "pictures"
        pair = self.pair()
        self.assertTrue(self.delete("history", "images")["warnings"])
        self.assertTrue(all(p.exists() for p in [*pair, fake]))

    def test_partial_failures_are_reported_and_work_ownership_survives(self):
        out = self.work / "20261229-125959"
        saved = self.write(out / "answer")
        self.assertTrue(work.record_outputs(out))
        with patch("wi.privacy.os.unlink", side_effect=PermissionError):
            result = self.delete("work")
        self.assertEqual(result["removed"], {"work": 0})
        self.assertTrue(result["warnings"])
        self.delete("work")
        self.assertFalse(saved.exists())
