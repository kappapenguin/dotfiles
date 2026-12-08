"""Unit tests for the single-file setup.py CLI (Python 3.8+, stdlib only)."""

import ast
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_PATH = REPO_ROOT / "setup.py"
HOOK_PATH = REPO_ROOT / "dotagents" / ".agents" / "hooks" / "session-start.mjs"


def load_setup_module():
    spec = importlib.util.spec_from_file_location("setup_under_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SETUP = load_setup_module()


class _TempWorkspaceMixin:
    def make_temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class RemoveJsoncExtrasTests(unittest.TestCase):
    def test_line_and_block_comments_are_removed(self):
        cleaned = SETUP.remove_jsonc_extras(
            '{\n  // line comment\n  "a": 1, /* block */\n  "b": 2\n}'
        )
        self.assertEqual({"a": 1, "b": 2}, json.loads(cleaned))
        self.assertNotIn("line comment", cleaned)
        self.assertNotIn("block", cleaned)

    def test_comment_like_text_inside_strings_is_preserved(self):
        text = '{\n  "url": "https://example.com/a//b",\n  "note": "/* keep */",\n  "k": "a,b]"\n}'
        cleaned = SETUP.remove_jsonc_extras(text)
        parsed = json.loads(cleaned)
        self.assertEqual("https://example.com/a//b", parsed["url"])
        self.assertEqual("/* keep */", parsed["note"])
        self.assertIn("//b", cleaned)
        self.assertIn("/* keep */", cleaned)

    def test_trailing_commas_are_removed(self):
        cleaned = SETUP.remove_jsonc_extras('{\n  "a": [1, 2,],\n  "b": {"c": 3,},\n}')
        self.assertEqual({"a": [1, 2], "b": {"c": 3}}, json.loads(cleaned))

    def test_bom_is_stripped_and_blank_input_becomes_empty(self):
        self.assertEqual("{}", SETUP.remove_jsonc_extras("\ufeff{}"))
        self.assertEqual("", SETUP.remove_jsonc_extras(" \n\t "))


class JsonEqualTests(unittest.TestCase):
    def test_bools_are_not_interchangeable_with_numbers(self):
        self.assertFalse(SETUP._json_equal(True, 1))
        self.assertFalse(SETUP._json_equal(False, 0))
        self.assertTrue(SETUP._json_equal(True, True))
        self.assertTrue(SETUP._json_equal(0, 0))

    def test_nested_dicts_and_lists(self):
        left = {"a": [1, {"b": [True, None, "x"]}], "c": {"d": 4}}
        self.assertTrue(
            SETUP._json_equal(left, {"a": [1, {"b": [True, None, "x"]}], "c": {"d": 4}})
        )
        self.assertFalse(
            SETUP._json_equal(
                left, {"a": [1, {"b": [False, None, "x"]}], "c": {"d": 4}}
            )
        )
        self.assertFalse(SETUP._json_equal({"a": [1, 2]}, {"a": [2, 1]}))

    def test_formatter_dict_is_not_equal_to_bool(self):
        self.assertFalse(
            SETUP._json_equal({"formatter": True}, {"formatter": {"enabled": True}})
        )
        self.assertFalse(SETUP._json_equal({"formatter": False}, {"formatter": 0}))


class MergeGeminiEntriesTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self):
        root = self.make_temp_dir()
        home = root / "home"
        home.mkdir()
        return home, SETUP.to_slash(root / "dotagents")

    def test_preserves_user_entries_and_top_level_keys(self):
        home, dot_slash = self._workspace()
        (home / "foo" / ".agents" / "skills").mkdir(parents=True)
        existing = {
            "version": 7,
            "entries": [
                {"path": "vendor/shared/skills"},
                {"path": dot_slash + "/.agents/skills"},
                {"path": dot_slash + "/.agents/rules/common"},
                {"path": "~/foo/.agents/skills"},
                {"path": "~/missing/.agents/skills"},
            ],
        }
        desired = [dot_slash + "/.agents/skills"]
        merged = SETUP._merge_gemini_entries(existing, desired, dot_slash, home)
        paths = [e.get("path") for e in merged["entries"]]
        self.assertEqual(7, merged["version"])
        self.assertIn("vendor/shared/skills", paths)
        self.assertIn("~/foo/.agents/skills", paths)
        self.assertNotIn(dot_slash + "/.agents/rules/common", paths)
        self.assertNotIn("~/missing/.agents/skills", paths)
        self.assertEqual(1, paths.count(dot_slash + "/.agents/skills"))

    def test_managed_entries_are_canonicalized_and_keep_extra_fields(self):
        home, dot_slash = self._workspace()
        alt = dot_slash.replace("/", "\\") + "\\.agents\\skills"
        merged = SETUP._merge_gemini_entries(
            {"entries": [{"path": alt, "label": "keep-me"}]},
            [dot_slash + "/.agents/skills"],
            dot_slash,
            home,
        )
        self.assertEqual(
            [{"path": dot_slash + "/.agents/skills", "label": "keep-me"}],
            merged["entries"],
        )

    def test_stale_managed_rules_are_dropped(self):
        home, dot_slash = self._workspace()
        existing = {
            "entries": [
                {"path": dot_slash + "/.agents/rules/common/old.md"},
                {"path": dot_slash + "/.agents/skills/old"},
            ]
        }
        self.assertEqual(
            [], SETUP._merge_gemini_entries(existing, [], dot_slash, home)["entries"]
        )

    def test_dict_entries_with_include_only_and_stale_pruning(self):
        home, dot_slash = self._workspace()
        existing = {
            "entries": [
                {"path": "vendor/shared/rules"},
                {"path": dot_slash + "/.agents/rules/common"},
                {"path": dot_slash + "/.agents/rules/commander", "note": "keep"},
            ]
        }
        desired = [
            {
                "path": dot_slash + "/.agents/rules/commander",
                "include_only": ["extra.md"],
            }
        ]
        merged = SETUP._merge_gemini_entries(existing, desired, dot_slash, home)
        self.assertEqual(
            [
                {"path": "vendor/shared/rules"},
                {
                    "path": dot_slash + "/.agents/rules/commander",
                    "note": "keep",
                    "include_only": ["extra.md"],
                },
            ],
            merged["entries"],
        )

    def test_relative_rule_or_skill_paths_are_preserved(self):
        home, dot_slash = self._workspace()
        existing = {"entries": [{"path": "subproj/.agents/skills"}]}
        merged = SETUP._merge_gemini_entries(
            existing, [dot_slash + "/.agents/skills"], dot_slash, home
        )
        paths = [e.get("path") for e in merged["entries"]]
        self.assertIn("subproj/.agents/skills", paths)


