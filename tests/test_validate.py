"""Repository, docs/rules/skills, AST hygiene, Lua/StyLua, and global validation tests."""

import ast
import contextlib
import io
import json
import os
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._support import (
    REPO_ROOT,
    SETUP,
    _TempWorkspaceMixin,
    _proc_result,
)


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
            "xo" + "xb-" + "A" * 12,
            "xo" + "xp-" + "1234567890-" + "B" * 12,
            "ey" + "J" + "A" * 12 + "." + "B" * 12 + "." + "C" * 12,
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
            "xox-without-dash",
            "eyJnotajwt",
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


class MarkdownCodeAndLinkTests(unittest.TestCase):
    def test_strip_md_code_removes_single_and_multi_backtick_spans(self):
        text = (
            "keep ``[a](missing-a.md)`` and ```[b](missing-b.md)``` "
            "and `[c](missing-c.md)` but [keep](keep.md) stays"
        )
        stripped = SETUP._strip_md_code(text)
        for missing in ("missing-a.md", "missing-b.md", "missing-c.md"):
            self.assertNotIn(missing, stripped)
        self.assertIn("[keep](keep.md)", stripped)

    def test_md_link_re_supports_one_balanced_paren_level(self):
        match = SETUP.MD_LINK_RE.search("[doc](docs/guide_(v2).md)")
        self.assertIsNotNone(match)
        self.assertEqual("docs/guide_(v2).md", match.group(1))

    def test_md_link_re_keeps_urls_with_parentheses(self):
        match = SETUP.MD_LINK_RE.search("[wiki](https://example.com/Foo_(bar))")
        self.assertIsNotNone(match)
        self.assertEqual("https://example.com/Foo_(bar)", match.group(1))

    def test_md_link_re_has_no_catastrophic_backtracking_on_unclosed_link(self):
        import time

        start = time.monotonic()
        self.assertIsNone(SETUP.MD_LINK_RE.search("[x](" + "a" * 5000))
        self.assertIsNone(SETUP.MD_LINK_RE.search("[" * 16000 + "x](" + "a" * 16000))
        self.assertLess(time.monotonic() - start, 0.5)

    def test_validation_cache_cleans_up_and_prevents_mutation_bleed(self):
        dot_root = REPO_ROOT / "dotagents"
        cache = SETUP._begin_validation_cache([])
        try:
            self.assertIs(SETUP._VALIDATION_CACHE, cache)
            first, err1 = SETUP.load_dotagents_models(dot_root)
            self.assertEqual(err1, "")
            first["__mutated__"] = True
            second, err2 = SETUP.load_dotagents_models(dot_root)
            self.assertEqual(err2, "")
            self.assertNotIn("__mutated__", second)
        finally:
            SETUP._end_validation_cache()
        self.assertIsNone(SETUP._VALIDATION_CACHE)

    def test_validate_encodings_reuses_preloaded_raw_cache_without_rereading(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            setup_py = root / "setup.py"
            note_md = root / "note.md"
            setup_py.write_bytes(b"x = 1\n")
            note_md.write_bytes(b"# title\n")
            files = [setup_py, note_md]
            val_cache = SETUP._begin_validation_cache(files)
            expected_keys = set(val_cache.keys())
            try:
                orig_read_bytes = Path.read_bytes
                disk_reads = []

                def tracked_read_bytes(p):
                    disk_reads.append(p)
                    return orig_read_bytes(p)

                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
                    stack.enter_context(
                        mock.patch.object(SETUP, "_run_git", return_value=None)
                    )
                    stack.enter_context(
                        mock.patch.object(
                            Path,
                            "read_bytes",
                            autospec=True,
                            side_effect=tracked_read_bytes,
                        )
                    )
                    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                    SETUP._validate_encodings_and_git(
                        files, lambda cond, msg: None, raw_cache=val_cache
                    )
                self.assertEqual(set(val_cache.keys()), expected_keys)
                self.assertEqual(disk_reads, [])
            finally:
                SETUP._end_validation_cache()


class OcInstructionsValidationTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_realpath_inside_managed_root_is_treated_as_managed(self):
        root = self.make_temp_dir()
        home = root / "home"
        home.mkdir()
        managed = root / "repo" / "dotagents" / ".agents"
        rule = managed / "rules" / "agent-mode.md"
        rule.parent.mkdir(parents=True)
        rule.write_text("- rule\n", encoding="utf-8")
        generated = root / "repo" / "dotagents" / "generated"
        generated.mkdir()
        mode = generated / "opencode-mode.md"
        mode.write_text("# mode\n", encoding="utf-8")
        alias = home / "linked-rule.md"

        real_realpath = os.path.realpath

        def fake_realpath(path):
            if Path(path) == alias:
                return str(rule)
            return real_realpath(path)

        instructions = [
            SETUP.to_slash(rule),
            SETUP.to_slash(mode),
            SETUP.to_slash(alias),
        ]
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(SETUP.os.path, "realpath", side_effect=fake_realpath)
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_oc_instructions(
                lambda cond, msg: failures.append(msg) if not cond else None,
                home,
                {"instructions": instructions},
                instructions,
                "",
                [managed, generated],
            )
        self.assertTrue(
            any("linked-rule.md" in msg and "exists" in msg for msg in failures),
            failures,
        )


class GlobalValidationWarningTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self):
        return self.make_dotagents_workspace()

    def _sync(self, root, home):
        self.require_link_creation()
        with mock.patch.object(SETUP, "REPO_ROOT", root), self.xdg_env(home):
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
            stack.enter_context(self.xdg_env(home))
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

    def test_empty_always_on_common_rules_validates_cleanly(self):
        root, home = self._workspace()
        (root / "dotagents" / ".agents" / "rules" / "agent-mode.md").write_text(
            "---\ntrigger: manual\n---\n\n- Reply in Japanese.\n",
            encoding="utf-8",
        )
        stderr = self._sync(root, home)
        self.assertIn("Skipping non-always_on", stderr)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc = json.loads(oc_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [SETUP.to_slash(home / ".config" / SETUP.GENERATED_MODE_REL)],
            oc["instructions"],
        )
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

    def test_opencode_json_shadow_fails_validation(self):
        root, home = self._workspace()
        self._sync(root, home)
        oc_path = home / ".config" / "opencode" / "opencode.jsonc"
        oc_path.with_suffix(".json").write_text("{}\n", encoding="utf-8")
        failures, _ = self._validate(root, home)
        self.assertTrue(
            any("opencode.json" in m and "shadow" in m for m in failures), failures
        )

    def test_stale_managed_instruction_fails_validation(self):
        root, home = self._workspace()
        self._sync(root, home)
        rule = root / "dotagents" / ".agents" / "rules" / "agent-mode.md"
        rule.write_text(
            "---\ntrigger: manual\n---\n\n- Resolved manually.\n", encoding="utf-8"
        )
        failures, _ = self._validate(root, home)
        self.assertTrue(any("managed instruction" in m for m in failures), failures)


class RepoFilesFallbackTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_non_git_fallback_excludes_handoff(self):
        root = self.make_temp_dir()
        (root / "README.md").write_text("readme\n", encoding="utf-8")
        (root / ".handoff").mkdir()
        (root / ".handoff" / "session.md").write_text("handoff\n", encoding="utf-8")
        (root / ".reports").mkdir()
        (root / ".reports" / "wave-report.md").write_text("report\n", encoding="utf-8")
        (root / ".secrets").mkdir()
        (root / ".secrets" / "owner.pw").write_text("secret\n", encoding="utf-8")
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
        self.assertNotIn("session.md", files)
        self.assertNotIn("wave-report.md", files)
        self.assertNotIn("owner.pw", files)

    def test_git_listing_excludes_untracked_temp_and_metadata_files(self):
        root = self.make_temp_dir()
        names = (
            "keep.md",
            "notes.tmp",
            ".DS_Store",
            "Thumbs.db",
            ".handoff/session.md",
            ".HANDOFF/upper.md",
            ".reports/wave-report.md",
            ".Reports/mixed.md",
            ".secrets/owner.pw",
            ".Secrets/mixed.txt",
            "cache.pyc",
        )
        for name in names:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n", encoding="utf-8")
        listing = b"\x00".join(name.encode("utf-8") for name in names)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(
                mock.patch.object(SETUP, "STATE_FILE", root / ".dots.json")
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP, "_run_git", return_value=_proc_result(stdout=listing)
                )
            )
            files = {p.name for p in SETUP.get_repo_files()}
        self.assertEqual({"keep.md"}, files)


