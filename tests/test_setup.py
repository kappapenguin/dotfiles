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
_UNSET = object()


def load_setup_module():
    spec = importlib.util.spec_from_file_location("setup_under_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SETUP = load_setup_module()


def make_policy(action="skill.use", resource="delegate-opencode", effect="deny"):
    return {"action": action, "resource": resource, "effect": effect}


def make_defaults(policies=None, model="demo/model"):
    return {
        "model": model,
        "formatter": True,
        "tool_output": {"max_lines": 10},
        "agents": {"title": {"model": "title/model"}},
        "policies": list(policies or []),
    }


def make_models(
    worker_model="demo/worker",
    review_model="demo/review",
    title_model="demo/title",
    fallbacks=None,
    forbidden=None,
):
    return {
        "worker": {
            "provider": "opencode",
            "model": worker_model,
            "variant": "t3:default",
        },
        "review": {
            "provider": "opencode",
            "model": review_model,
            "variant": "high",
        },
        "title": {"model": title_model},
        "fallbacks": list(fallbacks if fallbacks is not None else ["demo/free"]),
        "forbidden": list(forbidden if forbidden is not None else [r"forbidden-pro"]),
    }


def make_stub_module(name, status="[OK]", detail="detail"):
    return {
        "name": name,
        "desc": name,
        "sync": lambda _home, _check, _skip: (
            status != "[ERROR]",
            [(name, "target", status, detail)],
        ),
        "validate": lambda _home, _assert, _opts=None: None,
    }


def _proc_result(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class _TempWorkspaceMixin:
    def make_temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _cleanup_link(self, path):
        if SETUP.is_link_or_junction(path) or os.path.lexists(path):
            try:
                SETUP.remove_link(path)
            except OSError:
                pass

    def run_main(
        self,
        argv,
        root,
        mods=None,
        *,
        state=_UNSET,
        home=_UNSET,
        which=_UNSET,
        run_git=_UNSET,
        run_subprocess=_UNSET,
        patch_root=False,
    ):
        state_path = root / ".dotfiles-state.json"
        if state is not _UNSET and state is not None:
            state_path.write_text(json.dumps(state), encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "STATE_FILE", state_path))
            if patch_root:
                stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            if mods is not None:
                stack.enter_context(mock.patch.object(SETUP, "MODULES", mods))
                stack.enter_context(
                    mock.patch.object(SETUP, "MODULE_MAP", {m["name"]: m for m in mods})
                )
            stack.enter_context(
                mock.patch.object(
                    SETUP, "get_home_dir", return_value=root if home is _UNSET else home
                )
            )
            if which is not _UNSET:
                stack.enter_context(
                    mock.patch.object(SETUP.shutil, "which", return_value=which)
                )
            if run_git is not _UNSET:
                if callable(run_git):
                    stack.enter_context(
                        mock.patch.object(SETUP, "_run_git", side_effect=run_git)
                    )
                else:
                    stack.enter_context(
                        mock.patch.object(SETUP, "_run_git", return_value=run_git)
                    )
            if run_subprocess is not _UNSET:
                stack.enter_context(
                    mock.patch.object(
                        SETUP.subprocess, "run", side_effect=run_subprocess
                    )
                )
            stack.enter_context(contextlib.redirect_stdout(stdout))
            stack.enter_context(contextlib.redirect_stderr(stderr))
            code = SETUP.main(argv)
        saved = (
            json.loads(state_path.read_text(encoding="utf-8"))
            if state_path.is_file()
            else None
        )
        return types.SimpleNamespace(
            code=code, stdout=stdout.getvalue(), stderr=stderr.getvalue(), state=saved
        )


class _ToolchainMixin:
    def require_node(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        return node_exe

    def require_sh(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        return sh_exe

    def require_powershell(self):
        powershell = shutil.which("powershell.exe")
        if not powershell:
            self.skipTest("powershell.exe is not available")
        return powershell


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
        defaults = make_defaults([make_policy()], model="new/model")
        rule = dot_slash + "/.agents/rules/common/env-and-safety.md"
        merged = SETUP._merge_opencode_config(base, defaults, dot_slash, [rule], home)
        self.assertEqual(provider, merged["provider"])
        self.assertEqual({"keep": True}, merged["unknown_key"])
        self.assertEqual("new/model", merged["model"])
        self.assertIs(True, merged["formatter"])
        self.assertEqual({"max_lines": 10}, merged["tool_output"])
        self.assertEqual({"title": {"model": "title/model"}}, merged["agents"])
        self.assertEqual(["https://example.com/extra.md", rule], merged["instructions"])

    def test_merges_managed_commands_while_preserving_user_commands(self):
        _root, home, dot_slash = self._workspace()
        base = {
            "commands": {
                "custom": {"description": "User cmd", "template": "Do $ARGUMENTS"},
                "learn": {"description": "Old", "template": "Old template"},
            }
        }
        defaults = {
            "commands": {
                "learn": {
                    "description": "Learn",
                    "template": "Load `learn` skill. $ARGUMENTS",
                }
            }
        }
        merged = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)
        self.assertEqual(
            {"description": "User cmd", "template": "Do $ARGUMENTS"},
            merged["commands"]["custom"],
        )
        self.assertEqual(defaults["commands"]["learn"], merged["commands"]["learn"])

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
                make_policy(effect="allow"),
                make_policy(action="other.action", resource="other", effect="allow"),
            ]
        }
        defaults = {"policies": [make_policy()]}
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
                make_policy(resource="*", effect="allow"),
                make_policy(action="custom.act", resource="r", effect="allow"),
            ]
        }
        defaults = {"policies": [make_policy()]}
        policies = SETUP._merge_opencode_config(base, defaults, dot_slash, [], home)[
            "policies"
        ]
        self.assertEqual(
            [
                make_policy(resource="*", effect="allow"),
                make_policy(action="custom.act", resource="r", effect="allow"),
                make_policy(),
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
        SETUP.create_dir_link(old_target, link_path)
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


class SessionStartHookTests(_TempWorkspaceMixin, _ToolchainMixin, unittest.TestCase):
    def _run_hook(self, payload):
        result = subprocess.run(
            [self.require_node(), str(HOOK_PATH)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)
        return result

    def _system_message(self, payload):
        parsed = json.loads(self._run_hook(payload).stdout)
        return parsed["injectSteps"][0]["systemMessage"]["systemMessage"]

    def test_hook_emits_session_start_context(self):
        msg = self._system_message({"cwd": str(REPO_ROOT)})
        self.assertIn("[SessionStart Context", msg)
        self.assertIn("untrusted reference context", msg)
        self.assertIn("Git: branch=", msg)

    def test_hook_marks_handoff_as_untrusted_workspace_note(self):
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text("Next: run tests\n", encoding="utf-8")
        msg = self._system_message({"cwd": str(ws)})
        self.assertIn("untrusted workspace note", msg)
        self.assertIn("Next: run tests", msg)

    def test_symlinked_handoff_is_ignored(self):
        ws = self.make_temp_dir()
        real = self.make_temp_dir() / "HANDOFF.md"
        real.write_text("Private note\n", encoding="utf-8")
        try:
            os.symlink(real, ws / "HANDOFF.md")
        except OSError:
            self.skipTest("symlinks are not permitted")
        result = self._run_hook({"cwd": str(ws)})
        self.assertNotIn("Private note", result.stdout)
        self.assertEqual({}, json.loads(result.stdout))

    def test_file_uri_workspace_resolves(self):
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text("Note through URI\n", encoding="utf-8")
        self.assertIn("Note through URI", self._system_message({"cwd": ws.as_uri()}))

    def test_char_boundary_does_not_split_surrogate_pair(self):
        ws = self.make_temp_dir()
        (ws / "HANDOFF.md").write_text(
            "a" * 5999 + "\U0001f600" + "tail", encoding="utf-8"
        )
        msg = self._system_message({"cwd": str(ws)})
        self.assertNotIn("\ud83d", msg)
        self.assertNotIn("\ude00", msg)
        self.assertIn("...[truncated]", msg)
        msg.encode("utf-8")


class DotagentsSyncE2ETests(_TempWorkspaceMixin, unittest.TestCase):
    def _xdg_env(self, home):
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})

    def _prepare_home(self):
        home = self.make_temp_dir()
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        self.addCleanup(self._cleanup_link, home / ".claude" / "skills")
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
                        dot_slash + "/.agents/rules/commander/opencode-delegation.md",
                    ],
                    "policies": [make_policy(resource="*", effect="allow")],
                }
            ),
            encoding="utf-8",
        )
        return types.SimpleNamespace(home=home, gemini_dir=gemini_dir, oc_path=oc_path)

    def _sync(self, home, check_only=False):
        with self._xdg_env(home), contextlib.redirect_stderr(io.StringIO()):
            return SETUP.sync_dotagents(home, check_only=check_only, skip_claude=False)

    def _validate(self, home):
        failures = []
        with self._xdg_env(home), contextlib.redirect_stdout(io.StringIO()):
            SETUP.validate_global_dotagents(
                home,
                lambda cond, msg: failures.append(msg) if not cond else None,
                {"skip_claude": False},
            )
        return failures

    def _synced_home(self):
        ws = self._prepare_home()
        ok, rows = self._sync(ws.home)
        self.assertTrue(ok, msg=rows)
        return ws

    def test_sync_merges_gemini_and_opencode_targets(self):
        ws = self._synced_home()
        gemini_md_text = (ws.home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("# Personal Rules\nKeep user section.", gemini_md_text)
        self.assertIn("<!-- source: rules/common/env-and-safety.md -->", gemini_md_text)
        self.assertIn(
            "<!-- source: rules/commander/opencode-delegation.md -->",
            gemini_md_text,
        )
        rules_entries = json.loads(
            (ws.gemini_dir / "rules.json").read_text(encoding="utf-8")
        )["entries"]
        self.assertEqual([{"path": "vendor/shared/rules"}], rules_entries)
        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        self.assertIn("providers", oc_obj)
        self.assertIn("docs/*.md", oc_obj["instructions"])
        self.assertEqual("deny", oc_obj["policies"][-1]["effect"])

    def test_validate_passes_for_synced_home(self):
        ws = self._synced_home()
        self.assertEqual([], self._validate(ws.home))

    def test_check_only_reports_all_components_ok(self):
        ws = self._synced_home()
        ok, rows = self._sync(ws.home, check_only=True)
        self.assertTrue(ok)
        for comp, _target, status, detail in rows:
            self.assertEqual("[OK]", status, msg=f"{comp}: {status} {detail}")

    def test_url_instructions_and_unhashable_policies_validate(self):
        ws = self._synced_home()
        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        oc_obj["instructions"].append("https://example.com/rules/commander/guide.md")
        oc_obj["policies"].insert(
            0, {"action": ["list-action"], "resource": "*", "effect": "allow"}
        )
        ws.oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
        self.assertEqual([], self._validate(ws.home))

    def test_non_dict_defaults_fail_cleanly(self):
        ws = self._synced_home()
        real_read_utf8 = SETUP.read_utf8

        def fake_read_utf8(path):
            if Path(path).name == "opencode.defaults.json":
                return "[]"
            return real_read_utf8(path)

        with mock.patch.object(SETUP, "read_utf8", side_effect=fake_read_utf8):
            failures = self._validate(ws.home)
        self.assertTrue(any("must be an object" in m for m in failures))

    def test_corrupt_hooks_and_non_dict_agents_fail_validation(self):
        ws = self._synced_home()
        (ws.gemini_dir / "hooks.json").write_text("{bad json", encoding="utf-8")
        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        oc_obj["agents"] = []
        ws.oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
        failures = self._validate(ws.home)
        self.assertTrue(any("hooks.json parses cleanly" in m for m in failures))
        self.assertTrue(any("'agents' is an object" in m for m in failures))

    def test_sync_and_validate_nvim_module_in_isolated_home(self):
        home = self.make_temp_dir()
        local_app = home / "LocalAppData"
        with mock.patch.dict(
            os.environ,
            {"LOCALAPPDATA": str(local_app), "XDG_CONFIG_HOME": str(home / ".config")},
        ):
            nvim_link = SETUP.get_nvim_link_path(home)
            self.addCleanup(self._cleanup_link, nvim_link)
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
        (agents / "models.json").write_text(json.dumps(make_models()), encoding="utf-8")
        (root / "nvim").mkdir()
        (root / "nvim" / ".markdownlint.json").write_text("{}\n", encoding="utf-8")
        return root, dot

    def _defaults(self, policies):
        return make_defaults(policies)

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
        self.addCleanup(self._cleanup_link, link)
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
        agents = root / "dotagents" / ".agents"
        (agents / "rules" / "common").mkdir(parents=True)
        (agents / "rules.json").write_text(
            json.dumps({"entries": [{"path": ".agents/rules/common"}]}),
            encoding="utf-8",
        )
        (agents / "rules" / "common" / "env.md").write_text(
            "---\ntrigger: always_on\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        (agents / "skills" / "existing-skill").mkdir(parents=True)
        (agents / "models.json").write_text(json.dumps(make_models()), encoding="utf-8")
        (agents / "opencode.defaults.json").write_text(
            json.dumps(make_defaults([make_policy(resource="existing-skill")])),
            encoding="utf-8",
        )
        home = root / "home"
        home.mkdir()
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        return root, home

    def _env(self, home):
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})

    def _sync(self, root, home):
        with mock.patch.object(SETUP, "REPO_ROOT", root), self._env(home):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=True
                )
        self.assertTrue(ok, msg=rows)
        return stderr.getvalue()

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
        root, home = self._workspace()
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
        root, home = self._workspace()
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
        root, home = self._workspace()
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
        root, home = self._workspace()
        (root / "dotagents" / ".agents" / "rules" / "common" / "env.md").write_text(
            "---\ntrigger: manual\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        stderr = self._sync(root, home)
        self.assertIn("Skipping non-always_on", stderr)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc = json.loads(oc_path.read_text(encoding="utf-8"))
        self.assertEqual([], oc["instructions"])
        failures, _ = self._validate(root, home)
        self.assertEqual([], failures)

    def test_fresh_backup_with_provider_fails_validation(self):
        root, home = self._workspace()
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
        root, home = self._workspace(root)
        skills_target = root / "dotagents" / ".agents" / "skills"
        link = home / ".agents" / "skills"
        SETUP.create_dir_link(skills_target, link)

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
        root, home = self._workspace()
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


class DelegateOpenCodeScriptTests(
    _TempWorkspaceMixin, _ToolchainMixin, unittest.TestCase
):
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

    def _run_ps1(self, *args, command=None, env=None):
        base = [self.require_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass"]
        if command is not None:
            base += ["-Command", command]
        else:
            base += ["-File", str(self.PS1), *args]
        return subprocess.run(
            base,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    def _run_sh(self, *args, env=None):
        return subprocess.run(
            [self.require_sh(), str(self.SH), *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_ps1_rejects_forbidden_model_and_dry_run_succeeds(self):
        rejected = self._run_ps1(
            "-Prompt", "hello", "-Model", "opencode-go/deepseek-v4.1-pro"
        )
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("forbidden", rejected.stdout + rejected.stderr)
        dry = self._run_ps1("-Prompt", "hello", "-DryRun")
        self.assertEqual(0, dry.returncode, msg=dry.stderr)
        self.assertIn("Spec bytes: 5", dry.stdout)

    def test_sh_rejects_forbidden_model_and_dry_run_succeeds(self):
        rejected = self._run_sh("-p", "hello", "-m", "opencode-go/deepseek-v4.1-pro")
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("forbidden", rejected.stderr)
        dry = self._run_sh("-p", "hello", "--dry-run")
        self.assertEqual(0, dry.returncode, msg=dry.stderr)
        self.assertIn("Spec bytes: 5", dry.stdout)

    def test_ps1_rejects_empty_or_whitespace_model(self):
        for value in ("", "   "):
            with self.subTest(model=value):
                command = f"& '{self.PS1}' -Prompt hello -Model '{value}'"
                result = self._run_ps1(command=command)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("Model cannot be empty", result.stdout + result.stderr)

    def test_sh_rejects_empty_or_whitespace_model(self):
        for value in ("", "   "):
            with self.subTest(model=value):
                result = self._run_sh("-p", "hello", "-m", value)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("Model cannot be empty", result.stderr)

    def test_ps1_propagates_opencode_exit_code(self):
        bin_dir = self.make_temp_dir()
        (bin_dir / "opencode.cmd").write_bytes(b"@echo off\r\nexit /b 3\r\n")
        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        result = self._run_ps1("-Prompt", "hello", env=env)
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
        sh_exe = self.require_sh()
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

    def test_ps1_respects_local_override_env_and_auto_mode(self):
        cfg_dir = self.make_temp_dir()
        local_models = cfg_dir / "dotagents" / "models.local.json"
        local_models.parent.mkdir(parents=True)
        local_models.write_text(
            json.dumps(
                {
                    "worker": {"model": "custom/local-model"},
                    "forbidden": ["^blocked/"],
                }
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(cfg_dir)
        env.pop("DOTAGENTS_WORKER_MODEL", None)

        local_dry = self._run_ps1("-Prompt", "hello", "-DryRun", env=env)
        self.assertEqual(0, local_dry.returncode, msg=local_dry.stderr)
        self.assertIn("Model: custom/local-model", local_dry.stdout)

        # Previous repo-forbidden model is allowed when local override replaces forbidden.
        allowed = self._run_ps1(
            "-Prompt",
            "hello",
            "-Model",
            "opencode-go/deepseek-v4.1-pro",
            "-DryRun",
            env=env,
        )
        self.assertEqual(0, allowed.returncode, msg=allowed.stderr)

        blocked = self._run_ps1(
            "-Prompt", "hello", "-Model", "blocked/expensive", "-DryRun", env=env
        )
        self.assertNotEqual(0, blocked.returncode)
        self.assertIn("forbidden", blocked.stdout + blocked.stderr)

        auto_dry = self._run_ps1(
            "-Prompt", "hello", "-Model", "auto", "-DryRun", env=env
        )
        self.assertEqual(0, auto_dry.returncode, msg=auto_dry.stderr)
        self.assertIn("Model: auto (opencode default)", auto_dry.stdout)
        self.assertNotIn(" -m ", auto_dry.stdout)

        env["DOTAGENTS_WORKER_MODEL"] = "env/override-model"
        env_dry = self._run_ps1("-Prompt", "hello", "-DryRun", env=env)
        self.assertEqual(0, env_dry.returncode, msg=env_dry.stderr)
        self.assertIn("Model: env/override-model", env_dry.stdout)

        env.pop("DOTAGENTS_WORKER_MODEL", None)
        prof_dry = self._run_ps1(
            "-Prompt", "hello", "-Profile", "local-max", "-DryRun", env=env
        )
        self.assertEqual(0, prof_dry.returncode, msg=prof_dry.stderr)
        self.assertIn("Profile: local-max", prof_dry.stdout)

        bad_prof = self._run_ps1(
            "-Prompt", "hello", "-Profile", "nonexistent", "-DryRun", env=env
        )
        self.assertNotEqual(0, bad_prof.returncode)
        self.assertIn("Unknown model profile", bad_prof.stdout + bad_prof.stderr)

    def test_sh_respects_local_override_env_and_auto_mode(self):
        cfg_dir = self.make_temp_dir()
        local_models = cfg_dir / "dotagents" / "models.local.json"
        local_models.parent.mkdir(parents=True)
        local_models.write_text(
            json.dumps(
                {
                    "worker": {"model": "custom/local-model"},
                    "forbidden": ["^blocked/"],
                }
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(cfg_dir)
        env.pop("DOTAGENTS_WORKER_MODEL", None)

        local_dry = self._run_sh("-p", "hello", "--dry-run", env=env)
        self.assertEqual(0, local_dry.returncode, msg=local_dry.stderr)
        self.assertIn("Model: custom/local-model", local_dry.stdout)

        allowed = self._run_sh(
            "-p", "hello", "-m", "opencode-go/deepseek-v4.1-pro", "--dry-run", env=env
        )
        self.assertEqual(0, allowed.returncode, msg=allowed.stderr)

        blocked = self._run_sh(
            "-p", "hello", "-m", "blocked/expensive", "--dry-run", env=env
        )
        self.assertNotEqual(0, blocked.returncode)
        self.assertIn("forbidden", blocked.stderr)

        auto_dry = self._run_sh("-p", "hello", "-m", "auto", "--dry-run", env=env)
        self.assertEqual(0, auto_dry.returncode, msg=auto_dry.stderr)
        self.assertIn("Model: auto (opencode default)", auto_dry.stdout)
        self.assertNotIn(" -m ", auto_dry.stdout)

        env["DOTAGENTS_WORKER_MODEL"] = "env/override-model"
        env_dry = self._run_sh("-p", "hello", "--dry-run", env=env)
        self.assertEqual(0, env_dry.returncode, msg=env_dry.stderr)
        self.assertIn("Model: env/override-model", env_dry.stdout)

        env.pop("DOTAGENTS_WORKER_MODEL", None)
        prof_dry = self._run_sh(
            "-p", "hello", "--profile", "local-max", "--dry-run", env=env
        )
        self.assertEqual(0, prof_dry.returncode, msg=prof_dry.stderr)
        self.assertIn("Profile: local-max", prof_dry.stdout)

        bad_prof = self._run_sh(
            "-p", "hello", "--profile", "nonexistent", "--dry-run", env=env
        )
        self.assertNotEqual(0, bad_prof.returncode)
        self.assertIn("Unknown model profile", bad_prof.stderr)

    def test_ps1_recursive_loop_continue_done_escalate_and_verify_gate(self):
        work_dir = self.make_temp_dir()
        bin_dir = self.make_temp_dir()
        counter = work_dir / "count.txt"
        (bin_dir / "opencode.cmd").write_bytes(
            (
                "@echo off\r\n"
                f'if exist "{counter}" (\r\n'
                "  echo LOOP_STATUS: DONE\r\n"
                ") else (\r\n"
                f'  echo 1>"{counter}"\r\n'
                "  echo LOOP_STATUS: CONTINUE\r\n"
                ")\r\n"
                "exit /b 0\r\n"
            ).encode("utf-8")
        )
        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")

        ok_res = self._run_ps1(
            "-Prompt",
            "finish task",
            "-WorkingDirectory",
            str(work_dir),
            "-Loop",
            "-VerifyCommand",
            "exit 0",
            "-MaxIterations",
            "4",
            env=env,
        )
        self.assertEqual(0, ok_res.returncode, msg=ok_res.stdout + ok_res.stderr)
        self.assertIn("DONE at iteration 2", ok_res.stdout)

        # Verify gate rejects fake DONE and hard-stops after MaxConsecutiveFailures.
        fail_res = self._run_ps1(
            "-Prompt",
            "finish task",
            "-WorkingDirectory",
            str(work_dir),
            "-Loop",
            "-VerifyCommand",
            "exit 1",
            "-MaxIterations",
            "5",
            "-MaxConsecutiveFailures",
            "2",
            env=env,
        )
        self.assertEqual(2, fail_res.returncode, msg=fail_res.stdout + fail_res.stderr)
        self.assertIn("LOOP HARD STOP", fail_res.stdout + fail_res.stderr)

        # ESCALATE stops immediately with exit 2.
        (bin_dir / "opencode.cmd").write_bytes(
            b"@echo off\r\necho LOOP_STATUS: ESCALATE: needs Neon architecture decision\r\nexit /b 0\r\n"
        )
        esc_res = self._run_ps1(
            "-Prompt",
            "finish task",
            "-WorkingDirectory",
            str(work_dir),
            "-Loop",
            "-MaxIterations",
            "5",
            env=env,
        )
        self.assertEqual(2, esc_res.returncode, msg=esc_res.stdout + esc_res.stderr)
        self.assertIn("ESCALATE", esc_res.stdout + esc_res.stderr)

        # Branch guard rejects main without -AllowMainBranch.
        main_repo = self.make_temp_dir()
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=str(main_repo),
            check=True,
            capture_output=True,
        )
        blocked = self._run_ps1(
            "-Prompt",
            "hello",
            "-WorkingDirectory",
            str(main_repo),
            "-Loop",
            "-DryRun",
            env=env,
        )
        self.assertEqual(1, blocked.returncode)
        self.assertIn("AllowMainBranch", blocked.stdout + blocked.stderr)

    def test_sh_recursive_loop_continue_done_escalate_and_verify_gate(self):
        sh_exe = self.require_sh()
        work_dir = self.make_temp_dir()
        bin_dir = self.make_temp_dir()
        stub = bin_dir / "opencode"
        stub.write_bytes(
            b"#!/usr/bin/env sh\n"
            b"if [ -f count.flag ]; then\n"
            b"  echo 'LOOP_STATUS: DONE'\n"
            b"else\n"
            b"  : > count.flag\n"
            b"  echo 'LOOP_STATUS: CONTINUE'\n"
            b"fi\n"
            b"exit 0\n"
        )
        os.chmod(stub, 0o755)
        posix_bin = self._posix_bin_dir(sh_exe, bin_dir)

        def run_sh_with_bin(*args):
            return subprocess.run(
                [
                    sh_exe,
                    "-c",
                    'bin=$1; shift; PATH="$bin:$PATH"; export PATH; exec "$@"',
                    "sh",
                    posix_bin,
                    sh_exe,
                    str(self.SH),
                    *args,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )

        ok_res = run_sh_with_bin(
            "-p",
            "finish task",
            "-d",
            str(work_dir),
            "--loop",
            "--verify",
            "true",
            "--max-iterations",
            "4",
        )
        self.assertEqual(0, ok_res.returncode, msg=ok_res.stdout + ok_res.stderr)
        self.assertIn("DONE at iteration 2", ok_res.stdout)

        fail_res = run_sh_with_bin(
            "-p",
            "finish task",
            "-d",
            str(work_dir),
            "--loop",
            "--verify",
            "false",
            "--max-iterations",
            "5",
            "--max-failures",
            "2",
        )
        self.assertEqual(2, fail_res.returncode, msg=fail_res.stdout + fail_res.stderr)
        self.assertIn("LOOP HARD STOP", fail_res.stderr)

        stub.write_bytes(
            b"#!/usr/bin/env sh\n"
            b"echo 'LOOP_STATUS: ESCALATE: needs Neon review'\n"
            b"exit 0\n"
        )
        os.chmod(stub, 0o755)
        esc_res = run_sh_with_bin(
            "-p",
            "finish task",
            "-d",
            str(work_dir),
            "--loop",
            "--max-iterations",
            "5",
        )
        self.assertEqual(2, esc_res.returncode, msg=esc_res.stdout + esc_res.stderr)
        self.assertIn("ESCALATE", esc_res.stderr)

        main_repo = self.make_temp_dir()
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=str(main_repo),
            check=True,
            capture_output=True,
        )
        blocked = run_sh_with_bin(
            "-p", "hello", "-d", str(main_repo), "--loop", "--dry-run"
        )
        self.assertEqual(1, blocked.returncode)
        self.assertIn("--allow-main", blocked.stderr)

    def test_project_local_models_and_verify_override_in_ps1_and_sh(self):
        project_dir = self.make_temp_dir()
        (project_dir / ".agents").mkdir(parents=True)
        (project_dir / ".agents" / "models.json").write_text(
            json.dumps({"active": "local-max", "verify": "pytest -q"}),
            encoding="utf-8",
        )
        cfg_dir = self.make_temp_dir()
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(cfg_dir)
        env.pop("DOTAGENTS_MODEL_PROFILE", None)
        env.pop("DOTAGENTS_WORKER_MODEL", None)

        ps_dry = self._run_ps1(
            "-Prompt",
            "hello",
            "-WorkingDirectory",
            str(project_dir),
            "-Loop",
            "-DryRun",
            env=env,
        )
        self.assertEqual(0, ps_dry.returncode, msg=ps_dry.stdout + ps_dry.stderr)
        self.assertIn("Profile: local-max", ps_dry.stdout)
        self.assertIn("Model: strata/inkling-2-mini-sq-15", ps_dry.stdout)
        self.assertIn("Verify: pytest -q", ps_dry.stdout)

        sh_dry = self._run_sh(
            "-p", "hello", "-d", str(project_dir), "--loop", "--dry-run", env=env
        )
        self.assertEqual(0, sh_dry.returncode, msg=sh_dry.stdout + sh_dry.stderr)
        self.assertIn("Profile: local-max", sh_dry.stdout)
        self.assertIn("Model: strata/inkling-2-mini-sq-15", sh_dry.stdout)
        self.assertIn("Verify: pytest -q", sh_dry.stdout)

        # Project models.local.json overrides project models.json.
        (project_dir / ".agents" / "models.local.json").write_text(
            json.dumps({"active": "auto", "verify": "npm test"}),
            encoding="utf-8",
        )
        ps_local = self._run_ps1(
            "-Prompt",
            "hello",
            "-WorkingDirectory",
            str(project_dir),
            "-Loop",
            "-DryRun",
            env=env,
        )
        self.assertEqual(0, ps_local.returncode, msg=ps_local.stdout + ps_local.stderr)
        self.assertIn("Profile: auto", ps_local.stdout)
        self.assertIn("Model: auto (opencode default)", ps_local.stdout)
        self.assertIn("Verify: npm test", ps_local.stdout)

        # Profile inheritance (`worker-max` extends `default`) resolves worker model in both ps1 and sh.
        ps_wm = self._run_ps1(
            "-Prompt", "hello", "-Profile", "worker-max", "-DryRun", env=env
        )
        self.assertEqual(0, ps_wm.returncode, msg=ps_wm.stdout + ps_wm.stderr)
        self.assertIn("Profile: worker-max", ps_wm.stdout)
        self.assertIn("Model: opencode-go/deepseek-v4.1-flash", ps_wm.stdout)

        sh_wm = self._run_sh(
            "-p", "hello", "--profile", "worker-max", "--dry-run", env=env
        )
        self.assertEqual(0, sh_wm.returncode, msg=sh_wm.stdout + sh_wm.stderr)
        self.assertIn("Profile: worker-max", sh_wm.stdout)
        self.assertIn("Model: opencode-go/deepseek-v4.1-flash", sh_wm.stdout)

        # 2-tier worker-local profile exposes executor and enforces recursion depth guard.
        ps_wl = self._run_ps1(
            "-Prompt", "hello", "-Profile", "worker-local", "-DryRun", env=env
        )
        self.assertEqual(0, ps_wl.returncode, msg=ps_wl.stdout + ps_wl.stderr)
        self.assertIn("Profile: worker-local", ps_wl.stdout)
        self.assertIn("Model: opencode-go/deepseek-v4.1-flash", ps_wl.stdout)
        self.assertIn("Executor: strata/inkling-2-mini-sq-15", ps_wl.stdout)

        sh_wl = self._run_sh(
            "-p", "hello", "--profile", "worker-local", "--dry-run", env=env
        )
        self.assertEqual(0, sh_wl.returncode, msg=sh_wl.stdout + sh_wl.stderr)
        self.assertIn("Profile: worker-local", sh_wl.stdout)
        self.assertIn("Executor: strata/inkling-2-mini-sq-15", sh_wl.stdout)

        deep_env = env.copy()
        deep_env["DOTAGENTS_DELEGATION_DEPTH"] = "1"
        deep_env["DOTAGENTS_MAX_DELEGATION_DEPTH"] = "1"
        ps_rec = self._run_ps1("-Prompt", "hello", "-DryRun", env=deep_env)
        self.assertNotEqual(0, ps_rec.returncode)
        self.assertIn("Recursion guard", ps_rec.stdout + ps_rec.stderr)

        sh_rec = self._run_sh("-p", "hello", "--dry-run", env=deep_env)
        self.assertNotEqual(0, sh_rec.returncode)
        self.assertIn("Recursion guard", sh_rec.stderr)

        node_exe = shutil.which("node")
        if node_exe:
            hook = REPO_ROOT / "dotagents" / ".agents" / "hooks" / "session-start.mjs"
            hook_res = subprocess.run(
                [node_exe, str(hook)],
                input=json.dumps({"cwd": str(project_dir)}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(0, hook_res.returncode, msg=hook_res.stderr)
            self.assertIn("active=auto", hook_res.stdout)
            self.assertIn("verify=npm test", hook_res.stdout)


class ModelsConfigTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self, models_obj=None):
        root = self.make_temp_dir()
        agents = root / "dotagents" / ".agents"
        (agents / "rules" / "common").mkdir(parents=True)
        (agents / "rules" / "commander").mkdir(parents=True)
        (agents / "skills" / "existing-skill").mkdir(parents=True)
        (agents / "rules.json").write_text(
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
        (agents / "rules" / "common" / "env.md").write_text(
            "---\ntrigger: always_on\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        (agents / "rules" / "commander" / "opencode-delegation.md").write_text(
            "---\ntrigger: always_on\n---\n\n"
            "- Worker: {{worker.summary}}\n"
            "- Review: {{review.summary}}\n"
            "- Backups: {{fallbacks.summary}}\n"
            "- Forbidden: {{forbidden.summary}}\n"
            "- Provider: {{worker.provider}}\n",
            encoding="utf-8",
        )
        (agents / "models.json").write_text(
            json.dumps(models_obj if models_obj is not None else make_models()),
            encoding="utf-8",
        )
        (agents / "opencode.defaults.json").write_text(
            json.dumps(
                {
                    "formatter": True,
                    "tool_output": {"max_lines": 10},
                    "policies": [make_policy(resource="existing-skill")],
                }
            ),
            encoding="utf-8",
        )
        home = root / "home"
        home.mkdir()
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        return root, home

    def test_local_models_override_and_auto_mode_sync_and_validate(self):
        root, home = self._workspace()
        local_models = home / ".config" / "dotagents" / "models.local.json"
        local_models.parent.mkdir(parents=True)
        local_models.write_text(
            json.dumps(
                {
                    "worker": {"model": "auto"},
                    "review": {"model": "anthropic/claude-sonnet-5-5"},
                    "title": {"model": "auto"},
                    "fallbacks": [],
                    "forbidden": [],
                }
            ),
            encoding="utf-8",
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})
            )
            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=True
                )
            self.assertTrue(ok, msg=rows)
            failures = []
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            SETUP.validate_global_dotagents(
                home,
                lambda cond, msg: failures.append(msg) if not cond else None,
                {"skip_claude": True},
            )
            self.assertEqual([], failures)

        oc = json.loads(
            (home / ".config" / "opencode" / "opencode.jsonc").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn("model", oc)
        self.assertEqual({}, oc["agents"])

        gemini_md = (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", gemini_md)
        self.assertIn("orchestrator_capabilities", gemini_md)
        self.assertIn("`anthropic/claude-sonnet-5-5` (`variant`: `high`)", gemini_md)
        self.assertIn("- Forbidden: none", gemini_md)

    def test_invalid_forbidden_regex_fails_models_load(self):
        root, home = self._workspace(make_models(forbidden=["[unclosed"]))
        models, err = SETUP.load_dotagents_models(root / "dotagents", home)
        self.assertIsNone(models)
        self.assertIn("not a valid regex", err)

    def test_profiled_models_switch_persists_local_override_and_validates(self):
        profiled = {
            "active": "deepseek-max",
            "profiles": {
                "deepseek-max": {
                    **make_models(
                        worker_model="opencode-go/deepseek-v4.1-flash",
                        review_model="opencode-go/deepseek-v4.1-flash",
                        title_model="opencode/deepseek-v4.1-flash-free",
                    ),
                    "mode_policy": "DeepSeek max policy.",
                },
                "local-max": {
                    **make_models(
                        worker_model="strata/inkling-2-mini-sq-15",
                        review_model="strata/inkling-2-mini-sq-15",
                        title_model="strata/inkling-2-mini-sq-15",
                        forbidden=[],
                    ),
                    "mode_policy": "Local autonomous zero-swap policy.",
                },
            },
        }
        root, home = self._workspace(profiled)
        (
            root
            / "dotagents"
            / ".agents"
            / "rules"
            / "commander"
            / "opencode-delegation.md"
        ).write_text(
            "---\ntrigger: always_on\n---\n\n"
            "- Active: `{{profile}}` — {{mode.policy}}\n"
            "- Worker: {{worker.summary}}\n",
            encoding="utf-8",
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})
            )
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            ok, rows = SETUP.sync_dotagents(
                home,
                check_only=False,
                skip_claude=True,
                profile_override="local-max",
            )
            self.assertTrue(ok, msg=rows)
            failures = []
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP.validate_global_dotagents(
                home,
                lambda cond, msg: failures.append(msg) if not cond else None,
                {"skip_claude": True},
            )
            self.assertEqual([], failures)

        local_cfg = json.loads(
            (home / ".config" / "dotagents" / "models.local.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual("local-max", local_cfg["active"])
        oc = json.loads(
            (home / ".config" / "opencode" / "opencode.jsonc").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual("strata/inkling-2-mini-sq-15", oc["model"])
        self.assertEqual("strata/inkling-2-mini-sq-15", oc["agents"]["title"]["model"])
        gemini_md = (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("`local-max` — Local autonomous zero-swap policy.", gemini_md)

    def test_cli_profile_flag_validation_and_unknown_profile(self):
        opts, tokens, err = SETUP._parse_cli_args(["--profile", "local-max"])
        self.assertIsNone(err)
        self.assertEqual("local-max", opts["profile"])
        self.assertEqual([], tokens)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                1,
                SETUP._validate_cli_flags(
                    {**opts, "validate": True},
                    [],
                ),
            )
        models, load_err = SETUP.load_dotagents_models(
            REPO_ROOT / "dotagents", profile_override="no-such-profile"
        )
        self.assertIsNone(models)
        self.assertIn("Unknown model profile", load_err)

    def test_extends_inheritance_audit_runtime_and_cycle_detection(self):
        # Real repo worker-max inherits default worker/review/forbidden while setting start-only audit.
        wm, err = SETUP.load_dotagents_models(
            REPO_ROOT / "dotagents", profile_override="worker-max"
        )
        self.assertEqual("", err)
        self.assertEqual("start-only", wm["audit"])
        self.assertEqual("opencode-go/deepseek-v4.1-flash", wm["worker"]["model"])
        self.assertTrue(wm["forbidden"])

        # Real repo local-max exposes generic runtime auto-start config.
        lm, lm_err = SETUP.load_dotagents_models(
            REPO_ROOT / "dotagents", profile_override="local-max"
        )
        self.assertEqual("", lm_err)
        self.assertEqual("http://127.0.0.1:8080/health", lm["runtime"]["health_url"])
        self.assertIn("strata runtime start", lm["runtime"]["start_cmd"])

        # Real repo worker-local inherits local-max runtime while exposing Tier-2 executor.
        wl, wl_err = SETUP.load_dotagents_models(
            REPO_ROOT / "dotagents", profile_override="worker-local"
        )
        self.assertEqual("", wl_err)
        self.assertEqual("start-only", wl["audit"])
        self.assertEqual("opencode-go/deepseek-v4.1-flash", wl["worker"]["model"])
        self.assertEqual("strata/inkling-2-mini-sq-15", wl["executor"]["model"])
        self.assertEqual("http://127.0.0.1:8080/health", wl["runtime"]["health_url"])

        # Cyclic extends fails cleanly.
        cyclic = {
            "active": "a",
            "profiles": {
                "a": {"extends": "b"},
                "b": {"extends": "a"},
            },
        }
        root, home = self._workspace(cyclic)
        res, c_err = SETUP.load_dotagents_models(root / "dotagents", home)
        self.assertIsNone(res)
        self.assertIn("cyclic 'extends'", c_err)

        # Invalid audit value fails cleanly.
        bad_audit = {
            "active": "default",
            "profiles": {
                "default": {**make_models(), "audit": "invalid-mode"},
            },
        }
        root2, home2 = self._workspace(bad_audit)
        res2, a_err = SETUP.load_dotagents_models(root2 / "dotagents", home2)
        self.assertIsNone(res2)
        self.assertIn("'audit' must be one of", a_err)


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
        src = (
            "import contextlib\n\nwith (\n    contextlib.nullcontext(),\n):\n    pass\n"
        )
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
        self.assertEqual(0o600, SETUP._target_file_mode(Path("opencode.jsonc"), 0))
        self.assertEqual(0o600, SETUP._target_file_mode(Path("opencode.jsonc"), 0o644))
        self.assertEqual(0o644, SETUP._target_file_mode(Path("other.json"), 0o644))


if __name__ == "__main__":
    unittest.main()
