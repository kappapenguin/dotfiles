"""Unit tests for the single-file setup.py CLI (Python 3.8+, stdlib only)."""

import contextlib
import importlib.util
import io
import json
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


class RepositoryScanPatternTests(unittest.TestCase):
    def test_portability_pattern_matches_constructed_machine_paths(self):
        win_path = "C:" + "\\" + "Users" + "\\" + "alice" + "\\notes.txt"
        posix_path = "/" + "home" + "/" + "alice/notes.txt"
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(win_path))
        self.assertIsNotNone(SETUP.PORTABILITY_PATH_RE.search(posix_path))
        self.assertIsNone(SETUP.PORTABILITY_PATH_RE.search("dotagents/.agents/skills"))

    def test_secret_patterns_match_constructed_tokens(self):
        samples = ["gh" + "p_" + "A" * 24, "github" + "_pat_" + "B" * 20, "s" + "k-" + "C" * 24, "AK" + "IA" + "D" * 16, "-----BEGIN " + "RSA PRIVATE KEY-----"]
        for sample in samples:
            with self.subTest(sample=sample[:8]):
                self.assertTrue(any(p.search(sample) for p in SETUP.SECRET_PATTERNS))
        self.assertFalse(any(p.search("ordinary documentation text") for p in SETUP.SECRET_PATTERNS))


class SessionStartHookTests(unittest.TestCase):
    def test_hook_emits_session_start_context(self):
        node_exe = shutil.which("node")
        if not node_exe:
            self.skipTest("node is not in PATH")
        result = subprocess.run([node_exe, str(HOOK_PATH)], input=json.dumps({"cwd": str(REPO_ROOT)}), capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, result.returncode, msg=result.stderr)
        msg = json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("[SessionStart Context]", msg)
        self.assertIn("Git: branch=", msg)


if __name__ == "__main__":
    unittest.main()
