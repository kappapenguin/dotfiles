"""Unit tests for the single-file setup.py CLI (Python 3.8+, stdlib only)."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
        cleaned = SETUP.remove_jsonc_extras('{\n  // line comment\n  "a": 1, /* block */\n  "b": 2\n}')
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
        self.assertTrue(SETUP._json_equal(left, {"a": [1, {"b": [True, None, "x"]}], "c": {"d": 4}}))
        self.assertFalse(SETUP._json_equal(left, {"a": [1, {"b": [False, None, "x"]}], "c": {"d": 4}}))
        self.assertFalse(SETUP._json_equal({"a": [1, 2]}, {"a": [2, 1]}))

    def test_formatter_dict_is_not_equal_to_bool(self):
        self.assertFalse(SETUP._json_equal({"formatter": True}, {"formatter": {"enabled": True}}))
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
        merged = SETUP._merge_gemini_entries({"entries": [{"path": alt, "label": "keep-me"}]}, [dot_slash + "/.agents/skills"], dot_slash, home)
        self.assertEqual([{"path": dot_slash + "/.agents/skills", "label": "keep-me"}], merged["entries"])

    def test_stale_managed_rules_are_dropped(self):
        home, dot_slash = self._workspace()
        existing = {"entries": [{"path": dot_slash + "/.agents/rules/common/old.md"}, {"path": dot_slash + "/.agents/skills/old"}]}
        self.assertEqual([], SETUP._merge_gemini_entries(existing, [], dot_slash, home)["entries"])

    def test_dict_entries_with_include_only_and_stale_pruning(self):
        home, dot_slash = self._workspace()
        existing = {
            "entries": [
                {"path": "vendor/shared/rules"},
                {"path": dot_slash + "/.agents/rules/common"},
                {"path": dot_slash + "/.agents/rules/commander", "note": "keep"},
            ]
        }
        desired = [{"path": dot_slash + "/.agents/rules/commander", "include_only": ["extra.md"]}]
        merged = SETUP._merge_gemini_entries(existing, desired, dot_slash, home)
        self.assertEqual(
            [
                {"path": "vendor/shared/rules"},
                {"path": dot_slash + "/.agents/rules/commander", "note": "keep", "include_only": ["extra.md"]},
            ],
            merged["entries"],
        )

    def test_relative_rule_or_skill_paths_are_preserved(self):
        home, dot_slash = self._workspace()
        existing = {"entries": [{"path": "subproj/.agents/skills"}]}
        merged = SETUP._merge_gemini_entries(existing, [dot_slash + "/.agents/skills"], dot_slash, home)
        paths = [e.get("path") for e in merged["entries"]]
        self.assertIn("subproj/.agents/skills", paths)


class GeminiMdMergeTests(unittest.TestCase):
    def test_render_and_merge_new_file(self):
        block = SETUP._render_gemini_md_block([("rules/common/env-and-safety.md", "- Reply in Japanese.")])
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
        merged, err = SETUP._merge_gemini_md("# Personal Notes\r\nKeep this.\r\n", block)
        self.assertEqual("", err)
        self.assertNotIn("\r", merged)
        self.assertEqual("# Personal Notes\nKeep this.\n\n" + block + "\n", merged)

    def test_malformed_markers_return_error(self):
        block = SETUP._render_gemini_md_block([])
        for bad in (
            SETUP.GEMINI_MD_START + "\nmissing end\n",
            SETUP.GEMINI_MD_END + "\n" + SETUP.GEMINI_MD_START + "\n",
            SETUP.GEMINI_MD_START + "\n" + SETUP.GEMINI_MD_START + "\n" + SETUP.GEMINI_MD_END,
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
        base = {"provider": provider, "model": "old/model", "unknown_key": {"keep": True}, "instructions": ["https://example.com/extra.md"]}
        defaults = {
            "model": "new/model",
            "formatter": True,
            "tool_output": {"max_lines": 10},
            "agents": {"title": {"model": "title/model"}},
            "policies": [{"action": "skill.use", "resource": "delegate-opencode", "effect": "deny"}],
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
        cmd_rule = root / "third-party" / ".agents" / "rules" / "commander" / "delegation.md"
        cmd_rule.parent.mkdir(parents=True)
        cmd_rule.write_text("# delegation\n", encoding="utf-8")
        canonical = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config({"instructions": [str(cmd_rule)]}, {}, dot_slash, [canonical], home)
        self.assertEqual([canonical], merged["instructions"])

    def test_old_clone_common_rules_are_deduplicated(self):
        root, home, dot_slash = self._workspace()
        old = root / "old-clone" / ".agents" / "rules" / "common" / "env-and-safety.md"
        old.parent.mkdir(parents=True)
        old.write_text("# old\n", encoding="utf-8")
        canonical = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config({"instructions": [str(old), canonical]}, {}, dot_slash, [canonical], home)
        self.assertEqual([canonical], merged["instructions"])

    def test_policies_are_replaced_by_action_and_resource_on_effect_change(self):
        _root, home, dot_slash = self._workspace()
        base = {"policies": [
            {"action": "skill.use", "resource": "delegate-opencode", "effect": "allow"},
            {"action": "other.action", "resource": "other", "effect": "allow"},
        ]}
        defaults = {"policies": [{"action": "skill.use", "resource": "delegate-opencode", "effect": "deny"}]}
        policies = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)["policies"]
        sigs = {(p["action"], p["resource"], p["effect"]) for p in policies}
        self.assertEqual({("skill.use", "delegate-opencode", "deny"), ("other.action", "other", "allow")}, sigs)

    def test_instructions_are_deduplicated_case_insensitively_on_windows(self):
        _root, home, dot_slash = self._workspace()
        base = {"instructions": ["https://Example.com/Guide.md", "https://example.com/guide.md"]}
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
        defaults = {"policies": [{"action": "skill.use", "resource": "delegate-opencode", "effect": "deny"}]}
        policies = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)["policies"]
        self.assertEqual(
            [
                {"action": "skill.use", "resource": "*", "effect": "allow"},
                {"action": "custom.act", "resource": "r", "effect": "allow"},
                {"action": "skill.use", "resource": "delegate-opencode", "effect": "deny"},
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
        merged = SETUP._merge_opencode_config({"instructions": [user_rel]}, {}, dot_slash, [canonical], home)
        self.assertEqual([user_rel, canonical], merged["instructions"])


class PlatformPathAndFileTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_windows_xdg_config_home_is_honored_and_falls_back(self):
        home = self.make_temp_dir()
        xdg = home / "xdg_cfg"
        local = home / "LocalAppData"
        with mock.patch.object(SETUP, "IS_WINDOWS", True):
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg), "LOCALAPPDATA": str(local)}, clear=False):
                self.assertEqual(xdg / "nvim", SETUP.get_nvim_link_path(home))
                self.assertEqual(xdg / "opencode" / "opencode.jsonc", SETUP.get_opencode_config_path(home))
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "LOCALAPPDATA": str(local)}, clear=False):
                self.assertEqual(local / "nvim", SETUP.get_nvim_link_path(home))
                self.assertEqual(home / ".config" / "opencode" / "opencode.jsonc", SETUP.get_opencode_config_path(home))

    def test_create_dir_link_falls_back_to_symlink_when_junction_fails(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "link"
        target.mkdir()
        fake_winapi = types.SimpleNamespace(CreateJunction=mock.Mock(side_effect=OSError("network unsupported")))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", True))
            stack.enter_context(mock.patch.dict(sys.modules, {"_winapi": fake_winapi}))
            symlink_mock = stack.enter_context(mock.patch.object(SETUP.os, "symlink"))
            SETUP.create_dir_link(target, link_path)
        fake_winapi.CreateJunction.assert_called_once_with(str(target), str(link_path))
        symlink_mock.assert_called_once_with(str(target), str(link_path), target_is_directory=True)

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
            json.dumps({"entries": [{"path": ".agents/rules/common"}, {"path": ".agents/rules/commander"}]}),
            encoding="utf-8",
        )
        (common / "bad.md").write_bytes(b"\x80\x81invalid")
        (commander / "ok.md").write_text("---\ntrigger: always_on\n---\n\nbody\n", encoding="utf-8")

        _a, _c, err = SETUP.load_dotagents_rules(dot_root)
        self.assertIn("Cannot read", err)

        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_rules(dot_root, lambda cond, msg: failures.append(msg) if not cond else None)
        self.assertTrue(any("cannot read as UTF-8" in m for m in failures))


class SavedStateTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_backward_compatible_modules_only_state(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual((True, ["nvim"], {"skip_claude": False, "skip_hook": False}), SETUP.read_saved_state())

    def test_missing_or_invalid_state_is_reported_as_not_found(self):
        sf = self.make_temp_dir() / "state.json"
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            self.assertEqual((False, [], {"skip_claude": False, "skip_hook": False}), SETUP.read_saved_state())
            sf.write_text("{not json", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual((False, [], {"skip_claude": False, "skip_hook": False}), SETUP.read_saved_state())

    def test_unknown_module_is_ignored_while_preserving_valid_modules_and_flags(self):
        sf = self.make_temp_dir() / "state.json"
        sf.write_text(json.dumps({"modules": ["retired", "nvim"], "skip_claude": True, "skip_hook": True}), encoding="utf-8")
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

    def test_skip_flags_persist_and_clear(self):
        sf = self.make_temp_dir() / "state.json"
        with mock.patch.object(SETUP, "STATE_FILE", sf):
            SETUP.write_saved_state(["dotagents", "nvim"], True, True)
            raw = sf.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw)
            self.assertEqual({"modules": ["dotagents", "nvim"], "skip_claude": True, "skip_hook": True}, json.loads(raw.decode("utf-8")))
            self.assertEqual((True, ["dotagents", "nvim"], {"skip_claude": True, "skip_hook": True}), SETUP.read_saved_state())
            SETUP.write_saved_state(["nvim"], False, False)
            self.assertEqual({"modules": ["nvim"]}, json.loads(sf.read_text(encoding="utf-8")))

    def _run_main(self, argv, initial_state, fail_mods=()):
        root = self.make_temp_dir()
        sf = root / "state.json"
        if initial_state is not None:
            sf.write_text(json.dumps(initial_state), encoding="utf-8")
        mods = [
            {
                "name": name,
                "desc": name,
                "sync": (lambda n: (lambda _h, _c, _sc: (n not in fail_mods, [(n, "t", "[ERROR]" if n in fail_mods else "[OK]", "d")])))(name),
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
            stack.enter_context(mock.patch.object(SETUP, "get_home_dir", return_value=root))
            stack.enter_context(mock.patch.object(SETUP.shutil, "which", return_value=None))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(argv)
        return code, (json.loads(sf.read_text(encoding="utf-8")) if sf.is_file() else None)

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
            stack.enter_context(mock.patch.object(SETUP.shutil, "which", return_value="git"))
            stack.enter_context(mock.patch.object(SETUP.subprocess, "run", side_effect=fake_run))
            code = SETUP.main(["--update"])
        self.assertEqual(0, code)
        self.assertEqual(2, len(calls))
        self.assertEqual(["git", "-C", str(REPO_ROOT), "pull", "--ff-only"], calls[0][0])
        self.assertEqual("1", calls[0][1]["env"]["DOTFILES_SKIP_HOOK"])
        self.assertEqual([sys.executable, str(REPO_ROOT / "setup.py"), "--sync-saved"], calls[1][0])

    def test_skip_hook_unsets_githooks_only(self):
        for current_hook, expect_unset in ((".githooks", True), (".husky", False)):
            with self.subTest(current_hook=current_hook):
                sf = self.make_temp_dir() / "state.json"
                sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
                git_calls = []

                def fake_git(args, **kwargs):
                    git_calls.append(args)
                    if args[:3] == ["config", "--local", "--get"]:
                        return types.SimpleNamespace(returncode=0, stdout=current_hook + "\n")
                    return types.SimpleNamespace(returncode=0, stdout="")

                mods = [{
                    "name": "nvim",
                    "desc": "nvim",
                    "sync": lambda _h, _c, _sc: (True, [("nvim", "t", "[OK]", "d")]),
                    "validate": lambda _h, _a, _o=None: None,
                }]
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
                    stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
                    stack.enter_context(mock.patch.object(SETUP, "MODULE_MAP", {"nvim": mods[0]}))
                    stack.enter_context(mock.patch.object(SETUP, "get_home_dir", return_value=sf.parent))
                    stack.enter_context(mock.patch.object(SETUP, "_run_git", side_effect=fake_git))
                    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                    code = SETUP.main(["--sync-saved", "--skip-hook"])
                self.assertEqual(0, code)
                unset_called = ["config", "--local", "--unset", "core.hooksPath"] in git_calls
                self.assertEqual(expect_unset, unset_called)


class SyncLinkRollbackTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_create_failure_restores_original_directory(self):
        root = self.make_temp_dir()
        target, link_path = root / "target", root / "linked-config"
        target.mkdir()
        link_path.mkdir()
        (link_path / "marker.txt").write_text("original\n", encoding="utf-8")
        with mock.patch.object(SETUP, "is_link_or_junction", return_value=False), \
             mock.patch.object(SETUP, "create_dir_link", side_effect=OSError("synthetic failure")):
            row = SETUP.sync_link("Demo", link_path, target, False)
        self.assertEqual("[ERROR]", row[2])
        self.assertIn("original restored", row[3])
        self.assertEqual("original\n", (link_path / "marker.txt").read_text(encoding="utf-8"))
        self.assertEqual([], list(root.glob("linked-config.bak.*")))

    def test_replace_link_failure_restores_original_link(self):
        root = self.make_temp_dir()
        old_target, new_target, link_path = root / "old_t", root / "new_t", root / "link"
        old_target.mkdir()
        new_target.mkdir()
        SETUP.create_dir_link(old_target, link_path)
        self.addCleanup(lambda: SETUP.remove_link(link_path) if SETUP.is_link_or_junction(link_path) else None)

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
        self.assertEqual(SETUP.normalize_path(old_target), SETUP.get_link_target_normalized(link_path))


class LinkDetectionTests(unittest.TestCase):
    def _detect(self, tag, windows=True):
        fake_lstat = mock.Mock(return_value=types.SimpleNamespace(st_reparse_tag=tag))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", windows))
            stack.enter_context(mock.patch.object(SETUP.os.path, "islink", return_value=False))
            stack.enter_context(mock.patch.object(SETUP.os.path, "isjunction", return_value=False, create=True))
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
        self._assert_rejected(["--update", "--check"], "Cannot combine --update and --check")

    def test_skip_claude_flags_cannot_be_combined(self):
        self._assert_rejected(["--skip-claude", "--no-skip-claude"], "Cannot combine --skip-claude and --no-skip-claude")

    def test_skip_hook_flags_cannot_be_combined(self):
        self._assert_rejected(["--skip-hook", "--no-skip-hook"], "Cannot combine --skip-hook and --no-skip-hook")

    def test_validate_rejects_skip_flags(self):
        for flag in ("--skip-claude", "--no-skip-claude", "--skip-hook", "--no-skip-hook"):
            with self.subTest(flag=flag):
                self._assert_rejected(["--validate", flag], "Cannot combine --validate")

    def test_check_returns_1_when_pending(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sf = Path(tmp.name) / "state.json"
        sf.write_text(json.dumps({"modules": ["nvim"]}), encoding="utf-8")
        mods = [{
            "name": "nvim",
            "desc": "nvim",
            "sync": lambda _h, _c, _sc: (True, [("nvim", "t", "[PENDING]", "missing")]),
            "validate": lambda _h, _a, _o=None: None,
        }]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", sf))
            stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
            stack.enter_context(mock.patch.object(SETUP, "MODULE_MAP", {"nvim": mods[0]}))
            stack.enter_context(mock.patch.object(SETUP, "get_home_dir", return_value=Path(tmp.name)))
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

    def test_validate_encodings_rejects_utf16_text_and_nul_python_without_traceback(self):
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
            SETUP._validate_encodings_and_git([utf16_md, nul_py], lambda cond, msg: failures.append(msg) if not cond else None)
        self.assertTrue(any("note.md: UTF-8 without BOM" in m for m in failures))
        self.assertTrue(any("bad.py: syntax/encoding error" in m for m in failures))


class SessionStartHookTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_hook_emits_session_start_context(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        result = subprocess.run([node_exe, str(HOOK_PATH)], input=json.dumps({"cwd": str(REPO_ROOT)}), capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("[SessionStart Context", msg)
        self.assertIn("untrusted reference context", msg)
        self.assertIn("Git: branch=", msg)

    def test_hook_marks_handoff_as_untrusted_workspace_note(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text("Next: run tests\n", encoding="utf-8")
        result = subprocess.run([node_exe, str(HOOK_PATH)], input=json.dumps({"cwd": str(ws)}), capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("untrusted workspace note", msg)
        self.assertIn("Next: run tests", msg)


class DotagentsSyncE2ETests(_TempWorkspaceMixin, unittest.TestCase):
    def test_sync_and_validate_dotagents_in_isolated_home(self):
        home = self.make_temp_dir()
        for link_p in (home / ".agents" / "skills", home / ".claude" / "skills"):
            self.addCleanup(lambda p=link_p: SETUP.remove_link(p) if SETUP.is_link_or_junction(p) else None)

        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")}):
            dot_slash = SETUP.to_slash(REPO_ROOT / "dotagents")
            gemini_dir = home / ".gemini" / "config"
            gemini_dir.mkdir(parents=True)
            (home / ".gemini" / "GEMINI.md").write_text("# Personal Rules\nKeep user section.\n", encoding="utf-8")
            (gemini_dir / "rules.json").write_text(
                json.dumps({"entries": [{"path": dot_slash + "/.agents/rules/common"}, {"path": "vendor/shared/rules"}]}),
                encoding="utf-8",
            )
            oc_path = SETUP.get_opencode_config_path(home)
            oc_path.parent.mkdir(parents=True)
            oc_path.write_text(
                json.dumps({
                    "providers": {"custom": {"name": "Custom"}},
                    "instructions": ["docs/*.md", dot_slash + "/.agents/rules/commander/opencode-delegation.md"],
                    "policies": [{"action": "skill.use", "resource": "*", "effect": "allow"}],
                }),
                encoding="utf-8",
            )

            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=False)
            self.assertTrue(ok, msg=rows)

            gemini_md_text = (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
            self.assertIn("# Personal Rules\nKeep user section.", gemini_md_text)
            self.assertIn("<!-- source: rules/common/env-and-safety.md -->", gemini_md_text)
            self.assertIn("<!-- source: rules/commander/opencode-delegation.md -->", gemini_md_text)

            rules_entries = json.loads((gemini_dir / "rules.json").read_text(encoding="utf-8"))["entries"]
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
                ok_chk, rows_chk = SETUP.sync_dotagents(home, check_only=True, skip_claude=False)
            self.assertTrue(ok_chk)
            for comp, _t, status, detail in rows_chk:
                self.assertEqual("[OK]", status, msg=f"{comp}: {status} {detail}")

            # HTTPS URLs containing rules/commander and unhashable policy entries must not fail or crash
            oc_obj["instructions"].append("https://example.com/rules/commander/guide.md")
            oc_obj["policies"].insert(0, {"action": ["list-action"], "resource": "*", "effect": "allow"})
            oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
            url_failures = []
            SETUP.validate_global_dotagents(home, lambda c, m: url_failures.append(m) if not c else None, {"skip_claude": False})
            self.assertEqual([], url_failures)

            # Non-dict opencode.defaults.json must fail cleanly without traceback
            real_read_utf8 = SETUP.read_utf8
            def fake_read_utf8(path):
                if Path(path).name == "opencode.defaults.json":
                    return "[]"
                return real_read_utf8(path)
            defaults_failures = []
            with mock.patch.object(SETUP, "read_utf8", side_effect=fake_read_utf8):
                SETUP.validate_global_dotagents(home, lambda c, m: defaults_failures.append(m) if not c else None, {"skip_claude": False})
            self.assertTrue(any("must be an object" in m for m in defaults_failures))

            # Corrupt hooks.json and non-dict agents must fail validation without traceback
            (gemini_dir / "hooks.json").write_text("{bad json", encoding="utf-8")
            oc_obj["agents"] = []
            oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
            bad_failures = []
            SETUP.validate_global_dotagents(home, lambda c, m: bad_failures.append(m) if not c else None, {"skip_claude": False})
            self.assertTrue(any("hooks.json parses cleanly" in m for m in bad_failures))
            self.assertTrue(any("'agents' is an object" in m for m in bad_failures))

    def test_sync_and_validate_nvim_module_in_isolated_home(self):
        home = self.make_temp_dir()
        local_app = home / "LocalAppData"
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local_app), "XDG_CONFIG_HOME": str(home / ".config")}):
            nvim_link = SETUP.get_nvim_link_path(home)
            self.addCleanup(lambda p=nvim_link: SETUP.remove_link(p) if SETUP.is_link_or_junction(p) else None)
            ok, rows = SETUP.MODULE_MAP["nvim"]["sync"](home, False, False)
            self.assertTrue(ok, msg=rows)
            failures = []
            SETUP.MODULE_MAP["nvim"]["validate"](home, lambda c, m: failures.append(m) if not c else None, {})
            self.assertEqual([], failures)


if __name__ == "__main__":
    unittest.main()