class RulesValidationTests(_TempWorkspaceMixin, unittest.TestCase):
    def _dot(self):
        dot = self.make_temp_dir() / "dotagents"
        rules = dot / ".agents" / "rules"
        rules.mkdir(parents=True)
        (rules / "base.md").write_text(
            "---\ntrigger: always_on\n---\n\n- base\n", encoding="utf-8"
        )
        return dot

    def _failures(self, dot):
        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_rules(
                dot, lambda cond, msg: failures.append(msg) if not cond else None
            )
        return failures

    def test_valid_rules_pass(self):
        self.assertEqual([], self._failures(self._dot()))

    def test_harness_terms_are_rejected(self):
        dot = self._dot()
        (dot / ".agents" / "rules" / "leak.md").write_text(
            "---\ntrigger: always_on\n---\n\n- call `delegate_task`\n",
            encoding="utf-8",
        )
        failures = self._failures(dot)
        self.assertTrue(
            any("no harness-specific terms" in m and "leak.md" in m for m in failures),
            failures,
        )

    def test_invalid_trigger_and_oversized_rule_fail(self):
        dot = self._dot()
        rules = dot / ".agents" / "rules"
        (rules / "bad-trigger.md").write_text(
            "---\ntrigger: sometimes\n---\n\n- body\n", encoding="utf-8"
        )
        (rules / "big.md").write_text(
            "---\ntrigger: always_on\n---\n\n"
            + "".join(f"- line {i}\n" for i in range(30)),
            encoding="utf-8",
        )
        failures = self._failures(dot)
        self.assertTrue(any("trigger is valid" in m for m in failures), failures)
        self.assertTrue(any("<= 25 lines" in m for m in failures), failures)

    def test_nested_rule_directories_are_scanned(self):
        dot = self._dot()
        nested = dot / ".agents" / "rules" / "project"
        nested.mkdir()
        (nested / "extra.md").write_text(
            "---\ntrigger: always_on\n---\n\n- extra\n", encoding="utf-8"
        )
        self.assertEqual([], self._failures(dot))

    def test_total_always_on_rule_bytes_limit_is_enforced(self):
        dot = self._dot()
        rules = dot / ".agents" / "rules"
        payload = "x" * 1650
        (rules / "a.md").write_text(
            f"---\ntrigger: always_on\n---\n\n{payload}\n", encoding="utf-8"
        )
        (rules / "b.md").write_text(
            f"---\ntrigger: always_on\n---\n\n{payload}\n", encoding="utf-8"
        )
        failures = self._failures(dot)
        self.assertTrue(
            any("Total always_on rules <= 3,200 bytes" in m for m in failures),
            failures,
        )
        (rules / "a.md").unlink()
        (rules / "manual.md").write_text(
            f"---\ntrigger: manual\n---\n\n{payload}\n", encoding="utf-8"
        )
        self.assertEqual([], self._failures(dot))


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

    def test_angle_bracket_link_with_spaces_resolves(self):
        root = self._make_repo()
        docs = root / "docs"
        docs.mkdir()
        (docs / "my file.md").write_text("# doc\n", encoding="utf-8")
        with open(root / "README.md", "a", encoding="utf-8", newline="\n") as f:
            f.write("[doc](<docs/my file.md>)\n[sec](<docs/my file.md#part>)\n")
        self.assertEqual([], self._failures(root))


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

    def test_dead_public_function_is_reported(self):
        failures = self._hygiene("def unused_pub():\n    return 1\n\n\nvalue = 2\n")
        self.assertTrue(
            any("function 'unused_pub' is used" in m for m in failures), failures
        )

    def test_test_files_may_keep_private_helpers(self):
        failures = self._hygiene("def _unused():\n    return 1\n", subdir="tests")
        self.assertFalse(any("private helper" in m for m in failures), failures)

    def test_test_files_still_enforce_function_length_limit(self):
        body = "\n".join(f"    x = {i}" for i in range(85))
        source = f"def huge():\n{body}\n    return x\n"
        failures = self._hygiene(source, subdir="tests")
        self.assertTrue(
            any("huge" in m and "< 80 lines" in m for m in failures), failures
        )

    def test_invalid_python_syntax_is_rejected(self):
        root = self.make_temp_dir()
        broken = root / "broken.py"
        broken.write_bytes(b"def broken(:\n    pass\n")
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(mock.patch.object(SETUP, "_run_git", return_value=None))
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value=None)
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_encodings_and_git(
                [broken], lambda cond, msg: failures.append(msg) if not cond else None
            )
        self.assertTrue(
            any("broken.py: syntax/encoding error" in m for m in failures), failures
        )

    def test_valid_python312_and_parenthesized_with_are_allowed(self):
        src = (
            '"""Example:\nwith (\n    multi\n):\n"""\n'
            "import contextlib\n\n"
            "with (\n"
            "    contextlib.nullcontext() as val,\n"
            "):\n"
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


class StyluaDiscoveryTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_find_stylua_falls_back_to_mason_bin(self):
        root = self.make_temp_dir()
        if SETUP.IS_WINDOWS:
            bin_dir = root / "nvim-data" / "mason" / "bin"
            exe = bin_dir / "stylua.cmd"
            env = {"LOCALAPPDATA": str(root), "XDG_DATA_HOME": ""}
        else:
            bin_dir = root / "nvim" / "mason" / "bin"
            exe = bin_dir / "stylua"
            env = {"XDG_DATA_HOME": str(root)}
        bin_dir.mkdir(parents=True)
        exe.write_text("dummy\n", encoding="utf-8")
        with mock.patch.object(SETUP.shutil, "which", return_value=None):
            with mock.patch.dict(os.environ, env):
                self.assertEqual(str(exe), SETUP._find_stylua())


class LuaValidationPreferenceTests(_TempWorkspaceMixin, unittest.TestCase):
    def _run_with(self, available):
        calls = []

        def fake_which(name):
            return available.get(name)

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _proc_result()

        with mock.patch.object(SETUP.shutil, "which", side_effect=fake_which):
            with mock.patch.object(SETUP.subprocess, "run", side_effect=fake_run):
                events = SETUP._validate_lua_files([Path("demo.lua")])
        return calls, events

    def test_prefers_luajit_over_nvim(self):
        calls, events = self._run_with(
            {"luajit": "/bin/luajit", "nvim": "/bin/nvim", "luac": "/bin/luac"}
        )
        self.assertEqual("/bin/luajit", calls[0][0])
        self.assertIn("luajit", events[0][2])

    def test_falls_back_to_nvim_then_luac(self):
        calls, events = self._run_with({"nvim": "/bin/nvim", "luac": "/bin/luac"})
        self.assertEqual("/bin/nvim", calls[0][0])
        self.assertIn("nvim", events[0][2])
        calls, events = self._run_with({"luac": "/bin/luac"})
        self.assertEqual(["/bin/luac", "-p", "demo.lua"], calls[0])
        self.assertIn("luac", events[0][2])


class AstHygieneGroupTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_facade_exports_key_symbols_in_all(self):
        for name in (
            "REPO_ROOT",
            "STATE_FILE",
            "MODULES",
            "MODULE_MAP",
            "IS_WINDOWS",
            "_run_git",
            "_read_windows_user_env",
            "_target_file_mode",
            "create_dir_link",
            "remove_link",
            "is_link_or_junction",
            "main",
            "shutil",
            "subprocess",
        ):
            self.assertIn(name, SETUP.__all__)

    def _hygiene(self, source, filename="sample.py"):
        root = self.make_temp_dir()
        target = root / filename
        target.write_text(source, encoding="utf-8", newline="\n")
        failures = []
        SETUP._check_python_ast_hygiene(
            target,
            ast.parse(source),
            lambda cond, msg: failures.append(msg) if not cond else None,
            source_text=source,
        )
        return failures

    def test_all_reexports_excuse_unused_imports(self):
        src = 'from math import sqrt\n\n__all__ = ["sqrt"]\n'
        self.assertEqual([], self._hygiene(src))

    def test_dotsetup_group_allows_cross_module_helper_usage(self):
        root = self.make_temp_dir()
        setup_py = root / "setup.py"
        setup_py.write_text(
            'from dotsetup.a import helper\n\n__all__ = ["helper"]\n',
            encoding="utf-8",
            newline="\n",
        )
        pkg = root / "dotsetup"
        pkg.mkdir()
        init_py = pkg / "__init__.py"
        init_py.write_text("", encoding="utf-8", newline="\n")
        mod_a = pkg / "a.py"
        mod_a.write_text(
            "def helper():\n    return 1\n", encoding="utf-8", newline="\n"
        )
        mod_b = pkg / "b.py"
        mod_b.write_text(
            "from .a import helper\n\nvalue = helper()\n",
            encoding="utf-8",
            newline="\n",
        )
        files = [setup_py, init_py, mod_a, mod_b]
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_python_files(
                files,
                setup_py,
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
        self.assertEqual([], failures)

    def test_dotsetup_group_flags_cross_file_duplicate_defs(self):
        root = self.make_temp_dir()
        setup_py = root / "setup.py"
        setup_py.write_text("", encoding="utf-8", newline="\n")
        pkg = root / "dotsetup"
        pkg.mkdir()
        init_py = pkg / "__init__.py"
        init_py.write_text("", encoding="utf-8", newline="\n")
        mod_a = pkg / "a.py"
        mod_a.write_text("def dup():\n    return 1\n", encoding="utf-8", newline="\n")
        mod_b = pkg / "b.py"
        mod_b.write_text("def dup():\n    return 2\n", encoding="utf-8", newline="\n")
        files = [setup_py, init_py, mod_a, mod_b]
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_python_files(
                files,
                setup_py,
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("duplicate top-level definition 'dup'" in m for m in failures),
            failures,
        )


class HandoffSecretScanTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_handoff_secret_is_flagged_but_remains_excluded(self):
        root = self.make_temp_dir()
        (root / ".handoff").mkdir()
        (root / ".handoff" / "session.md").write_text(
            "token " + "ghp_" + "A" * 24 + "\n", encoding="utf-8"
        )
        (root / ".reports").mkdir()
        (root / ".reports" / "wave-report.md").write_text(
            "token " + "ghp_" + "B" * 24 + "\n", encoding="utf-8"
        )
        (root / ".secrets").mkdir()
        (root / ".secrets" / "owner.pw").write_text(
            "token " + "ghp_" + "C" * 24 + "\n", encoding="utf-8"
        )
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP._validate_portability_and_secrets(
                    [],
                    lambda cond, msg: failures.append(msg) if not cond else None,
                )
        self.assertTrue(
            any(".handoff/session.md" in m and "secret" in m.lower() for m in failures),
            failures,
        )
        self.assertTrue(
            any(
                ".reports/wave-report.md" in m and "secret" in m.lower()
                for m in failures
            ),
            failures,
        )
        self.assertFalse(any(".secrets/" in m for m in failures), failures)

    def test_opencode_json_shadow_makes_check_fail(self):
        self.require_link_creation()
        root, home = self.make_dotagents_workspace()
        with self.dotagents_env(root, home):
            with self.captured_stdio():
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=True
                )
        self.assertTrue(ok, msg=rows)
        opencode_json = home / ".config" / "opencode" / "opencode.json"
        opencode_json.write_text("{}\n", encoding="utf-8")
        mod = SETUP.MODULE_MAP["dotagents"]
        result = self.run_main(
            ["--check"],
            root,
            [mod],
            state={"modules": ["dotagents"]},
            home=home,
            patch_root=True,
        )
        self.assertEqual(1, result.code)
        self.assertIn("[PENDING]", result.stdout)
        self.assertIn("opencode.json shadows", result.stdout)


class Wave2ReviewRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_sync_json_object_check_only_flags_permissive_sensitive_mode(self):
        root = self.make_temp_dir()
        path = root / "opencode.jsonc"
        desired = {"model": "demo/model"}
        path.write_text(json.dumps(desired, indent=2) + "\n", encoding="utf-8")
        state = {
            "exists": True,
            "has_bom": False,
            "obj": dict(desired),
            "error": None,
        }
        fake_stat = types.SimpleNamespace(st_mode=0o100644)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", False))
            stack.enter_context(
                mock.patch.object(SETUP.os, "stat", return_value=fake_stat)
            )
            mock_chmod = stack.enter_context(mock.patch.object(SETUP.os, "chmod"))
            row = SETUP.sync_json_object(
                "opencode", path, desired, state, check_only=True
            )
        self.assertEqual("[PENDING]", row[2])
        self.assertIn("0600", row[3])
        mock_chmod.assert_not_called()

    def test_formatting_lua_preserves_merged_opts_tables(self):
        fmt_path = SETUP.REPO_ROOT / "nvim" / "lua" / "plugins" / "formatting.lua"
        content = fmt_path.read_text(encoding="utf-8")
        self.assertIn("opts.formatters_by_ft = opts.formatters_by_ft or {}", content)
        self.assertIn("opts.formatters = opts.formatters or {}", content)
        self.assertNotIn("opts.formatters_by_ft = {", content)
        self.assertNotIn("opts.formatters = {", content)


class GitTrackedForbiddenPathsTests(unittest.TestCase):
    def test_flags_forbidden_tracked_paths_and_allows_templates(self):
        tracked = [
            "README.md",
            ".env.example",
            ".secrets/owner.pw",
            ".Secrets/mixed.txt",
            ".handoff/session.md",
            ".HANDOFF/upper.md",
            ".reports/wave-report.md",
            ".Reports/mixed.md",
            ".env",
            "sub/.env.local",
            ".env.prod.local",
            "keys/id_rsa",
            "keys/id_ed25519",
            "certs/server.pem",
            "certs/private.key",
        ]
        listing = b"\x00".join(p.encode("utf-8") for p in tracked)
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    SETUP, "_run_git", return_value=_proc_result(stdout=listing)
                )
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_git_tracked_forbidden_paths(
                lambda cond, msg: failures.append(msg) if not cond else None
            )
        expected_bad = tracked[2:]
        for bad in expected_bad:
            self.assertTrue(
                any(
                    bad in msg and "Forbidden tracked/staged" in msg for msg in failures
                ),
                (bad, failures),
            )
        self.assertFalse(any(".env.example" in msg for msg in failures), failures)
        self.assertFalse(any("README.md" in msg for msg in failures), failures)

    def test_skips_when_git_unavailable_and_reports_git_error(self):
        failures = []
        with mock.patch.object(SETUP, "_run_git", return_value=None):
            SETUP._validate_git_tracked_forbidden_paths(
                lambda cond, msg: failures.append(msg) if not cond else None,
                printer=lambda _m: None,
            )
        self.assertEqual([], failures)
        with mock.patch.object(
            SETUP, "_run_git", return_value=_proc_result(returncode=128, stderr=b"boom")
        ):
            SETUP._validate_git_tracked_forbidden_paths(
                lambda cond, msg: failures.append(msg) if not cond else None,
                printer=lambda _m: None,
            )
        self.assertTrue(
            any("git ls-files -z --cached failed" in m for m in failures), failures
        )


if __name__ == "__main__":
    unittest.main()
