"""Local inference server manager facade (config, telemetry, CLI, re-exports)."""

import argparse
import ctypes
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import runtime
from .bytesio import has_any_bom_bytes, has_wide_bom_bytes, write_bytes_atomic
from .jsonc import _json_equal, strict_json_loads
from .local_bench import (
    _bench_sse_chat,
    _parse_sse_stream,
    _run_openai_benchmark,
    query_gpu_power_info,
    run_benchmark,
)
from .local_preflight import (
    _check_external_engine_preflight,
    _check_ollama_ps_and_vram,
    _probe_external_engine,
    _provision_external_models,
    _provision_ollama_alias,
    _provision_ollama_models,
    _required_external_wire_ids,
    _required_ollama_aliases,
    _smoke_test_tool_call,
    _validate_ping_tool_calls,
    check_preflight,
    provision_models,
)
from .local_server import (
    _basalt_env,
    _check_cold_memory_budget,
    _ensure_basalt_server,
    _ensure_local_server,
    _ensure_ollama_server,
    _ensure_strata_server,
    _evict_conflicting_vram,
    _find_basalt_binary,
    _is_basalt_loaded,
    _resolve_basalt_paths,
    _stop_local_servers,
    _terminate_process,
    _wait_basalt_loaded,
)
from .manifests import _LOCAL_SLOTS, _validate_local_models_schema

_REPO_ROOT = Path(__file__).resolve().parent.parent
_HTTP_ERRORS = (
    urllib.error.URLError,
    http.client.HTTPException,
    OSError,
    ValueError,
)

__all__ = [
    "_HTTP_ERRORS",
    "_LOCAL_SLOTS",
    "_REPO_ROOT",
    "_MemoryStatusEx",
    "_load_local_manifest",
    "_engine_kind",
    "_http_json",
    "query_system_memory_mib",
    "query_gpu_vram_mib",
    "build_modelfile",
    "build_ollama_env",
    "_detached_kwargs",
    "_basalt_model_section",
    "_existing_basalt_model",
    "build_basalt_config",
    "sync_basalt_config",
    "_build_local_parser",
    "local_mode_main",
    "_is_basalt_loaded",
    "_evict_conflicting_vram",
    "_check_cold_memory_budget",
    "_find_basalt_binary",
    "_resolve_basalt_paths",
    "_basalt_env",
    "_terminate_process",
    "_wait_basalt_loaded",
    "_ensure_basalt_server",
    "_ensure_ollama_server",
    "_ensure_strata_server",
    "_ensure_local_server",
    "_stop_local_servers",
    "_required_ollama_aliases",
    "_check_ollama_ps_and_vram",
    "_required_external_wire_ids",
    "_probe_external_engine",
    "_check_external_engine_preflight",
    "check_preflight",
    "_validate_ping_tool_calls",
    "_smoke_test_tool_call",
    "_provision_external_models",
    "_provision_ollama_alias",
    "_provision_ollama_models",
    "provision_models",
    "_parse_sse_stream",
    "_bench_sse_chat",
    "query_gpu_power_info",
    "_run_openai_benchmark",
    "run_benchmark",
    "time",
]


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _load_local_manifest(repo_root: Path = None) -> dict:
    root = repo_root or _REPO_ROOT
    path = root / "dotagents" / ".agents" / "local-mode-models.template.json"
    obj = strict_json_loads(path.read_text(encoding="utf-8-sig"))
    errs = _validate_local_models_schema(
        obj, "dotagents/.agents/local-mode-models.template.json"
    )
    if errs:
        raise ValueError("; ".join(errs))
    return obj


def _engine_kind(manifest: dict) -> str:
    return str((manifest.get("runtime") or {}).get("engine") or "ollama").strip()


_MAX_HTTP_JSON_BYTES = 16 * 1024 * 1024


def _http_json(url: str, payload: dict = None, timeout: int = 30) -> dict:
    data = (
        None
        if payload is None
        else json.dumps(payload, allow_nan=False).encode("utf-8")
    )
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(_MAX_HTTP_JSON_BYTES + 1)
    if len(raw) > _MAX_HTTP_JSON_BYTES:
        raise ValueError("HTTP JSON response exceeds 16 MiB limit")
    return strict_json_loads(raw.decode("utf-8"))


