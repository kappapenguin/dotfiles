"""CLI, sync, link, saved-state, backup, worktree, and git hook tests."""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._support import (
    REPO_ROOT,
    SETUP,
    _TempWorkspaceMixin,
    _ToolchainMixin,
    _proc_result,
    create_dir_link_or_skip,
    make_mcp,
    make_stub_module,
    symlink_or_skip,
)


class PlatformPathAndFileTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_windows_xdg_config_home_is_honored_and_falls_back(self):
        home = self.make_temp_dir()
        xdg = home / "xdg_cfg"
        local = home / "LocalAppData"
        with mock.patch.object(SETUP, "IS_WINDOWS", True):
            with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(xdg), "LOCALAPPDATA": str(local)},
                clear=False,
            ):
                self.assertEqual(xdg / "nvim", SETUP.get_nvim_link_path(home))
                self.assertEqual(
                    xdg / "opencode" / "opencode.jsonc",
                    SETUP.get_opencode_config_path(home),
                )
            with mock.patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": "", "LOCALAPPDATA": str(local)},
                clear=False,
            ):
                self.assertEqual(local / "nvim", SETUP.get_nvim_link_path(home))
                self.assertEqual(
                    home / ".config" / "opencode" / "opencode.jsonc",
                    SETUP.get_opencode_config_path(home),
                )

    def test_create_dir_link_falls_back_to_symlink_when_junction_fails(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "link"
        target.mkdir()
        fake_winapi = types.SimpleNamespace(
            CreateJunction=mock.Mock(side_effect=OSError("network unsupported"))
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            stack.enter_context(mock.patch.dict(sys.modules, {"_winapi": fake_winapi}))
            symlink_mock = stack.enter_context(mock.patch.object(SETUP.os, "symlink"))
            SETUP.create_dir_link(target, link_path)
        fake_winapi.CreateJunction.assert_called_once_with(str(target), str(link_path))
        symlink_mock.assert_called_once_with(
            str(target), str(link_path), target_is_directory=True
        )

    def test_create_dir_link_preserves_symlink_cause_on_dual_failure(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "link"
        target.mkdir()
        sym_exc = OSError("symlink denied")
        fake_winapi = types.SimpleNamespace(
            CreateJunction=mock.Mock(side_effect=OSError("junction denied"))
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            stack.enter_context(mock.patch.dict(sys.modules, {"_winapi": fake_winapi}))
            stack.enter_context(
                mock.patch.object(SETUP.os, "symlink", side_effect=sym_exc)
            )
            with self.assertRaises(OSError) as caught:
                SETUP.create_dir_link(target, link_path)
        self.assertEqual("junction denied", str(caught.exception))
        self.assertIs(sym_exc, caught.exception.__cause__)

    def test_create_dir_link_cleans_orphan_dir_before_symlink_fallback(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "link"
        target.mkdir()

        def fake_junction(src, dst):
            Path(dst).mkdir()
            raise OSError("junction denied")

        seen = []

        def fake_symlink(src, dst, target_is_directory=False):
            seen.append((src, dst, target_is_directory, os.path.lexists(dst)))

        fake_winapi = types.SimpleNamespace(
            CreateJunction=mock.Mock(side_effect=fake_junction)
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            stack.enter_context(mock.patch.dict(sys.modules, {"_winapi": fake_winapi}))
            stack.enter_context(
                mock.patch.object(SETUP.os, "symlink", side_effect=fake_symlink)
            )
            SETUP.create_dir_link(target, link_path)
        self.assertEqual([(str(target), str(link_path), True, False)], seen)
        self.assertFalse(link_path.exists())

    def test_create_dir_link_orphan_cleanup_restores_backup_on_failure(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "linked-config"
        target.mkdir()
        link_path.mkdir()
        (link_path / "marker.txt").write_text("original\n", encoding="utf-8")

        def fake_junction(src, dst):
            Path(dst).mkdir()
            raise OSError("junction denied")

        fake_winapi = types.SimpleNamespace(
            CreateJunction=mock.Mock(side_effect=fake_junction)
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            stack.enter_context(mock.patch.dict(sys.modules, {"_winapi": fake_winapi}))
            stack.enter_context(
                mock.patch.object(
                    SETUP.os, "symlink", side_effect=OSError("symlink denied")
                )
            )
            row = SETUP.sync_link("Demo", link_path, target, False)
        self.assertEqual("[ERROR]", row[2])
        self.assertIn("original restored", row[3])
        self.assertEqual(
            "original\n", (link_path / "marker.txt").read_text(encoding="utf-8")
        )
        self.assertEqual([], list(root.glob("linked-config.bak.*")))

    def test_write_utf8_no_bom_preserves_symlink(self):
        root = self.make_temp_dir()
        target, link_path = root / "real.md", root / "link.md"
        target.write_text("old\n", encoding="utf-8")
        symlink_or_skip(self, target, link_path)
        SETUP.write_utf8_no_bom(link_path, "new\n")
        self.assertTrue(os.path.islink(link_path))
        self.assertEqual("new\n", target.read_text(encoding="utf-8"))

    def test_invalid_utf8_rules_fail_gracefully_without_traceback(self):
        root = self.make_temp_dir()
        dot_root = root / "dotagents"
        rules = dot_root / ".agents" / "rules"
        nested = rules / "project"
        rules.mkdir(parents=True)
        nested.mkdir()
        (rules / "bad.md").write_bytes(b"\x80\x81invalid")
        (nested / "ok.md").write_text(
            "---\ntrigger: always_on\n---\n\nbody\n", encoding="utf-8"
        )

        _rules, _skipped, err = SETUP.load_opencode_rule_paths(dot_root)
        self.assertIn("Cannot read", err)

        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_rules(
                dot_root, lambda cond, msg: failures.append(msg) if not cond else None
            )
        self.assertTrue(any("cannot read as UTF-8" in m for m in failures))

    def test_missing_rules_directory_is_reported(self):
        dot_root = self.make_temp_dir() / "dotagents"
        (dot_root / ".agents").mkdir(parents=True)
        _rules, _skipped, err = SETUP.load_opencode_rule_paths(dot_root)
        self.assertIn("Missing rule directory", err)

    def test_workspace_mixin_clears_ambient_xdg_env(self):
        ambient = self.make_temp_dir()
        config_home = str(ambient / "ambient-config")
        data_home = str(ambient / "ambient-data")
        with mock.patch.dict(
            os.environ,
            {"XDG_CONFIG_HOME": config_home, "XDG_DATA_HOME": data_home},
            clear=False,
        ):

            class _Probe(_TempWorkspaceMixin, unittest.TestCase):
                def test_cleared(self):
                    home = self.make_temp_dir()
                    self.assertEqual(home / ".config", SETUP.get_xdg_config_dir(home))
                    self.assertNotIn("XDG_CONFIG_HOME", os.environ)
                    self.assertNotIn("XDG_DATA_HOME", os.environ)

            result = unittest.TextTestRunner(stream=io.StringIO()).run(
                unittest.TestSuite([_Probe("test_cleared")])
            )
            self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
            self.assertEqual(config_home, os.environ["XDG_CONFIG_HOME"])
            self.assertEqual(data_home, os.environ["XDG_DATA_HOME"])


class SavedStateTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_backward_compatible_modules_only_state(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual(
                (True, ["nvim"], {"skip_claude": False, "skip_hook": False}),
                SETUP.read_saved_state(),
            )

    def test_legacy_string_modules_state_is_rejected(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": "nvim,dotagents"}), encoding="utf-8")
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual(
                (False, [], {"skip_claude": False, "skip_hook": False}),
                SETUP.read_saved_state(),
            )

    def test_missing_or_invalid_state_is_reported_as_not_found(self):
        sf = self.make_temp_dir() / "state.json"
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual(
                (False, [], {"skip_claude": False, "skip_hook": False}),
                SETUP.read_saved_state(),
            )
            sf.write_text("{not json", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    (False, [], {"skip_claude": False, "skip_hook": False}),
                    SETUP.read_saved_state(),
                )

    def test_non_bool_saved_skip_flags_warn_and_default_false(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(
            json.dumps(
                {
                    "modules": ["nvim"],
                    "skip_claude": "false",
                    "skip_hook": "true",
                }
            ),
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(
                    (True, ["nvim"], {"skip_claude": False, "skip_hook": False}),
                    SETUP.read_saved_state(),
                )
        self.assertIn("non-boolean saved option 'skip_claude'", stderr.getvalue())
        self.assertIn("non-boolean saved option 'skip_hook'", stderr.getvalue())

    def test_unknown_module_is_ignored_while_preserving_valid_modules_and_flags(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(
            json.dumps(
                {"modules": ["retired", "nvim"], "skip_claude": True, "skip_hook": True}
            ),
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            with contextlib.redirect_stderr(stderr):
                found, mods, opts = SETUP.read_saved_state()
        self.assertTrue(found)
        self.assertEqual(["nvim"], mods)
        self.assertEqual({"skip_claude": True, "skip_hook": True}, opts)
        self.assertIn("retired", stderr.getvalue())

    def test_sync_saved_returns_0_when_missing_and_1_when_corrupt(self):
        sf = self.make_temp_dir() / "state.json"
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual(0, SETUP.main(["--sync-saved"]))
            sf.write_text("{corrupt", encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(1, SETUP.main(["--sync-saved"]))
            self.assertIn("invalid", stderr.getvalue())
            stderr_chk = io.StringIO()
            with contextlib.redirect_stderr(stderr_chk):
                self.assertEqual(1, SETUP.main(["--check"]))
            self.assertIn("invalid", stderr_chk.getvalue())

    def test_skip_flags_persist_and_clear(self):
        sf = self.make_temp_dir() / "state.json"
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            SETUP.write_saved_state(["dotagents", "nvim"], True, True)
            raw = sf.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw)
            self.assertEqual(
                {
                    "modules": ["dotagents", "nvim"],
                    "skip_claude": True,
                    "skip_hook": True,
                },
                json.loads(raw.decode("utf-8")),
            )
            self.assertEqual(
                (True, ["dotagents", "nvim"], {"skip_claude": True, "skip_hook": True}),
                SETUP.read_saved_state(),
            )
            SETUP.write_saved_state(["nvim"], False, False)
            self.assertEqual(
                {"modules": ["nvim"]}, json.loads(sf.read_text(encoding="utf-8"))
            )

    def test_write_saved_state_preserves_unknown_keys_and_warns(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(
            json.dumps({"modules": ["nvim"], "custom": "keep", "skip_claude": True}),
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            with contextlib.redirect_stderr(stderr):
                SETUP.write_saved_state(["nvim"], False, True)
        self.assertEqual(
            {"modules": ["nvim"], "custom": "keep", "skip_hook": True},
            json.loads(sf.read_text(encoding="utf-8")),
        )
        self.assertEqual(1, stderr.getvalue().count("custom"))

    def _run_main(self, argv, initial_state, fail_mods=()):
        root = self.make_temp_dir()
        mods = [
            make_stub_module(name, status="[ERROR]" if name in fail_mods else "[OK]")
            for name in ("dotagents", "nvim")
        ]
        result = self.run_main(argv, root, mods, state=initial_state, which=None)
        return result.code, result.state

    def test_explicit_single_module_preserves_existing_selection(self):
        code, state = self._run_main(["dotagents"], {"modules": ["nvim"]})
        self.assertEqual(0, code)
        self.assertEqual(["dotagents", "nvim"], state["modules"])

    def test_all_saves_every_module(self):
        code, state = self._run_main(["--all"], {"modules": ["dotagents"]})
        self.assertEqual(0, code)
        self.assertEqual(["dotagents", "nvim"], state["modules"])

    def test_partial_failure_saves_succeeded_module(self):
        code, state = self._run_main(["--all"], None, fail_mods={"nvim"})
        self.assertEqual(1, code)
        self.assertEqual(["dotagents"], state["modules"])

    def test_update_reexecs_setup_py(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return _proc_result()

        result = self.run_main(
            ["--update"],
            self.make_temp_dir(),
            state={"modules": ["nvim"]},
            which="git",
            run_subprocess=fake_run,
        )
        self.assertEqual(0, result.code)
        self.assertEqual(2, len(calls))
        self.assertEqual(
            ["git", "-C", str(REPO_ROOT), "pull", "--ff-only"], calls[0][0]
        )
        self.assertEqual("1", calls[0][1]["env"]["DOTFILES_SKIP_HOOK"])
        self.assertEqual(
            [sys.executable, str(REPO_ROOT / "setup.py"), "--sync-saved"], calls[1][0]
        )

    def test_skip_hook_unsets_githooks_only(self):
        for current_hook, expect_unset in ((".githooks", True), (".husky", False)):
            with self.subTest(current_hook=current_hook):
                git_calls = []

                def fake_git(args, **kwargs):
                    git_calls.append(args)
                    if args[:3] == ["config", "--local", "--get"]:
                        return _proc_result(stdout=current_hook + "\n")
                    return _proc_result()

                result = self.run_main(
                    ["--sync-saved", "--skip-hook"],
                    self.make_temp_dir(),
                    [make_stub_module("nvim")],
                    state={"modules": ["nvim"]},
                    run_git=fake_git,
                )
                self.assertEqual(0, result.code)
                unset_called = [
                    "config",
                    "--local",
                    "--unset",
                    "core.hooksPath",
                ] in git_calls
                self.assertEqual(expect_unset, unset_called)


class SyncLinkRollbackTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_create_failure_restores_original_directory(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "linked-config"
        target.mkdir()
        link_path.mkdir()
        (link_path / "marker.txt").write_text("original\n", encoding="utf-8")
        with mock.patch.object(SETUP, "is_link_or_junction", return_value=False):
            with mock.patch.object(
                SETUP, "create_dir_link", side_effect=OSError("synthetic failure")
            ):
                row = SETUP.sync_link("Demo", link_path, target, False)
        self.assertEqual("[ERROR]", row[2])
        self.assertIn("original restored", row[3])
        self.assertEqual(
            "original\n", (link_path / "marker.txt").read_text(encoding="utf-8")
        )
        self.assertEqual([], list(root.glob("linked-config.bak.*")))

    def test_replace_link_failure_restores_original_link(self):
        root = self.make_temp_dir()
        old_target, new_target, link_path = (
            root / "old_t",
            root / "new_t",
            root / "link",
        )
        old_target.mkdir()
        new_target.mkdir()
        create_dir_link_or_skip(self, old_target, link_path)
        self.addCleanup(self._cleanup_link, link_path)

        real_create = SETUP.create_dir_link

        def flaky_create(target, lp):
            if SETUP.normalize_path(target) == SETUP.normalize_path(new_target):
                raise OSError("synthetic replace failure")
            return real_create(target, lp)

        with mock.patch.object(SETUP, "create_dir_link", side_effect=flaky_create):
            row = SETUP.sync_link("Demo", link_path, new_target, False)
        self.assertEqual("[ERROR]", row[2])
        self.assertIn("original link restored", row[3])
        self.assertTrue(SETUP.is_link_or_junction(link_path))
        self.assertEqual(
            SETUP.normalize_path(old_target),
            SETUP.get_link_target_normalized(link_path),
        )

    def _patch_relative_link_rollback(
        self, stack, link_path, old_raw, new_target, create_calls
    ):
        real_readlink, real_lexists = os.readlink, os.path.lexists
        lexists_seq = iter([True, False])

        def fake_create(target, lp):
            create_calls.append(target)
            if SETUP.normalize_path(target) == SETUP.normalize_path(new_target):
                raise OSError("synthetic replace failure")

        def fake_readlink(path, *args, **kwargs):
            if Path(path) == link_path:
                return old_raw
            return real_readlink(path, *args, **kwargs)

        def fake_lexists(path):
            if Path(path) == link_path:
                return next(lexists_seq)
            return real_lexists(path)

        stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
        stack.enter_context(
            mock.patch.object(SETUP, "is_link_or_junction", return_value=True)
        )
        stack.enter_context(
            mock.patch.object(
                SETUP, "get_link_target_normalized", return_value="elsewhere"
            )
        )
        stack.enter_context(
            mock.patch.object(SETUP.os, "readlink", side_effect=fake_readlink)
        )
        stack.enter_context(mock.patch.object(SETUP, "remove_link"))
        stack.enter_context(
            mock.patch.object(SETUP.os.path, "lexists", side_effect=fake_lexists)
        )
        stack.enter_context(
            mock.patch.object(SETUP, "create_dir_link", side_effect=fake_create)
        )

    def test_replace_relative_windows_link_rollback_resolves_relative_target(self):
        root = self.make_temp_dir()
        old_target, new_target = root / "old_t", root / "new_t"
        old_target.mkdir()
        new_target.mkdir()
        link_path = root / "sub" / "link"
        link_path.parent.mkdir()
        old_raw = os.path.relpath(old_target, link_path.parent)
        create_calls = []
        with contextlib.ExitStack() as stack:
            self._patch_relative_link_rollback(
                stack, link_path, old_raw, new_target, create_calls
            )
            row = SETUP.sync_link("Demo", link_path, new_target, False)
        self.assertEqual("[ERROR]", row[2])
        self.assertIn("original link restored", row[3])
        self.assertEqual(2, len(create_calls))
        self.assertEqual(
            (link_path.parent / old_raw).resolve(), create_calls[1].resolve()
        )


class LinkDetectionTests(unittest.TestCase):
    def _detect(self, tag, windows=True):
        fake_lstat = mock.Mock(return_value=types.SimpleNamespace(st_reparse_tag=tag))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", windows))
            stack.enter_context(
                mock.patch.object(SETUP.os.path, "islink", return_value=False)
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.os.path, "isjunction", return_value=False, create=True
                )
            )
            stack.enter_context(mock.patch.object(SETUP.os, "lstat", fake_lstat))
            return SETUP.is_link_or_junction(Path("synthetic-link")), fake_lstat

    def test_windows_unknown_reparse_tag_is_not_a_link(self):
        detected, fake_lstat = self._detect(0x9000001A)
        self.assertFalse(detected)
        fake_lstat.assert_called_once()

    def test_windows_mount_point_and_symlink_tags_are_links(self):
        for tag in (0xA0000003, 0xA000000C):
            with self.subTest(tag=hex(tag)):
                self.assertTrue(self._detect(tag)[0])

    def test_non_windows_regular_path_is_not_a_link(self):
        detected, fake_lstat = self._detect(0x9000001A, windows=False)
        self.assertFalse(detected)
        fake_lstat.assert_not_called()


class CliValidationTests(_TempWorkspaceMixin, unittest.TestCase):
    def _assert_rejected(self, argv, expected_msg):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()):
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(1, SETUP.main(argv))
        self.assertIn(expected_msg, stderr.getvalue())

    def test_update_and_check_cannot_be_combined(self):
        self._assert_rejected(
            ["--update", "--check"], "Cannot combine --update and --check"
        )

    def test_skip_claude_flags_cannot_be_combined(self):
        self._assert_rejected(
            ["--skip-claude", "--no-skip-claude"],
            "Cannot combine --skip-claude and --no-skip-claude",
        )

    def test_skip_hook_flags_cannot_be_combined(self):
        self._assert_rejected(
            ["--skip-hook", "--no-skip-hook"],
            "Cannot combine --skip-hook and --no-skip-hook",
        )

    def test_validate_rejects_skip_flags(self):
        for flag in (
            "--skip-claude",
            "--no-skip-claude",
            "--skip-hook",
            "--no-skip-hook",
        ):
            with self.subTest(flag=flag):
                self._assert_rejected(["--validate", flag], "Cannot combine --validate")

    def test_check_returns_1_when_pending(self):
        root = self.make_temp_dir()
        result = self.run_main(
            ["--check"],
            root,
            [make_stub_module("nvim", status="[PENDING]", detail="missing")],
            state={"modules": ["nvim"]},
        )
        self.assertEqual(1, result.code)


class BackupRotationTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_sync_text_file_without_backup_preserves_existing_backups(self):
        root = self.make_temp_dir()
        target = root / "config.txt"
        target.write_text("old\n", encoding="utf-8")
        stale = target.with_name(target.name + ".bak.20200101-000000")
        stale.write_text("stale\n", encoding="utf-8")
        row = SETUP.sync_text_file("Demo", target, "new\n", False, backup=False)
        self.assertEqual("[UPDATED]", row[2])
        self.assertEqual("new\n", target.read_text(encoding="utf-8"))
        self.assertEqual([stale], list(root.glob("config.txt.bak.*")))

        row = SETUP.sync_text_file("Demo", target, "new\n", False, backup=False)
        self.assertEqual("[OK]", row[2])
        self.assertEqual([stale], list(root.glob("config.txt.bak.*")))

    def test_prune_old_backups_keeps_newest_five(self):
        root = self.make_temp_dir()
        target = root / "config.txt"
        target.write_text("current\n", encoding="utf-8")
        for idx in range(7):
            bak = target.with_name(f"{target.name}.bak.{idx:02d}")
            bak.write_text(f"v{idx}\n", encoding="utf-8")
            os.utime(bak, (1000 + idx, 1000 + idx))
        SETUP._prune_old_backups(target, SETUP.MAX_FILE_BACKUPS)
        remaining = sorted(p.name for p in root.glob("config.txt.bak.*"))
        self.assertEqual(
            [f"config.txt.bak.{idx:02d}" for idx in range(2, 7)], remaining
        )

    def test_sync_text_file_backup_rotates_to_max(self):
        root = self.make_temp_dir()
        target = root / "config.txt"
        target.write_text("start\n", encoding="utf-8")
        for idx in range(7):
            SETUP.sync_text_file("Demo", target, f"v{idx}\n", False)
        backups = list(root.glob("config.txt.bak.*"))
        self.assertEqual(SETUP.MAX_FILE_BACKUPS, len(backups))

    def test_backup_sort_key_tolerates_stat_oserror(self):
        good = types.SimpleNamespace(
            name="good.bak", stat=lambda: types.SimpleNamespace(st_mtime=5.0)
        )
        missing = types.SimpleNamespace(
            name="gone.bak", stat=mock.Mock(side_effect=OSError("missing"))
        )
        self.assertEqual((5.0, 0, "good.bak"), SETUP._backup_sort_key(good))
        self.assertEqual((0.0, 0, "gone.bak"), SETUP._backup_sort_key(missing))

    def test_backup_sort_key_orders_numeric_suffixes(self):
        def key_for(name):
            path = types.SimpleNamespace(
                name=name, stat=lambda: types.SimpleNamespace(st_mtime=5.0)
            )
            return SETUP._backup_sort_key(path)

        self.assertGreater(
            key_for("x.bak.20200101-000000-10"), key_for("x.bak.20200101-000000-2")
        )
        self.assertGreater(
            key_for("x.bak.20200101-000000-1"), key_for("x.bak.20200101-000000")
        )


class BackupAndWorktreeTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_consecutive_backups_do_not_overwrite(self):
        root = self.make_temp_dir()
        target = root / "config.txt"
        target.write_text("one\n", encoding="utf-8")
        bak1 = SETUP.backup_file_copy(target)
        bak2 = SETUP.backup_file_copy(target)
        self.assertNotEqual(bak1, bak2)
        self.assertTrue(bak1.is_file())
        self.assertTrue(bak2.is_file())
        self.assertEqual("one\n", bak1.read_text(encoding="utf-8"))
        self.assertEqual("one\n", bak2.read_text(encoding="utf-8"))

    def test_opencode_permissions_preserved_on_posix(self):
        if SETUP.IS_WINDOWS:
            self.skipTest("POSIX permission semantics are not available")
        root = self.make_temp_dir()
        oc_path = root / "opencode.jsonc"
        oc_path.write_text("{}\n", encoding="utf-8")
        os.chmod(oc_path, 0o644)
        bak = SETUP.backup_file_copy(oc_path)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(bak).st_mode))
        SETUP.write_utf8_no_bom(oc_path, '{"x": 1}\n')
        self.assertEqual(0o600, stat.S_IMODE(os.stat(oc_path).st_mode))

    def _worktree_root(self):
        root = self.make_temp_dir()
        (root / "dotagents").mkdir()
        (root / ".git").write_text(
            "gitdir: /synthetic/.git/worktrees/wt1\n", encoding="utf-8"
        )
        (root / "setup.py").write_text("", encoding="utf-8")
        return root

    def test_submodule_git_file_is_not_treated_as_linked_worktree(self):
        root = self.make_temp_dir()
        dot_git = root / ".git"
        for content in (
            "gitdir: /synthetic/.git/modules/sub\n",
            "gitdir: /synthetic/separate-git-dir\n",
        ):
            with self.subTest(content=content.strip()):
                dot_git.write_text(content, encoding="utf-8")
                self.assertFalse(SETUP.is_linked_git_worktree(root))
        dot_git.write_text(
            "gitdir: C:\\repo\\.git\\worktrees\\feat-1\n", encoding="utf-8"
        )
        self.assertTrue(SETUP.is_linked_git_worktree(root))

    def _run_main(self, argv, root):
        result = self.run_main(
            argv,
            root,
            [make_stub_module("dotagents")],
            home=root / "home",
            which=None,
            run_git=_proc_result(),
            patch_root=True,
        )
        return result.code, result.stderr

    def test_apply_from_linked_worktree_is_refused(self):
        root = self._worktree_root()
        code, stderr = self._run_main(["--all"], root)
        self.assertEqual(1, code)
        self.assertIn("Refusing to apply global links/configs", stderr)
        self.assertFalse((root / ".dotfiles-state.json").exists())

    def test_allow_worktree_permits_apply(self):
        root = self._worktree_root()
        code, stderr = self._run_main(["--all", "--allow-worktree"], root)
        self.assertEqual(0, code)
        self.assertIn("[WARN] Running setup from a linked git worktree", stderr)

    def test_check_is_allowed_from_linked_worktree(self):
        root = self._worktree_root()
        code, stderr = self._run_main(["--check"], root)
        self.assertEqual(0, code)
        self.assertNotIn("linked git worktree", stderr)

    def test_update_forwards_allow_worktree(self):
        root = self._worktree_root()
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _proc_result()

        result = self.run_main(
            ["--update", "--allow-worktree", "--all"],
            root,
            patch_root=True,
            run_git=_proc_result(),
            run_subprocess=fake_run,
        )
        self.assertEqual(0, result.code)
        self.assertTrue(calls)
        self.assertIn("--allow-worktree", calls[-1])

    def test_validate_rejects_allow_worktree(self):
        root = self._worktree_root()
        code, stderr = self._run_main(["--validate", "--allow-worktree"], root)
        self.assertEqual(1, code)
        self.assertIn("Cannot combine --validate", stderr)

    def test_update_from_linked_worktree_is_refused_before_pull(self):
        root = self._worktree_root()
        git_calls = []

        def fake_git(*args, **kwargs):
            git_calls.append(args)
            return _proc_result()

        result = self.run_main(["--update"], root, patch_root=True, run_git=fake_git)
        self.assertEqual(1, result.code)
        self.assertIn("Refusing to apply global links/configs", result.stderr)
        self.assertEqual([], git_calls)


class GitHooksScriptTests(_TempWorkspaceMixin, _ToolchainMixin, unittest.TestCase):
    def test_skip_hook_env_exits_cleanly(self):
        sh_exe = self.require_sh()
        env = os.environ.copy()
        env["DOTFILES_SKIP_HOOK"] = "1"
        for name, extra in (("post-merge", []), ("post-rewrite", ["rebase"])):
            with self.subTest(hook=name):
                result = subprocess.run(
                    [sh_exe, str(REPO_ROOT / ".githooks" / name), *extra],
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, result.returncode, msg=result.stderr)

    def test_post_rewrite_ignores_non_rebase_argument(self):
        sh_exe = self.require_sh()
        result = subprocess.run(
            [sh_exe, str(REPO_ROOT / ".githooks" / "post-rewrite"), "commit"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)

    def test_pre_commit_and_pre_push_skip_env_exits_cleanly(self):
        sh_exe = self.require_sh()
        env = os.environ.copy()
        env["DOTFILES_SKIP_HOOK"] = "1"
        for name in ("pre-commit", "pre-push"):
            with self.subTest(hook=name):
                result = subprocess.run(
                    [sh_exe, str(REPO_ROOT / ".githooks" / name)],
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, result.returncode, msg=result.stderr)

    def test_post_merge_hook_skips_linked_worktree(self):
        sh_exe = self.require_sh()
        root = self.make_temp_dir()
        hooks_dir = root / ".githooks"
        hooks_dir.mkdir()
        hook = hooks_dir / "post-merge"
        shutil.copyfile(REPO_ROOT / ".githooks" / "post-merge", hook)
        (root / ".git").write_text(
            "gitdir: /synthetic/.git/worktrees/wt1\n", encoding="utf-8"
        )
        (root / ".dotfiles-state.json").write_text("{}\n", encoding="utf-8")
        env = os.environ.copy()
        env.pop("DOTFILES_SKIP_HOOK", None)
        result = subprocess.run(
            [sh_exe, str(hook)],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)
        self.assertIn("Skipping auto-sync in linked git worktree", result.stderr)


class CliTestFlagTests(unittest.TestCase):
    def test_test_flag_rejects_combined_check(self):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()):
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(1, SETUP.main(["--test", "--check"]))
        self.assertIn("Cannot combine --test", stderr.getvalue())

    def test_test_flag_runs_unittest_discovery(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _proc_result()

        with mock.patch.object(SETUP.subprocess, "run", side_effect=fake_run):
            code = SETUP.main(["--test"])
        self.assertEqual(0, code)
        self.assertEqual(
            [
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    str(REPO_ROOT / "tests"),
                ]
            ],
            calls,
        )


class GitExecModeAndCliParseTests(unittest.TestCase):
    def test_shell_files_selects_launchers_hooks_and_sh(self):
        files = [
            REPO_ROOT / "setup",
            REPO_ROOT / "scripts" / "tool.sh",
            REPO_ROOT / ".githooks" / "pre-commit",
            REPO_ROOT / "README.md",
            REPO_ROOT / "setup.py",
        ]
        selected = [p.name for p in SETUP._shell_files(files)]
        self.assertEqual(["setup", "tool.sh", "pre-commit"], selected)

    def test_validate_git_exec_modes_checks_tracked_and_skips_untracked(self):
        repo_files = [
            REPO_ROOT / "setup",
            REPO_ROOT / "scripts" / "untracked.sh",
            REPO_ROOT / "scripts" / "bad.sh",
        ]
        ls_out = (
            "100755 deadbeef 0\tsetup\n"
            "100755 deadbeef 0\tsetup.py\n"
            "100644 deadbeef 0\tscripts/bad.sh\n"
            "malformed line without tab\n"
        )
        results = []
        stdout = io.StringIO()
        with mock.patch.object(
            SETUP, "_run_git", return_value=_proc_result(returncode=0, stdout=ls_out)
        ):
            with contextlib.redirect_stdout(stdout):
                SETUP._validate_git_exec_modes(
                    repo_files,
                    REPO_ROOT / "setup.py",
                    lambda cond, msg: results.append((cond, msg)),
                )
        self.assertIn((True, "setup: git mode is 100755"), results)
        self.assertIn((True, "setup.py: git mode is 100755"), results)
        self.assertIn((False, "scripts/bad.sh: git mode is 100755"), results)
        self.assertFalse(any("untracked.sh" in msg for _, msg in results))
        self.assertIn("scripts/untracked.sh: not tracked by git", stdout.getvalue())

    def test_validate_git_exec_modes_reports_git_error(self):
        results = []
        with mock.patch.object(
            SETUP,
            "_run_git",
            return_value=_proc_result(returncode=128, stderr="fatal: bad index"),
        ):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP._validate_git_exec_modes(
                    [REPO_ROOT / "setup"],
                    REPO_ROOT / "setup.py",
                    lambda cond, msg: results.append((cond, msg)),
                )
        self.assertEqual(1, len(results))
        self.assertFalse(results[0][0])
        self.assertIn("fatal: bad index", results[0][1])

    def test_parse_cli_args_handles_modules_equals_missing_and_unknown(self):
        opts, raw, err = SETUP._parse_cli_args(["--modules=dotagents,nvim", "--check"])
        self.assertIsNone(err)
        self.assertEqual(["dotagents,nvim"], raw)
        self.assertTrue(opts["check"])

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            opts, raw, err = SETUP._parse_cli_args(["--modules"])
        self.assertEqual(1, err)
        self.assertIsNone(opts)
        self.assertIn("Missing value for --modules", stderr.getvalue())

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            opts, raw, err = SETUP._parse_cli_args(["--bogus-flag"])
        self.assertEqual(1, err)
        self.assertIsNone(opts)
        self.assertIn("Unknown option: --bogus-flag", stderr.getvalue())

    def test_target_file_mode_guards_zero_mode_for_opencode(self):
        umask = os.umask(0)
        os.umask(umask)
        expected_new = 0o666 & ~umask
        self.assertEqual(0o600, SETUP._target_file_mode(Path("opencode.jsonc"), 0))
        self.assertEqual(0o600, SETUP._target_file_mode(Path("opencode.jsonc"), 0o644))
        self.assertEqual(0o644, SETUP._target_file_mode(Path("other.json"), 0o644))
        self.assertEqual(
            expected_new, SETUP._target_file_mode(Path("other.json"), None)
        )
        self.assertEqual(
            0o600,
            SETUP._target_file_mode(
                Path("real_target.json"), 0o644, orig_path=Path("settings.json")
            ),
        )
        self.assertEqual(0o600, SETUP._target_file_mode(Path("settings.json"), 0o644))
        self.assertEqual(0o600, SETUP._target_file_mode(Path("mcp_config.json"), 0))
        self.assertEqual(0o600, SETUP._target_file_mode(Path("mcp_config.json"), 0o640))

    def test_resolve_stdio_command_wraps_npx_only_on_windows(self):
        with mock.patch.object(SETUP, "IS_WINDOWS", True):
            self.assertEqual(
                ("cmd.exe", ["/d", "/c", "npx", "-y", "pkg"]),
                SETUP._resolve_stdio_command("npx", ["-y", "pkg"]),
            )
            self.assertEqual(
                ("python", ["-m", "srv"]),
                SETUP._resolve_stdio_command("python", ["-m", "srv"]),
            )
        with mock.patch.object(SETUP, "IS_WINDOWS", False):
            self.assertEqual(
                ("npx", ["-y", "pkg"]),
                SETUP._resolve_stdio_command("npx", ["-y", "pkg"]),
            )

    def test_ast_hygiene_flags_self_recursive_unused_function(self):
        src = "def _lonely(n):\n    return _lonely(n - 1) if n else 0\n"
        tree = SETUP.ast.parse(src, filename="sample.py")
        results = []
        SETUP._check_python_ast_hygiene(
            SETUP.REPO_ROOT / "sample.py",
            tree,
            lambda ok, msg: results.append((ok, msg)),
            src,
        )
        self.assertTrue(
            any(not ok and "_lonely" in msg for ok, msg in results), results
        )


class SensitiveJsonModeTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_sync_tightens_existing_sensitive_json_mode_when_content_matches(self):
        root = self.make_temp_dir()
        target = root / "opencode.jsonc"
        desired = {"a": 1}
        target.write_text(json.dumps(desired, indent=2) + "\n", encoding="utf-8")
        if SETUP.IS_WINDOWS:
            fake_stat = types.SimpleNamespace(st_mode=stat.S_IFREG | 0o644)
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", False))
                stack.enter_context(
                    mock.patch.object(SETUP.os, "stat", return_value=fake_stat)
                )
                mock_chmod = stack.enter_context(mock.patch.object(SETUP.os, "chmod"))
                row = SETUP.sync_json_object(
                    "OpenCode instructions",
                    target,
                    desired,
                    SETUP.get_json_state(target),
                    False,
                )
            mock_chmod.assert_called_once_with(target, 0o600)
        else:
            os.chmod(target, 0o644)
            with mock.patch.object(SETUP, "IS_WINDOWS", False):
                row = SETUP.sync_json_object(
                    "OpenCode instructions",
                    target,
                    desired,
                    SETUP.get_json_state(target),
                    False,
                )
            self.assertEqual(0o600, stat.S_IMODE(os.stat(target).st_mode))
        self.assertEqual("[UPDATED]", row[2])
        self.assertIn("600", row[3])

    def test_validate_global_json_file_rejects_group_readable_sensitive_file(self):
        if SETUP.IS_WINDOWS:
            self.skipTest("POSIX mode bits")
        root = self.make_temp_dir()
        path = root / "opencode.jsonc"
        path.write_text("{}\n", encoding="utf-8")
        os.chmod(path, 0o644)
        results = []
        with mock.patch.object(SETUP, "IS_WINDOWS", False):
            SETUP._validate_global_json_file(
                lambda ok, msg: results.append((ok, msg)),
                "Global opencode.jsonc",
                path,
            )
        self.assertIn(
            (False, "Global opencode.jsonc has restrictive permissions (0644)"),
            results,
        )


class Wave3RegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_opencode_preparation_errors_leave_generated_mode_untouched(self):
        for case in ("corrupt_json", "invalid_defaults"):
            with self.subTest(case=case):
                root, home = self.make_dotagents_workspace()
                mode_path = home / ".config" / SETUP.GENERATED_MODE_REL
                mode_path.parent.mkdir(parents=True)
                mode_path.write_text("stale\n", encoding="utf-8")
                oc_path = home / ".config" / "opencode" / "opencode.jsonc"
                oc_path.parent.mkdir(parents=True, exist_ok=True)
                if case == "corrupt_json":
                    oc_path.write_text("{bad json\n", encoding="utf-8")
                else:
                    defaults_path = (
                        root / "dotagents" / ".agents" / "opencode.defaults.json"
                    )
                    defaults_path.write_text("[]\n", encoding="utf-8")
                with self.dotagents_env(root, home):
                    with self.captured_stdio():
                        ok, rows = SETUP.sync_dotagents(
                            home, check_only=False, skip_claude=True
                        )
                self.assertFalse(ok)
                self.assertEqual("stale\n", mode_path.read_text(encoding="utf-8"))
                if case == "corrupt_json":
                    self.assertEqual("{bad json\n", oc_path.read_text(encoding="utf-8"))
                    expected_components = {"OpenCode instructions"}
                else:
                    self.assertFalse(oc_path.exists())
                    expected_components = {"OpenCode defaults"}
                self.assertTrue(
                    any(
                        r[0] in expected_components and r[2] == "[ERROR]" for r in rows
                    ),
                    rows,
                )

    def test_windows_registry_env_resolves_mcp_requirements(self):
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    SETUP,
                    "_read_windows_user_env",
                    return_value={"TEST_DEMO_MCP_TOKEN": "token"},
                )
            )
            stack.enter_context(mock.patch.dict(os.environ, {}, clear=True))
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            active, managed = SETUP._resolve_active_mcp_servers(make_mcp())
        self.assertEqual(["demo-local"], list(active))
        self.assertEqual(["demo-local", "demo-remote"], managed)


if __name__ == "__main__":
    unittest.main()
