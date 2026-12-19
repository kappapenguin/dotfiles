"""100% local inference server, preflight, benchmark, and config tests."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._support import REPO_ROOT, SETUP, _TempWorkspaceMixin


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
        self.assertEqual("medium", reviewer_m["options"]["reasoningEffort"])
        self.assertEqual("none", title_m["options"]["reasoningEffort"])
        self.assertEqual("Qwen4 (Thinking)", fast_m["name"])
        self.assertEqual("Qwen4 (No Thinking)", title_m["name"])
        self.assertEqual(131072, coder_m["limit"]["context"])
        self.assertEqual(4096, fast_m["limit"]["output"])
        self.assertEqual(16384, coder_m["limit"]["output"])
        self.assertEqual(4096, reviewer_m["limit"]["output"])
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
        self.assertEqual(
            "medium", cfg["agents"]["local-reviewer"]["options"]["reasoningEffort"]
        )
        self.assertEqual(12, cfg["agents"]["local-reviewer"]["steps"])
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
        self.assertIn('set "DOTFILES_PY_MODULE=dotsetup.local_mode"', w_text)
        self.assertIn('call "C:\\work\\dotfiles\\setup.cmd" %*', w_text)
        self.assertIn("exit /b %ERRORLEVEL%", w_text)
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

    def test_local_runtime_null_urls_and_engine_errors(self):
        base, err = SETUP.load_dotagents_local_models(REPO_ROOT / "dotagents")
        self.assertEqual("", err)
        for key in ("api_host", "ollama_host"):
            bad = json.loads(json.dumps(base))
            bad["runtime"][key] = None
            errs = SETUP._validate_local_models_schema(bad, "local")
            self.assertTrue(any(f"runtime.{key}" in e for e in errs), errs)
        bad_eng = json.loads(json.dumps(base))
        bad_eng["runtime"]["engine"] = None
        eng_errs = SETUP._validate_local_models_schema(bad_eng, "local")
        self.assertEqual(1, len(eng_errs), eng_errs)
        self.assertIn("runtime.engine", eng_errs[0])


if __name__ == "__main__":
    unittest.main()