def query_system_memory_mib() -> dict:
    if sys.platform == "win32":
        st = _MemoryStatusEx()
        st.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            used_commit = (st.ullTotalPageFile - st.ullAvailPageFile) // (1024 * 1024)
            return {
                "total_ram_mib": st.ullTotalPhys // (1024 * 1024),
                "free_ram_mib": st.ullAvailPhys // (1024 * 1024),
                "commit_used_mib": used_commit,
            }
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                vals[parts[0].rstrip(":")] = int(parts[1]) // 1024
        return {
            "total_ram_mib": vals.get("MemTotal", 0),
            "free_ram_mib": vals.get("MemAvailable", 0),
            "commit_used_mib": vals.get("Committed_AS", 0),
        }
    return {"total_ram_mib": 0, "free_ram_mib": 0, "commit_used_mib": 0}


def query_gpu_vram_mib() -> dict:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    cmd = [
        exe,
        "--query-gpu=memory.total,memory.free,memory.used",
        "--format=csv,noheader,nounits",
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if res.returncode != 0 or not res.stdout.strip():
        return {}
    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 3 or not all(p.isdigit() for p in parts[:3]):
        return {}
    return {
        "total_vram_mib": int(parts[0]),
        "free_vram_mib": int(parts[1]),
        "used_vram_mib": int(parts[2]),
    }


def build_modelfile(slot_cfg: dict, use_fallback: bool = False) -> str:
    base = (
        slot_cfg.get("fallback_base_model")
        if use_fallback
        else slot_cfg.get("base_model")
    )
    if not isinstance(base, str) or not base.strip():
        key = "fallback_base_model" if use_fallback else "base_model"
        raise ValueError(f"Missing {key} for Modelfile generation")
    lines = [f"FROM {base}"]
    for key in ("num_ctx", "num_predict", "temperature"):
        if slot_cfg.get(key) is not None:
            lines.append(f"PARAMETER {key} {slot_cfg[key]}")
    return "\n".join(lines) + "\n"


def build_ollama_env(manifest: dict, base_env: dict = None) -> dict:
    rt = manifest.get("runtime") or {}
    env = dict(os.environ if base_env is None else base_env)
    env["OLLAMA_FLASH_ATTENTION"] = "1" if rt.get("flash_attention", True) else "0"
    env["OLLAMA_KV_CACHE_TYPE"] = str(rt.get("kv_cache_type") or "q8_0")
    env["OLLAMA_MAX_LOADED_MODELS"] = str(int(rt.get("max_loaded_models", 1)))
    env["OLLAMA_NUM_PARALLEL"] = str(int(rt.get("num_parallel", 1)))
    env.setdefault("OLLAMA_KEEP_ALIVE", str(rt.get("keep_alive") or "30m"))
    parsed = urllib.parse.urlparse(
        str(rt.get("ollama_host") or "http://127.0.0.1:11434")
    )
    if parsed.netloc:
        env["OLLAMA_HOST"] = parsed.netloc
    return env


def _detached_kwargs(env: dict) -> dict:
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _basalt_model_section(rt: dict, basalt: dict, work: dict, existing_m: dict) -> dict:
    existing_gpu = existing_m.get("gpu", 0)
    if (
        isinstance(existing_gpu, bool)
        or not isinstance(existing_gpu, int)
        or existing_gpu < 0
    ):
        existing_gpu = 0
    existing_model = existing_m.get("model")
    if not isinstance(existing_model, str) or not existing_model.strip():
        existing_model = "models/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt"
    model_entry = {
        "model": existing_model,
        "alias": str(work.get("base_model") or "qwen4-35b-a3b"),
        "gpu": existing_gpu,
        "kv": str(rt.get("kv_cache_type") or "nvfp4"),
        "max-context": int(work.get("num_ctx") or 131072),
        "ple-io": str(rt.get("ple_io") or "direct"),
        "drafter": str(rt.get("drafter") or "dflash2"),
        "vision": str(rt.get("vision") or "off"),
        "max-running": int(basalt.get("max_running", 2)),
        "idle-unload": int(rt.get("idle_unload_sec", 900)),
        "thinking-max-codeblocks": int(basalt.get("thinking_max_codeblocks", 6)),
        "thinking-loop-tokens": int(basalt.get("thinking_loop_tokens", 192)),
        "fit-max-tokens": bool(basalt.get("fit_max_tokens", True)),
    }
    for src_k, dst_k in (
        ("temperature", "temperature"),
        ("top_p", "top-p"),
        ("top_k", "top-k"),
        ("min_p", "min-p"),
    ):
        if work.get(src_k) is not None:
            model_entry[dst_k] = work[src_k]
    return model_entry


def _existing_basalt_model(existing_cfg, alias: str = None) -> dict:
    if not isinstance(existing_cfg, dict):
        return {}
    models = existing_cfg.get("models")
    if not (isinstance(models, list) and models):
        return {}
    valid = [m for m in models if isinstance(m, dict)]
    if not valid:
        return {}
    if alias:
        for entry in valid:
            if entry.get("alias") == alias:
                return entry
    first = valid[0]
    if len(valid) == 1 and (not alias or not first.get("alias")):
        return first
    return {}


def _basalt_slot_aliases(manifest: dict) -> list:
    aliases = []
    for slot in _LOCAL_SLOTS:
        cfg = manifest.get(slot)
        base = cfg.get("base_model") if isinstance(cfg, dict) else None
        if isinstance(base, str) and base.strip() and base.strip() not in aliases:
            aliases.append(base.strip())
    if aliases:
        return aliases
    return ["qwen4-35b-a3b"]


def _basalt_alias_slots(manifest: dict, alias: str) -> list:
    matches = []
    for slot in _LOCAL_SLOTS:
        cfg = manifest.get(slot)
        base = cfg.get("base_model") if isinstance(cfg, dict) else None
        if isinstance(base, str) and base.strip() == alias:
            matches.append((slot, cfg))
    return matches


def _basalt_model_sections(
    rt: dict, basalt: dict, manifest: dict, existing_cfg
) -> list:
    work = manifest.get("worker") if isinstance(manifest.get("worker"), dict) else {}
    sections = []
    for alias in _basalt_slot_aliases(manifest):
        matches = _basalt_alias_slots(manifest, alias)
        slot_cfg = work
        for slot, matched in matches:
            if slot == "worker":
                slot_cfg = matched
                break
        else:
            if matches:
                slot_cfg = matches[0][1]
        cfg = dict(slot_cfg)
        cfg["base_model"] = alias
        if matches:
            ctxs = [
                int(c["num_ctx"])
                for _, c in matches
                if c.get("num_ctx") is not None
                and not isinstance(c.get("num_ctx"), bool)
            ]
            if ctxs:
                cfg["num_ctx"] = max(ctxs)
        existing_m = _existing_basalt_model(existing_cfg, alias)
        sections.append(_basalt_model_section(rt, basalt, cfg, existing_m))
    return sections


def build_basalt_config(manifest: dict, existing_cfg: dict = None) -> dict:
    rt = manifest.get("runtime") or {}
    basalt = rt.get("basalt") or {}
    api_host = str(rt.get("api_host") or "").strip()
    parsed = urllib.parse.urlparse(api_host or "http://127.0.0.1:8080")
    if parsed.port is not None:
        api_port = int(parsed.port)
    elif api_host:
        api_port = 443 if parsed.scheme == "https" else 80
    else:
        api_port = 8080
    server_cfg = {
        "host": parsed.hostname or "127.0.0.1",
        "port": api_port,
        "thinking-temperature": float(basalt.get("thinking_temperature", 0.6)),
        "force-call-on-reopen": bool(basalt.get("force_call_on_reopen", True)),
        "totals-file": str(basalt.get("totals_file") or "off"),
    }
    engine_cfg = {
        "vram-reserve-mib": int(basalt.get("vram_reserve_mib", 1024)),
        "ram-reserve-mib": int(basalt.get("ram_reserve_mib", 1536)),
        "checkpoint-pool-mib": int(basalt.get("checkpoint_pool_mib", 1536)),
        "prompt-cache": int(basalt.get("prompt_cache", 4)),
        "ple-row-cache": int(basalt.get("ple_row_cache", 2097152)),
        "prefill-cpu-share": float(basalt.get("prefill_cpu_share", 0.2)),
        "adapt-every": int(basalt.get("adapt_every", 2)),
    }
    return {
        "version": 2,
        "server": server_cfg,
        "engine": engine_cfg,
        "models": _basalt_model_sections(rt, basalt, manifest, existing_cfg),
    }


def sync_basalt_config(manifest: dict, cfg_path: Path = None) -> tuple:
    if cfg_path is None:
        _, cfg_path = _resolve_basalt_paths()
    is_symlink = cfg_path.is_symlink()
    existing = None
    raw = None
    if not is_symlink and cfg_path.is_file():
        raw = cfg_path.read_bytes()
        if has_wide_bom_bytes(raw):
            raise ValueError(f"Basalt config must be UTF-8: {cfg_path}")
        try:
            parsed = strict_json_loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"Basalt config is not valid JSON: {exc}")
        if not isinstance(parsed, dict):
            raise ValueError(f"Basalt config must be a JSON object: {cfg_path}")
        existing = parsed
    desired = build_basalt_config(manifest, existing_cfg=existing)
    if (
        raw is not None
        and (not has_any_bom_bytes(raw))
        and (b"\r" not in raw)
        and _json_equal(existing, desired)
    ):
        return False, cfg_path
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_mode = None
    if raw is not None:
        if not runtime.is_windows():
            cfg_mode = stat.S_IMODE(cfg_path.stat().st_mode)
        write_bytes_atomic(
            cfg_path.with_suffix(".json.bak"),
            raw,
            mode=cfg_mode,
            follow_symlinks=False,
        )
    payload = (json.dumps(desired, indent=2, allow_nan=False) + "\n").encode("utf-8")
    write_bytes_atomic(cfg_path, payload, mode=cfg_mode, follow_symlinks=False)
    return True, cfg_path


