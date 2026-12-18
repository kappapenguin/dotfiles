"""Unit tests for the setup.py facade / dotsetup package CLI (Python 3.12+, stdlib only)."""

import ast
import contextlib
import errno
import http.client
import http.server
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_PATH = REPO_ROOT / "setup.py"
_UNSET = object()


def load_setup_module():
    spec = importlib.util.spec_from_file_location("setup_under_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SETUP = load_setup_module()


def make_defaults(model="demo/model"):
    return {
        "model": model,
        "formatter": True,
        "tool_output": {"max_lines": 10},
        "agents": {"title": {"model": "title/model"}},
        "commands": {
            "learn": {"description": "Learn", "template": "Load `learn`. $ARGUMENTS"}
        },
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


def make_mcp():
    return {
        "demo-local": {
            "command": "npx",
            "args": ["-y", "demo-mcp@latest"],
            "env": {"DEMO_MCP_MODE": "read-only"},
            "requires_env": ["TEST_DEMO_MCP_TOKEN"],
        },
        "demo-remote": {
            "url": "${TEST_DEMO_MCP_URL}/mcp",
            "headers": {"Authorization": "Bearer ${TEST_DEMO_MCP_TOKEN}"},
            "requires_env": ["TEST_DEMO_MCP_URL", "TEST_DEMO_MCP_TOKEN"],
        },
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


_LINK_DENIED_WINERRORS = (5, 1314)


def _link_permission_denied(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if getattr(exc, "winerror", None) in _LINK_DENIED_WINERRORS:
        return True
    return getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM)


def create_dir_link_or_skip(test, target, link_path):
    try:
        SETUP.create_dir_link(target, link_path)
    except OSError as exc:
        cause = exc.__cause__
        if _link_permission_denied(exc) and (
            cause is None or _link_permission_denied(cause)
        ):
            test.skipTest(f"OS/user cannot create junction or symlink: {exc}")
        raise


def symlink_or_skip(test, target, link_path):
    try:
        os.symlink(target, link_path)
    except OSError as exc:
        if _link_permission_denied(exc):
            test.skipTest(f"OS/user cannot create symlink: {exc}")
        raise


class _TempWorkspaceMixin:
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("XDG_DATA_HOME", None)
        reg_patch = mock.patch.object(SETUP, "_read_windows_user_env", return_value={})
        reg_patch.start()
        self.addCleanup(reg_patch.stop)

    def make_temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def xdg_env(self, home):
        return mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")})

    @contextlib.contextmanager
    def dotagents_env(self, root, home):
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            with self.xdg_env(home):
                yield

    @contextlib.contextmanager
    def captured_stdio(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            yield stdout, stderr

    def make_dotagents_workspace(self, models_obj=None, mcp_obj=None):
        base = self.make_temp_dir()
        root = base / "repo"
        home = base / "home"
        root.mkdir()
        home.mkdir()
        agents = root / "dotagents" / ".agents"
        (agents / "rules").mkdir(parents=True)
        (agents / "rules" / "agent-mode.md").write_text(
            "---\ntrigger: always_on\n---\n\n- Resolve the mode first.\n",
            encoding="utf-8",
        )
        (agents / "skills" / "existing-skill").mkdir(parents=True)
        (agents / "models.json").write_text(
            json.dumps(models_obj if models_obj is not None else make_models()),
            encoding="utf-8",
        )
        (agents / "mcp.json").write_text(
            json.dumps(mcp_obj if mcp_obj is not None else make_mcp()),
            encoding="utf-8",
        )
        (agents / "opencode.defaults.json").write_text(
            json.dumps(make_defaults()), encoding="utf-8"
        )
        self.addCleanup(self._cleanup_link, home / ".agents" / "skills")
        self.addCleanup(self._cleanup_link, home / ".claude" / "skills")
        return root, home

    def _cleanup_link(self, path):
        if SETUP.is_link_or_junction(path) or os.path.lexists(path):
            try:
                SETUP.remove_link(path)
            except OSError:
                pass

    def require_link_creation(self):
        probe = self.make_temp_dir()
        target, link_path = probe / "target", probe / "link"
        target.mkdir()
        create_dir_link_or_skip(self, target, link_path)
        self._cleanup_link(link_path)

    def _enter_run_main_patches(
        self,
        stack,
        root,
        state_path,
        home,
        which,
        run_git,
        run_subprocess,
        mods,
        patch_root,
    ):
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
            side = (
                {"side_effect": run_git}
                if callable(run_git)
                else {"return_value": run_git}
            )
            stack.enter_context(mock.patch.object(SETUP, "_run_git", **side))
        if run_subprocess is not _UNSET:
            stack.enter_context(
                mock.patch.object(SETUP.subprocess, "run", side_effect=run_subprocess)
            )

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
            self._enter_run_main_patches(
                stack,
                root,
                state_path,
                home,
                which,
                run_git,
                run_subprocess,
                mods,
                patch_root,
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
    def require_sh(self):
        sh_exe = SETUP.find_posix_sh()
        if not sh_exe:
            self.skipTest("POSIX sh is not available")
        return sh_exe


class _LocalStubHandler(http.server.BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(b'{"loaded": true}', "application/json")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = (
            b'data: {"choices":[{"delta":{"content":"hi"}}],'
            b'"usage":{"completion_tokens":2}}\n\n'
            b"data: [DONE]\n\n"
        )
        self._send(body, "text/event-stream")

    def log_message(self, format, *args):
        pass


@contextlib.contextmanager
def local_http_host():
    server = http.server.HTTPServer(("127.0.0.1", 0), _LocalStubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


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

    def test_git_listing_excludes_untracked_temp_and_metadata_files(self):
        root = self.make_temp_dir()
        names = (
            "keep.md",
            "notes.tmp",
            ".DS_Store",
            "Thumbs.db",
            ".handoff/session.md",
            ".reports/wave-report.md",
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


class LocalModeTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_local_models_manifest_validates_and_rejects_bad_types(self):
        dot_root = REPO_ROOT / "dotagents"
        obj, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        self.assertIsInstance(obj, dict)
        self.assertEqual("basalt", obj["runtime"]["engine"])
        bad = json.loads(json.dumps(obj))
        bad["orchestrator"]["num_ctx"] = True
        bad["orchestrator"]["reasoning_effort"] = "turbo"
        bad["worker"]["model"] = "opencode-go/deepseek-v4.1-flash"
        bad["runtime"]["api_host"] = "http://remote.example:8080"
        bad["runtime"]["ollama_host"] = "http://remote.example:11434"
        bad["forbidden"] = ["[unclosed"]
        errs = SETUP._validate_local_models_schema(
            bad, "local-mode-models.template.json"
        )
        self.assertTrue(any("num_ctx" in e for e in errs))
        self.assertTrue(any("reasoning_effort" in e for e in errs))
        self.assertTrue(any("local provider prefix" in e for e in errs))
        self.assertTrue(any("api_host" in e and "loopback URL" in e for e in errs))
        self.assertTrue(any("ollama_host" in e and "loopback URL" in e for e in errs))
        self.assertTrue(any("valid regex" in e for e in errs))

    def _build_repo_local_config(self):
        dot_root = REPO_ROOT / "dotagents"
        local_models, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        prompts, perr = SETUP.load_dotagents_local_prompts(dot_root)
        self.assertEqual("", perr)
        base_oc = {
            "provider": {
                "ollama": {
                    "options": {"baseURL": "http://localhost:11434/v1"},
                    "models": {},
                },
                "opencode-go": {"options": {"baseURL": "https://cloud.example/v1"}},
            },
            "mcp": {"chrome-devtools": {"type": "local", "enabled": True}},
        }
        cfg = SETUP._build_local_opencode_config(
            base_oc,
            local_models,
            prompts,
            ["rules/a.md", "generated/opencode-local-mode.md"],
        )
        return cfg

    def test_build_local_opencode_config_blocks_cloud_and_mcp(self):
        cfg = self._build_repo_local_config()
        self.assertFalse(cfg["autoupdate"])
        self.assertEqual(["basalt"], cfg["enabled_providers"])
        self.assertIn(
            {"action": "websearch", "resource": "*", "effect": "deny"},
            cfg["permissions"],
        )
        basalt_prov = cfg["provider"]["basalt"]
        self.assertEqual("http://127.0.0.1:8080/v1", basalt_prov["options"]["baseURL"])
        self.assertEqual("@ai-sdk/openai-compatible", basalt_prov["npm"])
        fast_m = basalt_prov["models"]["local-qwen4-fast"]
        coder_m = basalt_prov["models"]["local-qwen4-coder"]
        reviewer_m = basalt_prov["models"]["local-qwen4-reviewer"]
        title_m = basalt_prov["models"]["local-qwen4-title"]
        self.assertEqual("qwen4-35b-a3b", fast_m["id"])
        self.assertEqual("reasoning_content", fast_m["compatibility"]["reasoningField"])
        self.assertEqual("low", fast_m["options"]["reasoningEffort"])
        self.assertEqual("high", coder_m["options"]["reasoningEffort"])
        self.assertEqual("high", reviewer_m["options"]["reasoningEffort"])
        self.assertEqual("none", title_m["options"]["reasoningEffort"])
        self.assertEqual("Qwen4 (Thinking)", fast_m["name"])
        self.assertEqual("Qwen4 (No Thinking)", title_m["name"])
        self.assertEqual(131072, coder_m["limit"]["context"])
        self.assertEqual(4096, fast_m["limit"]["output"])
        self.assertEqual(16384, coder_m["limit"]["output"])
        self.assertEqual(8192, reviewer_m["limit"]["output"])
        self.assertEqual(16384, title_m["limit"]["context"])
        self.assertEqual(64, title_m["limit"]["output"])
        self.assertEqual(
            {
                "chrome-devtools": {
                    "type": "local",
                    "enabled": False,
                    "command": ["true"],
                }
            },
            cfg["mcp"],
        )
        self.assertEqual("local-orchestrator", cfg["default_agent"])
        self.assertEqual("basalt/local-qwen4-fast", cfg["model"])
        self.assertEqual("basalt/local-qwen4-title", cfg["small_model"])
        self.assertEqual(False, cfg["compaction"]["background"])
        self.assertNotIn("opencode-go", cfg["provider"])

    def test_local_opencode_enables_only_allowlisted_mcp_servers(self):
        dot_root = REPO_ROOT / "dotagents"
        local_models, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        prompts, perr = SETUP.load_dotagents_local_prompts(dot_root)
        self.assertEqual("", perr)
        base_oc = {
            "mcp": {
                "rustxng": {"type": "local", "command": ["rustxng", "mcp"]},
                "playwright": {"type": "local", "command": ["y"]},
                "codebase-memory-mcp": {
                    "type": "local",
                    "command": ["npx", "codebase-memory-mcp"],
                },
                "custom_mcp": {"type": "local", "command": ["custom-mcp"]},
            }
        }
        cfg = SETUP._build_local_opencode_config(
            base_oc, local_models, prompts, ["rules/a.md"]
        )
        for name in ("codebase-memory-mcp", "rustxng", "playwright"):
            self.assertIs(True, cfg["mcp"][name]["enabled"])
        self.assertIs(False, cfg["mcp"]["custom_mcp"]["enabled"])

    def test_local_schema_rejects_non_string_mcp_servers(self):
        dot_root = REPO_ROOT / "dotagents"
        obj, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        bad = json.loads(json.dumps(obj))
        bad["runtime"]["mcp_servers"] = ["serena", ""]
        errs = SETUP._validate_local_models_schema(
            bad, "local-mode-models.template.json"
        )
        self.assertTrue(any("mcp_servers" in e for e in errs), errs)
        bad["runtime"]["mcp_servers"] = "serena"
        errs = SETUP._validate_local_models_schema(
            bad, "local-mode-models.template.json"
        )
        self.assertTrue(any("mcp_servers" in e for e in errs), errs)
        bad["runtime"]["mcp_servers"] = ["rustxng", "rustxng"]
        errs = SETUP._validate_local_models_schema(
            bad, "local-mode-models.template.json"
        )
        self.assertTrue(any("duplicates" in e for e in errs), errs)

    def test_build_local_opencode_config_isolates_agents_and_commands(self):
        cfg = self._build_repo_local_config()
        self.assertEqual(
            "low", cfg["agents"]["local-orchestrator"]["options"]["reasoningEffort"]
        )
        self.assertEqual(
            "high", cfg["agents"]["local-coder"]["options"]["reasoningEffort"]
        )
        rev_perms = cfg["agents"]["local-reviewer"]["permissions"]
        self.assertIn({"action": "edit", "resource": "*", "effect": "deny"}, rev_perms)
        self.assertIn("local-loop", cfg["commands"])
        self.assertIn("local-audit", cfg["commands"])

    def test_local_mode_build_modelfile_and_env(self):
        slot = {
            "base_model": "hf.co/example/primary:IQ4",
            "fallback_base_model": "gemma4:12b",
            "num_ctx": 24576,
            "num_predict": 2048,
            "temperature": 0.2,
        }
        mf = SETUP.build_modelfile(slot, use_fallback=False)
        self.assertIn("FROM hf.co/example/primary:IQ4", mf)
        self.assertIn("PARAMETER num_ctx 24576", mf)
        fb = SETUP.build_modelfile(slot, use_fallback=True)
        self.assertIn("FROM gemma4:12b", fb)
        env = SETUP.build_ollama_env(
            {
                "runtime": {
                    "ollama_host": "http://127.0.0.1:11434",
                    "flash_attention": True,
                    "kv_cache_type": "q8_0",
                    "keep_alive": "30m",
                    "max_loaded_models": 1,
                    "num_parallel": 1,
                }
            },
            base_env={},
        )
        self.assertEqual("1", env["OLLAMA_FLASH_ATTENTION"])
        self.assertEqual("q8_0", env["OLLAMA_KV_CACHE_TYPE"])
        self.assertEqual("30m", env["OLLAMA_KEEP_ALIVE"])

    def test_local_mode_preflight_vram_guard(self):
        low_vram = {
            "total_vram_mib": 16303,
            "free_vram_mib": 2048,
            "used_vram_mib": 14255,
        }
        checks = SETUP._check_ollama_ps_and_vram(
            low_vram, [], {"min_free_vram_mib": 13500}
        )
        self.assertFalse(checks[0][0])
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "max_vram_mib": 14800,
                "min_steady_free_ram_mib": 1536,
            }
        }
        vram = {
            "total_vram_mib": 16303,
            "free_vram_mib": 2000,
            "used_vram_mib": 14000,
        }
        ram = {"free_ram_mib": 2500, "total_ram_mib": 32210}

        def fake_http(url, **kwargs):
            if url.endswith("/health"):
                return {"loaded": True}
            return {"data": [{"id": "qwen4-35b-a3b"}]}

        with mock.patch.object(SETUP.local_mode, "_http_json", side_effect=fake_http):
            warm_ok = SETUP._check_external_engine_preflight(manifest, vram, ram, [])
            self.assertTrue(all(ok for ok, _ in warm_ok), msg=warm_ok)
            collision = SETUP._check_external_engine_preflight(
                manifest, vram, ram, [{"name": "gemma4:12b"}]
            )
            self.assertTrue(
                any((not ok) and "collision" in msg for ok, msg in collision)
            )

    def test_local_mode_round3_hardening_regressions(self):
        manifest = {"runtime": {"min_free_vram_mib": 13500, "min_free_ram_mib": 12288}}
        with (
            mock.patch.object(
                SETUP.local_mode,
                "query_gpu_vram_mib",
                return_value={
                    "total_vram_mib": 16303,
                    "free_vram_mib": 15000,
                    "used_vram_mib": 1300,
                },
            ),
            mock.patch.object(
                SETUP.local_mode,
                "query_system_memory_mib",
                return_value={
                    "total_ram_mib": 32210,
                    "free_ram_mib": 8000,
                    "commit_used_mib": 24000,
                },
            ),
        ):
            ok, err = SETUP.local_mode._check_cold_memory_budget(
                manifest, evicted=False
            )
            self.assertFalse(ok)
            self.assertIn("SSD swap", err)
        tmp = self.make_temp_dir()
        (tmp / ".venv" / "lib" / "site-packages" / "basalt").mkdir(parents=True)
        bin_file = tmp / "bin" / "basalt"
        bin_file.parent.mkdir(parents=True)
        bin_file.write_text("#!/bin/sh\n", encoding="utf-8")
        with mock.patch.object(SETUP.local_mode.os, "access", return_value=True):
            self.assertEqual(
                bin_file, SETUP.local_mode._find_basalt_binary(tmp, "basalt")
            )
        self.assertTrue(
            SETUP.local_mode._validate_ping_tool_calls(
                [{"function": {"name": "ping", "arguments": '{"value":"ok"}'}}]
            )
        )
        self.assertFalse(
            SETUP.local_mode._validate_ping_tool_calls(
                [{"function": {"name": "wrong", "arguments": '{"value":"ok"}'}}]
            )
        )
        lines = [
            b'data: {"choices":[{"delta":{"reasoning":"ok"}}],"usage":{"completion_tokens":8}}\n',
            b"data: [DONE]\n",
        ]
        res = SETUP.local_mode._parse_sse_stream(lines, time.perf_counter() - 0.1)
        self.assertEqual(8, res["tokens"])
        self.assertGreater(res["tok_s"], 0)
        self.assertLess(res["tok_s"], 500)

    def test_build_basalt_config_and_idle_wake_and_auto_reclaim(self):
        dot_root = REPO_ROOT / "dotagents"
        manifest, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        cfg = SETUP.local_mode.build_basalt_config(
            manifest,
            existing_cfg={"models": [{"model": "models/custom.basalt", "gpu": 1}]},
        )
        self.assertEqual("models/custom.basalt", cfg["models"][0]["model"])
        self.assertEqual(1, cfg["models"][0]["gpu"])
        self.assertEqual(1152, cfg["engine"]["vram-reserve-mib"])
        self.assertEqual(1, cfg["models"][0]["max-running"])
        self.assertEqual(900, cfg["models"][0]["idle-unload"])
        self.assertEqual(0.6, cfg["server"]["thinking-temperature"])
        self.assertEqual(0.05, cfg["models"][0]["min-p"])
        self.assertEqual("off", cfg["server"]["totals-file"])
        # idle-unload wake via /v1/load without spawning Popen
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                side_effect=[(False, {"loaded": False}), (True, {"loaded": True})],
            ),
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_check_cold_memory_budget", return_value=(True, "")
            ),
            mock.patch.object(
                SETUP.local_mode, "_http_json", return_value={"ok": True}
            ) as mock_http,
            mock.patch.object(SETUP.local_mode.subprocess, "Popen") as mock_popen,
        ):
            ok, _ = SETUP.local_mode._ensure_basalt_server(manifest)
            self.assertTrue(ok)
            mock_popen.assert_not_called()
            self.assertTrue(
                any("/v1/load" in str(c.args[0]) for c in mock_http.call_args_list)
            )
        # local-dev is server-only: rejects removed OpenCode launcher flags
        for removed in ("--tui", "--loop", "--keep-server", "--stop-on-exit"):
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    SETUP.local_mode._build_local_parser().parse_args([removed])
        with (
            mock.patch.object(
                SETUP.local_mode, "_load_local_manifest", return_value=manifest
            ),
            mock.patch.object(
                SETUP.local_mode, "_ensure_local_server", return_value=(True, {})
            ) as mock_ensure,
            mock.patch.object(
                SETUP.local_mode, "check_preflight", return_value=(True, [])
            ),
        ):
            self.assertEqual(0, SETUP.local_mode.local_mode_main([]))
            mock_ensure.assert_called_once()

    def test_local_field_lessons_config_prompts_and_shim(self):
        dot_root = REPO_ROOT / "dotagents"
        manifest, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        self.assertEqual(15100, manifest["runtime"]["max_vram_mib"])
        self.assertEqual("low", manifest["orchestrator"]["reasoning_effort"])
        self.assertEqual(28, manifest["runtime"]["steps"]["orchestrator"])
        for rel in (
            ".agents/local/orchestrator.md",
            ".agents/local/coder.md",
            ".agents/local/reviewer.md",
            ".agents/skills/local-autonomous-dev/SKILL.md",
        ):
            text = (dot_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("./setup", text, rel)
        for cname, cspec in SETUP.opencode._LOCAL_COMMANDS.items():
            self.assertNotIn("./setup", cspec["template"], cname)
        from dotsetup.targets import render_local_dev_shim

        w_name, w_bytes, w_exec = render_local_dev_shim(Path("C:/work/dotfiles"), "nt")
        self.assertEqual("local-dev.cmd", w_name)
        self.assertFalse(w_exec)
        self.assertFalse(w_bytes.startswith(b"\xef\xbb\xbf"))
        w_text = w_bytes.decode("utf-8")
        self.assertIn("\r\n", w_text)
        self.assertIn("for %%V in (-3 -3.15 -3.14 -3.13 -3.12) do (", w_text)
        self.assertIn('set "PY_VER=%%V"', w_text)
        self.assertIn("goto :run_py", w_text)
        self.assertIn("py %PY_VER% -m dotsetup.local_mode %*", w_text)
        self.assertIn("if not errorlevel 1 goto :run_python", w_text)
        self.assertIn("if not errorlevel 1 goto :run_python3", w_text)
        self.assertNotIn("where py", w_text)
        p_name, p_bytes, p_exec = render_local_dev_shim(Path("/work/dotfiles"), "posix")
        self.assertEqual("local-dev", p_name)
        self.assertTrue(p_exec)
        self.assertNotIn(b"\r", p_bytes)
        self.assertIn(b'exec /work/dotfiles/dotagents/local-dev.sh "$@"', p_bytes)

    def test_sync_dotagents_generates_local_files_without_mutating_default_cloud_slot(
        self,
    ):
        self.require_link_creation()
        home = self.make_temp_dir()
        oc_path = SETUP.get_opencode_config_path(home)
        oc_path.parent.mkdir(parents=True, exist_ok=True)
        oc_path.write_text('{"provider": {"ollama": {"models": {}}}}', encoding="utf-8")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")}):
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
            self.assertTrue(ok, msg=rows)
            cloud_oc = json.loads(oc_path.read_text(encoding="utf-8"))
            self.assertNotIn("local-orchestrator", cloud_oc.get("agents") or {})
            local_cfg = SETUP.get_generated_local_opencode_config_path(home)
            local_mode = SETUP.get_generated_local_mode_path(home)
            self.assertTrue(local_cfg.is_file())
            self.assertTrue(local_mode.is_file())
            parsed = json.loads(local_cfg.read_text(encoding="utf-8"))
            self.assertEqual("local-orchestrator", parsed["default_agent"])
            oc_path.write_text("{corrupt", encoding="utf-8")
            ok_bad, rows_bad = SETUP.sync_dotagents(
                home, check_only=False, skip_claude=True
            )
            self.assertFalse(ok_bad)
            self.assertTrue(
                any(
                    r[0] == "Generated local OpenCode config" and r[2] == "[ERROR]"
                    for r in rows_bad
                )
            )


class Wave6RegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_local_mcp_disabled_entries_are_v2_compatible(self):
        out = SETUP._disabled_mcp_entries(
            {
                "local-no-type": {"command": ["x"]},
                "remote-no-type": {"url": "https://example.test/mcp"},
                "typed": {"type": "local", "command": ["y"], "enabled": True},
            }
        )
        self.assertEqual("local", out["local-no-type"]["type"])
        self.assertEqual(["x"], out["local-no-type"]["command"])
        self.assertEqual("remote", out["remote-no-type"]["type"])
        self.assertEqual("local", out["typed"]["type"])
        self.assertEqual(["y"], out["typed"]["command"])
        for entry in out.values():
            self.assertIs(False, entry["enabled"])

    def test_local_schema_rejects_llama_server_engine_mismatch_and_empty_alias(self):
        bad = self._local_models()
        bad["runtime"]["engine"] = "llama_server"
        bad["worker"]["model"] = "llama_server/foo"
        errs = SETUP._validate_local_models_schema(
            bad, "local-mode-models.template.json"
        )
        self.assertTrue(any("runtime.engine" in e for e in errs), errs)
        self.assertTrue(any("local provider prefix" in e for e in errs), errs)
        mixed = self._local_models()
        mixed["runtime"]["engine"] = "ollama"
        mixed["worker"]["provider"] = "ollama"
        errs = SETUP._validate_local_models_schema(
            mixed, "local-mode-models.template.json"
        )
        self.assertTrue(any("must match runtime.engine" in e for e in errs), errs)
        empty = self._local_models()
        empty["title"]["model"] = "basalt/"
        errs = SETUP._validate_local_models_schema(
            empty, "local-mode-models.template.json"
        )
        self.assertTrue(any("non-empty model alias" in e for e in errs), errs)

    def test_strata_post_start_http_error_returns_failure(self):
        manifest = {
            "runtime": {
                "engine": "strata",
                "api_host": "http://127.0.0.1:8080",
                "strata_profile": "qwen4-local",
            }
        }
        res = types.SimpleNamespace(returncode=0)
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode,
                    "_http_json",
                    side_effect=[OSError("cold"), TimeoutError("post-start")],
                )
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode, "_is_basalt_loaded", return_value=(False, None)
                )
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode,
                    "_check_cold_memory_budget",
                    return_value=(True, ""),
                )
            )
            stack.enter_context(
                mock.patch.object(SETUP.local_mode, "_evict_conflicting_vram")
            )
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value="strata")
            )
            stack.enter_context(
                mock.patch.object(SETUP.subprocess, "run", return_value=res)
            )
            ok, detail = SETUP._ensure_strata_server(manifest)
        self.assertFalse(ok)
        self.assertIn("unreachable after start", detail)

    def test_provision_missing_fallback_base_model_is_explicit(self):
        manifest = {
            "runtime": {"engine": "ollama", "ollama_host": "http://127.0.0.1:11434"},
            "orchestrator": {
                "provider": "ollama",
                "model": "ollama/fast",
                "base_model": "qwen4",
            },
        }
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode,
                    "_ensure_ollama_server",
                    return_value=(True, {"models": []}),
                )
            )
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value="ollama")
            )
            stdout, stderr = stack.enter_context(self.captured_stdio())
            code = SETUP.provision_models(manifest, pull=False, use_fallback_root=True)
        self.assertEqual(1, code)
        self.assertEqual("", stdout.getvalue())
        self.assertIn("Missing fallback_base_model", stderr.getvalue())

    def _provision_created_aliases(self, manifest):
        res = types.SimpleNamespace(returncode=0)
        calls = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode,
                    "_ensure_ollama_server",
                    return_value=(True, {"models": [{"name": "qwen4"}]}),
                )
            )
            stack.enter_context(
                mock.patch.object(SETUP.shutil, "which", return_value="ollama")
            )
            stack.enter_context(
                mock.patch.object(SETUP.local_mode, "build_ollama_env", return_value={})
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.local_mode, "_smoke_test_tool_call", return_value=(True, "ok")
                )
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.subprocess,
                    "run",
                    side_effect=lambda *a, **k: calls.append(a[0]) or res,
                )
            )
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            code = SETUP.provision_models(manifest, pull=False)
        self.assertEqual(0, code)
        return [cmd[2] for cmd in calls]

    def test_provision_covers_all_unique_ollama_aliases(self):
        aliases = []
        for role, alias in (
            ("orchestrator", "orch"),
            ("worker", "worker"),
            ("review", "review"),
            ("title", "title"),
        ):
            aliases.append(
                {
                    "provider": "ollama",
                    "model": f"ollama/{alias}",
                    "base_model": "qwen4",
                }
            )
        manifest = {
            "runtime": {"engine": "ollama", "ollama_host": "http://127.0.0.1:11434"},
            "orchestrator": aliases[0],
            "worker": aliases[1],
            "review": aliases[2],
            "title": aliases[3],
        }
        self.assertEqual(
            {"orch", "worker", "review", "title"},
            set(self._provision_created_aliases(manifest)),
        )
        manifest["title"]["model"] = "ollama/orch"
        manifest["review"]["model"] = "ollama/worker"
        self.assertEqual(
            {"orch", "worker"}, set(self._provision_created_aliases(manifest))
        )

    def _synced_local_workspace(self):
        self.require_link_creation()
        root, home = self.make_dotagents_workspace()
        src = REPO_ROOT / "dotagents" / ".agents"
        (
            root / "dotagents" / ".agents" / "local-mode-models.template.json"
        ).write_bytes((src / "local-mode-models.template.json").read_bytes())
        shutil.copytree(src / "local", root / "dotagents" / ".agents" / "local")
        with self.dotagents_env(root, home):
            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(home, False, skip_claude=True)
        self.assertTrue(ok, msg=rows)
        return root, home

    def _validate_local(self, root, home):
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root), self.xdg_env(home):
            with contextlib.redirect_stdout(io.StringIO()):
                SETUP.validate_global_dotagents(
                    home,
                    lambda cond, msg: failures.append(msg) if not cond else None,
                    {"skip_claude": True},
                )
        return failures

    def test_validate_local_generated_files_and_drift(self):
        root, home = self._synced_local_workspace()
        self.assertEqual([], self._validate_local(root, home))
        mode_path = SETUP.get_generated_local_mode_path(home)
        cfg_path = SETUP.get_generated_local_opencode_config_path(home)
        self.assertTrue(mode_path.is_file())
        self.assertTrue(cfg_path.is_file())
        mode_raw, cfg_raw = mode_path.read_bytes(), cfg_path.read_bytes()
        mode_path.unlink()
        self.assertTrue(
            any(
                "Generated local agent mode exists" in m
                for m in self._validate_local(root, home)
            )
        )
        mode_path.write_bytes(mode_raw)
        cfg_path.unlink()
        self.assertTrue(
            any(
                "Generated local OpenCode config exists" in m
                for m in self._validate_local(root, home)
            )
        )
        cfg_path.write_bytes(cfg_raw)
        mode_path.write_text("stale\n", encoding="utf-8")
        failures = self._validate_local(root, home)
        self.assertTrue(
            any("Generated local agent mode matches" in m for m in failures)
        )
        mode_path.write_bytes(mode_raw)
        drifted = json.loads(cfg_raw.decode("utf-8"))
        drifted["default_agent"] = "broken"
        cfg_path.write_text(json.dumps(drifted), encoding="utf-8")
        failures = self._validate_local(root, home)
        self.assertTrue(
            any("Generated local OpenCode config matches" in m for m in failures)
        )

    def _mutated_mcp_synced_workspace(self):
        root, home = self._synced_local_workspace()
        mcp_path = root / "dotagents" / ".agents" / "mcp.json"
        mcp_obj = json.loads(mcp_path.read_text(encoding="utf-8"))
        mcp_obj["demo-added"] = {"command": "node"}
        mcp_path.write_text(json.dumps(mcp_obj), encoding="utf-8")
        return root, home

    def test_check_detects_mcp_change_in_generated_local_config(self):
        root, home = self._mutated_mcp_synced_workspace()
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
        self.assertIn("Generated local OpenCode config", result.stdout)
        self.assertIn("[PENDING]", result.stdout)

    def test_validate_detects_mcp_change_in_generated_local_config(self):
        root, home = self._mutated_mcp_synced_workspace()
        failures = self._validate_local(root, home)
        self.assertTrue(
            any("Generated local OpenCode config matches" in m for m in failures),
            failures,
        )

    def test_validate_local_generated_files_encoding_and_permissions(self):
        root, home = self._synced_local_workspace()
        mode_path = SETUP.get_generated_local_mode_path(home)
        cfg_path = SETUP.get_generated_local_opencode_config_path(home)
        cfg_raw = cfg_path.read_bytes()
        mode_path.write_bytes(b"\xef\xbb\xbfstale\n")
        failures = self._validate_local(root, home)
        self.assertTrue(
            any("Generated local agent mode has no BOM" in m for m in failures)
        )
        cfg_path.write_bytes(cfg_raw.replace(b"\n", b"\r\n"))
        failures = self._validate_local(root, home)
        self.assertTrue(
            any("Generated local OpenCode config uses LF" in m for m in failures)
        )
        cfg_path.write_bytes(cfg_raw)
        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            if Path(path) == cfg_path:
                return types.SimpleNamespace(st_mode=0o100644)
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(SETUP, "IS_WINDOWS", False):
            with mock.patch.object(SETUP.os, "stat", side_effect=fake_stat):
                failures = self._validate_local(root, home)
        self.assertTrue(any("restrictive permissions" in m for m in failures), failures)

    def test_generated_local_opencode_config_crlf_check_and_resync(self):
        root, home = self._synced_local_workspace()
        cfg_path = SETUP.get_generated_local_opencode_config_path(home)
        cfg_path.write_bytes(cfg_path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertTrue(SETUP.get_json_state(cfg_path)["has_cr"])
        with self.dotagents_env(root, home):
            with contextlib.redirect_stderr(io.StringIO()):
                ok, rows = SETUP.sync_dotagents(home, True, skip_claude=True)
        self.assertTrue(ok, msg=rows)
        self.assertTrue(
            any(
                r[0] == "Generated local OpenCode config" and r[2] == "[PENDING]"
                for r in rows
            ),
            rows,
        )
        with self.dotagents_env(root, home):
            with contextlib.redirect_stderr(io.StringIO()):
                ok2, rows2 = SETUP.sync_dotagents(home, False, skip_claude=True)
        self.assertTrue(ok2, msg=rows2)
        self.assertNotIn(b"\r", cfg_path.read_bytes())


class Wave7RegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_schema_rejects_unhashable_json_values_without_typeerror(self):
        for path in (
            ("runtime", "engine"),
            ("runtime", "ple_io"),
            ("runtime", "vision"),
        ):
            for bad_val in ([], {}):
                with self.subTest(path=path, bad_val=bad_val):
                    obj = self._local_models()
                    obj[path[0]][path[1]] = bad_val
                    errs = SETUP._validate_local_models_schema(
                        obj, "local-mode-models.template.json"
                    )
                    self.assertTrue(any(f"runtime.{path[1]}" in e for e in errs), errs)
        for bad_val in ([], {}):
            with self.subTest(effort=bad_val):
                obj = self._local_models()
                obj["worker"]["reasoning_effort"] = bad_val
                errs = SETUP._validate_local_models_schema(
                    obj, "local-mode-models.template.json"
                )
                self.assertTrue(any("reasoning_effort" in e for e in errs), errs)

    def test_schema_rejects_invalid_basalt_and_compaction_values(self):
        bad_basalt = (
            ("max_running", "x"),
            ("max_running", None),
            ("prefill_cpu_share", True),
            ("vram_reserve_mib", -1),
            ("force_call_on_reopen", "yes"),
            ("totals_file", 5),
            ("unknown_key", 1),
        )
        for key, val in bad_basalt:
            with self.subTest(basalt=key, val=val):
                obj = self._local_models()
                obj["runtime"]["basalt"][key] = val
                errs = SETUP._validate_local_models_schema(
                    obj, "local-mode-models.template.json"
                )
                self.assertTrue(any("basalt" in e and key in e for e in errs), errs)
        bad_compaction = (
            ("auto", "yes"),
            ("buffer", ""),
            ("keep", "nope"),
            ("keep", {"tokens": "x"}),
            ("keep", {"tokens": None}),
        )
        for key, val in bad_compaction:
            with self.subTest(compaction=key, val=val):
                obj = self._local_models()
                obj["runtime"]["compaction"][key] = val
                errs = SETUP._validate_local_models_schema(
                    obj, "local-mode-models.template.json"
                )
                self.assertTrue(any("compaction" in e for e in errs), errs)
        self.assertEqual(
            [], SETUP._validate_local_models_schema(self._local_models(), "m.json")
        )

    def test_build_basalt_config_tolerates_unexpected_existing_models_shape(self):
        manifest = self._local_models()
        for existing in (
            None,
            {},
            {"models": []},
            {"models": {}},
            {"models": ["str"]},
            {"models": [None]},
            {"models": "bad"},
            {"models": 5},
        ):
            with self.subTest(existing=existing):
                cfg = SETUP.local_mode.build_basalt_config(
                    manifest, existing_cfg=existing
                )
                self.assertEqual(1, len(cfg["models"]))
                self.assertEqual(0, cfg["models"][0]["gpu"])
                self.assertTrue(cfg["models"][0]["model"].endswith(".basalt"))

    def test_resolve_basalt_paths_resolves_relative_env_paths(self):
        tmp = self.make_temp_dir()
        sub = tmp / "workdir"
        sub.mkdir()
        (sub / "basalt.bin").write_text("#!/bin/sh\n", encoding="utf-8")
        (sub / "basalt_config.json").write_text("{}\n", encoding="utf-8")
        old_cwd = os.getcwd()
        try:
            os.chdir(sub)
            with mock.patch.dict(
                os.environ,
                {"BASALT_BIN": "basalt.bin", "BASALT_CONFIG": "basalt_config.json"},
                clear=False,
            ):
                exe, cfg = SETUP.local_mode._resolve_basalt_paths()
        finally:
            os.chdir(old_cwd)
        self.assertTrue(exe.is_absolute())
        self.assertEqual((sub / "basalt.bin").resolve(), exe)
        self.assertTrue(cfg.is_absolute())
        self.assertEqual((sub / "basalt_config.json").resolve(), cfg)

    def test_resolve_basalt_paths_uses_env_overridden_home(self):
        home = self.make_temp_dir()
        env_key = "USERPROFILE" if sys.platform == "win32" else "HOME"
        with (
            mock.patch.dict(
                os.environ,
                {
                    env_key: str(home),
                    "LOCALAPPDATA": "",
                    "BASALT_BIN": "",
                    "BASALT_CONFIG": "",
                },
                clear=False,
            ),
            mock.patch.object(SETUP.shutil, "which", return_value=None),
            mock.patch.object(
                Path,
                "home",
                side_effect=AssertionError("Path.home must not be consulted"),
            ),
        ):
            exe, cfg = SETUP.local_mode._resolve_basalt_paths()
        self.assertIsNone(exe)
        expected = (
            home / ".local" / "share" / "basalt" / "basalt_config.json"
        ).resolve()
        self.assertEqual(expected, cfg)

    def test_basalt_loaded_but_models_failure_records_failed_check(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "max_vram_mib": 14800,
                "min_steady_free_ram_mib": 1536,
            },
            "worker": {"base_model": "qwen4-35b-a3b"},
        }
        vram = {"used_vram_mib": 1200, "free_vram_mib": 14000}
        ram = {"free_ram_mib": 8000}
        for models_resp in (OSError("models down"), {"data": []}):
            with self.subTest(models_resp=models_resp):
                with mock.patch.object(
                    SETUP.local_mode,
                    "_http_json",
                    side_effect=[{"loaded": True}, models_resp],
                ):
                    checks = SETUP.local_mode._check_external_engine_preflight(
                        manifest, vram, ram, []
                    )
                self.assertTrue(
                    any(not ok and "/v1/models failed" in msg for ok, msg in checks),
                    checks,
                )
                self.assertTrue(
                    any(
                        not ok and "wire model exposed: qwen4-35b-a3b" in msg
                        for ok, msg in checks
                    ),
                    checks,
                )
                self.assertFalse(all(ok for ok, _ in checks))


