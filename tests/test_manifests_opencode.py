"""JSONC, manifest schema, OpenCode/Gemini sync, and MCP/model config tests."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._support import (
    REPO_ROOT,
    SETUP,
    _TempWorkspaceMixin,
    make_defaults,
    make_mcp,
    make_models,
)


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


class MergeOpencodeConfigTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self):
        root = self.make_temp_dir()
        home = root / "home"
        home.mkdir()
        return root, home, SETUP.to_slash(REPO_ROOT / "dotagents")

    def _merge(self, base, defaults, desired, roots, home, models=None):
        return SETUP._merge_opencode_config(
            base, defaults, desired, roots, home, models=models
        )

    def test_preserves_provider_and_user_keys_while_applying_defaults(self):
        _root, home, dot_slash = self._workspace()
        provider = {"custom": {"apiKey": "placeholder"}}
        base = {
            "provider": provider,
            "model": "old/model",
            "unknown_key": {"keep": True},
            "instructions": ["https://example.com/extra.md"],
        }
        defaults = make_defaults(model="new/model")
        rule = dot_slash + "/.agents/rules/env-and-safety.md"
        merged = self._merge(
            base,
            defaults,
            [rule],
            [Path(dot_slash) / ".agents"],
            home,
        )
        self.assertEqual(provider, merged["provider"])
        self.assertEqual({"keep": True}, merged["unknown_key"])
        self.assertEqual("old/model", merged["model"])
        self.assertIs(True, merged["formatter"])
        self.assertEqual({"max_lines": 10}, merged["tool_output"])
        self.assertEqual({"title": {"model": "title/model"}}, merged["agents"])
        self.assertEqual(["https://example.com/extra.md", rule], merged["instructions"])

    def test_merges_managed_commands_while_preserving_user_commands(self):
        _root, home, _dot_slash = self._workspace()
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
        merged = self._merge(base, defaults, [], [], home)
        self.assertEqual(
            {"description": "User cmd", "template": "Do $ARGUMENTS"},
            merged["commands"]["custom"],
        )
        self.assertEqual(defaults["commands"]["learn"], merged["commands"]["learn"])

    def test_stale_managed_paths_are_dropped(self):
        root, home, dot_slash = self._workspace()
        old_rule = root / "third-party" / ".agents" / "rules" / "commander" / "x.md"
        old_rule.parent.mkdir(parents=True)
        old_rule.write_text("# old\n", encoding="utf-8")
        generated = root / "generated" / "opencode-mode.md"
        generated.parent.mkdir()
        generated.write_text("# mode\n", encoding="utf-8")
        canonical = dot_slash + "/.agents/rules/agent-mode.md"
        merged = self._merge(
            {"instructions": [str(old_rule), str(generated), "vendor/notes.md"]},
            {},
            [canonical],
            [old_rule.parent, generated.parent],
            home,
        )
        self.assertEqual(["vendor/notes.md", canonical], merged["instructions"])

    def test_relative_and_external_instructions_are_preserved(self):
        _root, home, dot_slash = self._workspace()
        base = {
            "instructions": [
                ".agents/rules/custom.md",
                "myproj/.agents/rules/agent-mode.md",
            ]
        }
        canonical = dot_slash + "/.agents/rules/agent-mode.md"
        merged = self._merge(base, {}, [canonical], [Path(dot_slash) / ".agents"], home)
        self.assertEqual(
            [
                ".agents/rules/custom.md",
                "myproj/.agents/rules/agent-mode.md",
                canonical,
            ],
            merged["instructions"],
        )

    def test_instructions_are_deduplicated_case_insensitively_on_windows(self):
        _root, home, _dot_slash = self._workspace()
        base = {
            "instructions": [
                "https://Example.com/Guide.md",
                "https://example.com/guide.md",
            ]
        }
        with mock.patch.object(SETUP, "IS_WINDOWS", True):
            merged = self._merge(base, {}, [], [], home)
        self.assertEqual(["https://Example.com/Guide.md"], merged["instructions"])

    def test_models_override_provider_model_and_title(self):
        _root, home, _dot_slash = self._workspace()
        base = {"agents": {"title": {"model": "stale/model"}}}
        models = make_models(worker_model="demo/worker", title_model="demo/title")
        merged = self._merge(base, {}, [], [], home, models=models)
        self.assertEqual("demo/worker", merged["model"])
        self.assertEqual("demo/title", merged["agents"]["title"]["model"])

        auto = make_models(worker_model="auto", title_model="auto")
        merged_auto = self._merge(
            {"model": "old/model", "agents": {"title": {"model": "old"}}},
            {},
            [],
            [],
            home,
            models=auto,
        )
        self.assertNotIn("model", merged_auto)
        self.assertNotIn("agents", merged_auto)


class DotagentsSyncE2ETests(_TempWorkspaceMixin, unittest.TestCase):
    def _prepare_home(self):
        home = self.make_temp_dir()
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        self.addCleanup(self._cleanup_link, home / ".claude" / "skills")
        env = self.xdg_env(home)
        env.start()
        self.addCleanup(env.stop)
        dot_slash = SETUP.to_slash(REPO_ROOT / "dotagents")
        oc_path = SETUP.get_opencode_config_path(home)
        oc_path.parent.mkdir(parents=True, exist_ok=True)
        oc_path.write_text(
            json.dumps(
                {
                    "providers": {"custom": {"name": "Custom"}},
                    "instructions": [
                        "docs/*.md",
                        dot_slash + "/.agents/rules/commander/opencode-delegation.md",
                    ],
                    "policies": [
                        {"action": "skill.use", "resource": "*", "effect": "allow"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        return types.SimpleNamespace(home=home, oc_path=oc_path)

    def _sync(self, home, check_only=False):
        self.require_link_creation()
        with self.xdg_env(home), contextlib.redirect_stderr(io.StringIO()):
            return SETUP.sync_dotagents(home, check_only=check_only, skip_claude=False)

    def _validate(self, home):
        failures = []
        with self.xdg_env(home), contextlib.redirect_stdout(io.StringIO()):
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

    def test_sync_writes_rules_and_generated_mode(self):
        ws = self._synced_home()
        mode_path = SETUP.get_generated_mode_path(ws.home)
        self.assertTrue(mode_path.is_file())
        raw_mode = mode_path.read_bytes()
        self.assertFalse(raw_mode.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw_mode)
        mode_text = raw_mode.decode("utf-8")
        self.assertIn("- **Mode policy**:", mode_text)
        self.assertIn("- **Worker slot**:", mode_text)
        self.assertNotIn("## Routing", mode_text)
        self.assertNotIn("- **Executor slot**:", mode_text)
        self.assertNotIn("- **Local runtime**:", mode_text)

        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        self.assertIn("providers", oc_obj)
        self.assertEqual(
            [{"action": "skill.use", "resource": "*", "effect": "allow"}],
            oc_obj["policies"],
        )
        rule_paths = [
            SETUP.to_slash(p)
            for p in SETUP.load_opencode_rule_paths(REPO_ROOT / "dotagents")[0]
        ]
        self.assertEqual(
            ["docs/*.md"] + rule_paths + [SETUP.to_slash(mode_path)],
            oc_obj["instructions"],
        )
        self.assertFalse(
            any("rules/commander" in x for x in oc_obj["instructions"]), oc_obj
        )

    def test_validate_passes_for_synced_home(self):
        ws = self._synced_home()
        self.assertEqual([], self._validate(ws.home))

    def test_check_only_reports_all_components_ok(self):
        ws = self._synced_home()
        ok, rows = self._sync(ws.home, check_only=True)
        self.assertTrue(ok)
        for comp, _target, status, detail in rows:
            self.assertEqual("[OK]", status, msg=f"{comp}: {status} {detail}")

    def test_url_instructions_validate(self):
        ws = self._synced_home()
        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        oc_obj["instructions"].append("https://example.com/guide.md")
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

    def test_corrupt_opencode_and_non_dict_agents_fail_validation(self):
        ws = self._synced_home()
        oc_obj = json.loads(ws.oc_path.read_text(encoding="utf-8"))
        oc_obj["agents"] = []
        ws.oc_path.write_text(json.dumps(oc_obj), encoding="utf-8")
        failures = self._validate(ws.home)
        self.assertTrue(any("'agents' is an object" in m for m in failures))
        ws.oc_path.write_text("{bad json", encoding="utf-8")
        failures = self._validate(ws.home)
        self.assertTrue(any("parses cleanly" in m for m in failures))

    def test_generated_mode_drift_and_bom_fail_validation(self):
        ws = self._synced_home()
        mode_path = SETUP.get_generated_mode_path(ws.home)
        mode_path.write_bytes(b"\xef\xbb\xbfstale\n")
        failures = self._validate(ws.home)
        self.assertTrue(any("has no BOM" in m for m in failures), failures)
        self.assertTrue(
            any("matches resolved models.json" in m for m in failures), failures
        )

    def test_sync_and_validate_nvim_module_in_isolated_home(self):
        self.require_link_creation()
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


class GeminiInstructionsTests(_TempWorkspaceMixin, unittest.TestCase):
    def _sync(self, root, home):
        self.require_link_creation()
        with self.dotagents_env(root, home):
            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=True
                )
        self.assertTrue(ok, msg=rows)
        return rows

    def _validate(self, root, home):
        failures = []
        with self.dotagents_env(root, home):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP.validate_global_dotagents(
                    home,
                    lambda cond, msg: failures.append(msg) if not cond else None,
                    {"skip_claude": True},
                )
        return failures

    def test_gemini_instructions_skipped_without_gemini_dir(self):
        root, home = self.make_dotagents_workspace()
        self._sync(root, home)
        self.assertFalse((home / ".gemini" / "GEMINI.md").exists())

    def test_gemini_legacy_block_is_replaced_and_custom_text_preserved(self):
        root, home = self.make_dotagents_workspace()
        gemini_path = SETUP.get_gemini_instructions_path(home)
        gemini_path.parent.mkdir()
        gemini_path.write_text(
            "# Custom\n\nabove\n\n"
            "<!-- dotagents:start (old) -->\nlegacy\n<!-- dotagents:end -->\n\n"
            "below\n",
            encoding="utf-8",
        )
        self._sync(root, home)
        text = gemini_path.read_text(encoding="utf-8")
        self.assertIn("# Custom", text)
        self.assertIn("above", text)
        self.assertIn("below", text)
        self.assertNotIn("legacy", text)
        self.assertIn("- Resolve the mode first.", text)
        self.assertIn(SETUP.MANAGED_BLOCK_START, text)
        self.assertIn(SETUP.MANAGED_BLOCK_END, text)
        self.assertGreater(text.index("below"), text.index(SETUP.MANAGED_BLOCK_END))
        self.assertEqual([], self._validate(root, home))

    def test_duplicate_managed_blocks_fail_validation(self):
        root, home = self.make_dotagents_workspace()
        gemini_path = SETUP.get_gemini_instructions_path(home)
        gemini_path.parent.mkdir()
        gemini_path.write_text("# Custom\n", encoding="utf-8")
        self._sync(root, home)
        text = gemini_path.read_text(encoding="utf-8")
        duplicate = text[text.index(SETUP.MANAGED_BLOCK_START) :]
        gemini_path.write_text(text + "\n" + duplicate, encoding="utf-8")
        failures = self._validate(root, home)
        self.assertTrue(
            any("managed block matches SSOT" in m for m in failures), failures
        )


class ManifestStructureTests(_TempWorkspaceMixin, unittest.TestCase):
    def _root(self):
        root, _home = self.make_dotagents_workspace()
        (root / "nvim").mkdir()
        (root / "nvim" / ".markdownlint.json").write_text("{}\n", encoding="utf-8")
        return root, root / "dotagents"

    def _failures(self, root, dot):
        failures = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            SETUP._validate_manifests(
                dot, lambda cond, msg: failures.append(msg) if not cond else None
            )
        return failures

    def test_valid_structure_passes(self):
        root, dot = self._root()
        self.assertEqual([], self._failures(root, dot))

    def test_rules_manifest_is_rejected(self):
        root, dot = self._root()
        (dot / ".agents" / "rules.json").write_text("{}", encoding="utf-8")
        self.assertTrue(
            any("No rules.json manifest" in m for m in self._failures(root, dot))
        )

    def test_policies_and_hooks_are_rejected(self):
        root, dot = self._root()
        defaults = make_defaults()
        defaults["policies"] = [
            {"action": "skill.use", "resource": "existing-skill", "effect": "deny"}
        ]
        (dot / ".agents" / "opencode.defaults.json").write_text(
            json.dumps(defaults), encoding="utf-8"
        )
        (dot / ".agents" / "hooks").mkdir()
        failures = self._failures(root, dot)
        self.assertTrue(any("no skill deny policies" in m for m in failures), failures)
        self.assertTrue(any("No hooks directory" in m for m in failures), failures)

    def test_missing_mcp_manifest_is_rejected(self):
        root, dot = self._root()
        (dot / ".agents" / "mcp.json").unlink()
        failures = self._failures(root, dot)
        self.assertTrue(
            any("Local MCP manifest exists" in m for m in failures), failures
        )


class RuleLoaderTests(_TempWorkspaceMixin, unittest.TestCase):
    def _write_rule(self, path, trigger, body="- body"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntrigger: {trigger}\n---\n\n{body}\n", encoding="utf-8")

    def test_only_always_on_rules_are_selected_recursively(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        rules = dot / ".agents" / "rules"
        self._write_rule(rules / "always.md", "always_on")
        self._write_rule(rules / "manual.md", "manual")
        self._write_rule(rules / "nested" / "deep.md", "always_on")
        paths, skipped, err = SETUP.load_opencode_rule_paths(dot)
        self.assertEqual("", err)
        self.assertEqual({"always.md", "deep.md"}, {Path(p).name for p in paths})
        self.assertEqual({"manual.md"}, {Path(p).name for p in skipped})

    def test_missing_frontmatter_fails_cleanly(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        rules = dot / ".agents" / "rules"
        rules.mkdir(parents=True)
        (rules / "bad.md").write_text("no frontmatter\n", encoding="utf-8")
        paths, _skipped, err = SETUP.load_opencode_rule_paths(dot)
        self.assertEqual([], paths)
        self.assertIn("Missing YAML frontmatter", err)


class ModelsConfigTests(_TempWorkspaceMixin, unittest.TestCase):
    def _workspace(self, models_obj=None, mcp_obj=None):
        return self.make_dotagents_workspace(models_obj, mcp_obj)

    def _sync(self, root, home):
        self.require_link_creation()
        with mock.patch.object(SETUP, "REPO_ROOT", root), self.xdg_env(home):
            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(
                    home, check_only=False, skip_claude=True
                )
        self.assertTrue(ok, msg=rows)
        return rows

    def _validate(self, root, home):
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root), self.xdg_env(home):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP.validate_global_dotagents(
                    home,
                    lambda cond, msg: failures.append(msg) if not cond else None,
                    {"skip_claude": True},
                )
        return failures

    def _oc_path(self, home):
        return home / ".config" / "opencode" / "opencode.jsonc"

    def _read_json(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path, obj):
        path.write_text(json.dumps(obj), encoding="utf-8")

    def _mcp_env(self):
        return {
            "TEST_DEMO_MCP_TOKEN": "token",
            "TEST_DEMO_MCP_URL": "https://example.test",
        }

    def test_default_models_only_ignore_local_models_file(self):
        repo_models, repo_err = SETUP.load_dotagents_models(REPO_ROOT / "dotagents")
        self.assertEqual("", repo_err)
        self.assertEqual(
            "opencode-go/deepseek-v4.1-flash", repo_models["worker"]["model"]
        )
        self.assertEqual(
            "opencode/deepseek-v4.1-flash-free", repo_models["fallbacks"][0]
        )
        self.assertEqual("high", repo_models["review"]["variant"])

        root, home = self._workspace()
        legacy = home / ".config" / "dotagents" / "local-mode-models.template.json"
        legacy.parent.mkdir(parents=True)
        self._write_json(legacy, {"review": {"variant": "medium"}})
        self._sync(root, home)
        mode_text = (home / ".config" / SETUP.GENERATED_MODE_REL).read_text(
            encoding="utf-8"
        )
        self.assertIn("variant `high`", mode_text)
        self.assertNotIn("medium", mode_text)

    def test_models_schema_requires_all_slots_and_rejects_legacy_keys(self):
        models_obj = make_models()
        models_obj.pop("worker")
        models_obj.pop("fallbacks")
        root, _home = self._workspace(models_obj)
        models, err = SETUP.load_dotagents_models(root / "dotagents")
        self.assertIsNone(models)
        self.assertIn("missing 'worker'", err)
        self.assertIn("missing 'fallbacks'", err)

        models_obj = make_models()
        models_obj["active"] = "default"
        root, _home = self._workspace(models_obj)
        models, err = SETUP.load_dotagents_models(root / "dotagents")
        self.assertIsNone(models)
        self.assertIn("unknown key(s): active", err)

        models_obj = make_models()
        models_obj["worker"]["unknown"] = True
        root, _home = self._workspace(models_obj)
        models, err = SETUP.load_dotagents_models(root / "dotagents")
        self.assertIsNone(models)
        self.assertIn("'worker' has unknown field(s): unknown", err)

    def test_invalid_forbidden_regex_fails_models_load(self):
        root, _home = self._workspace(make_models(forbidden=["[unclosed"]))
        models, err = SETUP.load_dotagents_models(root / "dotagents")
        self.assertIsNone(models)
        self.assertIn("not a valid regex", err)

    def test_repo_mcp_manifest_loads_and_validates(self):
        mcp, err = SETUP.load_dotagents_mcp(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        for name in (
            "rustxng",
            "playwright",
            "codebase-memory-mcp",
        ):
            self.assertIn(name, mcp)
        for old in (
            "mcp-searxng",
            "chrome-devtools",
            "context7",
            "serena",
        ):
            self.assertNotIn(old, mcp)

    def test_mcp_manifest_rejects_non_object_and_malformed_servers(self):
        root, _home = self._workspace()
        mcp_path = root / "dotagents" / ".agents" / "mcp.json"
        mcp_path.write_text("[]", encoding="utf-8")
        mcp, err = SETUP.load_dotagents_mcp(root / "dotagents")
        self.assertIsNone(mcp)
        self.assertIn("must be a JSON object", err)

        cases = {
            "both-transports": {"command": "npx", "url": "https://example.test/mcp"},
            "no-transport": {"args": ["-y"]},
            "bad-requires-env": {"command": "npx", "requires_env": ["1BAD"]},
            "empty-requires-env": {"command": "npx", "requires_env": [""]},
            "stdio-headers": {
                "command": "npx",
                "headers": {"Authorization": "Bearer x"},
            },
            "remote-env": {"url": "https://example.test/mcp", "env": {"A": "b"}},
            "remote-args": {"url": "https://example.test/mcp", "args": ["-y"]},
            "enabled-not-bool": {"command": "npx", "enabled": "yes"},
            "unknown-key": {"command": "npx", "bogus": True},
            "empty-command": {"command": ""},
            "empty-url": {"url": "  "},
            "args-not-strings": {"command": "npx", "args": [1]},
            "bad-headers": {"url": "https://example.test/mcp", "headers": {"A": 1}},
        }
        for name, spec in cases.items():
            with self.subTest(case=name):
                root, _home = self._workspace(mcp_obj={"demo": spec})
                mcp, err = SETUP.load_dotagents_mcp(root / "dotagents")
                self.assertIsNone(mcp)
                self.assertIn("'demo'", err)

    def test_requires_env_gating_selects_active_servers(self):
        token = {"TEST_DEMO_MCP_TOKEN": "token"}
        active, managed = SETUP._resolve_active_mcp_servers(make_mcp(), token)
        self.assertEqual(["demo-local"], list(active))
        self.assertEqual(["demo-local", "demo-remote"], managed)

        both = dict(token, TEST_DEMO_MCP_URL="https://example.test")
        active, _managed = SETUP._resolve_active_mcp_servers(make_mcp(), both)
        self.assertEqual({"demo-local", "demo-remote"}, set(active))

        blank = {
            "TEST_DEMO_MCP_TOKEN": "  ",
            "TEST_DEMO_MCP_URL": "https://example.test",
        }
        active, _managed = SETUP._resolve_active_mcp_servers(make_mcp(), blank)
        self.assertEqual(set(), set(active))

        disabled = make_mcp()
        disabled["demo-local"]["enabled"] = False
        active, managed = SETUP._resolve_active_mcp_servers(disabled, token)
        self.assertNotIn("demo-local", active)
        self.assertIn("demo-local", managed)

    def test_opencode_mcp_sync_converts_env_syntax(self):
        base = {
            "mcp": {
                "demo-local": {"type": "local", "command": ["stale"], "enabled": True},
                "demo-remote": {"type": "remote", "url": "stale", "enabled": True},
                "user-server": {
                    "type": "local",
                    "command": ["keep"],
                    "enabled": True,
                },
            }
        }
        with mock.patch.dict(os.environ, self._mcp_env()):
            merged = SETUP._merge_opencode_config(
                base, {}, [], [], None, mcp=make_mcp()
            )
        servers = merged["mcp"]
        self.assertEqual(["keep"], servers["user-server"]["command"])
        local = servers["demo-local"]
        self.assertEqual("local", local["type"])
        self.assertIs(True, local["enabled"])
        exe, args = SETUP._resolve_stdio_command("npx", ["-y", "demo-mcp@latest"])
        self.assertEqual([exe] + args, local["command"])
        self.assertEqual({"DEMO_MCP_MODE": "read-only"}, local["environment"])
        remote = servers["demo-remote"]
        self.assertEqual("remote", remote["type"])
        self.assertEqual("{env:TEST_DEMO_MCP_URL}/mcp", remote["url"])
        self.assertEqual(
            {"Authorization": "Bearer {env:TEST_DEMO_MCP_TOKEN}"},
            remote["headers"],
        )

    def test_opencode_mcp_sync_removes_inactive_managed_servers(self):
        base = {
            "mcp": {
                "demo-local": {"type": "local", "command": ["stale"], "enabled": True},
                "demo-remote": {"type": "remote", "url": "stale", "enabled": True},
            }
        }
        with mock.patch.dict(os.environ, {}, clear=True):
            merged = SETUP._merge_opencode_config(
                base, {}, [], [], None, mcp=make_mcp()
            )
        self.assertNotIn("mcp", merged)

    def test_gemini_settings_merge_preserves_security_and_env_syntax(self):
        base = {
            "security": {"auth": "selected"},
            "mcpServers": {"user": {"command": "keep"}, "demo-local": {"x": 1}},
        }
        with mock.patch.dict(os.environ, self._mcp_env()):
            merged = SETUP._merge_gemini_settings_mcp(base, make_mcp())
        self.assertEqual({"auth": "selected"}, merged["security"])
        servers = merged["mcpServers"]
        self.assertEqual({"command": "keep"}, servers["user"])
        exe, args = SETUP._resolve_stdio_command("npx", ["-y", "demo-mcp@latest"])
        self.assertEqual(
            {"command": exe, "args": args, "env": {"DEMO_MCP_MODE": "read-only"}},
            servers["demo-local"],
        )
        self.assertEqual(
            {
                "httpUrl": "${TEST_DEMO_MCP_URL}/mcp",
                "headers": {"Authorization": "Bearer ${TEST_DEMO_MCP_TOKEN}"},
            },
            servers["demo-remote"],
        )

    def test_gemini_mcp_config_skips_header_remote_and_keeps_stdio(self):
        base = {"mcpServers": {"user": {"url": "https://keep.test/mcp"}}}
        with mock.patch.dict(os.environ, self._mcp_env()):
            merged = SETUP._merge_gemini_mcp_config(base, make_mcp())
        servers = merged["mcpServers"]
        self.assertEqual({"url": "https://keep.test/mcp"}, servers["user"])
        self.assertNotIn("demo-remote", servers)
        exe, args = SETUP._resolve_stdio_command("npx", ["-y", "demo-mcp@latest"])
        self.assertEqual(
            {"command": exe, "args": args, "env": {"DEMO_MCP_MODE": "read-only"}},
            servers["demo-local"],
        )

    def test_gemini_mcp_sync_handles_empty_config_file_and_validates(self):
        root, home = self._workspace()
        (home / ".gemini" / "config").mkdir(parents=True)
        settings = SETUP.get_gemini_settings_path(home)
        self._write_json(settings, {"security": {"auth": "selected"}})
        config = SETUP.get_gemini_mcp_config_path(home)
        config.write_bytes(b"")
        with mock.patch.dict(os.environ, self._mcp_env()):
            self._sync(root, home)
            self.assertEqual([], self._validate(root, home))
        settings_obj = self._read_json(settings)
        self.assertEqual({"auth": "selected"}, settings_obj["security"])
        self.assertIn("demo-local", settings_obj["mcpServers"])
        self.assertIn("demo-remote", settings_obj["mcpServers"])
        config_obj = self._read_json(config)
        self.assertIn("demo-local", config_obj["mcpServers"])
        self.assertNotIn("demo-remote", config_obj["mcpServers"])

    def test_validate_detects_opencode_mcp_drift(self):
        root, home = self._workspace()
        with mock.patch.dict(os.environ, self._mcp_env()):
            self._sync(root, home)
            self.assertEqual([], self._validate(root, home))
            oc_path = self._oc_path(home)
            oc = self._read_json(oc_path)
            oc["mcp"]["demo-local"]["command"] = ["stale"]
            self._write_json(oc_path, oc)
            failures = self._validate(root, home)
        self.assertTrue(any("'mcp' matches" in m for m in failures), failures)

    def test_validate_detects_gemini_mcp_drift(self):
        root, home = self._workspace()
        (home / ".gemini" / "config").mkdir(parents=True)
        with mock.patch.dict(os.environ, self._mcp_env()):
            self._sync(root, home)
            self.assertEqual([], self._validate(root, home))
            settings = SETUP.get_gemini_settings_path(home)
            obj = self._read_json(settings)
            obj["mcpServers"].pop("demo-local")
            self._write_json(settings, obj)
            failures = self._validate(root, home)
        self.assertTrue(
            any("Gemini MCP settings 'mcpServers' matches" in m for m in failures),
            failures,
        )


class McpSyncErrorPropagationTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_invalid_mcp_json_fails_sync_dotagents_without_gemini_dir(self):
        root, home = self.make_dotagents_workspace()
        (root / "dotagents" / ".agents" / "mcp.json").write_text(
            "[]\n", encoding="utf-8"
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(SETUP, "REPO_ROOT", root))
            stack.enter_context(self.xdg_env(home))
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
        self.assertFalse(ok)
        self.assertTrue(
            any(r[0] == "OpenCode instructions" and r[2] == "[ERROR]" for r in rows),
            rows,
        )
        self.assertEqual(
            ["mcp.json 's' 'requires_env[0]' must be an environment variable name"],
            SETUP._validate_mcp_schema(
                {"s": {"command": "node", "requires_env": ["BAD\n"]}}, "mcp.json"
            ),
        )

    def test_secret_patterns_and_backup_symlink_mode(self):
        # Construct test tokens dynamically so test_setup.py does not trip its own scanner.
        samples = [
            "ASIA" + "1234567890ABCDEF",
            "glpat-" + "a" * 22,
            "gab_" + "b" * 24,
            "gabo_" + "c" * 24,
            "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----",
        ]
        for s in samples:
            self.assertTrue(
                any(pat.search(s) for pat in SETUP.SECRET_PATTERNS),
                f"SECRET_PATTERNS missed {s}",
            )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            secret_target = root / "opencode.jsonc"
            secret_target.write_text("{}\n", encoding="utf-8")
            alias_link = root / "alias.txt"
            captured = []
            orig_tfm = SETUP._target_file_mode

            def spy_tfm(path, existing_mode=None, orig_path=None):
                captured.append((path, existing_mode, orig_path))
                return orig_tfm(path, existing_mode, orig_path=orig_path)

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(SETUP, "IS_WINDOWS", False))
                stack.enter_context(
                    mock.patch.object(
                        SETUP.os.path, "realpath", return_value=str(secret_target)
                    )
                )
                stack.enter_context(
                    mock.patch.object(SETUP, "_target_file_mode", side_effect=spy_tfm)
                )
                mock_chmod = stack.enter_context(mock.patch.object(SETUP.os, "chmod"))
                alias_link.write_text("{}\n", encoding="utf-8")
                bak = SETUP.backup_file_copy(alias_link)
                self.assertTrue(bak.is_file())
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0][0], secret_target)
                self.assertEqual(captured[0][2], alias_link)
                mock_chmod.assert_called_once_with(bak, 0o600)

    def test_nvim_init_enforces_buffer_local_formatoptions_and_indent(self):
        nvim_exe = shutil.which("nvim")
        if not nvim_exe:
            self.skipTest("nvim not found in PATH")
        init_lua = REPO_ROOT / "nvim" / "init.lua"
        lua_check = (
            "local cases = { "
            "{ ft = 'lua', et = true }, "
            "{ ft = 'python', et = true }, "
            "{ ft = 'go', et = false }, "
            "}; "
            "for _, c in ipairs(cases) do "
            "vim.cmd('enew'); "
            "vim.bo.filetype = c.ft; "
            "assert(not vim.bo.formatoptions:find('[cro]'), c.ft .. ' formatoptions=' .. vim.bo.formatoptions); "
            "assert(vim.bo.expandtab == c.et, c.ft .. ' expandtab=' .. tostring(vim.bo.expandtab)); "
            "assert(vim.bo.tabstop == 2 and vim.bo.shiftwidth == 2, c.ft .. ' indent mismatch'); "
            "end"
        )
        res = subprocess.run(
            [
                nvim_exe,
                "--headless",
                "-u",
                str(init_lua),
                "+lua " + lua_check,
                "+qa!",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(
            res.returncode,
            0,
            f"headless nvim FileType check failed:\nstdout={res.stdout}\nstderr={res.stderr}",
        )


class ManagedBlockMergeTests(unittest.TestCase):
    def test_merge_managed_block_normalizes_lone_cr(self):
        block = (
            SETUP.MANAGED_BLOCK_START
            + "\n\nnew body\n"
            + SETUP.MANAGED_BLOCK_END
            + "\n"
        )
        old_block = (
            SETUP.MANAGED_BLOCK_START
            + "\n\nold body\n"
            + SETUP.MANAGED_BLOCK_END
            + "\n"
        )
        merged = SETUP._merge_managed_block(
            "before\rline\n" + old_block + "after\rline\n", block
        )
        self.assertNotIn("\r", merged)
        self.assertEqual("before\nline\n" + block + "after\nline\n", merged)


class DefaultsLoaderTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_load_dotagents_defaults_valid_cached_and_errors(self):
        root = self.make_temp_dir()
        dot = root / "dotagents"
        agents = dot / ".agents"
        agents.mkdir(parents=True)
        path = agents / "opencode.defaults.json"
        path.write_text(json.dumps(make_defaults()), encoding="utf-8")
        data, err = SETUP.load_dotagents_defaults(dot)
        self.assertEqual("", err)
        self.assertEqual("demo/model", data["model"])

        SETUP._begin_validation_cache([])
        try:
            first, err1 = SETUP.load_dotagents_defaults(dot)
            self.assertEqual("", err1)
            first["model"] = "mutated"
            second, err2 = SETUP.load_dotagents_defaults(dot)
            self.assertEqual("", err2)
            self.assertEqual("demo/model", second["model"])
        finally:
            SETUP._end_validation_cache()

        path.write_text("[]\n", encoding="utf-8")
        data, err = SETUP.load_dotagents_defaults(dot)
        self.assertIsNone(data)
        self.assertIn("must be an object", err)
        path.write_text("{bad\n", encoding="utf-8")
        data, err = SETUP.load_dotagents_defaults(dot)
        self.assertIsNone(data)
        self.assertIn("Invalid JSON", err)
        path.unlink()
        data, err = SETUP.load_dotagents_defaults(dot)
        self.assertIsNone(data)
        self.assertIn("Missing defaults manifest", err)


class ClaudeSyncTests(_TempWorkspaceMixin, unittest.TestCase):
    def _sync(self, root, home, *, check_only=False, skip_claude=False):
        self.require_link_creation()
        with self.dotagents_env(root, home):
            with contextlib.redirect_stderr(io.StringIO()):
                return SETUP.sync_dotagents(
                    home, check_only=check_only, skip_claude=skip_claude
                )

    def _validate(self, root, home, *, skip_claude=False):
        failures = []
        with self.dotagents_env(root, home):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP.validate_global_dotagents(
                    home,
                    lambda cond, msg: failures.append(msg) if not cond else None,
                    {"skip_claude": skip_claude},
                )
        return failures

    def test_claude_sync_creates_instructions_and_settings_and_validates(self):
        root, home = self.make_dotagents_workspace()
        ok, rows = self._sync(root, home, skip_claude=False)
        self.assertTrue(ok, msg=rows)
        cl_md = SETUP.get_claude_instructions_path(home)
        cl_settings = SETUP.get_claude_settings_path(home)
        self.assertTrue(cl_md.is_file())
        self.assertTrue(cl_settings.is_file())
        self.assertIn(SETUP.MANAGED_BLOCK_START, cl_md.read_text(encoding="utf-8"))
        settings = json.loads(cl_settings.read_text(encoding="utf-8"))
        self.assertEqual(
            list(SETUP.CLAUDE_MANAGED_DENY_RULES), settings["permissions"]["deny"]
        )
        self.assertNotIn("Read(.env.example)", settings["permissions"]["deny"])
        self.assertEqual([], self._validate(root, home, skip_claude=False))
        ok_chk, rows_chk = self._sync(root, home, check_only=True, skip_claude=False)
        self.assertTrue(ok_chk, msg=rows_chk)
        self.assertTrue(
            all(r[2] == "[OK]" for r in rows_chk if "Claude" in r[0]), rows_chk
        )

    def test_claude_preserves_custom_instructions_and_detects_duplicate_block(self):
        root, home = self.make_dotagents_workspace()
        cl_md = SETUP.get_claude_instructions_path(home)
        cl_md.parent.mkdir(parents=True)
        cl_md.write_text(
            "# User Header\n\n"
            "<!-- dotagents:start (old) -->\nold body\n<!-- dotagents:end -->\n\n"
            "footer note\n",
            encoding="utf-8",
        )
        ok, rows = self._sync(root, home)
        self.assertTrue(ok, msg=rows)
        text = cl_md.read_text(encoding="utf-8")
        self.assertIn("# User Header", text)
        self.assertIn("footer note", text)
        self.assertNotIn("old body", text)
        self.assertEqual([], self._validate(root, home))
        dup = text[text.index(SETUP.MANAGED_BLOCK_START) :]
        cl_md.write_text(text + "\n" + dup, encoding="utf-8")
        failures = self._validate(root, home)
        self.assertTrue(
            any("Claude global instructions managed block" in m for m in failures),
            failures,
        )

    def test_claude_settings_merge_preserves_existing_keys_and_custom_rules(self):
        base = {
            "env": {"DEMO": "1"},
            "hooks": {"PreToolUse": []},
            "model": "custom-model",
            "statusLine": {"type": "command", "command": "echo ok"},
            "permissions": {
                "allow": ["Read(.env.example)"],
                "ask": ["Bash"],
                "defaultMode": "default",
                "deny": ["Read(.env)", "WebFetch"],
            },
        }
        merged = SETUP._merge_claude_settings(base)
        for key in ("env", "hooks", "model", "statusLine"):
            self.assertEqual(base[key], merged[key])
        self.assertEqual(["Read(.env.example)"], merged["permissions"]["allow"])
        self.assertEqual(["Bash"], merged["permissions"]["ask"])
        self.assertEqual("default", merged["permissions"]["defaultMode"])
        deny = merged["permissions"]["deny"]
        self.assertEqual(deny.count("Read(.env)"), 1)
        self.assertIn("WebFetch", deny)
        for rule in SETUP.CLAUDE_MANAGED_DENY_RULES:
            self.assertIn(rule, deny)

    def test_claude_settings_rejects_invalid_schema_without_overwriting(self):
        for bad in (
            {"permissions": None},
            {"permissions": "oops"},
            {"permissions": {"deny": None}},
            {"permissions": {"deny": "oops"}},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    SETUP._merge_claude_settings(bad)
        root, home = self.make_dotagents_workspace()
        cl_settings = SETUP.get_claude_settings_path(home)
        cl_settings.parent.mkdir(parents=True)
        raw_bad = json.dumps({"permissions": {"deny": "invalid"}}) + "\n"
        cl_settings.write_text(raw_bad, encoding="utf-8")
        ok, rows = self._sync(root, home, skip_claude=False)
        self.assertFalse(ok)
        self.assertTrue(
            any(r[0] == "Claude settings" and r[2] == "[ERROR]" for r in rows), rows
        )
        self.assertEqual(raw_bad, cl_settings.read_text(encoding="utf-8"))
        failures = self._validate(root, home, skip_claude=False)
        self.assertTrue(
            any("Claude settings schema is valid" in m for m in failures), failures
        )

    def test_skip_claude_skips_all_three_claude_targets(self):
        root, home = self.make_dotagents_workspace()
        ok, rows = self._sync(root, home, skip_claude=True)
        self.assertTrue(ok, msg=rows)
        self.assertFalse((home / ".claude").exists())
        self.assertFalse(any("Claude" in r[0] for r in rows), rows)
        self.assertEqual([], self._validate(root, home, skip_claude=True))


if __name__ == "__main__":
    unittest.main()