def _build_local_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local inference server manager (start, stop, doctor, provision, bench)"
    )
    parser.add_argument(
        "--doctor", action="store_true", help="Run zero-swap and model preflight checks"
    )
    parser.add_argument(
        "--provision",
        action="store_true",
        help="Verify/provision local engine models and tool_calls",
    )
    parser.add_argument(
        "--pull",
        action="store_true",
        help="Allow pulling missing base models during --provision",
    )
    parser.add_argument(
        "--use-fallback-root",
        action="store_true",
        help="Use fallback base model for Ollama root",
    )
    parser.add_argument(
        "--bench",
        action="store_true",
        help="Run local inference speed and VRAM/RAM benchmark",
    )
    parser.add_argument(
        "--rounds", type=int, default=2, help="Measured rounds for --bench"
    )
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help="Skip preflight check before starting server",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop local inference servers and release VRAM/RAM",
    )
    parser.add_argument(
        "--sync-basalt-config",
        action="store_true",
        help="Sync basalt_config.json from local-mode-models.template.json",
    )
    return parser


def _run_sync_basalt_config(manifest: dict, cfg_path: Path = None) -> int:
    if _engine_kind(manifest) != "basalt":
        print(
            f"[ERROR] --sync-basalt-config requires engine='basalt' (current: {_engine_kind(manifest)})",
            file=sys.stderr,
        )
        return 1
    try:
        changed, path = sync_basalt_config(manifest, cfg_path)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] Failed to sync Basalt config: {exc}", file=sys.stderr)
        return 1
    if changed:
        print(f"[UPDATED] Basalt config synced: {path}")
        _stop_local_servers(manifest)
    else:
        print(f"[OK] Basalt config already current: {path}")
    return 0