class Wave8RegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_load_local_manifest_accepts_utf8_bom(self):
        root = self.make_temp_dir()
        dst = root / "dotagents" / ".agents" / "local-mode-models.template.json"
        dst.parent.mkdir(parents=True)
        src = REPO_ROOT / "dotagents" / ".agents" / "local-mode-models.template.json"
        dst.write_bytes(b"\xef\xbb\xbf" + src.read_bytes())
        manifest = SETUP.local_mode._load_local_manifest(root)
        self.assertEqual("basalt", manifest["runtime"]["engine"])

    def test_local_schema_rejects_non_finite_numbers(self):
        for key in ("temperature", "top_p", "min_p"):
            for bad in (float("nan"), float("inf"), float("-inf")):
                obj = self._local_models()
                obj["worker"][key] = bad
                errs = SETUP._validate_local_models_schema(
                    obj, "local-mode-models.template.json"
                )
                self.assertTrue(any(f"worker.{key}" in e for e in errs), errs)
        for key in ("thinking_temperature", "prefill_cpu_share"):
            for bad in (float("nan"), float("inf")):
                obj = self._local_models()
                obj["runtime"]["basalt"][key] = bad
                errs = SETUP._validate_local_models_schema(
                    obj, "local-mode-models.template.json"
                )
                self.assertTrue(any(key in e for e in errs), errs)
        with self.assertRaises(ValueError):
            SETUP.local_mode._http_json("http://127.0.0.1:9/x", {"value": float("nan")})

    def test_basalt_v1_load_failure_does_not_fall_through_to_popen(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
            },
            "worker": {"base_model": "qwen4-35b-a3b"},
        }
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                return_value=(False, {"loaded": False}),
            ),
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_check_cold_memory_budget", return_value=(True, "")
            ),
            mock.patch.object(
                SETUP.local_mode, "_http_json", side_effect=OSError("load down")
            ),
            mock.patch.object(SETUP.local_mode.subprocess, "Popen") as mock_popen,
        ):
            ok, err = SETUP.local_mode._ensure_basalt_server(manifest)
        self.assertFalse(ok)
        self.assertIn("failed to load Basalt model", err)
        self.assertIn("/v1/load", err)
        mock_popen.assert_not_called()

    def test_popen_oserror_is_reported_for_basalt_and_ollama(self):
        tmp = self.make_temp_dir()
        exe = tmp / "basalt"
        cfg = tmp / "basalt_config.json"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        cfg.write_text("{}\n", encoding="utf-8")
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
            }
        }
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                return_value=(False, None),
            ),
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_resolve_basalt_paths", return_value=(exe, cfg)
            ),
            mock.patch.object(SETUP.local_mode, "_basalt_env", return_value={}),
            mock.patch.object(
                SETUP.local_mode.subprocess,
                "Popen",
                side_effect=OSError("spawn failed"),
            ),
        ):
            ok, err = SETUP.local_mode._ensure_basalt_server(
                manifest, skip_preflight=True
            )
        self.assertFalse(ok)
        self.assertIn("failed to start Basalt server", err)
        with (
            mock.patch.object(
                SETUP.local_mode, "_http_json", side_effect=OSError("down")
            ),
            mock.patch.object(SETUP.shutil, "which", return_value="ollama"),
            mock.patch.object(
                SETUP.local_mode.subprocess,
                "Popen",
                side_effect=OSError("spawn failed"),
            ),
        ):
            ok, err = SETUP.local_mode._ensure_ollama_server(manifest)
        self.assertFalse(ok)
        self.assertIn("failed to start Ollama server", err)

    def test_stop_local_servers_continues_after_command_failure(self):
        manifest = {"runtime": {"engine": "basalt", "strata_profile": "qwen4-local"}}
        with (
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_http_json", side_effect=OSError("stopped")
            ),
            mock.patch.object(SETUP.shutil, "which", return_value="strata"),
            mock.patch.object(SETUP.local_mode.sys, "platform", "win32"),
            mock.patch.object(
                SETUP.local_mode.subprocess,
                "run",
                side_effect=[
                    subprocess.TimeoutExpired("strata", 30),
                    OSError("taskkill failed"),
                ],
            ) as mock_run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = SETUP.local_mode._stop_local_servers(manifest)
        self.assertEqual(0, rc)
        self.assertEqual(2, mock_run.call_count)

    def test_malformed_user_limit_values_are_ignored(self):
        cfg = {"num_ctx": 131072, "num_predict": 2048}
        for bad in ("abc", [1], {"x": 1}, True, None, 3.5):
            with self.subTest(bad=bad):
                entry = {"limit": {"context": bad, "output": bad}}
                SETUP._configure_local_model_entry(entry, cfg, "basalt", "label")
                self.assertEqual(131072, entry["limit"]["context"])
                self.assertEqual(2048, entry["limit"]["output"])
        entry = {"limit": {"context": 200000, "output": 4096, "custom": 7}}
        SETUP._configure_local_model_entry(entry, cfg, "basalt", "label")
        self.assertEqual(131072, entry["limit"]["context"])
        self.assertEqual(2048, entry["limit"]["output"])
        self.assertEqual(7, entry["limit"]["custom"])
        for bad_limit in ("bad", [1], 5):
            entry = {"limit": bad_limit}
            SETUP._configure_local_model_entry(entry, cfg, "basalt", "label")
            self.assertEqual(131072, entry["limit"]["context"])
            self.assertEqual(2048, entry["limit"]["output"])