class GeminiMdMergeTests(unittest.TestCase):
    def test_render_and_merge_new_file(self):
        block = SETUP._render_gemini_md_block(
            [("rules/common/env-and-safety.md", "- Reply in Japanese.")]
        )
        self.assertIn(SETUP.GEMINI_MD_START, block)
        self.assertIn("<!-- source: rules/common/env-and-safety.md -->", block)
        self.assertIn(SETUP.GEMINI_MD_END, block)
        merged, err = SETUP._merge_gemini_md(None, block)
        self.assertEqual("", err)
        self.assertEqual(block + "\n", merged)

    def test_preserves_user_text_before_and_after_and_is_idempotent(self):
        block1 = SETUP._render_gemini_md_block([("rules/common/a.md", "First")])
        initial = "# User Header\n\n" + block1 + "\n\n## User Footer\n"
        block2 = SETUP._render_gemini_md_block([("rules/common/a.md", "Second")])
        merged, err = SETUP._merge_gemini_md(initial, block2)
        self.assertEqual("", err)
        self.assertTrue(merged.startswith("# User Header\n\n"))
        self.assertIn("Second", merged)
        self.assertNotIn("First", merged)
        self.assertTrue(merged.endswith("\n\n## User Footer\n"))
        merged_again, err2 = SETUP._merge_gemini_md(merged, block2)
        self.assertEqual("", err2)
        self.assertEqual(merged, merged_again)

    def test_appends_when_user_file_has_no_markers(self):
        block = SETUP._render_gemini_md_block([("rules/common/a.md", "Body")])
        merged, err = SETUP._merge_gemini_md(
            "# Personal Notes\r\nKeep this.\r\n", block
        )
        self.assertEqual("", err)
        self.assertNotIn("\r", merged)
        self.assertEqual("# Personal Notes\nKeep this.\n\n" + block + "\n", merged)

    def test_malformed_markers_return_error(self):
        block = SETUP._render_gemini_md_block([])
        for bad in (
            SETUP.GEMINI_MD_START + "\nmissing end\n",
            SETUP.GEMINI_MD_END + "\n" + SETUP.GEMINI_MD_START + "\n",
            SETUP.GEMINI_MD_START
            + "\n"
            + SETUP.GEMINI_MD_START
            + "\n"
            + SETUP.GEMINI_MD_END,
        ):
            with self.subTest(bad=bad[:24]):
                merged, err = SETUP._merge_gemini_md(bad, block)
                self.assertEqual("", merged)
                self.assertIn("Malformed", err)


class MergeOpencodeConfigTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self):
        root = self.make_temp_dir()
        home = root / "home"
        home.mkdir()
        return root, home, SETUP.to_slash(REPO_ROOT / "dotagents")

    def test_preserves_provider_and_user_keys_while_applying_defaults(self):
        _root, home, dot_slash = self._workspace()
        provider = {"custom": {"apiKey": "placeholder"}}
        base = {
            "provider": provider,
            "model": "old/model",
            "unknown_key": {"keep": True},
            "instructions": ["https://example.com/extra.md"],
        }
        defaults = {
            "model": "new/model",
            "formatter": True,
            "tool_output": {"max_lines": 10},
            "agents": {"title": {"model": "title/model"}},
            "policies": [
                {
                    "action": "skill.use",
                    "resource": "delegate-opencode",
                    "effect": "deny",
                }
            ],
        }
        rule = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config(base, defaults, dot_slash, [rule], home)
        self.assertEqual(provider, merged["provider"])
        self.assertEqual({"keep": True}, merged["unknown_key"])
        self.assertEqual("new/model", merged["model"])
        self.assertIs(True, merged["formatter"])
        self.assertEqual({"max_lines": 10}, merged["tool_output"])
        self.assertEqual({"title": {"model": "title/model"}}, merged["agents"])
        self.assertEqual(["https://example.com/extra.md", rule], merged["instructions"])

    def test_commander_rules_are_dropped_even_when_file_exists(self):
        root, home, dot_slash = self._workspace()
        cmd_rule = (
            root / "third-party" / ".agents" / "rules" / "commander" / "delegation.md"
        )
        cmd_rule.parent.mkdir(parents=True)
        cmd_rule.write_text("# delegation\n", encoding="utf-8")
        canonical = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config(
            {"instructions": [str(cmd_rule)]}, {}, dot_slash, [canonical], home
        )
        self.assertEqual([canonical], merged["instructions"])

    def test_old_clone_common_rules_are_deduplicated(self):
        root, home, dot_slash = self._workspace()
        old = root / "old-clone" / ".agents" / "rules" / "common" / "env-and-safety.md"
        old.parent.mkdir(parents=True)
        old.write_text("# old\n", encoding="utf-8")
        canonical = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config(
            {"instructions": [str(old), canonical]}, {}, dot_slash, [canonical], home
        )
        self.assertEqual([canonical], merged["instructions"])

    def test_policies_are_replaced_by_action_and_resource_on_effect_change(self):
        _root, home, dot_slash = self._workspace()
        base = {
            "policies": [
                {
                    "action": "skill.use",
                    "resource": "delegate-opencode",
                    "effect": "allow",
                },
                {"action": "other.action", "resource": "other", "effect": "allow"},
            ]
        }
        defaults = {
            "policies": [
                {
                    "action": "skill.use",
                    "resource": "delegate-opencode",
                    "effect": "deny",
                }
            ]
        }
        policies = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)[
            "policies"
        ]
        sigs = {(p["action"], p["resource"], p["effect"]) for p in policies}
        self.assertEqual(
            {
                ("skill.use", "delegate-opencode", "deny"),
                ("other.action", "other", "allow"),
            },
            sigs,
        )

    def test_instructions_are_deduplicated_case_insensitively_on_windows(self):
        _root, home, dot_slash = self._workspace()
        base = {
            "instructions": [
                "https://Example.com/Guide.md",
                "https://example.com/guide.md",
            ]
        }
        with mock.patch.object(SETUP, "IS_WINDOWS", True):
            merged = SETUP._merge_opencode_config(base, {}, dot_slash, [], home)
        self.assertEqual(["https://Example.com/Guide.md"], merged["instructions"])

    def test_managed_deny_policies_follow_user_wildcard_allow(self):
        _root, home, dot_slash = self._workspace()
        base = {
            "policies": [
                {"action": "skill.use", "resource": "*", "effect": "allow"},
                {"action": "custom.act", "resource": "r", "effect": "allow"},
            ]
        }
        defaults = {
            "policies": [
                {
                    "action": "skill.use",
                    "resource": "delegate-opencode",
                    "effect": "deny",
                }
            ]
        }
        policies = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)[
            "policies"
        ]
        self.assertEqual(
            [
                {"action": "skill.use", "resource": "*", "effect": "allow"},
                {"action": "custom.act", "resource": "r", "effect": "allow"},
                {
                    "action": "skill.use",
                    "resource": "delegate-opencode",
                    "effect": "deny",
                },
            ],
            policies,
        )

    def test_relative_rule_instructions_are_preserved(self):
        _root, home, dot_slash = self._workspace()
        base = {"instructions": [".agents/rules/common/custom.md"]}
        merged = SETUP._merge_opencode_config(base, {}, dot_slash, [], home)
        self.assertEqual([".agents/rules/common/custom.md"], merged["instructions"])

    def test_relative_rule_with_managed_basename_is_preserved(self):
        _root, home, dot_slash = self._workspace()
        canonical = dot_slash + "/.agents/rules/common/env-and-safety.md"
        user_rel = "myproj/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config(
            {"instructions": [user_rel]}, {}, dot_slash, [canonical], home
        )
        self.assertEqual([user_rel, canonical], merged["instructions"])

    def test_extra_managed_rule_dirs_are_pruned(self):
        root, home, dot_slash = self._workspace()
        extra = root / "shared-rules"
        extra.mkdir()
        extra_slash = SETUP.to_slash(extra)
        merged = SETUP._merge_opencode_config(
            {"instructions": [extra_slash + "/old.md", "vendor/notes.md"]},
            {},
            dot_slash,
            [],
            home,
            managed_rule_dirs=[extra_slash],
        )
        self.assertEqual(["vendor/notes.md"], merged["instructions"])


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

    def test_write_utf8_no_bom_preserves_symlink(self):
        root = self.make_temp_dir()
        target, link_path = root / "real.md", root / "link.md"
        target.write_text("old\n", encoding="utf-8")
        try:
            os.symlink(target, link_path)
        except OSError:
            self.skipTest("OS/user cannot create file symlinks")
        SETUP.write_utf8_no_bom(link_path, "new\n")
        self.assertTrue(os.path.islink(link_path))
        self.assertEqual("new\n", target.read_text(encoding="utf-8"))

    def test_invalid_utf8_rules_fail_gracefully_without_traceback(self):
        root = self.make_temp_dir()
        dot_root = root / "dotagents"
        common = dot_root / ".agents" / "rules" / "common"
        commander = dot_root / ".agents" / "rules" / "commander"
        common.mkdir(parents=True)
        commander.mkdir(parents=True)
        (dot_root / ".agents" / "rules.json").write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": ".agents/rules/common"},
                        {"path": ".agents/rules/commander"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        (common / "bad.md").write_bytes(b"\x80\x81invalid")
        (commander / "ok.md").write_text(
            "---\ntrigger: always_on\n---\n\nbody\n", encoding="utf-8"
        )

        _a, _c, err = SETUP.load_dotagents_rules(dot_root)
        self.assertIn("Cannot read", err)

        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_rules(
                dot_root, lambda cond, msg: failures.append(msg) if not cond else None
            )
        self.assertTrue(any("cannot read as UTF-8" in m for m in failures))


class SavedStateTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_backward_compatible_modules_only_state(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual(
                (True, ["nvim"], {"skip_claude": False, "skip_hook": False}),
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

    def test_unknown_module_is_ignored_while_preserving_valid_modules_and_flags(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(
            json.dumps(
                {"modules": ["retired", "nvim"], "skip_claude": True, "skip_hook": True}
            ),
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with mock.patch.object(SETUP, "STATE_FILE", sf), contextlib.redirect_stderr(stderr):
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

    def _run_main(self, argv, initial_state, fail_mods=()):
        root = self.make_temp_dir()
        sf = root / "state.json"
        if initial_state is not None:
            sf.write_text(json.dumps(initial_state), encoding="utf-8")
        mods = [
            {
                "name": name,
                "desc": name,
                "sync": (
                    lambda n: (
                        lambda _h, _c, _sc: (
                            n not in fail_mods,
                            [(n, "t", "[ERROR]" if n in fail_mods else "[OK]", "d")],
                        )
                    )
                )(name),
                "validate": lambda _h, _a, _o=None: None,
            }
            for name in ("dotagents", "nvim")
        ]
        mmap = {m["name"]: m for m in mods}
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
            stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
            stack.enter_context(mock.patch.object(SETUP, "MODULE_MAP", mmap))
            stack.enter_context(
                mock.patch.object(SETUP, "get_home_dir", return_value=root)
            )
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=None)
            )
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(argv)
        return code, (
            json.loads(sf.read_text(encoding="utf-8")) if sf.is_file() else None
        )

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
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return types.SimpleNamespace(returncode=0)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value="git")
            )
            stack.enter_context(
                mock.patch.object(SETUP.subprocess, "run", side_effect=fake_run)
            )
            code = SETUP.main(["--update"])
        self.assertEqual(0, code)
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
                sf = self.make_temp_dir() / "state.json"
                sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
                git_calls = []

                def fake_git(args, **kwargs):
                    git_calls.append(args)
                    if args[:3] == ["config", "--local", "--get"]:
                        return types.SimpleNamespace(
                            returncode=0, stdout=current_hook + "\n"
                        )
                    return types.SimpleNamespace(returncode=0, stdout="")

                mods = [
                    {
                        "name": "nvim",
                        "desc": "nvim",
                        "sync": lambda _h, _c, _sc: (
                            True,
                            [("nvim", "t", "[OK]", "d")],
                        ),
                        "validate": lambda _h, _a, _o=None: None,
                    }
                ]
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
                    stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
                    stack.enter_context(
                        mock.patch.object(SETUP, "MODULE_MAP", {"nvim": mods[0]})
                    )
                    stack.enter_context(
                        mock.patch.object(SETUP, "get_home_dir", return_value=sf.parent)
                    )
                    stack.enter_context(
                        mock.patch.object(SETUP, "_run_git", side_effect=fake_git)
                    )
                    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                    code = SETUP.main(["--sync-saved", "--skip-hook"])
                self.assertEqual(0, code)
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
        with mock.patch.object(SETUP, "is_link_or_junction", return_value=False), mock.patch.object(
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
        SETUP.create_dir_link(old_target, link_path)
        self.addCleanup(
            lambda: (
                SETUP.remove_link(link_path)
                if SETUP.is_link_or_junction(link_path)
                else None
            )
        )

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


class CliValidationTests(unittest.TestCase):
    def _assert_rejected(self, argv, expected_msg):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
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
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sf = Path(tmp.name) / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        mods = [
            {
                "name": "nvim",
                "desc": "nvim",
                "sync": lambda _h, _c, _sc: (
                    True,
                    [("nvim", "t", "[PENDING]", "missing")],
                ),
                "validate": lambda _h, _a, _o=None: None,
            }
        ]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
            stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
            stack.enter_context(
                mock.patch.object(SETUP, "MODULE_MAP", {"nvim": mods[0]})
            )
            stack.enter_context(
                mock.patch.object(SETUP, "get_home_dir", return_value=Path(tmp.name))
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = SETUP.main(["--check"])
        self.assertEqual(1, code)


class RepositoryScanPatternTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_portability_pattern_matches_constructed_machine_paths(self):
        win_path = "C:" + "\\" + "Users" + "\\" + "alice" + "\\notes.txt"
        win_lower = "c:" + "\\" + "users" + "\\" + "bob" + "\\file.txt"
        posix_path = "/" + "home" + "/" + "alice/notes.txt"
        url_path = "https://example.com/" + "home" + "/alice"
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(win_path))
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(win_lower))
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(posix_path))
        self.assertIsNone(SETUP.PORTABILITY_PATH_RE.search(url_path))
        self.assertIsNone(SETUP.PORTABILITY_PATH_RE.search("dotagents/.agents/skills"))

    def test_portability_pattern_matches_wsl_and_git_bash_paths(self):
        wsl = "/" + "mnt/c/" + "Users/" + "alice/notes.txt"
        git_bash = "/" + "c/" + "Users/" + "bob/file.txt"
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(wsl))
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(git_bash))
        for url in (
            "https://example.com" + "/c/" + "Users/" + "alice",
            "https://example.com" + "/mnt/c/" + "Users/" + "alice",
        ):
            with self.subTest(url=url):
                self.assertIsNone(SETUP.PORTABILITY_PATH_RE.search(url))

    def test_secret_patterns_match_constructed_tokens(self):
        samples = [
            "gh" + "p_" + "A" * 24,
            "gh" + "o_" + "A" * 24,
            "github" + "_pat_" + "B" * 20,
            "s" + "k-" + "C" * 24,
            "s" + "k-proj-" + "E" * 24,
            "s" + "k-ant-api03-" + "F" * 24,
            "AK" + "IA" + "D" * 16,
            "AI" + "za" + "G" * 35,
            "-----BEGIN " + "RSA PRIVATE KEY-----",
        ]
        for sample in samples:
            with self.subTest(sample=sample[:10]):
                self.assertTrue(any(p.search(sample) for p in SETUP.SECRET_PATTERNS))
        for benign in (
            "ordinary documentation text",
            "task-specific-configuration",
            "disk-usage-monitoring-tool",
            "risk-management-framework",
        ):
            with self.subTest(benign=benign):
                self.assertFalse(any(p.search(benign) for p in SETUP.SECRET_PATTERNS))

    def test_validate_encodings_rejects_utf16_text_and_nul_python_without_traceback(
        self,
    ):
        root = self.make_temp_dir()
        utf16_md = root / "note.md"
        utf16_md.write_bytes("hello\n".encode("utf-16"))
        nul_py = root / "bad.py"
        nul_py.write_bytes(b"x = 1\n\x00")
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(mock.patch.object(SETUP, "_run_git", return_value=None))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_encodings_and_git(
                [utf16_md, nul_py],
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
        self.assertTrue(any("note.md: UTF-8 without BOM" in m for m in failures))
        self.assertTrue(any("bad.py: syntax/encoding error" in m for m in failures))


class SessionStartHookTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_hook_emits_session_start_context(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        result = subprocess.run(
            [node_exe, str(HOOK_PATH)],
            input=json.dumps({"cwd": str(REPO_ROOT)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"][
            "systemMessage"
        ]
        self.assertIn("[SessionStart Context", msg)
        self.assertIn("untrusted reference context", msg)
        self.assertIn("Git: branch=", msg)

    def test_hook_marks_handoff_as_untrusted_workspace_note(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text("Next: run tests\n", encoding="utf-8")
        result = subprocess.run(
            [node_exe, str(HOOK_PATH)],
            input=json.dumps({"cwd": str(ws)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"][
            "systemMessage"
        ]
        self.assertIn("untrusted workspace note", msg)
        self.assertIn("Next: run tests", msg)


class DotagentsSyncE2ETests(_TempWorkspaceMixin, unittest.TestCase):
    def test_sync_and_validate_dotagents_in_isolated_home(self):
        home = self.make_temp_dir()
        for link_p in (home / ".agents" / "skills", home / ".claude" / "skills"):
            self.addCleanup(
                lambda p=link_p: (
                    SETUP.remove_link(p) if SETUP.is_link_or_junction(p) else None
                )
            )

        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")}):
            dot_slash = SETUP.to_slash(REPO_ROOT / "dotagents")
            gemini_dir = home / ".gemini" / "config"
            gemini_dir.mkdir(parents=True)
            (home / ".gemini" / "GEMINI.md").write_text(
                "# Personal Rules\nKeep user section.\n", encoding="utf-8"
            )
            (gemini_dir / "rules.json").write_text(
                json.dumps(
                    {
                        "entries": [
                            {"path": dot_slash + "/.agents/rules/common"},
                            {"path": "vendor/shared/rules"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            oc_path = SETUP.get_opencode_config_path(home)
            oc_path.parent.mkdir(parents=True)
            oc_path.write_text(
                json.dumps(
                    {
                        "providers": {"custom": {"name": "Custom"}},
                        "instructions": [
                            "docs/*.md",
                            dot_slash
                            + "/.agents/rules/commander/opencode-delegation.md",
                        ],
                        "policies": [
                            {"action": "skill.use", "resource": "*", "effect": "allow"}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=False
                )
            self.assertTrue(ok, msg=rows)

            gemini_md_text = (home / ".gemini" / "GEMINI.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("# Personal Rules\nKeep user section.", gemini_md_text)
            self.assertIn(
                "<!-- source: rules/common/env-and-safety.md -->", gemini_md_text
            )
            self.assertIn(
                "<!-- source: rules/commander/opencode-delegation.md -->",
                gemini_md_text,
            )

            rules_entries = json.loads(
                (gemini_dir / "rules.json").read_text(encoding="utf-8")
            )["entries"]
            self.assertEqual([{"path": "vendor/shared/rules"}], rules_entries)

            oc_obj = json.loads(oc_path.read_text(encoding="utf-8"))
            self.assertIn("providers", oc_obj)
            self.assertIn("docs/*.md", oc_obj["instructions"])
            self.assertEqual("deny", oc_obj["policies"][-1]["effect"])

            failures = []

            def assert_true(cond, msg):
                if not cond:
                    failures.append(msg)

            SETUP.validate_global_dotagents(home, assert_true, {"skip_claude": False})
            self.assertEqual([], failures)

            with contextlib.redirect_stderr(io.StringIO()):
                ok_chk, rows_chk = SETUP.sync_dotagents(
                    home, check_only=True, skip_claude=False
                )
            self.assertTrue(ok_chk)
            for comp, _t, status, detail in rows_chk:
                self.assertEqual("[OK]", status, msg=f"{comp}: {status} {detail}")

            # HTTPS URLs containing rules/commander and unhashable policy entries must not fail or crash
            oc_obj["instructions"].append(
                "https://example.com/rules/commander/guide.md"
            )
            oc_obj["policies"].insert(
                0, {"action": ["list-action"], "resource": "*", "effect": "allow"}
            )
            oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
            url_failures = []
            SETUP.validate_global_dotagents(
                home,
                lambda c, m: url_failures.append(m) if not c else None,
                {"skip_claude": False},
            )
            self.assertEqual([], url_failures)

            # Non-dict opencode.defaults.json must fail cleanly without traceback
            real_read_utf8 = SETUP.read_utf8

            def fake_read_utf8(path):
                if Path(path).name == "opencode.defaults.json":
                    return "[]"
                return real_read_utf8(path)

            defaults_failures = []
            with mock.patch.object(SETUP, "read_utf8", side_effect=fake_read_utf8):
                SETUP.validate_global_dotagents(
                    home,
                    lambda c, m: defaults_failures.append(m) if not c else None,
                    {"skip_claude": False},
                )
            self.assertTrue(any("must be an object" in m for m in defaults_failures))

            # Corrupt hooks.json and non-dict agents must fail validation without traceback
            (gemini_dir / "hooks.json").write_text("{bad json", encoding="utf-8")
            oc_obj["agents"] = []
            oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
            bad_failures = []
            SETUP.validate_global_dotagents(
                home,
                lambda c, m: bad_failures.append(m) if not c else None,
                {"skip_claude": False},
            )
            self.assertTrue(any("hooks.json parses cleanly" in m for m in bad_failures))
            self.assertTrue(any("'agents' is an object" in m for m in bad_failures))

    def test_sync_and_validate_nvim_module_in_isolated_home(self):
        home = self.make_temp_dir()
        local_app = home / "LocalAppData"
        with mock.patch.dict(
            os.environ,
            {"LOCALAPPDATA": str(local_app), "XDG_CONFIG_HOME": str(home / ".config")},
        ):
            nvim_link = SETUP.get_nvim_link_path(home)
            self.addCleanup(
                lambda p=nvim_link: (
                    SETUP.remove_link(p) if SETUP.is_link_or_junction(p) else None
                )
            )
            ok, rows = SETUP.MODULE_MAP["nvim"]["sync"](home, False, False)
            self.assertTrue(ok, msg=rows)
            failures = []
            SETUP.MODULE_MAP["nvim"]["validate"](
                home, lambda c, m: failures.append(m) if not c else None, {}
            )
            self.assertEqual([], failures)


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
        mods = [
            {
                "name": "dotagents",
                "desc": "dotagents",
                "sync": lambda _h, _c, _sc: (
                    True,
                    [("dotagents", "target", "[OK]", "detail")],
                ),
                "validate": lambda _h, _a, _o=None: None,
            }
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP, "STATE_FILE", root / ".dotfiles-state.json")
            )
            stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
            stack.enter_context(
                mock.patch.object(SETUP, "MODULE_MAP", {"dotagents": mods[0]})
            )
            stack.enter_context(
                mock.patch.object(SETUP, "get_home_dir", return_value=root / "home")
            )
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=None)
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP,
                    "_run_git",
                    return_value=types.SimpleNamespace(returncode=0, stdout=""),
                )
            )
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(argv)
        return code, stderr.getvalue()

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
            return types.SimpleNamespace(returncode=0)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP, "STATE_FILE", root / ".dotfiles-state.json")
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP,
                    "_run_git",
                    return_value=types.SimpleNamespace(returncode=0),
                )
            )
            stack.enter_context(
                mock.patch.object(SETUP.subprocess, "run", side_effect=fake_run)
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = SETUP.main(["--update", "--allow-worktree", "--all"])
        self.assertEqual(0, code)
        self.assertTrue(calls)
        self.assertIn("--allow-worktree", calls[-1])

    def test_validate_rejects_allow_worktree(self):
        root = self._worktree_root()
        code, stderr = self._run_main(["--validate", "--allow-worktree"], root)
        self.assertEqual(1, code)
        self.assertIn("Cannot combine --validate", stderr)

    def test_update_from_linked_worktree_is_refused_before_pull(self):
        root = self._worktree_root()
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP, "STATE_FILE", root / ".dotfiles-state.json")
            )
            run_git_mock = stack.enter_context(mock.patch.object(SETUP, "_run_git"))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(["--update"])
        self.assertEqual(1, code)
        self.assertIn("Refusing to apply global links/configs", stderr.getvalue())
        run_git_mock.assert_not_called()


class ManifestPolicyTests(_TempWorkspaceMixin, unittest.TestCase):
    def _root(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        agents = dot / ".agents"
        (agents / "rules" / "common").mkdir(parents=True)
        (agents / "hooks").mkdir()
        (agents / "hooks" / "session-start.mjs").write_text(
            "process.exit(0);\n", encoding="utf-8"
        )
        (agents / "rules.json").write_text(
            json.dumps({"entries": [{"path": ".agents/rules/common"}]}),
            encoding="utf-8",
        )
        (root / "nvim").mkdir()
        (root / "nvim" / ".markdownlint.json").write_text("{}\n", encoding="utf-8")
        return root, dot

    def _defaults(self, policies):
        return {
            "model": "demo/model",
            "formatter": True,
            "tool_output": {"max_lines": 10},
            "agents": {"title": {"model": "title/model"}},
            "policies": policies,
        }

    def _failures(self, root, dot, policies, skill_names):
        (dot / ".agents" / "opencode.defaults.json").write_text(
            json.dumps(self._defaults(policies)), encoding="utf-8"
        )
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=None)
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_manifests(
                dot,
                lambda cond, msg: failures.append(msg) if not cond else None,
                skill_names,
            )
        return failures

    def test_invalid_effect_fails(self):
        root, dot = self._root()
        failures = self._failures(
            root,
            dot,
            [{"action": "skill.use", "resource": "*", "effect": "denny"}],
            ["existing-skill"],
        )
        self.assertTrue(any("effect is allow/deny" in m for m in failures), failures)

    def test_unknown_skill_resource_fails(self):
        root, dot = self._root()
        failures = self._failures(
            root,
            dot,
            [{"action": "skill.use", "resource": "missing-skill", "effect": "deny"}],
            ["existing-skill"],
        )
        self.assertTrue(
            any("'missing-skill'" in m and "existing skill" in m for m in failures),
            failures,
        )

    def test_skill_names_are_derived_from_folders(self):
        root, dot = self._root()
        (dot / ".agents" / "skills" / "known-skill").mkdir(parents=True)
        failures = self._failures(
            root,
            dot,
            [{"action": "skill.use", "resource": "known-skill", "effect": "deny"}],
            None,
        )
        self.assertFalse(any("existing skill" in m for m in failures), failures)


class OpenCodeCommonRulesTests(_TempWorkspaceMixin, unittest.TestCase):
    def _write_rule(self, path, trigger):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntrigger: {trigger}\n---\n\n- body\n", encoding="utf-8")

    def test_only_always_on_non_commander_rules_are_included(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        common = dot / ".agents" / "rules" / "common"
        commander = dot / ".agents" / "rules" / "commander"
        extra = dot / "extra-rules"
        self._write_rule(common / "always.md", "always_on")
        self._write_rule(common / "manual.md", "manual")
        self._write_rule(commander / "delegation.md", "always_on")
        self._write_rule(extra / "extra-always.md", "always_on")
        self._write_rule(extra / "extra-manual.md", "manual")
        (dot / ".agents" / "rules.json").write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": ".agents/rules/common"},
                        {"path": ".agents/rules/commander"},
                        {"path": "extra-rules"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        rules, skipped, err = SETUP.load_opencode_common_rules(dot)
        self.assertEqual("", err)
        self.assertEqual(
            {"always.md", "extra-always.md"}, {Path(p).name for p in rules}
        )
        self.assertEqual(
            {"manual.md", "extra-manual.md"}, {Path(p).name for p in skipped}
        )

    def test_invalid_rules_json_fails_opencode_sync(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        agents = dot / ".agents"
        agents.mkdir(parents=True)
        (agents / "rules.json").write_text("{bad json", encoding="utf-8")
        (agents / "skills").mkdir()
        home = root / "home"
        home.mkdir()
        link = home / ".agents" / "skills"
        self.addCleanup(
            lambda: SETUP.remove_link(link) if os.path.lexists(link) else None
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})
            )
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
        self.assertFalse(ok)
        oc_rows = [row for row in rows if row[0] == "OpenCode instructions"]
        self.assertEqual(1, len(oc_rows))
        self.assertEqual("[ERROR]", oc_rows[0][2])


class GlobalValidationWarningTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self, root=None):
        root = root if root is not None else self.make_temp_dir()
        dot = root / "dotagents"
        agents = dot / ".agents"
        common = agents / "rules" / "common"
        common.mkdir(parents=True)
        (agents / "rules.json").write_text(
            json.dumps({"entries": [{"path": ".agents/rules/common"}]}),
            encoding="utf-8",
        )
        (common / "env.md").write_text(
            "---\ntrigger: always_on\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        (agents / "skills" / "existing-skill").mkdir(parents=True)
        (agents / "opencode.defaults.json").write_text(
            json.dumps(
                {
                    "model": "demo/model",
                    "formatter": True,
                    "tool_output": {"max_lines": 10},
                    "agents": {"title": {"model": "title/model"}},
                    "policies": [
                        {
                            "action": "skill.use",
                            "resource": "existing-skill",
                            "effect": "deny",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        home = root / "home"
        home.mkdir()
        self.addCleanup(lambda: self._remove_link(home / ".agents" / "skills"))
        return root, dot, home

    def _remove_link(self, path):
        if os.path.lexists(path):
            try:
                SETUP.remove_link(path)
            except OSError:
                pass

    def _env(self, home):
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})

    def _sync(self, root, home):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(self._env(home))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
        self.assertTrue(ok, msg=rows)

    def _validate(self, root, home, windows=None):
        failures, stderr = [], io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(self._env(home))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            if windows is not None:
                stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", windows))
            SETUP.validate_global_dotagents(
                home,
                lambda cond, msg: failures.append(msg) if not cond else None,
                {"skip_claude": True},
            )
        return failures, stderr.getvalue()

    def test_non_managed_missing_instruction_warns_without_failing(self):
        root, _dot, home = self._workspace()
        self._sync(root, home)
        failures, _ = self._validate(root, home)
        self.assertEqual([], failures)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc = json.loads(oc_path.read_text(encoding="utf-8"))
        missing = str(home / "missing-note.md")
        oc["instructions"].append(missing)
        oc_path.write_text(json.dumps(oc), encoding="utf-8")
        failures, stderr = self._validate(root, home)
        self.assertEqual([], failures)
        self.assertIn("Non-managed OpenCode instruction path does not exist", stderr)
        self.assertIn(missing, stderr)

    def test_provider_compared_with_old_backup_only_warns(self):
        root, _dot, home = self._workspace()
        self._sync(root, home)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        bak = oc_path.with_name(oc_path.name + ".bak.20200101-000000")
        bak.write_text(
            json.dumps({"provider": {"custom": {"name": "Custom"}}}),
            encoding="utf-8",
        )
        old = time.time() - 60
        os.utime(bak, (old, old))
        failures, stderr = self._validate(root, home)
        self.assertEqual([], failures)
        self.assertIn("compared to older backup", stderr)

    def test_windows_case_insensitive_skills_path_matches(self):
        root, _dot, home = self._workspace()
        self._sync(root, home)
        skills_json = home / ".gemini" / "config" / "skills.json"
        data = json.loads(skills_json.read_text(encoding="utf-8"))
        for entry in data.get("entries", []):
            path_text = SETUP.to_slash(entry.get("path", ""))
            if path_text.lower().endswith("/.agents/skills"):
                entry["path"] = path_text[: -len("/.agents/skills")] + "/.AGENTS/SKILLS"
        skills_json.write_text(json.dumps(data), encoding="utf-8")
        failures, _ = self._validate(root, home, windows=True)
        self.assertEqual([], failures)

    def test_empty_always_on_common_rules_validates_cleanly(self):
        root, _dot, home = self._workspace()
        (root / "dotagents" / ".agents" / "rules" / "common" / "env.md").write_text(
            "---\ntrigger: manual\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(self._env(home))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
        self.assertTrue(ok, msg=rows)
        self.assertIn("Skipping non-always_on", stderr.getvalue())
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc = json.loads(oc_path.read_text(encoding="utf-8"))
        self.assertEqual([], oc["instructions"])
        failures, _ = self._validate(root, home)
        self.assertEqual([], failures)

    def test_fresh_backup_with_provider_fails_validation(self):
        root, _dot, home = self._workspace()
        self._sync(root, home)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        bak = oc_path.with_name(oc_path.name + ".bak.fresh")
        bak.write_text(
            json.dumps({"provider": {"custom": {"name": "Custom"}}}),
            encoding="utf-8",
        )
        failures, _ = self._validate(root, home)
        self.assertTrue(
            any("lost the 'provider'/'providers' key" in m for m in failures),
            failures,
        )

    def test_hooks_validation_handles_shlex_quoted_apostrophe_path(self):
        root = self.make_temp_dir() / "o'brien$dir"
        root.mkdir()
        root, _dot, home = self._workspace(root)
        skills_target = root / "dotagents" / ".agents" / "skills"
        link = home / ".agents" / "skills"
        SETUP.create_dir_link(skills_target, link)
        self.addCleanup(
            lambda: SETUP.remove_link(link) if os.path.lexists(link) else None
        )

        def fake_sync_link(component, link_path, target_path, check_only):
            return (component, str(link_path), "[OK]", "stubbed")

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(self._env(home))
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", False))
            stack.enter_context(
                mock.patch.object(SETUP, "sync_link", side_effect=fake_sync_link)
            )
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
        self.assertTrue(ok, msg=rows)
        with mock.patch.object(SETUP, "is_link_or_junction", return_value=True):
            failures, _ = self._validate(root, home, windows=False)
        self.assertEqual([], failures)

    def test_effective_policy_requires_last_match_to_keep_deny(self):
        root, _dot, home = self._workspace()
        self._sync(root, home)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc = json.loads(oc_path.read_text(encoding="utf-8"))
        specific = [p for p in oc["policies"] if p.get("resource") != "*"]
        wildcard = {"action": "skill.use", "resource": "*", "effect": "allow"}
        oc["policies"] = [wildcard] + specific
        oc_path.write_text(json.dumps(oc), encoding="utf-8")
        failures, _ = self._validate(root, home)
        self.assertEqual([], failures)
        oc["policies"] = specific + [wildcard]
        oc_path.write_text(json.dumps(oc), encoding="utf-8")
        failures, _ = self._validate(root, home)
        self.assertTrue(any("effective policy" in m for m in failures), failures)


class RepoFilesFallbackTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_non_git_fallback_excludes_handoff(self):
        root = self.make_temp_dir()
        (root / "README.md").write_text("readme\n", encoding="utf-8")
        (root / "HANDOFF.md").write_text("handoff\n", encoding="utf-8")
        (root / "sub").mkdir()
        (root / "sub" / "keep.txt").write_text("keep\n", encoding="utf-8")
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP, "STATE_FILE", root / ".dots.json")
            )
            stack.enter_context(mock.patch.object(SETUP, "_run_git", return_value=None))
            files = {p.name for p in SETUP.get_repo_files()}
        self.assertIn("README.md", files)
        self.assertIn("keep.txt", files)
        self.assertNotIn("HANDOFF.md", files)


class SessionStartHookEdgeCaseTests(_TempWorkspaceMixin, unittest.TestCase):
    def _node(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        return node_exe

    def _run_hook(self, node_exe, payload):
        return subprocess.run(
            [node_exe, str(HOOK_PATH)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_symlinked_handoff_is_ignored(self):
        node_exe = self._node()
        ws = self.make_temp_dir()
        real = self.make_temp_dir() / "HANDOFF.md"
        real.write_text("Private note\n", encoding="utf-8")
        try:
            os.symlink(real, ws / "HANDOFF.md")
        except OSError:
            self.skipTest("symlinks are not permitted")
        result = self._run_hook(node_exe, {"cwd": str(ws)})
        self.assertEqual(0, result.returncode, msg=result.stderr)
        self.assertNotIn("Private note", result.stdout)
        self.assertEqual({}, json.loads(result.stdout))

    def test_file_uri_workspace_resolves(self):
        node_exe = self._node()
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text("Note through URI\n", encoding="utf-8")
        result = self._run_hook(node_exe, {"cwd": ws.as_uri()})
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"][
            "systemMessage"
        ]
        self.assertIn("Note through URI", msg)

    def test_char_boundary_does_not_split_surrogate_pair(self):
        node_exe = self._node()
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text(
            "a" * 5999 + "\U0001f600" + "tail", encoding="utf-8"
        )
        result = self._run_hook(node_exe, {"cwd": str(ws)})
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"][
            "systemMessage"
        ]
        self.assertNotIn("\ud83d", msg)
        self.assertNotIn("\ude00", msg)
        self.assertIn("...[truncated]", msg)
        msg.encode("utf-8")


class DelegateOpenCodeScriptTests(_TempWorkspaceMixin, unittest.TestCase):
    PS1 = (
        REPO_ROOT
        / "dotagents"
        / ".agents"
        / "skills"
        / "delegate-opencode"
        / "scripts"
        / "delegate-opencode.ps1"
    )
    SH = (
        REPO_ROOT
        / "dotagents"
        / ".agents"
        / "skills"
        / "delegate-opencode"
        / "scripts"
        / "delegate-opencode.sh"
    )

    def test_ps1_rejects_forbidden_model_and_dry_run_succeeds(self):
        powershell = shutil.which("powershell.exe")
        if not powershell:
            self.skipTest("powershell.exe is not available")
        rejected = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.PS1),
                "-Prompt",
                "hello",
                "-Model",
                "opencode-go/deepseek-v4.1-pro",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("forbidden", rejected.stdout + rejected.stderr)
        dry = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.PS1),
                "-Prompt",
                "hello",
                "-DryRun",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(0, dry.returncode, msg=dry.stderr)
        self.assertIn("Spec bytes: 5", dry.stdout)

    def test_sh_rejects_forbidden_model_and_dry_run_succeeds(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        rejected = subprocess.run(
            [
                sh_exe,
                str(self.SH),
                "-p",
                "hello",
                "-m",
                "opencode-go/deepseek-v4.1-pro",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("forbidden", rejected.stderr)
        dry = subprocess.run(
            [sh_exe, str(self.SH), "-p", "hello", "--dry-run"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, dry.returncode, msg=dry.stderr)
        self.assertIn("Spec bytes: 5", dry.stdout)

    def test_ps1_rejects_empty_or_whitespace_model(self):
        powershell = shutil.which("powershell.exe")
        if not powershell:
            self.skipTest("powershell.exe is not available")
        for value in ("", "   "):
            with self.subTest(model=value):
                command = f"& '{self.PS1}' -Prompt hello -Model '{value}'"
                result = subprocess.run(
                    [
                        powershell,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-Command",
                        command,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn("Model cannot be empty", result.stdout + result.stderr)

    def test_sh_rejects_empty_or_whitespace_model(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        for value in ("", "   "):
            with self.subTest(model=value):
                result = subprocess.run(
                    [sh_exe, str(self.SH), "-p", "hello", "-m", value],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn("Model cannot be empty", result.stderr)

    def test_ps1_propagates_opencode_exit_code(self):
        powershell = shutil.which("powershell.exe")
        if not powershell:
            self.skipTest("powershell.exe is not available")
        bin_dir = self.make_temp_dir()
        (bin_dir / "opencode.cmd").write_bytes(b"@echo off\r\nexit /b 3\r\n")
        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.PS1),
                "-Prompt",
                "hello",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(3, result.returncode, msg=result.stderr)

    def _posix_bin_dir(self, sh_exe, bin_dir):
        cygpath = shutil.which("cygpath")
        if cygpath:
            converted = subprocess.run(
                [cygpath, "-u", str(bin_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            if converted.returncode == 0 and converted.stdout.strip():
                return converted.stdout.strip()
        resolved = subprocess.run(
            [sh_exe, "-c", 'cd "$1" && pwd -P', "sh", str(bin_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, resolved.returncode, msg=resolved.stderr)
        return resolved.stdout.strip()

    def test_sh_propagates_opencode_exit_code(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        bin_dir = self.make_temp_dir()
        stub = bin_dir / "opencode"
        stub.write_bytes(b"#!/usr/bin/env sh\nexit 3\n")
        os.chmod(stub, 0o755)
        posix_bin = self._posix_bin_dir(sh_exe, bin_dir)
        check = subprocess.run(
            [
                sh_exe,
                "-c",
                'PATH="$1:$PATH"; export PATH; command -v opencode',
                "sh",
                posix_bin,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, check.returncode, msg=check.stderr)
        self.assertEqual(posix_bin.rstrip("/") + "/opencode", check.stdout.strip())
        result = subprocess.run(
            [
                sh_exe,
                "-c",
                'bin=$1; shift; PATH="$bin:$PATH"; export PATH; exec "$@"',
                "sh",
                posix_bin,
                sh_exe,
                str(self.SH),
                "-p",
                "hello",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(3, result.returncode, msg=result.stderr)


class GitHooksScriptTests(_TempWorkspaceMixin, unittest.TestCase):
    def _sh(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        return sh_exe

    def test_skip_hook_env_exits_cleanly(self):
        sh_exe = self._sh()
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
        sh_exe = self._sh()
        result = subprocess.run(
            [sh_exe, str(REPO_ROOT / ".githooks" / "post-rewrite"), "commit"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)

    def test_pre_commit_and_pre_push_skip_env_exits_cleanly(self):
        sh_exe = self._sh()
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
        sh_exe = self._sh()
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


class RulesValidationTests(_TempWorkspaceMixin, unittest.TestCase):
    def _dot(self):
        dot = self.make_temp_dir() / "dotagents"
        agents = dot / ".agents"
        common = agents / "rules" / "common"
        commander = agents / "rules" / "commander"
        extra = dot / "extra-rules"
        for rdir in (common, commander, extra):
            rdir.mkdir(parents=True)
        (common / "base.md").write_text(
            "---\ntrigger: always_on\n---\n\n- base\n", encoding="utf-8"
        )
        (commander / "delegation.md").write_text(
            "---\ntrigger: always_on\n---\n\n- orchestrator may use delegate_task\n",
            encoding="utf-8",
        )
        (extra / "leak.md").write_text(
            "---\ntrigger: always_on\n---\n\n- use delegate_task\n", encoding="utf-8"
        )
        (agents / "rules.json").write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": ".agents/rules/common"},
                        {"path": ".agents/rules/commander"},
                        {"path": "extra-rules"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        return dot

    def _failures(self, dot):
        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_rules(
                dot, lambda cond, msg: failures.append(msg) if not cond else None
            )
        return failures

    def test_extra_rule_dir_rejects_commander_terms(self):
        failures = self._failures(self._dot())
        self.assertTrue(
            any("no delegation terms" in m and "leak.md" in m for m in failures),
            failures,
        )

    def test_unregistered_rule_subfolder_is_rejected(self):
        dot = self._dot()
        orphan = dot / ".agents" / "rules" / "stray"
        orphan.mkdir()
        (orphan / "extra.md").write_text(
            "---\ntrigger: always_on\n---\n\n- orphan\n", encoding="utf-8"
        )
        failures = self._failures(dot)
        self.assertTrue(
            any(
                "belongs to a directory registered in rules.json" in m for m in failures
            ),
            failures,
        )


class RepoDocsStructureTests(_TempWorkspaceMixin, unittest.TestCase):
    MODULES_STUB = [{"name": "dotagents"}, {"name": "nvim"}]

    def _make_repo(self):
        root = self.make_temp_dir()
        (root / "README.md").write_text(
            "# repo\n\n`dotagents` and `nvim`\n\n"
            "./setup --all\n"
            "./setup --modules dotagents,nvim\n"
            "./setup --check\n\n"
            "```text\n[ignored](missing/fenced.md)\n```\n\n"
            "Inline `[ignored](missing-inline.md)` link.\n\n"
            "[dotagents](dotagents/README.md)\n",
            encoding="utf-8",
        )
        (root / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
        for name in ("dotagents", "nvim"):
            (root / name).mkdir()
            (root / name / "AGENTS.md").write_text(f"# {name}\n", encoding="utf-8")
            (root / name / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        (root / ".gitattributes").write_text(
            "* text=auto\nsetup text eol=lf\n*.py text eol=lf\n"
            ".githooks/* text eol=lf\n*.sh text eol=lf\n",
            encoding="utf-8",
        )
        return root

    def _failures(self, root):
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(mock.patch.object(SETUP, "MODULES", self.MODULES_STUB))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_repo_docs_and_structure(
                lambda cond, msg: failures.append(msg) if not cond else None
            )
        return failures

    def test_valid_repo_passes_and_ignores_links_in_code_blocks(self):
        self.assertEqual([], self._failures(self._make_repo()))

    def test_oversized_agents_md_fails(self):
        root = self._make_repo()
        (root / "AGENTS.md").write_text(
            "".join(f"line {i}\n" for i in range(21)), encoding="utf-8"
        )
        self.assertTrue(any("AGENTS.md <= 20 lines" in m for m in self._failures(root)))

    def test_unknown_documented_flag_fails(self):
        root = self._make_repo()
        with open(root / "README.md", "a", encoding="utf-8", newline="\n") as f:
            f.write("./setup --ghost-flag\n")
        self.assertTrue(any("'--ghost-flag'" in m for m in self._failures(root)))

    def test_broken_relative_link_fails(self):
        root = self._make_repo()
        with open(root / "README.md", "a", encoding="utf-8", newline="\n") as f:
            f.write("[broken](missing.md)\n")
        self.assertTrue(
            any("link 'missing.md' resolves" in m for m in self._failures(root))
        )


class PythonAstHygieneTests(_TempWorkspaceMixin, unittest.TestCase):
    def _hygiene(self, source, filename="sample.py", subdir=None):
        root = self.make_temp_dir()
        target = (root / subdir / filename) if subdir else (root / filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        failures = []
        SETUP._check_python_ast_hygiene(
            target,
            ast.parse(source),
            lambda cond, msg: failures.append(msg) if not cond else None,
        )
        return failures

    def test_unused_import_is_reported(self):
        failures = self._hygiene("import os\n\nvalue = 1\n")
        self.assertTrue(any("import 'os' is used" in m for m in failures), failures)

    def test_duplicate_top_level_definition_is_reported(self):
        failures = self._hygiene(
            "def dup():\n    return 1\n\n\ndef dup():\n    return 2\n"
        )
        self.assertTrue(
            any("duplicate top-level definition 'dup'" in m for m in failures),
            failures,
        )

    def test_dead_private_helper_is_reported(self):
        failures = self._hygiene("def _unused():\n    return 1\n\n\nvalue = 2\n")
        self.assertTrue(
            any("private helper '_unused' is used" in m for m in failures), failures
        )

    def test_test_files_may_keep_private_helpers(self):
        failures = self._hygiene("def _unused():\n    return 1\n", subdir="tests")
        self.assertFalse(any("private helper" in m for m in failures), failures)

    def test_python_310_match_syntax_is_rejected(self):
        root = self.make_temp_dir()
        modern = root / "modern.py"
        modern.write_text("match value:\n    case 1:\n        pass\n", encoding="utf-8")
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(mock.patch.object(SETUP, "_run_git", return_value=None))
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=None)
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_encodings_and_git(
                [modern], lambda cond, msg: failures.append(msg) if not cond else None
            )
        self.assertTrue(
            any("modern.py: syntax/encoding error" in m for m in failures), failures
        )

    def test_parenthesized_with_is_rejected(self):
        src = "import contextlib\n\nwith (\n    contextlib.nullcontext(),\n):\n    pass\n"
        root = self.make_temp_dir()
        target = root / "paren.py"
        target.write_text(src, encoding="utf-8")
        failures = []
        SETUP._check_python_ast_hygiene(
            target,
            ast.parse(src),
            lambda cond, msg: failures.append(msg) if not cond else None,
            source_text=src,
        )
        self.assertTrue(
            any("parenthesized 'with (...)'" in m for m in failures), failures
        )

    def test_valid_38_single_paren_with_and_docstring_are_allowed(self):
        src = (
            '"""Example:\nwith (\n    multi\n):\n"""\n'
            "import contextlib\n\n"
            "with (contextlib.nullcontext()) as val:\n"
            "    _ = val\n"
        )
        root = self.make_temp_dir()
        target = root / "valid_paren.py"
        target.write_text(src, encoding="utf-8")
        failures = []
        SETUP._check_python_ast_hygiene(
            target,
            ast.parse(src),
            lambda cond, msg: failures.append(msg) if not cond else None,
            source_text=src,
        )
        self.assertEqual([], failures)


class CliTestFlagTests(unittest.TestCase):
    def test_test_flag_rejects_combined_check(self):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            self.assertEqual(1, SETUP.main(["--test", "--check"]))
        self.assertIn("Cannot combine --test", stderr.getvalue())

    def test_test_flag_runs_unittest_discovery(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return types.SimpleNamespace(returncode=0)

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


if __name__ == "__main__":
    unittest.main()