def local_mode_main(argv: list = None) -> int:
    args = _build_local_parser().parse_args(argv)
    manifest = _load_local_manifest()
    if args.stop:
        return _stop_local_servers(manifest)
    if args.provision:
        return provision_models(
            manifest,
            pull=args.pull,
            use_fallback_root=args.use_fallback_root,
            skip_preflight=args.skip_preflight,
            sync_cfg=args.sync_basalt_config,
        )
    if args.sync_basalt_config:
        return _run_sync_basalt_config(manifest)
    if args.bench:
        return run_benchmark(
            manifest, rounds=max(1, args.rounds), skip_preflight=args.skip_preflight
        )
    if not args.doctor:
        ok_srv, srv_err = _ensure_local_server(
            manifest, skip_preflight=args.skip_preflight
        )
        if not ok_srv:
            print(f"[ERROR] {srv_err}", file=sys.stderr)
            return 1
    ok, checks = check_preflight(manifest)
    if args.doctor or not ok:
        for passed, msg in checks:
            print(f"[{'PASS' if passed else 'FAIL'}] {msg}")
        if args.doctor:
            return 0 if ok else 1
        if not args.skip_preflight:
            print(
                "[ERROR] Preflight failed; run --provision or ./setup dotagents first.",
                file=sys.stderr,
            )
            return 1
    rt = manifest.get("runtime") or {}
    host = (
        rt.get("ollama_host", "http://127.0.0.1:11434")
        if _engine_kind(manifest) == "ollama"
        else rt.get("api_host", "http://127.0.0.1:8080")
    )
    print(f"[OK] Local server ready at {host} (use --stop to stop, --doctor to check)")
    return 0


if __name__ == "__main__":
    sys.exit(local_mode_main())