class Round1AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def test_local_provider_resync_overwrites_stale_managed_fields_and_keeps_custom(
        self,
    ):
        dot_root = REPO_ROOT / "dotagents"
        local_models, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        base_providers = {
            "basalt": {
                "models": {
                    "local-qwen4-fast": {
                        "options": {
                            "reasoningEffort": "none",
                            "temperature": 0.9,
                            "topP": 0.5,
                            "userExtra": "keep",
                        },
                        "limit": {"context": 262144, "output": 99999},
                    }
                }
            }
        }
        provs = SETUP._ensure_local_providers(base_providers, local_models)
        fast = provs["basalt"]["models"]["local-qwen4-fast"]
        self.assertEqual("low", fast["options"]["reasoningEffort"])
        self.assertEqual(0.2, fast["options"]["temperature"])
        self.assertEqual(0.85, fast["options"]["topP"])
        self.assertEqual("keep", fast["options"]["userExtra"])
        self.assertEqual(131072, fast["limit"]["context"])
        self.assertEqual(4096, fast["limit"]["output"])

    def test_validate_global_opencode_detects_local_provider_drift(self):
        self.require_link_creation()
        home = self.make_temp_dir()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / ".config")}):
            ok, rows = SETUP.sync_dotagents(home, check_only=False, skip_claude=True)
            self.assertTrue(ok, msg=rows)
            oc_path = SETUP.get_opencode_config_path(home)
            oc = json.loads(oc_path.read_text(encoding="utf-8"))
            oc["provider"]["basalt"]["models"]["local-qwen4-fast"]["options"][
                "reasoningEffort"
            ] = "none"
            oc_path.write_text(json.dumps(oc, indent=2) + "\n", encoding="utf-8")
            results = []
            SETUP.validate_global_dotagents(
                home,
                lambda cond, msg: results.append((cond, msg)),
                {"skip_claude": True},
            )
        self.assertTrue(
            any(not cond and "local 'provider'" in msg for cond, msg in results),
            results,
        )

    def test_local_mode_main_skip_preflight_still_fails_on_server_error_and_prints_ollama_host(
        self,
    ):
        manifest = {
            "runtime": {
                "engine": "ollama",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
            }
        }
        err_buf = io.StringIO()
        out_buf = io.StringIO()
        with (
            mock.patch.object(
                SETUP.local_mode, "_load_local_manifest", return_value=manifest
            ),
            mock.patch.object(
                SETUP.local_mode, "_ensure_local_server", return_value=(False, "down")
            ),
            contextlib.redirect_stdout(out_buf),
            contextlib.redirect_stderr(err_buf),
        ):
            rc = SETUP.local_mode.local_mode_main(["--skip-preflight"])
        self.assertEqual(1, rc)
        self.assertNotIn("Local server ready", out_buf.getvalue())

        out_ok = io.StringIO()
        with (
            mock.patch.object(
                SETUP.local_mode, "_load_local_manifest", return_value=manifest
            ),
            mock.patch.object(
                SETUP.local_mode, "_ensure_local_server", return_value=(True, {})
            ),
            mock.patch.object(
                SETUP.local_mode, "check_preflight", return_value=(True, [])
            ),
            contextlib.redirect_stdout(out_ok),
        ):
            rc_ok = SETUP.local_mode.local_mode_main([])
        self.assertEqual(0, rc_ok)
        self.assertIn("http://127.0.0.1:11434", out_ok.getvalue())

    def test_basalt_and_ollama_terminate_orphan_process_on_timeout_and_interrupt(self):
        tmp = self.make_temp_dir()
        exe = tmp / "basalt"
        cfg = tmp / "basalt_config.json"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        cfg.write_text("{}\n", encoding="utf-8")
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
            }
        }
        proc = mock.Mock()
        proc.poll.return_value = None
        with (
            mock.patch.object(
                SETUP.local_mode, "_is_basalt_loaded", return_value=(False, None)
            ),
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_resolve_basalt_paths", return_value=(exe, cfg)
            ),
            mock.patch.object(SETUP.local_mode, "_basalt_env", return_value={}),
            mock.patch.object(SETUP.local_mode.subprocess, "Popen", return_value=proc),
            mock.patch.object(
                SETUP.local_mode,
                "_wait_basalt_loaded",
                return_value=(False, "Timed out"),
            ),
        ):
            ok, _ = SETUP.local_mode._ensure_basalt_server(
                manifest, skip_preflight=True
            )
        self.assertFalse(ok)
        proc.terminate.assert_called_once()

        early_proc = mock.Mock()
        early_proc.poll.return_value = 2
        early_proc.returncode = 2
        with (
            mock.patch.object(
                SETUP.local_mode, "_http_json", side_effect=OSError("down")
            ),
            mock.patch.object(SETUP.shutil, "which", return_value="ollama"),
            mock.patch.object(
                SETUP.local_mode.subprocess, "Popen", return_value=early_proc
            ),
        ):
            ok_o, err_o = SETUP.local_mode._ensure_ollama_server(
                manifest, timeout_s=5.0
            )
        self.assertFalse(ok_o)
        self.assertIn("prematurely", err_o)

        hang_proc = mock.Mock()
        hang_proc.poll.return_value = None
        with (
            mock.patch.object(
                SETUP.local_mode, "_http_json", side_effect=OSError("down")
            ),
            mock.patch.object(SETUP.shutil, "which", return_value="ollama"),
            mock.patch.object(
                SETUP.local_mode.subprocess, "Popen", return_value=hang_proc
            ),
            mock.patch.object(SETUP.local_mode.time, "sleep", return_value=None),
            mock.patch.object(
                SETUP.local_mode.time, "monotonic", side_effect=[0.0, 0.1, 2.0]
            ),
        ):
            ok_t, _ = SETUP.local_mode._ensure_ollama_server(manifest, timeout_s=1.0)
        self.assertFalse(ok_t)
        hang_proc.terminate.assert_called_once()

    def test_local_dev_shim_quoting_exec_repair_and_validation(self):
        from dotsetup.targets import _sync_local_dev_shim, render_local_dev_shim

        _n, raw, _e = render_local_dev_shim(Path("/tmp/my $dir"), "posix")
        self.assertIn(b"'/tmp/my $dir'", raw)
        with mock.patch.object(SETUP, "IS_WINDOWS", False):
            name, desired, executable = render_local_dev_shim(Path("/work/dotfiles"))
            self.assertEqual("local-dev", name)
            self.assertTrue(executable)
            home = self.make_temp_dir()
            shim_path = home / ".local" / "bin" / name
            shim_path.parent.mkdir(parents=True, exist_ok=True)
            shim_path.write_bytes(desired)
            fake_stat = mock.Mock(st_mode=0o100644)
            rows_chk = []
            with mock.patch.object(SETUP.targets.os, "stat", return_value=fake_stat):
                _sync_local_dev_shim(rows_chk, home, Path("/work/dotfiles"), True)
            self.assertEqual("[PENDING]", rows_chk[0][2])
            rows_fix = []
            with (
                mock.patch.object(SETUP.targets.os, "stat", return_value=fake_stat),
                mock.patch.object(SETUP.targets.os, "chmod") as mock_chmod,
            ):
                _sync_local_dev_shim(rows_fix, home, Path("/work/dotfiles"), False)
            self.assertEqual("[UPDATED]", rows_fix[0][2])
            mock_chmod.assert_called_once_with(shim_path, 0o755)

        home_v = self.make_temp_dir()
        checks = []
        SETUP.validate_global._validate_local_dev_shim(
            home_v, lambda cond, msg: checks.append((cond, msg))
        )
        self.assertTrue(any(not c and "local-dev" in m for c, m in checks), checks)

    def test_local_dev_shim_matches_setup_cmd_contract_and_escapes_special_chars(self):
        from dotsetup.targets import render_local_dev_shim

        self.assertTrue((REPO_ROOT / "dotagents" / "local-dev.sh").is_file())
        setup_cmd = (REPO_ROOT / "setup.cmd").read_text(encoding="utf-8")
        for line in (
            "for %%V in (-3 -3.15 -3.14 -3.13 -3.12) do (",
            '  py %%V -c "%PY_CHECK%" >nul 2>nul',
            'set "PY_VER=%%V"',
            "goto :run_py",
            'py %PY_VER% "%SETUP_PY%" %*',
            'python -c "%PY_CHECK%" >nul 2>nul',
            'python3 -c "%PY_CHECK%" >nul 2>nul',
            "set \"PY_CHECK=import sys; sys.exit(0 if sys.platform == 'win32' and sys.version_info >= (3, 12) else 1)\"",
            "exit /b %ERRORLEVEL%",
        ):
            self.assertIn(line, setup_cmd)
        _name, raw, _exec = render_local_dev_shim(
            Path("C:/work/100% & share/dotfiles"), "nt"
        )
        text = raw.decode("utf-8")
        for line in (
            "for %%V in (-3 -3.15 -3.14 -3.13 -3.12) do (",
            '  py %%V -c "%PY_CHECK%" >nul 2>nul',
            'set "PY_VER=%%V"',
            "goto :run_py",
            "py %PY_VER% -m dotsetup.local_mode %*",
            'python -c "%PY_CHECK%" >nul 2>nul',
            'python3 -c "%PY_CHECK%" >nul 2>nul',
            "if not errorlevel 1 goto :run_python",
            "if not errorlevel 1 goto :run_python3",
        ):
            self.assertIn(line, text)
        self.assertIn(
            'if defined PYTHONPATH set "PYTHONPATH=C:\\work\\100%% & share\\dotfiles;%PYTHONPATH%"',
            text,
        )
        self.assertIn(
            'if not defined PYTHONPATH set "PYTHONPATH=C:\\work\\100%% & share\\dotfiles"',
            text,
        )
        self.assertNotIn("where py", text)
        self.assertIn(
            "import sys; sys.exit(0 if sys.platform == 'win32' and sys.version_info >= (3, 12) else 1)",
            text,
        )
        _pname, p_bytes, p_exec = render_local_dev_shim(
            Path("/work/it's $here"), "posix"
        )
        self.assertTrue(p_exec)
        self.assertNotIn(b"\r", p_bytes)
        self.assertIn(
            b"exec '/work/it'\"'\"'s $here'/dotagents/local-dev.sh \"$@\"",
            p_bytes,
        )

    def test_sync_basalt_config_refuses_corrupt_json_and_writes_lf(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        cfg_path.write_text("{broken json", encoding="utf-8")
        manifest, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        with self.assertRaises(ValueError):
            SETUP.local_mode.sync_basalt_config(manifest, cfg_path)
        self.assertEqual("{broken json", cfg_path.read_text(encoding="utf-8"))

        clean_path = tmp / "clean_basalt.json"
        changed, _ = SETUP.local_mode.sync_basalt_config(manifest, clean_path)
        self.assertTrue(changed)
        self.assertNotIn(b"\r", clean_path.read_bytes())

    def test_sync_basalt_config_backs_up_atomically(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        manifest, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        cfg_path.write_text('{"version": 1}\n', encoding="utf-8")
        original = cfg_path.read_bytes()
        real_write = SETUP.local_mode.write_bytes_atomic
        calls = []

        def spy(path, data, **kwargs):
            calls.append((Path(path), data))
            return real_write(path, data, **kwargs)

        with mock.patch.object(SETUP.local_mode, "write_bytes_atomic", side_effect=spy):
            changed, out = SETUP.local_mode.sync_basalt_config(manifest, cfg_path)
        self.assertTrue(changed)
        self.assertEqual(cfg_path, out)
        bak = cfg_path.with_suffix(".json.bak")
        self.assertEqual(original, bak.read_bytes())
        self.assertIn((bak, original), calls)
        self.assertIn(cfg_path, [path for path, _data in calls])

    def test_standalone_local_mode_sync_basalt_without_setup_facade(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT)
        script = (
            "import sys; from pathlib import Path; "
            "from dotsetup.local_mode import _load_local_manifest, sync_basalt_config; "
            "assert '_dotfiles_setup' not in sys.modules; "
            "m = _load_local_manifest(); "
            f"changed, out = sync_basalt_config(m, Path({str(cfg_path)!r})); "
            "assert changed and out.is_file()"
        )
        res = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(0, res.returncode, msg=res.stderr)
        self.assertNotIn(b"\r", cfg_path.read_bytes())

    def test_standalone_sync_basalt_config_cli_flag(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        manifest, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        out_buf = io.StringIO()
        with (
            mock.patch.object(
                SETUP.local_mode, "_load_local_manifest", return_value=manifest
            ),
            mock.patch.object(
                SETUP.local_mode,
                "_resolve_basalt_paths",
                return_value=(tmp / "basalt", cfg_path),
            ),
            mock.patch.object(
                SETUP.local_mode, "_stop_local_servers", return_value=0
            ) as mock_stop,
            mock.patch.object(SETUP.local_mode, "_ensure_local_server") as mock_ensure,
            contextlib.redirect_stdout(out_buf),
        ):
            rc = SETUP.local_mode.local_mode_main(["--sync-basalt-config"])
        self.assertEqual(0, rc)
        self.assertTrue(cfg_path.is_file())
        self.assertIn("[UPDATED]", out_buf.getvalue())
        mock_stop.assert_called_once()
        mock_ensure.assert_not_called()

        non_basalt = json.loads(json.dumps(manifest))
        non_basalt["runtime"]["engine"] = "ollama"
        err_buf = io.StringIO()
        with (
            mock.patch.object(
                SETUP.local_mode, "_load_local_manifest", return_value=non_basalt
            ),
            contextlib.redirect_stderr(err_buf),
        ):
            rc_bad = SETUP.local_mode.local_mode_main(["--sync-basalt-config"])
        self.assertEqual(1, rc_bad)
        self.assertIn("requires engine='basalt'", err_buf.getvalue())

    def test_mcp_cross_check_strict_markdownlint_and_ast_function_length(self):
        dot_root = REPO_ROOT / "dotagents"
        checks = []
        SETUP.validate._validate_local_models_manifest(
            dot_root,
            lambda cond, msg: checks.append((cond, msg)),
            mcp_obj={"rustxng": {}},
        )
        self.assertTrue(
            any(not c and "exists in mcp.json" in m for c, m in checks), checks
        )

        tmp = self.make_temp_dir()
        ml = tmp / "nvim" / ".markdownlint.json"
        ml.parent.mkdir(parents=True, exist_ok=True)
        ml.write_text("// comment\n{}\n", encoding="utf-8")
        ml_checks = []
        with mock.patch.object(SETUP, "REPO_ROOT", tmp):
            SETUP.validate._validate_markdownlint_config(
                lambda cond, msg: ml_checks.append((cond, msg))
            )
        self.assertTrue(any(not c and "markdownlint" in m for c, m in ml_checks))

        body = "\n".join(f"    x = {i}" for i in range(85))
        tree = ast.parse(f"def huge():\n{body}\n    return x\n")
        len_checks = []
        SETUP.astcheck._check_python_function_lengths(
            "demo.py",
            SETUP.astcheck._collect_function_lengths(tree),
            lambda cond, msg: len_checks.append((cond, msg)),
        )
        self.assertTrue(any(not c and "huge" in m for c, m in len_checks), len_checks)

        manifest, err = SETUP.load_dotagents_local_models(dot_root)
        self.assertEqual("", err)
        bad = json.loads(json.dumps(manifest))
        bad["runtime"]["auto_stop_on_exit"] = True
        errs = SETUP._validate_local_models_schema(bad, "local")
        self.assertTrue(any("auto_stop_on_exit" in e for e in errs), errs)

        ps1 = (dot_root / "local-dev.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("'-3'", ps1)
        self.assertIn("& py $ver", ps1)
        self.assertIn("PSNativeCommandUseErrorActionPreference", ps1)
        sh = (dot_root / "local-dev.sh").read_text(encoding="utf-8")
        self.assertIn("pwd -P", sh)
        dot_readme = (dot_root / "README.md").read_text(encoding="utf-8")
        self.assertNotIn('--loop "', dot_readme)
        self.assertIn("opencode.local.jsonc", dot_readme)


class Round2AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_is_crlf_rejects_lone_cr_and_lf(self):
        self.assertTrue(SETUP._is_crlf(b"a\r\nb\r\n"))
        self.assertFalse(SETUP._is_crlf(b"a\r\nb\r"))
        self.assertFalse(SETUP._is_crlf(b"a\r\nb\n"))
        self.assertFalse(SETUP._is_crlf(b"a\nb"))
        self.assertFalse(SETUP._is_crlf(b"a\rb"))

    def test_cmd_bat_and_ps1_validate_utf8_and_crlf(self):
        root = self.make_temp_dir()
        setup_cmd = root / "setup.cmd"
        setup_cmd.write_bytes(b"@echo off\r\n")
        bad_bat = root / "tool.bat"
        bad_bat.write_bytes(b"\xff\xfe\r\n")
        lone_cmd = root / "lone.cmd"
        lone_cmd.write_bytes(b"@echo off\r\nrem x\r")
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_cmd_files(
                [setup_cmd, bad_bat, lone_cmd],
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("tool.bat" in m and "UTF-8" in m for m in failures), failures
        )
        self.assertTrue(
            any("lone.cmd" in m and "CRLF" in m for m in failures), failures
        )
        bad_ps1 = root / "bad.ps1"
        bad_ps1.write_bytes(b"\xef\xbb\xbf\xff\xfe\r\n")
        ps_failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            with mock.patch.object(SETUP, "IS_WINDOWS", False):
                SETUP._validate_ps1_files(
                    [bad_ps1],
                    lambda cond, msg: ps_failures.append(msg) if not cond else None,
                )
        self.assertTrue(
            any("bad.ps1" in m and "UTF-8" in m for m in ps_failures), ps_failures
        )

    def test_remaining_text_files_and_jsonc_validation(self):
        root = self.make_temp_dir()
        license_file = root / "nvim" / "LICENSE"
        license_file.parent.mkdir()
        license_file.write_bytes(b"MIT\r\n")
        notes = root / "notes.txt"
        notes.write_bytes("hello\n".encode("utf-16"))
        good_jsonc = root / "good.jsonc"
        good_jsonc.write_bytes(b'// comment\n{"a": [1, 2,],}\n')
        bad_jsonc = root / "bad.jsonc"
        bad_jsonc.write_bytes(b'{"a": }\n')
        failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_text_files(
                [license_file, notes, good_jsonc, bad_jsonc],
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("nvim/LICENSE" in m and "LF" in m for m in failures), failures
        )
        self.assertTrue(
            any("notes.txt" in m and "UTF-8" in m for m in failures), failures
        )
        self.assertTrue(
            any("bad.jsonc" in m and "JSONC" in m for m in failures), failures
        )
        self.assertFalse(any("good.jsonc" in m for m in failures), failures)

    def test_models_schema_enforces_forbidden_patterns_on_slots_and_fallbacks(self):
        for slot in ("worker", "review", "title"):
            models = make_models()
            models[slot]["model"] = "forbidden-pro/model"
            errs = SETUP._validate_models_schema(models, "models.json")
            self.assertTrue(
                any(f"{slot}.model" in e and "forbidden" in e for e in errs), errs
            )
        models = make_models(fallbacks=["forbidden-pro/free"])
        errs = SETUP._validate_models_schema(models, "models.json")
        self.assertTrue(
            any("fallbacks[0]" in e and "forbidden" in e for e in errs), errs
        )

    def test_local_schema_requires_base_model_and_rejects_unknown_runtime_keys(
        self,
    ):
        for slot in ("orchestrator", "worker", "review", "title"):
            obj = self._local_models()
            obj[slot].pop("base_model", None)
            errs = SETUP._validate_local_models_schema(obj, "local.json")
            self.assertTrue(any(f"{slot}.base_model" in e for e in errs), errs)
        obj = self._local_models()
        obj["runtime"]["tool_output"]["bogus"] = 1
        obj["runtime"]["steps"]["coder"] = 28
        errs = SETUP._validate_local_models_schema(obj, "local.json")
        self.assertTrue(
            any("runtime.tool_output" in e and "unknown" in e for e in errs), errs
        )
        self.assertTrue(
            any("runtime.steps" in e and "unknown" in e for e in errs), errs
        )

    def test_build_basalt_config_covers_all_slot_base_models(self):
        manifest = self._local_models()
        bases = {
            "orchestrator": "orch-base",
            "worker": "worker-base",
            "review": "review-base",
            "title": "title-base",
        }
        for slot, base in bases.items():
            manifest[slot]["base_model"] = base
        cfg = SETUP.local_mode.build_basalt_config(manifest)
        aliases = [m["alias"] for m in cfg["models"]]
        self.assertEqual(set(bases.values()), set(aliases))
        self.assertEqual(len(bases), len(aliases))

    def test_resolve_user_path_expands_tilde_without_explicit_home(self):
        home = self.make_temp_dir()
        with mock.patch.object(SETUP, "get_home_dir", return_value=home):
            self.assertEqual(home, SETUP.resolve_user_path("~", None))
            self.assertEqual(home / "notes", SETUP.resolve_user_path("~/notes", None))
            self.assertEqual(home / "notes", SETUP.resolve_user_path("~\\notes", None))
        other = self.make_temp_dir()
        self.assertEqual(other / "x", SETUP.resolve_user_path("~/x", other))

    def test_setup_launcher_probes_python_312_plus_candidates(self):
        text = (REPO_ROOT / "setup").read_text(encoding="utf-8")
        self.assertIn("for ver in -3 -3.15 -3.14 -3.13 -3.12; do", text)
        self.assertIn('has_py py "$ver" && exec py "$ver"', text)
        self.assertIn("for cand in python python3; do", text)
        self.assertIn(
            "for cand in python3 python python3.15 python3.14 python3.13 python3.12; do",
            text,
        )


class Round3AuditRegressionTests(
    _TempWorkspaceMixin, _ToolchainMixin, unittest.TestCase
):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_local_dev_ps1_win32_quotes_and_help_exit_zero(self):
        if sys.platform != "win32":
            self.skipTest("powershell.exe regression test is Windows-only")
        ps_exe = shutil.which("powershell.exe")
        if not ps_exe:
            self.skipTest("powershell.exe is not available")
        script = REPO_ROOT / "dotagents" / "local-dev.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"sys.platform == 'win32'", raw)
        result = subprocess.run(
            [
                ps_exe,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "--help",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(0, result.returncode, msg=result.stderr)

    def test_basalt_health_requires_boolean_loaded(self):
        with mock.patch.object(
            SETUP.local_mode, "_http_json", return_value={"status": "ok"}
        ):
            self.assertEqual(
                (False, None),
                SETUP.local_mode._is_basalt_loaded("http://127.0.0.1:8080"),
            )
        with mock.patch.object(
            SETUP.local_mode, "_http_json", return_value={"loaded": "true"}
        ):
            self.assertEqual(
                (False, None),
                SETUP.local_mode._is_basalt_loaded("http://127.0.0.1:8080"),
            )
        payload = {"loaded": True}
        with mock.patch.object(SETUP.local_mode, "_http_json", return_value=payload):
            self.assertEqual(
                (True, payload),
                SETUP.local_mode._is_basalt_loaded("http://127.0.0.1:8080"),
            )

    def test_ensure_basalt_server_reprobes_after_eviction(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
            },
            "worker": {"base_model": "qwen4-35b-a3b"},
        }
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                side_effect=[(False, None), (True, {"loaded": True})],
            ) as probe,
            mock.patch.object(
                SETUP.local_mode,
                "_evict_conflicting_vram",
                return_value=["strata:qwen4-local"],
            ),
            mock.patch.object(SETUP.local_mode, "_http_json") as mock_http,
            mock.patch.object(SETUP.local_mode.subprocess, "Popen") as mock_popen,
        ):
            ok, info = SETUP.local_mode._ensure_basalt_server(
                manifest, skip_preflight=True
            )
        self.assertTrue(ok)
        self.assertEqual({"loaded": True}, info)
        self.assertEqual(2, probe.call_count)
        mock_http.assert_not_called()
        mock_popen.assert_not_called()

    def test_git_hooks_resolve_paths_with_non_empty_cdpath(self):
        sh_exe = self.require_sh()
        base = self.make_temp_dir()
        root = base / "repo"
        hooks = root / ".githooks"
        hooks.mkdir(parents=True)
        (base / "trap" / ".githooks").mkdir(parents=True)
        names = ("pre-commit", "pre-push", "post-merge", "post-rewrite")
        for name in names:
            dst = hooks / name
            shutil.copyfile(REPO_ROOT / ".githooks" / name, dst)
            os.chmod(dst, 0o755)
        setup_script = root / "setup"
        setup_script.write_text(
            "#!/usr/bin/env sh\nprintf 'HOOK_OK\\n'\n", encoding="utf-8", newline="\n"
        )
        os.chmod(setup_script, 0o755)
        (root / ".dotfiles-state.json").write_text("{}\n", encoding="utf-8")
        env = os.environ.copy()
        env["CDPATH"] = SETUP.to_slash(base / "trap")
        env.pop("DOTFILES_SKIP_HOOK", None)
        cases = (
            ("pre-commit", []),
            ("pre-push", []),
            ("post-merge", []),
            ("post-rewrite", ["rebase"]),
        )
        for name, extra in cases:
            with self.subTest(hook=name):
                result = subprocess.run(
                    [sh_exe, f".githooks/{name}", *extra],
                    cwd=str(root),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(0, result.returncode, msg=result.stderr)
                self.assertIn("HOOK_OK", result.stdout)

    def test_local_http_bypasses_proxy_env(self):
        with local_http_host() as host:
            env = {
                "HTTP_PROXY": "http://127.0.0.1:1",
                "http_proxy": "http://127.0.0.1:1",
            }
            with mock.patch.dict(os.environ, env):
                os.environ.pop("NO_PROXY", None)
                os.environ.pop("no_proxy", None)
                data = SETUP.local_mode._http_json(f"{host}/health", timeout=5)
                self.assertEqual({"loaded": True}, data)
                result = SETUP.local_mode._bench_sse_chat(host, "m", "hi", 4)
                self.assertEqual(2, result["tokens"])

    def test_write_utf8_no_bom_replaces_dangling_symlink(self):
        root = self.make_temp_dir()
        link = root / "dangling.md"
        target = root / "missing" / "dir" / "target.md"
        symlink_or_skip(self, target, link)
        self.assertTrue(os.path.islink(link))
        SETUP.write_utf8_no_bom(link, "new\n")
        self.assertFalse(os.path.islink(link))
        self.assertEqual("new\n", link.read_text(encoding="utf-8"))
        self.assertFalse((root / "missing").exists())

    def test_strict_utf8_rejected_across_validators(self):
        root = self.make_temp_dir()
        bad_md = root / "bad.md"
        bad_md.write_bytes(b"ok \xff\n")
        failures = []
        fail = lambda cond, msg: failures.append(msg) if not cond else None
        self.assertIsNone(
            SETUP._read_checked_text(bad_md, "Bad file", fail, require_utf8=True)
        )
        self.assertTrue(any("Bad file is valid UTF-8" in m for m in failures))
        bad_py = root / "bad.py"
        bad_py.write_bytes(b"x = '\xff'\n")
        py_failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_python_files(
                [bad_py],
                root / "setup.py",
                lambda cond, msg: py_failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("bad.py: UTF-8 without BOM" in m for m in py_failures), py_failures
        )
        bad_sh = root / "bad.sh"
        bad_sh.write_bytes(b"#!/bin/sh\necho \xff\n")
        sh_failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_shell_files(
                [bad_sh],
                lambda cond, msg: sh_failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("bad.sh: UTF-8 without BOM" in m for m in sh_failures), sh_failures
        )

    def test_global_text_validation_rejects_invalid_utf8(self):
        root = self.make_temp_dir()
        home = root / "home"
        home.mkdir()
        mode_path = SETUP.get_generated_mode_path(home)
        mode_path.parent.mkdir(parents=True)
        mode_path.write_bytes(b"mode \xff\n")
        failures = []
        fail = lambda cond, msg: failures.append(msg) if not cond else None
        SETUP._validate_generated_mode(home, fail)
        self.assertTrue(
            any("Generated agent mode is valid UTF-8" in m for m in failures),
            failures,
        )
        gemini = SETUP.get_gemini_instructions_path(home)
        gemini.parent.mkdir(parents=True)
        gemini.write_bytes(b"gemini \xff\n")
        g_failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            SETUP._validate_gemini_instructions(
                home,
                root,
                lambda cond, msg: g_failures.append(msg) if not cond else None,
                models=None,
                models_err="skip",
            )
        self.assertTrue(
            any("Gemini global instructions is valid UTF-8" in m for m in g_failures),
            g_failures,
        )
        dot_root = root / "dotagents"
        template = dot_root / ".agents" / "local-mode-models.template.json"
        template.parent.mkdir(parents=True)
        template.write_text("{}\n", encoding="utf-8")
        local_mode = SETUP.get_generated_local_mode_path(home)
        local_mode.write_bytes(b"local \xff\n")
        l_failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(SETUP, "REPO_ROOT", root):
                SETUP._validate_local_mode_files(
                    home,
                    dot_root,
                    lambda cond, msg: l_failures.append(msg) if not cond else None,
                    local_models={},
                )
        self.assertTrue(
            any("Generated local agent mode is valid UTF-8" in m for m in l_failures),
            l_failures,
        )

    def test_build_basalt_config_shared_base_model_max_ctx_and_worker_sampling(
        self,
    ):
        manifest = self._local_models()
        for slot in ("orchestrator", "worker", "review", "title"):
            manifest[slot]["base_model"] = "shared-base"
        manifest["orchestrator"]["num_ctx"] = 262144
        manifest["worker"]["num_ctx"] = 131072
        manifest["review"]["num_ctx"] = 196608
        manifest["worker"]["temperature"] = 0.35
        cfg = SETUP.local_mode.build_basalt_config(manifest)
        self.assertEqual(1, len(cfg["models"]))
        entry = cfg["models"][0]
        self.assertEqual("shared-base", entry["alias"])
        self.assertEqual(262144, entry["max-context"])
        self.assertEqual(0.35, entry["temperature"])


class Round4AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_idle_unloaded_basalt_blocks_strata_and_does_not_stop_external_strata(
        self,
    ):
        manifest = {
            "runtime": {
                "engine": "strata",
                "api_host": "http://127.0.0.1:8080",
                "strata_profile": "qwen4-local",
            }
        }
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                return_value=(False, {"loaded": False}),
            ),
            mock.patch.object(SETUP.local_mode, "_http_json") as mock_http,
            mock.patch.object(SETUP.local_mode.subprocess, "run") as mock_run,
        ):
            ok, detail = SETUP.local_mode._ensure_strata_server(manifest)
        self.assertFalse(ok)
        self.assertIn("Basalt is already serving", detail)
        mock_http.assert_not_called()
        mock_run.assert_not_called()

    def test_evict_conflicting_vram_treats_idle_basalt_on_api_host_as_basalt(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
                "strata_profile": "qwen4-local",
            }
        }
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_is_basalt_loaded",
                return_value=(False, {"loaded": False}),
            ),
            mock.patch.object(
                SETUP.local_mode, "_http_json", return_value={"models": []}
            ) as mock_http,
            mock.patch.object(SETUP.local_mode.shutil, "which", return_value="strata"),
            mock.patch.object(SETUP.local_mode.subprocess, "run") as mock_run,
        ):
            unloaded = SETUP.local_mode._evict_conflicting_vram(manifest)
        self.assertEqual([], unloaded)
        urls = [str(c.args[0]) for c in mock_http.call_args_list]
        self.assertFalse(any("/v1/models" in url for url in urls), urls)
        mock_run.assert_not_called()

    def test_probe_external_engine_rejects_malformed_basalt_health(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
            }
        }
        for payload in (["loaded"], {"loaded": "false"}, {"loaded": 1}):
            with self.subTest(payload=payload):
                with mock.patch.object(
                    SETUP.local_mode, "_http_json", return_value=payload
                ) as mock_http:
                    loaded, _detail, served, models_err = (
                        SETUP.local_mode._probe_external_engine(manifest)
                    )
                self.assertFalse(loaded)
                self.assertEqual(set(), served)
                self.assertEqual("", models_err)
                self.assertEqual(1, mock_http.call_count)
        with mock.patch.object(
            SETUP.local_mode, "_http_json", side_effect=[{"loaded": True}, ["bad"]]
        ):
            loaded, detail, served, models_err = (
                SETUP.local_mode._probe_external_engine(manifest)
            )
        self.assertTrue(loaded)
        self.assertEqual("loaded=True", detail)
        self.assertEqual(set(), served)
        self.assertEqual("empty model list", models_err)

    def test_malformed_http_json_payloads_guard_dict_access(self):
        ollama = {
            "runtime": {
                "engine": "ollama",
                "ollama_host": "http://127.0.0.1:11434",
            }
        }
        vram = {"total_vram_mib": 16000, "used_vram_mib": 0, "free_vram_mib": 16000}
        ram = {"total_ram_mib": 32000, "free_ram_mib": 32000, "commit_used_mib": 0}
        with (
            mock.patch.object(SETUP.local_mode, "_http_json", return_value=["bad"]),
            mock.patch.object(
                SETUP.local_mode, "query_gpu_vram_mib", return_value=vram
            ),
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=ram
            ),
        ):
            ok, checks = SETUP.local_mode.check_preflight(ollama)
            self.assertTrue(ok, msg=checks)
            self.assertEqual([], SETUP.local_mode._evict_conflicting_vram(ollama))
            smoke_ok, _detail = SETUP.local_mode._smoke_test_tool_call(
                "http://127.0.0.1:8080", "demo"
            )
            self.assertFalse(smoke_ok)
        with (
            mock.patch.object(
                SETUP.local_mode,
                "_ensure_ollama_server",
                return_value=(True, ["bad"]),
            ),
            mock.patch.object(SETUP.local_mode.shutil, "which", return_value="ollama"),
            mock.patch.object(SETUP.local_mode, "build_ollama_env", return_value={}),
        ):
            self.assertEqual(
                0,
                SETUP.local_mode._provision_ollama_models(ollama, False, False),
            )

    def test_get_json_state_tracks_cr_and_sync_json_object_require_lf(self):
        root = self.make_temp_dir()
        path = root / "cfg.jsonc"
        desired = {"a": 1}
        crlf = (json.dumps(desired, indent=2) + "\n").replace("\n", "\r\n")
        path.write_bytes(crlf.encode("utf-8"))
        state = SETUP.get_json_state(path)
        self.assertTrue(state["exists"])
        self.assertFalse(state["has_bom"])
        self.assertTrue(state["has_cr"])
        self.assertEqual(desired, state["obj"])
        row = SETUP.sync_json_object(
            "Generated local OpenCode config",
            path,
            desired,
            state,
            True,
            require_lf=True,
        )
        self.assertEqual("[PENDING]", row[2])
        row_ok = SETUP.sync_json_object(
            "Generated local OpenCode config", path, desired, state, True
        )
        self.assertEqual("[OK]", row_ok[2])
        row_fix = SETUP.sync_json_object(
            "Generated local OpenCode config",
            path,
            desired,
            state,
            False,
            require_lf=True,
        )
        self.assertEqual("[UPDATED]", row_fix[2])
        self.assertNotIn(b"\r", path.read_bytes())
        self.assertFalse(SETUP.get_json_state(path)["has_cr"])

    def test_sync_basalt_config_backup_preserves_mode_and_no_follow(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        cfg_path.write_text('{"version": 1}\n', encoding="utf-8")
        if not SETUP.IS_WINDOWS:
            os.chmod(cfg_path, 0o600)
        manifest = self._local_models()
        real_write = SETUP.local_mode.write_bytes_atomic
        calls = {}

        def spy(path, data, **kwargs):
            calls[Path(path)] = kwargs
            return real_write(path, data, **kwargs)

        with mock.patch.object(SETUP.local_mode, "write_bytes_atomic", side_effect=spy):
            changed, out = SETUP.local_mode.sync_basalt_config(manifest, cfg_path)
        self.assertTrue(changed)
        self.assertEqual(cfg_path, out)
        bak = cfg_path.with_suffix(".json.bak")
        self.assertIs(False, calls[bak].get("follow_symlinks"))
        if not SETUP.IS_WINDOWS:
            self.assertEqual(0o600, calls[cfg_path].get("mode"))
            self.assertEqual(0o600, stat.S_IMODE(os.stat(bak).st_mode))
            self.assertEqual(0o600, stat.S_IMODE(os.stat(cfg_path).st_mode))

    def test_sync_basalt_config_backup_replaces_symlink(self):
        tmp = self.make_temp_dir()
        cfg_path = tmp / "basalt_config.json"
        cfg_path.write_text('{"version": 1}\n', encoding="utf-8")
        original = cfg_path.read_bytes()
        target = tmp / "victim.json"
        target.write_text("keep\n", encoding="utf-8")
        bak = cfg_path.with_suffix(".json.bak")
        symlink_or_skip(self, target, bak)
        manifest = self._local_models()
        changed, _out = SETUP.local_mode.sync_basalt_config(manifest, cfg_path)
        self.assertTrue(changed)
        self.assertFalse(bak.is_symlink())
        self.assertEqual("keep\n", target.read_text(encoding="utf-8"))
        self.assertEqual(original, bak.read_bytes())

    def test_local_dev_shim_symlink_replaced_and_validation_rejects(self):
        from dotsetup.targets import _sync_local_dev_shim, render_local_dev_shim

        _n, desired, _e = render_local_dev_shim(Path("/work/dotfiles"), "posix")
        home = self.make_temp_dir()
        shim_path = home / ".local" / "bin" / "local-dev"
        shim_path.parent.mkdir(parents=True, exist_ok=True)
        target = home / "shim-target"
        target.write_bytes(desired)
        if not SETUP.IS_WINDOWS:
            os.chmod(target, 0o755)
        symlink_or_skip(self, target, shim_path)
        checks = []
        with (
            mock.patch.object(SETUP, "IS_WINDOWS", False),
            mock.patch.object(SETUP, "REPO_ROOT", Path("/work/dotfiles")),
        ):
            SETUP.validate_global._validate_local_dev_shim(
                home, lambda cond, msg: checks.append((cond, msg))
            )
            self.assertTrue(
                any(not cond and "not a symlink" in msg for cond, msg in checks),
                checks,
            )
            rows_chk = []
            with mock.patch.object(
                SETUP.targets, "_shim_needs_exec_bit", return_value=False
            ):
                _sync_local_dev_shim(rows_chk, home, Path("/work/dotfiles"), True)
            self.assertEqual("[PENDING]", rows_chk[0][2])
            rows_fix = []
            with mock.patch.object(
                SETUP.targets, "_shim_needs_exec_bit", return_value=False
            ):
                _sync_local_dev_shim(rows_fix, home, Path("/work/dotfiles"), False)
        self.assertEqual("[UPDATED]", rows_fix[0][2])
        self.assertFalse(shim_path.is_symlink())
        self.assertEqual(desired, shim_path.read_bytes())

    def test_any_bom_bytes_and_validators_reject_utf16_utf32(self):
        boms = (
            b"\xef\xbb\xbf",
            b"\xff\xfe\x00\x00",
            b"\x00\x00\xfe\xff",
            b"\xff\xfe",
            b"\xfe\xff",
        )
        for bom in boms:
            self.assertTrue(SETUP.has_any_bom_bytes(bom + b"x"))
        self.assertTrue(SETUP.has_bom_bytes(b"\xef\xbb\xbfx"))
        for bom in boms[1:]:
            self.assertFalse(SETUP.has_bom_bytes(bom + b"x"))
        root = self.make_temp_dir()
        setup_cmd = root / "setup.cmd"
        setup_cmd.write_bytes(b"@echo off\r\n")
        cases = (
            ("utf32be.cmd", b"\x00\x00\xfe\xff@echo off\r\n"),
            ("utf16le.cmd", b"\xff\xfe@\x00"),
        )
        for name, raw in cases:
            with self.subTest(name=name):
                bad = root / name
                bad.write_bytes(raw)
                failures = []
                with mock.patch.object(SETUP, "REPO_ROOT", root):
                    SETUP._validate_cmd_files(
                        [setup_cmd, bad],
                        lambda cond, msg: failures.append(msg) if not cond else None,
                    )
                self.assertTrue(
                    any(name in m and "UTF-8 without BOM" in m for m in failures),
                    failures,
                )
                self.assertTrue(SETUP.get_json_state(bad)["has_bom"])
                json_failures = []
                if raw.startswith((b"\x00\x00\xfe\xff",)):
                    json_path = root / "utf32be.json"
                    json_path.write_bytes(raw)
                    SETUP._load_validated_json_object(
                        json_path,
                        "UTF32 JSON",
                        lambda cond, msg: (
                            json_failures.append(msg) if not cond else None
                        ),
                    )
                    self.assertTrue(
                        any("UTF32 JSON has no BOM" in m for m in json_failures),
                        json_failures,
                    )
        text_failures = []
        SETUP._assert_utf8_no_bom_lf(
            b"\x00\x00\xfe\xffx",
            lambda cond, msg: text_failures.append(msg) if not cond else None,
            "utf32be has no BOM",
            "utf32be uses LF",
        )
        self.assertEqual(["utf32be has no BOM"], text_failures)


class Round5AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_jsonc_strict_json_null_and_empty_tracking(self):
        root = self.make_temp_dir()
        with self.assertRaises(ValueError):
            SETUP._parse_json_object_bytes(b"null")
        with self.assertRaises(ValueError):
            SETUP._parse_json_object_bytes(b'// c\n{"a": 1}\n')
        self.assertEqual(
            {"a": 1},
            SETUP._parse_json_object_bytes(b'// c\n{"a": 1,}\n', allow_jsonc=True),
        )
        strict = root / "settings.json"
        strict.write_bytes(b'// c\n{"a": 1}\n')
        self.assertTrue(SETUP.get_json_state(strict)["error"])
        strict_checks = []
        SETUP._load_validated_json_object(
            strict,
            "Strict JSON",
            lambda cond, msg: strict_checks.append((cond, msg)),
        )
        self.assertTrue(
            any(not cond and "parses cleanly" in msg for cond, msg in strict_checks),
            strict_checks,
        )
        jsonc = root / "cfg.jsonc"
        jsonc.write_bytes(b'// c\n{"a": 1,}\n')
        self.assertEqual({"a": 1}, SETUP.get_json_state(jsonc)["obj"])
        for name in ("empty.json", "empty.jsonc"):
            path = root / name
            path.write_bytes(b"")
            checks = []
            SETUP._load_validated_json_object(
                path, name, lambda cond, msg: checks.append((cond, msg))
            )
            self.assertTrue(
                any(not cond and "not empty" in msg for cond, msg in checks), checks
            )
        empty = root / "zero.json"
        empty.write_bytes(b"")
        state = SETUP.get_json_state(empty)
        self.assertTrue(state["is_empty"])
        self.assertEqual(
            "[PENDING]", SETUP.sync_json_object("Cfg", empty, {}, state, True)[2]
        )
        self.assertEqual(
            "[UPDATED]", SETUP.sync_json_object("Cfg", empty, {}, state, False)[2]
        )
        state_after = SETUP.get_json_state(empty)
        self.assertFalse(state_after["is_empty"])
        self.assertEqual(
            "[OK]",
            SETUP.sync_json_object("Cfg", empty, {}, state_after, True)[2],
        )

    def test_model_id_name_guards_require_nonempty_strings(self):
        strata = {"runtime": {"engine": "strata", "api_host": "http://127.0.0.1:8080"}}
        payload = {
            "data": [{}, {"id": None}, {"id": "  "}, {"id": 7}, {"id": " qwen "}]
        }
        with mock.patch.object(SETUP.local_mode, "_http_json", return_value=payload):
            loaded, _detail, served, _err = SETUP.local_mode._probe_external_engine(
                strata
            )
        self.assertTrue(loaded)
        self.assertEqual({"qwen"}, served)
        empty_payload = {"data": [{}, {"id": None}, {"id": "  "}, {"id": 7}]}
        with mock.patch.object(
            SETUP.local_mode, "_http_json", return_value=empty_payload
        ):
            loaded2, _detail2, served2, _err2 = SETUP.local_mode._probe_external_engine(
                strata
            )
        self.assertFalse(loaded2)
        self.assertEqual(set(), served2)
        manifest = {
            "runtime": {
                "engine": "ollama",
                "ollama_host": "http://127.0.0.1:11434",
            },
            "worker": {"model": "ollama/demo"},
        }
        vram = {"total_vram_mib": 16000, "used_vram_mib": 0, "free_vram_mib": 16000}
        ram = {"total_ram_mib": 32000, "free_ram_mib": 32000, "commit_used_mib": 0}

        def fake_http(url, *args, **kwargs):
            if url.endswith("/api/tags"):
                return {"models": [{}, {"name": None}, {"name": "  "}, {"name": 5}]}
            return {"models": []}

        with (
            mock.patch.object(SETUP.local_mode, "_http_json", side_effect=fake_http),
            mock.patch.object(
                SETUP.local_mode, "query_gpu_vram_mib", return_value=vram
            ),
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=ram
            ),
        ):
            ok, checks = SETUP.local_mode.check_preflight(manifest)
        self.assertFalse(ok)
        self.assertTrue(
            any(not cond and "Ollama model ready: demo" in msg for cond, msg in checks),
            checks,
        )

    def test_provision_and_evict_guard_ollama_names(self):
        manifest = {
            "runtime": {
                "engine": "ollama",
                "ollama_host": "http://127.0.0.1:11434",
            },
            "worker": {"model": "ollama/demo", "base_model": "base"},
        }
        captured = {}

        def fake_alias(role, slot, alias, fb, exe, host, env, existing, pull):
            captured["existing"] = set(existing)
            return 0

        with (
            mock.patch.object(
                SETUP.local_mode,
                "_ensure_ollama_server",
                return_value=(
                    True,
                    {
                        "models": [
                            {"name": None},
                            {"name": "  "},
                            {"name": 5},
                            {"name": " base:latest "},
                        ]
                    },
                ),
            ),
            mock.patch.object(SETUP.local_mode.shutil, "which", return_value="ollama"),
            mock.patch.object(SETUP.local_mode, "build_ollama_env", return_value={}),
            mock.patch.object(
                SETUP.local_preflight, "_provision_ollama_alias", side_effect=fake_alias
            ),
        ):
            rc = SETUP.local_mode._provision_ollama_models(manifest, False, False)
        self.assertEqual(0, rc)
        self.assertEqual({"base:latest"}, captured["existing"])
        calls = []

        def fake_evict_http(url, *args, **kwargs):
            calls.append(url)
            if url.endswith("/api/ps"):
                return {
                    "models": [
                        {"name": None},
                        {"name": "  "},
                        {"name": 5},
                        {"name": " real "},
                    ]
                }
            return {}

        with mock.patch.object(
            SETUP.local_mode, "_http_json", side_effect=fake_evict_http
        ):
            unloaded = SETUP.local_mode._evict_conflicting_vram(
                {
                    "runtime": {
                        "engine": "ollama",
                        "ollama_host": "http://127.0.0.1:11434",
                    }
                }
            )
        self.assertEqual(["real"], unloaded)
        self.assertTrue(any("/api/generate" in url for url in calls), calls)

    def test_ollama_preflight_detects_strata_on_api_host(self):
        manifest = {
            "runtime": {
                "engine": "ollama",
                "ollama_host": "http://127.0.0.1:11434",
                "api_host": "http://127.0.0.1:8080",
            }
        }
        vram = {"total_vram_mib": 16000, "used_vram_mib": 0, "free_vram_mib": 16000}
        ram = {"total_ram_mib": 32000, "free_ram_mib": 32000, "commit_used_mib": 0}

        def make_http(models_payload):
            def fake(url, *args, **kwargs):
                if url.endswith("/health"):
                    return {"status": "ok"}
                if url.endswith("/v1/models"):
                    return models_payload
                return {"models": []}

            return fake

        cases = (
            (None, True),
            ({"data": [{}, {"id": "  "}]}, True),
            ({"data": [{"id": "qwen"}]}, False),
        )
        for payload, expected_ok in cases:
            with self.subTest(payload=payload):
                with (
                    mock.patch.object(
                        SETUP.local_mode, "_http_json", side_effect=make_http(payload)
                    ),
                    mock.patch.object(
                        SETUP.local_mode,
                        "query_gpu_vram_mib",
                        return_value=vram,
                    ),
                    mock.patch.object(
                        SETUP.local_mode,
                        "query_system_memory_mib",
                        return_value=ram,
                    ),
                ):
                    ok, checks = SETUP.local_mode.check_preflight(manifest)
                self.assertEqual(expected_ok, ok, checks)
                collision = [
                    passed
                    for passed, msg in checks
                    if "No external api_host VRAM collision" in msg
                ]
                self.assertEqual([expected_ok], collision)

    def test_audit_decodes_utf32_and_repo_uses_shared_bom_helper(self):
        for raw in (
            "hello\n".encode("utf-32"),
            b"\x00\x00\xfe\xff" + "hello\n".encode("utf-32-be"),
        ):
            self.assertEqual("hello\n", SETUP._decode_text_for_scan(raw))
        self.assertEqual("hi\n", SETUP._decode_text_for_scan("hi\n".encode("utf-16")))
        self.assertIsNone(SETUP._decode_text_for_scan(b"a\x00b\x00"))
        utf32 = b"\x00\x00\xfe\xff" + "x".encode("utf-32-be")
        utf16 = b"\xff\xfe" + "x".encode("utf-16-le")
        self.assertFalse(SETUP._looks_binary(Path("x.txt"), utf32))
        self.assertFalse(SETUP._looks_binary(Path("x.txt"), utf16))
        self.assertTrue(SETUP._looks_binary(Path("x.txt"), b"\x00\x01"))

    def test_any_bom_helpers_and_sync_text_file_diagnostics(self):
        root = self.make_temp_dir()
        utf16 = root / "u16.txt"
        utf16.write_bytes("hello\n".encode("utf-16"))
        utf32 = root / "u32.txt"
        utf32.write_bytes(b"\x00\x00\xfe\xff" + "hello\n".encode("utf-32-be"))
        self.assertTrue(SETUP.has_bom(utf16))
        self.assertTrue(SETUP.has_bom(utf32))
        plain = root / "plain.txt"
        plain.write_bytes(b"hello\n")
        self.assertFalse(SETUP.has_bom(plain))
        row_bom = SETUP.sync_text_file("Text", utf32, "hello\n", True)
        self.assertEqual("[PENDING]", row_bom[2])
        self.assertEqual("Unexpected BOM", row_bom[3])
        crlf = root / "crlf.txt"
        crlf.write_bytes(b"hello\r\n")
        row_cr = SETUP.sync_text_file("Text", crlf, "hello\n", True)
        self.assertEqual("[PENDING]", row_cr[2])
        self.assertEqual("Unexpected CR line endings", row_cr[3])
        row_fix = SETUP.sync_text_file("Text", crlf, "hello\n", False)
        self.assertEqual("[UPDATED]", row_fix[2])
        self.assertEqual("hello\n", crlf.read_text(encoding="utf-8"))
        ml_root = self.make_temp_dir()
        ml = ml_root / "nvim" / ".markdownlint.json"
        ml.parent.mkdir(parents=True)
        ml.write_bytes('{"a": 1}\n'.encode("utf-16"))
        ml_checks = []
        with mock.patch.object(SETUP, "REPO_ROOT", ml_root):
            SETUP.validate._validate_markdownlint_config(
                lambda cond, msg: ml_checks.append((cond, msg))
            )
        self.assertTrue(any(not cond for cond, _msg in ml_checks), ml_checks)

    def test_basalt_gpu_sanitize_and_sync_config_bom_lf_and_backup(self):
        manifest = self._local_models()
        work = {"base_model": "demo"}
        for bad in (-1, True, "2", 1.5, None):
            section = SETUP.local_mode._basalt_model_section({}, {}, work, {"gpu": bad})
            self.assertEqual(0, section["gpu"], bad)
        good = SETUP.local_mode._basalt_model_section({}, {}, work, {"gpu": 3})
        self.assertEqual(3, good["gpu"])
        root = self.make_temp_dir()
        cfg = root / "basalt_config.json"
        changed, _ = SETUP.local_mode.sync_basalt_config(manifest, cfg)
        self.assertTrue(changed)
        payload = cfg.read_bytes()
        changed_again, _ = SETUP.local_mode.sync_basalt_config(manifest, cfg)
        self.assertFalse(changed_again)
        bom_payload = b"\xef\xbb\xbf" + payload
        cfg.write_bytes(bom_payload)
        real_read = Path.read_bytes
        reads = []

        def spy_read(self):
            reads.append(self)
            return real_read(self)

        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=spy_read):
            changed_bom, _ = SETUP.local_mode.sync_basalt_config(manifest, cfg)
        self.assertTrue(changed_bom)
        self.assertEqual([cfg], reads)
        self.assertEqual(bom_payload, cfg.with_suffix(".json.bak").read_bytes())
        self.assertNotIn(b"\xef\xbb\xbf", cfg.read_bytes())
        cfg.write_bytes(payload.replace(b"\n", b"\r\n"))
        changed_cr, _ = SETUP.local_mode.sync_basalt_config(manifest, cfg)
        self.assertTrue(changed_cr)
        self.assertEqual(payload, cfg.read_bytes())
        wide = payload.decode("utf-8").encode("utf-16")
        cfg.write_bytes(wide)
        with self.assertRaises(ValueError):
            SETUP.local_mode.sync_basalt_config(manifest, cfg)
        self.assertEqual(wide, cfg.read_bytes())

    def test_loopback_url_rejects_bad_port_userinfo_path_query_fragment(self):
        valid = (
            "http://127.0.0.1:8080",
            "https://localhost",
            "http://[::1]:8080/",
        )
        invalid = (
            "http://localhost:99999",
            "http://localhost:0",
            "http://localhost:abc",
            "http://user:pass@localhost:8080",
            "http://user@localhost:8080",
            "http://localhost:8080/?q=1",
            "http://localhost:8080?",
            "http://localhost:8080/#frag",
            "http://localhost:8080/v1",
            "http://example.com:8080",
        )
        for url in valid:
            errs = []
            SETUP._validate_loopback_url(url, "local", "api_host", errs)
            self.assertEqual([], errs, url)
        for url in invalid:
            errs = []
            SETUP._validate_loopback_url(url, "local", "api_host", errs)
            self.assertEqual(1, len(errs), url)
            self.assertIn("runtime.api_host", errs[0])

    def test_local_dev_shim_symlink_skips_reads_and_reports_updated(self):
        from dotsetup.targets import _sync_local_dev_shim, render_local_dev_shim

        _name, desired, _exec = render_local_dev_shim(Path("/work/dotfiles"), "posix")
        home = self.make_temp_dir()
        shim_path = home / ".local" / "bin" / "local-dev"
        rows = []
        with (
            mock.patch.object(SETUP, "IS_WINDOWS", False),
            mock.patch.object(Path, "is_symlink", autospec=True, return_value=True),
            mock.patch.object(
                Path, "is_file", autospec=True, side_effect=AssertionError("is_file")
            ),
            mock.patch.object(
                Path, "read_bytes", autospec=True, side_effect=AssertionError("read")
            ),
            mock.patch.object(
                SETUP.targets,
                "_shim_needs_exec_bit",
                side_effect=AssertionError("needs_exec"),
            ),
        ):
            _sync_local_dev_shim(rows, home, Path("/work/dotfiles"), False)
        self.assertEqual("[UPDATED]", rows[0][2])
        self.assertEqual(desired, shim_path.read_bytes())

    def test_write_bytes_atomic_direct_symlink_skips_stat(self):
        file_path = self.make_temp_dir() / "atomic.bin"
        file_path.write_bytes(b"old")
        real_stat = os.stat

        def guarded_stat(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and Path(path) == file_path:
                raise AssertionError("followed symlink")
            return real_stat(path, *args, **kwargs)

        with (
            mock.patch.object(SETUP, "IS_WINDOWS", False),
            mock.patch.object(SETUP.os.path, "exists", return_value=True),
            mock.patch.object(SETUP.os.path, "islink", return_value=True),
            mock.patch.object(SETUP.os, "stat", side_effect=guarded_stat),
        ):
            SETUP.write_bytes_atomic(file_path, b"new", follow_symlinks=False)
        self.assertEqual(b"new", file_path.read_bytes())


class Round6AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_strata_probe_rejects_running_basalt_server(self):
        manifest = {
            "runtime": {"engine": "strata", "api_host": "http://127.0.0.1:8080"}
        }
        expected = (
            False,
            "Basalt is serving on api_host; stop Basalt first",
            set(),
            "",
        )
        for loaded, health in ((True, {"loaded": True}), (False, {"loaded": False})):
            with self.subTest(health=health):
                with (
                    mock.patch.object(
                        SETUP.local_mode,
                        "_is_basalt_loaded",
                        return_value=(loaded, health),
                    ),
                    mock.patch.object(SETUP.local_mode, "_http_json") as mock_http,
                ):
                    result = SETUP.local_mode._probe_external_engine(manifest)
                self.assertEqual(expected, result)
                mock_http.assert_not_called()

    def test_case_insensitive_suffix_validation(self):
        root = self.make_temp_dir()
        setup_py = root / "setup.py"
        setup_py.write_text("", encoding="utf-8")
        bad_py = root / "Bad.PY"
        bad_py.write_bytes(b"print('x')\r\n")
        py_failures = []
        with mock.patch.object(SETUP, "REPO_ROOT", root):
            SETUP._validate_python_files(
                [bad_py],
                setup_py,
                lambda cond, msg: py_failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("Bad.PY" in m and "LF" in m for m in py_failures), py_failures
        )
        bad_ps1 = root / "Bad.PS1"
        bad_ps1.write_bytes(b"Write-Output 1\r\n")
        ps_failures = []
        with (
            mock.patch.object(SETUP, "REPO_ROOT", root),
            mock.patch.object(SETUP, "IS_WINDOWS", False),
        ):
            SETUP._validate_ps1_files(
                [bad_ps1],
                lambda cond, msg: ps_failures.append(msg) if not cond else None,
            )
        self.assertTrue(
            any("Bad.PS1" in m and "BOM" in m for m in ps_failures), ps_failures
        )
        for name, raw, needle in (
            ("Bad.JSON", b'{"a": }\n', "JSON syntax error"),
            ("Bad.JSONC", b'{"a": }\n', "JSONC syntax error"),
        ):
            path = root / name
            path.write_bytes(raw)
            failures = []
            SETUP._validate_structured_text(
                path,
                raw,
                name,
                lambda cond, msg: failures.append(msg) if not cond else None,
            )
            self.assertTrue(any(needle in m for m in failures), failures)

    def test_validate_encodings_selects_uppercase_lua(self):
        root = self.make_temp_dir()
        setup_py = root / "setup.py"
        setup_py.write_text("", encoding="utf-8")
        lua = root / "Bad.LUA"
        lua.write_bytes(b"return 1\n")
        captured, checks = [], []
        with (
            mock.patch.object(SETUP, "REPO_ROOT", root),
            contextlib.ExitStack() as stack,
        ):
            for name in (
                "_validate_python_files",
                "_validate_shell_and_ps1",
                "_validate_text_files",
            ):
                stack.enter_context(mock.patch.object(SETUP.validate_repo, name))
            stack.enter_context(
                mock.patch.object(
                    SETUP.validate_repo,
                    "_validate_lua_files",
                    side_effect=lambda files: captured.extend(files) or [],
                )
            )
            stack.enter_context(
                mock.patch.object(
                    SETUP.validate_repo, "_run_stylua_check", return_value=[]
                )
            )
            stack.enter_context(
                mock.patch.object(SETUP.audit, "_validate_portability_and_secrets")
            )
            stack.enter_context(
                mock.patch.object(SETUP.audit, "_validate_git_exec_modes")
            )
            SETUP._validate_encodings_and_git(
                [lua],
                lambda cond, msg: checks.append(msg) if not cond else None,
            )
        self.assertEqual([lua], captured)
        self.assertEqual([], checks)

    def test_comment_only_jsonc_is_empty_and_invalid(self):
        root = self.make_temp_dir()
        path = root / "comments.jsonc"
        path.write_bytes(b"// generated\n/* only comments */\n")
        state = SETUP.get_json_state(path)
        self.assertTrue(state["is_empty"])
        self.assertEqual("", state["error"])
        self.assertEqual(
            "[PENDING]", SETUP.sync_json_object("Cfg", path, {}, state, True)[2]
        )
        row = SETUP.sync_json_object("Cfg", path, {}, state, False)
        self.assertEqual("[UPDATED]", row[2])
        self.assertFalse(SETUP.get_json_state(path)["is_empty"])
        path.write_bytes(b"// only comment\n")
        checks = []
        SETUP._load_validated_json_object(
            path, "Comment-only JSONC", lambda cond, msg: checks.append((cond, msg))
        )
        self.assertTrue(
            any(not cond and "not empty" in msg for cond, msg in checks), checks
        )
        failures = []
        SETUP._validate_structured_text(
            path,
            path.read_bytes(),
            "comments.jsonc",
            lambda cond, msg: failures.append(msg) if not cond else None,
        )
        self.assertTrue(any("JSONC syntax error" in m for m in failures), failures)

    def test_strict_json_loads_rejects_nan_and_infinity(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            text = f'{{"a": {token}}}'.encode("utf-8")
            with self.subTest(token=token):
                with self.assertRaisesRegex(ValueError, "Non-standard JSON constant"):
                    SETUP.strict_json_loads(text.decode("utf-8"))
                with self.assertRaisesRegex(ValueError, "Non-standard JSON constant"):
                    SETUP._parse_json_object_bytes(text)
        root = self.make_temp_dir()
        manifest = self._local_models()
        cfg = root / "basalt_config.json"
        cfg.write_bytes(b'{"version": 2, "models": NaN}\n')
        with self.assertRaises(ValueError):
            SETUP.local_mode.sync_basalt_config(manifest, cfg)
        manifest_root = root / "root"
        agents = manifest_root / "dotagents" / ".agents"
        agents.mkdir(parents=True)
        (agents / "local-mode-models.template.json").write_bytes(b'{"runtime": NaN}\n')
        with self.assertRaises(ValueError):
            SETUP.local_mode._load_local_manifest(manifest_root)
        ml_root = self.make_temp_dir()
        ml = ml_root / "nvim" / ".markdownlint.json"
        ml.parent.mkdir()
        ml.write_bytes(b'{"a": NaN}\n')
        ml_checks = []
        with mock.patch.object(SETUP, "REPO_ROOT", ml_root):
            SETUP.validate._validate_markdownlint_config(
                lambda cond, msg: ml_checks.append((cond, msg))
            )
        self.assertTrue(any(not cond for cond, _msg in ml_checks), ml_checks)
        repo = self.make_dotagents_workspace()[0]
        (repo / "dotagents" / ".agents" / "models.json").write_bytes(
            b'{"worker": NaN}\n'
        )
        models, err = SETUP.load_dotagents_models(repo / "dotagents")
        self.assertIsNone(models)
        self.assertIn("Invalid JSON", err)

    def test_ollama_ps_rejects_malformed_size_entries(self):
        vram = {
            "total_vram_mib": 16000,
            "free_vram_mib": 15000,
            "used_vram_mib": 1000,
        }
        good = [{"name": "m", "size": 4096, "size_vram": 4096}]
        checks = SETUP._check_ollama_ps_and_vram(vram, good, {})
        self.assertEqual([True], [ok for ok, msg in checks if "0% CPU spill" in msg])
        bad_models = (
            [{}],
            [{"size": 4096}],
            [{"size": 0, "size_vram": 0}],
            [{"size": "4096", "size_vram": "4096"}],
            [{"size": 4096, "size_vram": "4096"}],
            [{"size": True, "size_vram": True}],
            [{"size": 4096.0, "size_vram": 4096.0}],
            [{"size": 4096, "size_vram": 2048}],
            [good[0], {"size_vram": "bad"}],
        )
        for ps_models in bad_models:
            with self.subTest(ps_models=ps_models):
                checks = SETUP._check_ollama_ps_and_vram(vram, ps_models, {})
                self.assertEqual(
                    [False], [ok for ok, msg in checks if "0% CPU spill" in msg]
                )

    def test_local_schema_forbidden_base_models_and_mcp_urls(self):
        for field in ("base_model", "fallback_base_model"):
            obj = self._local_models()
            obj["worker"][field] = "secret-model"
            obj["forbidden"] = ["secret"]
            errs = SETUP._validate_local_models_schema(obj, "local.json")
            self.assertTrue(
                any(f"worker.{field}" in e and "forbidden" in e for e in errs), errs
            )
        for url in (
            "https://example.test/mcp",
            "http://127.0.0.1:8080/mcp",
            "${TEST_MCP_URL}/mcp",
        ):
            errs = SETUP._validate_mcp_schema({"srv": {"url": url}}, "mcp.json")
            self.assertEqual([], errs, url)
        for url in (
            "ftp://example.test/mcp",
            "https://",
            "https://exa mple.test/mcp",
            "not-a-url",
            "//example.test/mcp",
            " https://example.test/mcp",
        ):
            errs = SETUP._validate_mcp_schema({"srv": {"url": url}}, "mcp.json")
            self.assertTrue(any("'url'" in e for e in errs), (url, errs))

    def test_basalt_model_section_rejects_non_string_model(self):
        work = {"base_model": "demo"}
        for bad in (123, None, "", "   ", ["m"], {"m": 1}, True):
            section = SETUP.local_mode._basalt_model_section(
                {}, {}, work, {"model": bad}
            )
            self.assertTrue(section["model"].endswith(".basalt"), (bad, section))
        good = SETUP.local_mode._basalt_model_section(
            {}, {}, work, {"model": "custom.basalt"}
        )
        self.assertEqual("custom.basalt", good["model"])

    def test_local_dev_shim_new_file_reports_updated_no_follow(self):
        from dotsetup.targets import _sync_local_dev_shim

        home = self.make_temp_dir()
        rows, calls = [], []
        real_write = SETUP.targets.write_bytes_atomic

        def spy(path, data, **kwargs):
            calls.append(kwargs)
            return real_write(path, data, **kwargs)

        with (
            mock.patch.object(SETUP, "IS_WINDOWS", False),
            mock.patch.object(SETUP.targets, "write_bytes_atomic", side_effect=spy),
        ):
            _sync_local_dev_shim(rows, home, Path("/work/dotfiles"), False)
        self.assertEqual("[UPDATED]", rows[0][2])
        self.assertEqual(1, len(calls))
        self.assertIs(False, calls[0].get("follow_symlinks"))

    def test_basalt_paths_expand_env_and_sync_places_bak(self):
        tmp = self.make_temp_dir().resolve()
        bin_file = tmp / "bin" / "basalt.bin"
        bin_file.parent.mkdir()
        bin_file.write_text("#!/bin/sh\n", encoding="utf-8")
        cfg = tmp / "configured.json"
        cfg.write_text('{"version": 1}\n', encoding="utf-8")
        env = {
            "BASALT_BIN": "${DOTFILES_TEST_BASALT_DIR}/bin/basalt.bin",
            "BASALT_CONFIG": "${DOTFILES_TEST_BASALT_DIR}/configured.json",
            "DOTFILES_TEST_BASALT_DIR": str(tmp),
        }
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(SETUP.shutil, "which", return_value=None),
        ):
            exe, cfg_path = SETUP.local_mode._resolve_basalt_paths()
        self.assertEqual(bin_file.resolve(), exe)
        self.assertEqual(cfg, cfg_path)
        original = cfg.read_bytes()
        calls = {}
        real_write = SETUP.local_mode.write_bytes_atomic

        def spy(path, data, **kwargs):
            calls[Path(path)] = kwargs
            return real_write(path, data, **kwargs)

        with mock.patch.object(SETUP.local_mode, "write_bytes_atomic", side_effect=spy):
            changed, out = SETUP.local_mode.sync_basalt_config(
                self._local_models(), cfg_path
            )
        self.assertTrue(changed)
        self.assertEqual(cfg_path, out)
        bak = cfg_path.with_suffix(".json.bak")
        self.assertEqual(original, bak.read_bytes())
        self.assertIs(False, calls[cfg_path].get("follow_symlinks"))
        self.assertIs(False, calls[bak].get("follow_symlinks"))

    def test_basalt_paths_replace_symlink_config_without_backup(self):
        tmp = self.make_temp_dir().resolve()
        target_cfg = tmp / "real.json"
        target_cfg.write_text('{"version": 1}\n', encoding="utf-8")
        original = target_cfg.read_bytes()
        cfg_link = tmp / "configured.json"
        symlink_or_skip(self, target_cfg, cfg_link)
        env = {"BASALT_CONFIG": str(cfg_link), "BASALT_BIN": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            _exe, cfg = SETUP.local_mode._resolve_basalt_paths()
        self.assertEqual(cfg_link, cfg)
        self.assertTrue(cfg.is_symlink())
        changed, out = SETUP.local_mode.sync_basalt_config(self._local_models(), cfg)
        self.assertTrue(changed)
        self.assertEqual(cfg, out)
        self.assertFalse(cfg.is_symlink())
        self.assertFalse(cfg.with_suffix(".json.bak").exists())
        self.assertEqual(original, target_cfg.read_bytes())
        self.assertEqual(
            SETUP.local_mode.build_basalt_config(self._local_models()),
            json.loads(cfg.read_text(encoding="utf-8")),
        )


class Round7AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_parse_sse_stream_guards_malformed_shapes(self):
        bad_payloads = (
            b"[]",
            b'"text"',
            b'{"usage":"bad"}',
            b'{"usage":{"completion_tokens":true}}',
            b'{"usage":{"completion_tokens":"8"}}',
            b'{"usage":{"completion_tokens":4.5}}',
            b'{"usage":{"completion_tokens":-3}}',
            b'{"choices":"bad"}',
            b'{"choices":["bad"]}',
            b'{"choices":[null]}',
            b'{"choices":[{"delta":"bad"}]}',
        )
        lines = [b"data: " + payload + b"\n" for payload in bad_payloads]
        lines.append(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n')
        lines.append(b"data: [DONE]\n")
        res = SETUP.local_mode._parse_sse_stream(lines, time.perf_counter())
        self.assertEqual(1, res["tokens"])

    def test_query_gpu_power_info_rejects_nonfinite_and_negative(self):
        def fake_run(stdout):
            return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        with mock.patch.object(
            SETUP.local_mode.shutil, "which", return_value="nvidia-smi"
        ):
            for stdout in (
                "nan, P0, 40\n",
                "inf, P0, 40\n",
                "-1, P0, 40\n",
                "100, P0, nan\n",
                "100, P0, inf\n",
                "100, P0, 1e309\n",
            ):
                with self.subTest(stdout=stdout):
                    with mock.patch.object(
                        SETUP.local_mode.subprocess,
                        "run",
                        return_value=fake_run(stdout),
                    ):
                        self.assertEqual({}, SETUP.local_bench.query_gpu_power_info())
            with mock.patch.object(
                SETUP.local_mode.subprocess,
                "run",
                return_value=fake_run("123.5, P0, 65.0\n"),
            ):
                self.assertEqual(
                    {"power_w": 123.5, "pstate": "P0", "temp_c": 65},
                    SETUP.local_bench.query_gpu_power_info(),
                )

    def test_openai_bench_summary_guards_power_w(self):
        results = {"coder_think": [{"tok_s": 10.0, "ttft_s": 1.0}]}
        mem = {"commit_used_mib": 100}
        for power_w in (float("nan"), float("inf"), -5.0, 0, True, 10**400):
            with self.subTest(power_w=power_w):
                with (
                    mock.patch.object(
                        SETUP.local_mode,
                        "query_system_memory_mib",
                        return_value=mem,
                    ),
                    mock.patch.object(
                        SETUP.local_mode,
                        "query_gpu_vram_mib",
                        return_value={},
                    ),
                    mock.patch.object(
                        SETUP.local_mode,
                        "query_gpu_power_info",
                        return_value={"power_w": power_w},
                    ),
                    self.captured_stdio() as (out, _err),
                ):
                    SETUP.local_bench._print_openai_bench_summary(results, mem, 512)
                self.assertIn("coder_tok_per_joule=0.0", out.getvalue())
        with (
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=mem
            ),
            mock.patch.object(SETUP.local_mode, "query_gpu_vram_mib", return_value={}),
            mock.patch.object(
                SETUP.local_mode,
                "query_gpu_power_info",
                return_value={"power_w": 50.0},
            ),
            self.captured_stdio() as (out, _err),
        ):
            SETUP.local_bench._print_openai_bench_summary(results, mem, 512)
        self.assertIn("coder_tok_per_joule=0.2", out.getvalue())

    def test_remote_mcp_url_rejects_hostless_and_bad_ports(self):
        for url in (
            "https://:8080/x",
            "https://user@/x",
            "https://example.test:0/x",
            "https://example.test:65536/x",
            "https://example.test:abc/x",
        ):
            with self.subTest(url=url):
                self.assertFalse(SETUP._is_valid_remote_mcp_url(url))
        for url in (
            "https://example.test:1/mcp",
            "https://example.test:65535/mcp",
            "${TEST_MCP_URL}/mcp",
        ):
            with self.subTest(url=url):
                self.assertTrue(SETUP._is_valid_remote_mcp_url(url))

    def test_sync_basalt_config_ignores_symlink_target(self):
        tmp = self.make_temp_dir()
        manifest = self._local_models()
        desired = SETUP.local_mode.build_basalt_config(manifest)
        payload = (json.dumps(desired, indent=2, allow_nan=False) + "\n").encode(
            "utf-8"
        )
        for idx, target_bytes in enumerate((b"{broken json", payload)):
            with self.subTest(case=idx):
                target = tmp / f"target-{idx}.json"
                target.write_bytes(target_bytes)
                cfg = tmp / f"cfg-{idx}.json"
                symlink_or_skip(self, target, cfg)
                calls = []
                real_write = SETUP.local_mode.write_bytes_atomic

                def spy(path, data, **kwargs):
                    calls.append((Path(path), kwargs))
                    return real_write(path, data, **kwargs)

                with mock.patch.object(
                    SETUP.local_mode, "write_bytes_atomic", side_effect=spy
                ):
                    changed, out = SETUP.local_mode.sync_basalt_config(manifest, cfg)
                self.assertTrue(changed)
                self.assertEqual(cfg, out)
                self.assertFalse(cfg.is_symlink())
                self.assertEqual(target_bytes, target.read_bytes())
                self.assertFalse(cfg.with_suffix(".json.bak").exists())
                self.assertEqual([cfg], [path for path, _kw in calls])
                self.assertIs(False, calls[0][1].get("follow_symlinks"))

    def test_bom_only_json_is_empty_and_rejected(self):
        root = self.make_temp_dir()
        for name in ("bom.json", "bom.jsonc"):
            with self.subTest(name=name):
                path = root / name
                path.write_bytes(b"\xef\xbb\xbf\n")
                state = SETUP.get_json_state(path)
                self.assertTrue(state["is_empty"])
                checks = []
                SETUP._load_validated_json_object(
                    path, name, lambda cond, msg: checks.append((cond, msg))
                )
                self.assertIn((False, f"{name} is not empty"), checks)
                self.assertNotIn((True, f"{name} parses cleanly"), checks)


class Round8AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_jsonc_backup_state_and_provider_drift_allow_jsonc(self):
        root = self.make_temp_dir()
        path = root / "opencode.jsonc"
        path.write_text("{}\n", encoding="utf-8")
        backup = root / "opencode.jsonc.bak.20260101"
        backup.write_bytes(b'{ // c\n "provider": {"p": {}}, }\n')
        self.assertTrue(SETUP.get_json_state(backup)["error"])
        self.assertEqual(
            {"provider": {"p": {}}},
            SETUP.get_json_state(backup, allow_jsonc=True)["obj"],
        )
        jsonc = root / "cfg.jsonc"
        jsonc.write_bytes(b'{ // c\n "a": 1, }\n')
        self.assertTrue(SETUP.get_json_state(jsonc, allow_jsonc=False)["error"])
        failures = []
        SETUP._validate_oc_provider_drift(
            lambda cond, msg: failures.append(msg) if not cond else None,
            {},
            path,
        )
        self.assertTrue(
            any("lost the 'provider'/'providers'" in m for m in failures), failures
        )

    def test_loopback_url_rejects_whitespace_params_and_empty_port(self):
        for url in (
            " http://127.0.0.1:8080",
            "http://127.0.0.1:8080 ",
            "http://127.0.0.1:8080\r\n",
            "http://localhost:8080/;param",
            "http://localhost:8080;p",
            "http://127.0.0.1:",
            "http://[::1]:",
        ):
            with self.subTest(url=url):
                errs = []
                SETUP._validate_loopback_url(url, "local", "api_host", errs)
                self.assertEqual(1, len(errs), url)

    def test_remote_mcp_url_placeholders_and_empty_port(self):
        for url in (
            "https://example.com:/mcp",
            "https://${HOST}:/mcp",
            "${BAD/mcp",
            "${A}://evil",
            "https://example.com:${BAD/mcp",
        ):
            with self.subTest(url=url):
                self.assertFalse(SETUP._is_valid_remote_mcp_url(url))
        for url in (
            "https://${HOST}:${PORT}/mcp",
            "${HOST}:${PORT}/mcp",
            "https://example.com:${PORT}/mcp",
            "${HOST}/mcp",
        ):
            with self.subTest(url=url):
                self.assertTrue(SETUP._is_valid_remote_mcp_url(url))

    def test_basalt_shared_base_model_ignores_omitted_num_ctx(self):
        manifest = self._local_models()
        for slot in ("orchestrator", "worker", "review", "title"):
            manifest[slot]["base_model"] = "shared-base"
        manifest["worker"]["num_ctx"] = 65536
        for slot in ("orchestrator", "review", "title"):
            manifest[slot].pop("num_ctx", None)
        cfg = SETUP.local_mode.build_basalt_config(manifest)
        self.assertEqual(1, len(cfg["models"]))
        self.assertEqual(65536, cfg["models"][0]["max-context"])

    def test_basalt_config_default_port_follows_scheme(self):
        manifest = self._local_models()
        for api_host, expected in (
            ("https://127.0.0.1", 443),
            ("http://localhost", 80),
            ("", 8080),
            (None, 8080),
            ("https://localhost:9443", 9443),
        ):
            with self.subTest(api_host=api_host):
                manifest["runtime"]["api_host"] = api_host
                cfg = SETUP.local_mode.build_basalt_config(manifest)
                self.assertEqual(expected, cfg["server"]["port"])

    def _run_bench_ids(self, manifest):
        calls = []

        def fake_chat(host, model, prompt, max_tokens, effort):
            calls.append(model)
            return {"tok_s": 1.0, "ttft_s": 0.5}

        mem = {"commit_used_mib": 100, "free_ram_mib": 1000}
        with (
            mock.patch.object(
                SETUP.local_mode, "_bench_sse_chat", side_effect=fake_chat
            ),
            mock.patch.object(
                SETUP.local_mode, "_smoke_test_tool_call", return_value=(True, "ok")
            ) as smoke,
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=mem
            ),
            mock.patch.object(SETUP.local_mode, "query_gpu_vram_mib", return_value={}),
            mock.patch.object(
                SETUP.local_mode, "query_gpu_power_info", return_value={}
            ),
            self.captured_stdio(),
        ):
            rc = SETUP.local_bench._run_openai_benchmark(manifest, 0)
        return rc, calls, smoke

    def test_openai_bench_uses_separate_orchestrator_and_worker_models(self):
        runtime = {"api_host": "http://127.0.0.1:8080"}
        manifest = {
            "runtime": runtime,
            "orchestrator": {"base_model": " root-model "},
            "worker": {"base_model": " coder-model "},
        }
        rc, calls, smoke = self._run_bench_ids(manifest)
        self.assertEqual(0, rc)
        self.assertEqual(["root-model", "coder-model"], calls)
        self.assertEqual("coder-model", smoke.call_args[0][1])
        fallback = {"runtime": runtime, "worker": {"base_model": "worker-only"}}
        rc, calls, _smoke = self._run_bench_ids(fallback)
        self.assertEqual(0, rc)
        self.assertEqual(["worker-only", "worker-only"], calls)
        default = {"runtime": runtime, "worker": {}}
        rc, calls, _smoke = self._run_bench_ids(default)
        self.assertEqual(0, rc)
        self.assertEqual(["qwen4-35b-a3b", "qwen4-35b-a3b"], calls)

    def test_local_engine_defaults_to_ollama_when_omitted(self):
        bad = {
            "runtime": {},
            "orchestrator": {"provider": "basalt", "model": "basalt/x"},
        }
        errs = SETUP._validate_local_engine_matches(bad, "local")
        self.assertEqual(2, len(errs))
        self.assertTrue(all("runtime.engine 'ollama'" in e for e in errs), errs)
        self.assertEqual(
            [],
            SETUP._validate_local_engine_matches(
                {"runtime": {}, "worker": {"provider": "ollama", "model": "ollama/x"}},
                "local",
            ),
        )
        self.assertEqual(
            [],
            SETUP._validate_local_engine_matches(
                {"runtime": {"engine": None}, "worker": {"model": "ollama/x"}}, "local"
            ),
        )
        self.assertEqual(
            [],
            SETUP._validate_local_engine_matches(
                {"runtime": {"engine": "bogus"}, "worker": {"model": "basalt/x"}},
                "local",
            ),
        )

    def test_jsonc_comment_removal_preserves_token_boundary(self):
        cleaned = SETUP.remove_jsonc_extras('{"a": 1/*c*/2}')
        self.assertEqual('{"a": 1 2}', cleaned)
        with self.assertRaises(json.JSONDecodeError):
            json.loads(cleaned)
        cleaned = SETUP.remove_jsonc_extras('{"b": t/*c*/rue}')
        self.assertEqual('{"b": t rue}', cleaned)
        with self.assertRaises(json.JSONDecodeError):
            json.loads(cleaned)


class Stage3AuditRegressionTests(_TempWorkspaceMixin, unittest.TestCase):
    def _local_models(self):
        obj, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        return json.loads(json.dumps(obj))

    def test_local_http_probes_catch_http_exceptions(self):
        manifest = {
            "runtime": {
                "engine": "ollama",
                "ollama_host": "http://127.0.0.1:11434",
                "api_host": "http://127.0.0.1:8080",
            }
        }
        err = http.client.HTTPException("bad status line")
        with mock.patch.object(SETUP.local_mode, "_http_json", side_effect=err):
            self.assertEqual(
                (False, None),
                SETUP.local_mode._is_basalt_loaded("http://127.0.0.1:8080"),
            )
            self.assertEqual([], SETUP.local_mode._evict_conflicting_vram(manifest))
            self.assertFalse(
                SETUP.local_server._api_host_responding("http://127.0.0.1:8080")
            )
        basalt = {"runtime": {"engine": "basalt", "api_host": "http://127.0.0.1:8080"}}
        with mock.patch.object(SETUP.local_mode, "_http_json", side_effect=err):
            loaded, detail, served, models_err = (
                SETUP.local_mode._probe_external_engine(basalt)
            )
        self.assertFalse(loaded)
        self.assertIn("unreachable", detail)
        self.assertEqual((set(), ""), (served, models_err))
        bench_err = http.client.IncompleteRead(b"x")
        with (
            mock.patch.object(
                SETUP.local_mode, "_bench_sse_chat", side_effect=bench_err
            ),
            self.captured_stdio() as (_out, err_buf),
        ):
            rc = SETUP.local_mode._run_openai_benchmark(
                {
                    "runtime": {"api_host": "http://127.0.0.1:8080"},
                    "worker": {"base_model": "worker"},
                },
                0,
            )
        self.assertEqual(1, rc)
        self.assertIn("Benchmark failed", err_buf.getvalue())

    def test_wait_api_host_stopped_bounds_polling(self):
        clock = [0.0]

        def advance(dt):
            clock[0] += dt

        with (
            mock.patch.object(
                SETUP.local_mode, "_http_json", return_value={"data": []}
            ) as mock_http,
            mock.patch.object(
                SETUP.local_mode.time, "monotonic", side_effect=lambda: clock[0]
            ),
            mock.patch.object(
                SETUP.local_mode.time, "sleep", side_effect=advance
            ) as mock_sleep,
        ):
            stopped = SETUP.local_server._wait_api_host_stopped(
                "http://127.0.0.1:8080", timeout_s=0.5
            )
        self.assertFalse(stopped)
        self.assertGreaterEqual(clock[0], 0.5)
        self.assertTrue(mock_http.called)
        self.assertTrue(mock_sleep.called)
        with mock.patch.object(
            SETUP.local_mode, "_http_json", side_effect=OSError("down")
        ):
            self.assertTrue(
                SETUP.local_server._wait_api_host_stopped(
                    "http://127.0.0.1:8080", timeout_s=0.5
                )
            )

    def test_stop_local_servers_escalates_on_posix_when_responding(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "strata_profile": "qwen4-local",
            }
        }
        calls = []

        def fake_which(name):
            if name == "pkill":
                return "pkill"
            return "strata" if name == "strata" else None

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _proc_result()

        with (
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_server, "_wait_api_host_stopped", return_value=False
            ) as mock_wait,
            mock.patch.object(SETUP.local_mode.shutil, "which", side_effect=fake_which),
            mock.patch.object(SETUP.local_mode.sys, "platform", "linux"),
            mock.patch.object(SETUP.local_mode.subprocess, "run", side_effect=fake_run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = SETUP.local_mode._stop_local_servers(manifest)
        self.assertEqual(0, rc)
        mock_wait.assert_called_once_with("http://127.0.0.1:8080")
        self.assertIn(["strata", "runtime", "stop", "--profile", "qwen4-local"], calls)
        self.assertIn(["pkill", "-9", "-f", "basalt serve"], calls)

    def test_cold_memory_budget_honors_reclaim_grace_flag(self):
        manifest = {"runtime": {"min_free_vram_mib": 13500, "min_free_ram_mib": 12288}}
        clock = [0.0]
        low = {"total_vram_mib": 16303, "free_vram_mib": 1000, "used_vram_mib": 15000}
        ok_vram = {
            "total_vram_mib": 16303,
            "free_vram_mib": 15000,
            "used_vram_mib": 1000,
        }
        ram = {"total_ram_mib": 32000, "free_ram_mib": 16000, "commit_used_mib": 100}
        with (
            mock.patch.object(
                SETUP.local_mode,
                "query_gpu_vram_mib",
                side_effect=[low, ok_vram],
            ),
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=ram
            ),
            mock.patch.object(
                SETUP.local_mode.time, "monotonic", side_effect=lambda: clock[0]
            ),
            mock.patch.object(
                SETUP.local_mode.time,
                "sleep",
                side_effect=lambda dt: clock.__setitem__(0, clock[0] + dt),
            ) as mock_sleep,
        ):
            ok, err = SETUP.local_mode._check_cold_memory_budget(
                manifest, evicted=False, reclaim_grace=True
            )
        self.assertTrue(ok, err)
        self.assertEqual("", err)
        self.assertTrue(mock_sleep.called)
        with (
            mock.patch.object(SETUP.local_mode, "query_gpu_vram_mib", return_value=low),
            mock.patch.object(
                SETUP.local_mode, "query_system_memory_mib", return_value=ram
            ),
        ):
            ok_nowait, _err = SETUP.local_mode._check_cold_memory_budget(
                manifest, evicted=False, reclaim_grace=False
            )
        self.assertFalse(ok_nowait)

    def test_provision_external_models_marks_grace_after_sync_stop(self):
        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
            },
            "worker": {"base_model": "qwen4-35b-a3b"},
        }
        cfg = self.make_temp_dir() / "basalt_config.json"
        with (
            mock.patch.object(
                SETUP.local_mode, "_resolve_basalt_paths", return_value=(None, cfg)
            ),
            mock.patch.object(
                SETUP.local_mode, "sync_basalt_config", return_value=(True, cfg)
            ),
            mock.patch.object(
                SETUP.local_mode, "_stop_local_servers", return_value=0
            ) as mock_stop,
            mock.patch.object(
                SETUP.local_mode,
                "_ensure_local_server",
                return_value=(False, "down"),
            ) as mock_ensure,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = SETUP.local_mode._provision_external_models(manifest, sync_cfg=True)
        self.assertEqual(1, rc)
        mock_stop.assert_called_once_with(manifest)
        mock_ensure.assert_called_once_with(
            manifest, skip_preflight=False, reclaim_grace=True
        )

    def test_provision_ollama_pulls_shared_base_once(self):
        manifest = {
            "runtime": {"engine": "ollama", "ollama_host": "http://127.0.0.1:11434"},
            "orchestrator": {
                "provider": "ollama",
                "model": "ollama/orch",
                "base_model": "qwen4",
            },
            "worker": {
                "provider": "ollama",
                "model": "ollama/worker",
                "base_model": "qwen4",
            },
            "review": {
                "provider": "ollama",
                "model": "ollama/review",
                "base_model": "qwen4",
            },
            "title": {
                "provider": "ollama",
                "model": "ollama/title",
                "base_model": "qwen4",
            },
        }
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            return _proc_result()

        with (
            mock.patch.object(
                SETUP.local_mode,
                "_ensure_ollama_server",
                return_value=(True, {"models": []}),
            ),
            mock.patch.object(SETUP.shutil, "which", return_value="ollama"),
            mock.patch.object(SETUP.local_mode, "build_ollama_env", return_value={}),
            mock.patch.object(
                SETUP.local_mode, "_smoke_test_tool_call", return_value=(True, "ok")
            ),
            mock.patch.object(SETUP.local_mode.subprocess, "run", side_effect=fake_run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = SETUP.provision_models(manifest, pull=True)
        self.assertEqual(0, rc)
        pulls = [cmd for cmd in commands if cmd[1] == "pull"]
        creates = [cmd for cmd in commands if cmd[1] == "create"]
        self.assertEqual([["ollama", "pull", "qwen4"]], pulls)
        self.assertEqual(4, len(creates))

    def test_explicit_missing_basalt_bin_does_not_fall_back(self):
        tmp = self.make_temp_dir().resolve()
        missing = tmp / "missing-basalt"
        cfg = tmp / "configured.json"
        env = {"BASALT_BIN": str(missing), "BASALT_CONFIG": str(cfg)}

        def fake_which(name):
            if name in ("basalt", "basalt.exe"):
                return str(tmp / "path-basalt")
            return None

        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(SETUP.shutil, "which", side_effect=fake_which),
        ):
            exe, cfg_path = SETUP.local_mode._resolve_basalt_paths()
        self.assertIsNone(exe)
        self.assertEqual(cfg, cfg_path)
        manifest = {
            "runtime": {"engine": "basalt", "api_host": "http://127.0.0.1:8080"}
        }
        with (
            mock.patch.object(
                SETUP.local_mode, "_is_basalt_loaded", return_value=(False, None)
            ),
            mock.patch.object(
                SETUP.local_mode, "_evict_conflicting_vram", return_value=[]
            ),
            mock.patch.object(
                SETUP.local_mode, "_resolve_basalt_paths", return_value=(None, cfg)
            ),
        ):
            ok, err = SETUP.local_mode._ensure_basalt_server(
                manifest, skip_preflight=True
            )
        self.assertFalse(ok)
        self.assertIn("basalt executable not found", err)

    def test_windows_registry_env_lookup_is_case_insensitive(self):
        mcp = {"gh": {"command": "npx", "requires_env": ["GITHUB_TOKEN"]}}
        with (
            mock.patch.object(
                SETUP,
                "_read_windows_user_env",
                return_value={"Github_Token": "placeholder"},
            ),
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(SETUP, "IS_WINDOWS", True),
        ):
            active, managed = SETUP._resolve_active_mcp_servers(mcp)
        self.assertEqual(["gh"], list(active))
        self.assertEqual(["gh"], managed)

    def test_configure_local_model_entry_clears_removed_managed_keys(self):
        entry = {
            "options": {
                "reasoningEffort": "high",
                "temperature": 0.7,
                "topP": 0.9,
                "userExtra": "keep",
            },
            "limit": {"context": 131072, "output": 4096},
        }
        cfg = {"reasoning_effort": None, "temperature": None, "top_p": None}
        SETUP._configure_local_model_entry(entry, cfg, "basalt", "label")
        self.assertEqual({"userExtra": "keep"}, entry["options"])
        self.assertNotIn("limit", entry)
        partial = {
            "options": {"reasoningEffort": "high", "userExtra": "keep"},
            "limit": {"context": 8192, "custom": 7},
        }
        SETUP._configure_local_model_entry(
            partial, {"temperature": 0.2}, "basalt", "label"
        )
        self.assertEqual({"temperature": 0.2, "userExtra": "keep"}, partial["options"])
        self.assertEqual({"custom": 7}, partial["limit"])
        plain = {"options": {}, "limit": {}}
        SETUP._configure_local_model_entry(plain, {}, "basalt", "label")
        self.assertNotIn("options", plain)
        self.assertNotIn("limit", plain)
        shared = {"options": {"reasoningEffort": "high", "temperature": 0.5}}
        SETUP._configure_local_model_entry(
            shared, {"temperature": 0.3}, "basalt", "label", merge_limits=True
        )
        self.assertEqual(
            {"reasoningEffort": "high", "temperature": 0.3}, shared["options"]
        )

    def test_audit_skips_symlinked_state_entries(self):
        secret = "ghp_" + "S" * 24
        cases = (
            (".handoff", None, ".handoff/leak.md", True),
            (".handoff", ".handoff", ".handoff/leak.md", False),
            (".handoff", ".handoff/sub", ".handoff/sub/leak.md", False),
            (".reports", ".reports/leak.md", ".reports/leak.md", False),
        )
        for state_dir, linked_rel, secret_rel, expect_fail in cases:
            with self.subTest(linked=linked_rel, state=state_dir):
                root = self.make_temp_dir()
                secret_file = root / secret_rel
                secret_file.parent.mkdir(parents=True, exist_ok=True)
                secret_file.write_text("leak " + secret + "\n", encoding="utf-8")
                linked = root / linked_rel if linked_rel else None
                failures = []
                with (
                    mock.patch.object(SETUP, "REPO_ROOT", root),
                    mock.patch.object(
                        Path,
                        "is_symlink",
                        autospec=True,
                        side_effect=lambda p: Path(str(p)) == linked,
                    ),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    SETUP._validate_portability_and_secrets(
                        [],
                        lambda cond, msg: failures.append(msg) if not cond else None,
                    )
                self.assertEqual(expect_fail, bool(failures), failures)


if __name__ == "__main__":
    unittest.main()
