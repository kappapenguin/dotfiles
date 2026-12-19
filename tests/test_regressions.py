"""Cross-cutting audit regression tests (Rounds 1-8 and Stage 3)."""

import ast
import contextlib
import http.client
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import time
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
    local_http_host,
    make_models,
    symlink_or_skip,
)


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
            '    set "PY_VER=%%V"',
            "    goto :run_py",
            "if defined DOTFILES_PY_MODULE goto :exec_module",
            '%PY_CMD% "%SETUP_PY%" %*',
            '%PY_CMD% -m "%DOTFILES_PY_MODULE%" %*',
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
        self.assertIn('set "DOTFILES_PY_MODULE=dotsetup.local_mode"', text)
        self.assertIn('call "C:\\work\\100%% & share\\dotfiles\\setup.cmd" %*', text)
        self.assertIn("exit /b %ERRORLEVEL%", text)
        self.assertNotIn("where py", text)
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
        self.assertIn("DOTFILES_PY_MODULE = 'dotsetup.local_mode'", ps1)
        self.assertIn("setup.cmd", ps1)
        self.assertIn("PSNativeCommandUseErrorActionPreference", ps1)
        sh = (dot_root / "local-dev.sh").read_text(encoding="utf-8")
        self.assertIn("pwd -P", sh)
        self.assertIn("DOTFILES_PY_MODULE=dotsetup.local_mode", sh)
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
        self.assertIn(b"DOTFILES_PY_MODULE", raw)
        self.assertIn(
            b"sys.platform == 'win32'", (REPO_ROOT / "setup.cmd").read_bytes()
        )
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

    def test_local_slots_keep_uniform_context_and_tiered_review_budget(self):
        manifest, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        ctxs = {
            manifest[slot]["num_ctx"] for slot in ("orchestrator", "worker", "review")
        }
        self.assertEqual(1, len(ctxs), ctxs)
        self.assertLessEqual(
            manifest["review"]["num_predict"], manifest["worker"]["num_predict"]
        )
        self.assertLess(
            manifest["runtime"]["steps"]["review"],
            manifest["runtime"]["steps"]["worker"],
        )

    def test_checked_tool_oserror_and_local_hardening_guards(self):
        with (
            mock.patch(
                "dotsetup.validate_repo._pick_lua_tool",
                return_value=("luac", "luac"),
            ),
            mock.patch.object(
                SETUP.subprocess, "run", side_effect=PermissionError("WinError 5")
            ),
        ):
            ev = SETUP._validate_lua_files([Path("a.lua")])
            self.assertTrue(any(e[0] == "assert" and not e[1] for e in ev), ev)
            sev = SETUP.validate_repo._run_stylua_check(
                [Path("a.lua")],
                "stylua",
                REPO_ROOT / "nvim" / "stylua.toml",
                REPO_ROOT / "nvim",
            )
            self.assertEqual([("assert", False, mock.ANY)], sev)
        self.assertEqual(
            subprocess.DEVNULL, SETUP._detached_kwargs({})["stdin"]
        )
        for bad_calls in (None, "bad", [{"function": "ping"}]):
            self.assertFalse(SETUP._validate_ping_tool_calls(bad_calls))

        multi = {
            "runtime": {"engine": "strata", "api_host": "http://127.0.0.1:8080"},
            "orchestrator": {"base_model": "   ", "model": "strata/orch-m", "reasoning_effort": "low"},
            "worker": {"base_model": "work-m", "reasoning_effort": "high"},
            "review": {"base_model": "rev-m", "reasoning_effort": "medium"},
            "title": {"base_model": "title-m"},
        }
        seen = []
        with (
            mock.patch.object(
                SETUP.local_mode, "_ensure_local_server", return_value=(True, "")
            ),
            mock.patch.object(
                SETUP.local_mode,
                "_smoke_test_tool_call",
                side_effect=lambda _h, mid, effort="none": (seen.append((mid, effort)) or True, "ok"),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(0, SETUP.local_mode._provision_external_models(multi))
        self.assertEqual(
            [
                ("orch-m", "low"),
                ("work-m", "high"),
                ("rev-m", "medium"),
                ("title-m", "none"),
            ],
            seen,
        )
        empty_m = {"runtime": {"engine": "strata", "api_host": "http://127.0.0.1:8080"}}
        with (
            mock.patch.object(
                SETUP.local_mode, "_ensure_local_server", return_value=(True, "")
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(1, SETUP.local_mode._provision_external_models(empty_m))

    def test_bounded_reads_strata_dedup_and_unreadable_local_cfg_guards(self):
        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return b"x" * n

        with mock.patch("urllib.request.OpenerDirector.open", return_value=_FakeResp()):
            with self.assertRaises(ValueError):
                SETUP.local_mode._http_json("http://127.0.0.1:8080/health")

        root = self.make_temp_dir()
        (root / ".reports").mkdir()
        huge = root / ".reports" / "big.log"
        with (
            mock.patch.object(SETUP, "REPO_ROOT", root),
            mock.patch.object(SETUP.audit, "_MAX_STATE_SCAN_BYTES", 8),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            huge.write_bytes(b"0123456789")
            fails = []
            SETUP._validate_portability_and_secrets(
                [], lambda cond, msg: fails.append(msg) if not cond else None
            )
            self.assertTrue(any("16 MiB" in m for m in fails), fails)

        manifest = {
            "runtime": {
                "engine": "basalt",
                "api_host": "http://127.0.0.1:8080",
                "ollama_host": "http://127.0.0.1:11434",
                "strata_profile": "p1",
            }
        }
        runs = []
        with (
            mock.patch.object(SETUP.local_mode, "_is_basalt_loaded", return_value=(False, None)),
            mock.patch.object(SETUP.local_mode, "_http_json", return_value={"data": []}),
            mock.patch.object(SETUP.local_mode.shutil, "which", return_value="strata"),
            mock.patch.object(
                SETUP.local_mode.subprocess,
                "run",
                side_effect=lambda c, **k: (runs.append(list(c)) or subprocess.CompletedProcess(c, 0)),
            ),
            mock.patch("dotsetup.local_server._wait_api_host_stopped", return_value=True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            SETUP.local_mode._stop_local_servers(manifest)
        self.assertEqual(1, sum(1 for c in runs if c[:3] == ["strata", "runtime", "stop"]))

        home = self.make_temp_dir()
        checks = []
        with (
            mock.patch("dotsetup.validate_global._validate_global_json_file", return_value={}),
            mock.patch.object(Path, "read_bytes", autospec=True, side_effect=OSError("denied")),
        ):
            SETUP.validate_global._validate_local_mode_files(
                home,
                REPO_ROOT / "dotagents",
                lambda cond, msg: checks.append((cond, msg)),
                local_models={"runtime": {}},
                local_err="",
            )
        self.assertTrue(any((not ok) and "is readable" in m for ok, m in checks), checks)


if __name__ == "__main__":
    unittest.main()
