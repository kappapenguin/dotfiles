"""Opt-in 100% local-only dev launcher, preflight zero-swap checker, provisioner, and benchmarker."""

import argparse
import ctypes
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .manifests import _validate_local_models_schema
from .opencode import _LOCAL_COMMANDS, _strip_provider_prefix
from .paths import get_generated_local_opencode_config_path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LOCAL_SLOTS = ("orchestrator", "worker", "review", "title")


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
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    errs = _validate_local_models_schema(obj, "dotagents/.agents/local-mode-models.template.json")
    if errs:
        raise ValueError("; ".join(errs))
    return obj


def _local_config_path() -> Path:
    return get_generated_local_opencode_config_path(Path.home())


def _engine_kind(manifest: dict) -> str:
    return str((manifest.get("runtime") or {}).get("engine") or "ollama").strip()


def _http_json(url: str, payload: dict = None, timeout: int = 30) -> dict:
    data = (
        None
        if payload is None
        else json.dumps(payload, allow_nan=False).encode("utf-8")
    )
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _basalt_model_section(rt: dict, basalt: dict, work: dict, existing_m: dict) -> dict:
    model_entry = {
        "model": str(
            existing_m.get("model") or "models/Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt"
        ),
        "alias": str(work.get("base_model") or "qwen4-35b-a3b"),
        "gpu": existing_m.get("gpu", 0),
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


def _existing_basalt_model(existing_cfg) -> dict:
    if not isinstance(existing_cfg, dict):
        return {}
    models = existing_cfg.get("models")
    if isinstance(models, list) and models and isinstance(models[0], dict):
        return models[0]
    return {}


def build_basalt_config(manifest: dict, existing_cfg: dict = None) -> dict:
    rt = manifest.get("runtime") or {}
    basalt = rt.get("basalt") or {}
    work = manifest.get("worker") or {}
    existing_m = _existing_basalt_model(existing_cfg)
    parsed = urllib.parse.urlparse(str(rt.get("api_host") or "http://127.0.0.1:8080"))
    server_cfg = {
        "host": parsed.hostname or "127.0.0.1",
        "port": int(parsed.port or 8080),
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
        "models": [_basalt_model_section(rt, basalt, work, existing_m)],
    }


def sync_basalt_config(manifest: dict, cfg_path: Path = None) -> tuple:
    if cfg_path is None:
        _, cfg_path = _resolve_basalt_paths()
    existing = None
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = None
    desired = build_basalt_config(manifest, existing_cfg=existing)
    if existing == desired:
        return False, cfg_path
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if cfg_path.is_file():
        cfg_path.with_suffix(".json.bak").write_bytes(cfg_path.read_bytes())
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(desired, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    tmp.replace(cfg_path)
    return True, cfg_path


def _is_basalt_loaded(host: str) -> tuple:
    try:
        h = _http_json(f"{host}/health", timeout=3)
        return bool(h.get("loaded")), h
    except (urllib.error.URLError, OSError, ValueError):
        return False, None


def _evict_conflicting_vram(manifest: dict) -> list:
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    unloaded = []
    try:
        ps_models = _http_json(f"{ollama_host}/api/ps", timeout=1).get("models") or []
    except (urllib.error.URLError, OSError, ValueError):
        ps_models = []
    for m in ps_models:
        name = m.get("name")
        if not name:
            continue
        try:
            _http_json(
                f"{ollama_host}/api/generate",
                payload={"model": name, "keep_alive": 0},
                timeout=10,
            )
            unloaded.append(name)
        except (urllib.error.URLError, OSError, ValueError):
            pass
    if _engine_kind(manifest) == "basalt":
        api_host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
        basalt_ok, _ = _is_basalt_loaded(api_host)
        if not basalt_ok:
            try:
                _http_json(f"{api_host}/v1/models", timeout=2)
                strata_exe = shutil.which("strata")
                if strata_exe:
                    profile = str(rt.get("strata_profile") or "qwen4-local")
                    subprocess.run(
                        [strata_exe, "runtime", "stop", "--profile", profile],
                        timeout=30,
                    )
                    unloaded.append(f"strata:{profile}")
            except (
                urllib.error.URLError,
                OSError,
                ValueError,
                subprocess.TimeoutExpired,
            ):
                pass
    return unloaded


def _check_cold_memory_budget(manifest: dict, evicted: bool = False) -> tuple:
    rt = manifest.get("runtime") or {}
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    min_ram = int(rt.get("min_free_ram_mib", 12288))
    deadline = time.monotonic() + (2.0 if evicted else 0.0)
    while True:
        vram = query_gpu_vram_mib()
        ram = query_system_memory_mib()
        vram_ok = bool(vram) and vram["free_vram_mib"] >= min_vram
        ram_ok = ram["free_ram_mib"] >= min_ram
        if (vram_ok and ram_ok) or time.monotonic() >= deadline:
            if not vram:
                return (
                    False,
                    "Cold preflight failed: nvidia-smi not found or GPU unreadable",
                )
            if not vram_ok:
                return (
                    False,
                    f"Cold preflight failed: free VRAM {vram['free_vram_mib']} MiB < {min_vram} MiB",
                )
            if not ram_ok:
                return (
                    False,
                    f"Cold preflight failed: free RAM {ram['free_ram_mib']} MiB < {min_ram} MiB (would risk SSD swap)",
                )
            return True, ""
        time.sleep(0.25)


def _find_basalt_binary(base_dir: Path, name: str):
    for direct in (base_dir / "bin" / name, base_dir / name):
        if direct.is_file() and os.access(direct, os.X_OK):
            return direct
    hits = []
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = [
            d for d in dirs if d not in (".venv", "models", "__pycache__", ".git")
        ]
        if name in files:
            cand = Path(root) / name
            if cand.is_file() and os.access(cand, os.X_OK):
                hits.append(cand)
    hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return hits[0] if hits else None


def _resolve_basalt_paths() -> tuple:
    env_bin = os.environ.get("BASALT_BIN", "").strip()
    env_cfg = os.environ.get("BASALT_CONFIG", "").strip()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    base_dir = (
        Path(local_app) / "Basalt"
        if (sys.platform == "win32" and local_app)
        else (Path.home() / ".local" / "share" / "basalt")
    )
    name = "basalt.exe" if sys.platform == "win32" else "basalt"
    exe = None
    if env_bin:
        cand = Path(env_bin).resolve()
        if cand.is_file():
            exe = cand
        elif shutil.which(env_bin):
            exe = Path(shutil.which(env_bin)).resolve()
    if not exe:
        found = shutil.which(name) or shutil.which("basalt")
        if found:
            exe = Path(found).resolve()
        elif base_dir.is_dir():
            exe = _find_basalt_binary(base_dir, name)
    cfg = (Path(env_cfg) if env_cfg else (base_dir / "basalt_config.json")).resolve()
    return exe, cfg


def _basalt_env() -> dict:
    env = os.environ.copy()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            cuda13 = (
                Path(local_app) / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v13"
            )
            if cuda13.is_dir():
                env["PATH"] = f"{cuda13}{os.pathsep}{env.get('PATH', '')}"
    return env


def _wait_basalt_loaded(host: str, timeout_s: float, proc=None) -> tuple:
    deadline = time.monotonic() + timeout_s
    t_start = time.monotonic()
    while time.monotonic() < deadline:
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                return False, f"basalt serve exited early with code {rc}"
        loaded, h = _is_basalt_loaded(host)
        if loaded:
            return True, h
        elapsed = time.monotonic() - t_start
        time.sleep(0.25 if elapsed < 4.0 else (0.5 if elapsed < 20.0 else 1.0))
    return False, f"Timed out waiting for Basalt /health loaded=true at {host}"


def _ensure_basalt_server(
    manifest: dict,
    timeout_s: float = 120.0,
    skip_preflight: bool = False,
    lifecycle: dict = None,
) -> tuple:
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    loaded, h = _is_basalt_loaded(host)
    if loaded:
        return True, h
    evicted = bool(_evict_conflicting_vram(manifest))
    if not skip_preflight:
        mem_ok, mem_err = _check_cold_memory_budget(manifest, evicted=evicted)
        if not mem_ok:
            return False, mem_err
    if isinstance(h, dict):
        wire_id = str(
            (manifest.get("worker") or {}).get("base_model") or "qwen4-35b-a3b"
        )
        try:
            _http_json(f"{host}/v1/load", payload={"model": wire_id}, timeout=30)
            return _wait_basalt_loaded(host, timeout_s)
        except Exception as exc:
            return False, f"failed to load Basalt model via {host}/v1/load: {exc}"
    exe, cfg = _resolve_basalt_paths()
    if not exe or not exe.is_file():
        return (
            False,
            "basalt executable not found (set BASALT_BIN or install under LocalAppData/Basalt)",
        )
    if not cfg.is_file():
        return False, f"Basalt config not found: {cfg}"
    popen_kw = _detached_kwargs(_basalt_env())
    if cfg.parent.is_dir():
        popen_kw["cwd"] = str(cfg.parent)
    try:
        proc = subprocess.Popen([str(exe), "serve", "--config", str(cfg)], **popen_kw)
    except OSError as exc:
        return False, f"failed to start Basalt server: {exc}"
    if isinstance(lifecycle, dict):
        lifecycle.update({"owned": True, "engine": "basalt", "proc": proc})
    return _wait_basalt_loaded(host, timeout_s, proc=proc)


def _ensure_ollama_server(manifest: dict, timeout_s: float = 10.0) -> tuple:
    host = str(
        (manifest.get("runtime") or {}).get("ollama_host") or "http://127.0.0.1:11434"
    ).rstrip("/")
    try:
        return True, _http_json(f"{host}/api/tags", timeout=3)
    except (urllib.error.URLError, OSError, ValueError):
        pass
    parsed = urllib.parse.urlparse(host)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False, f"Ollama unreachable at {host}"
    exe = shutil.which("ollama")
    if not exe:
        return False, "ollama executable not found in PATH"
    try:
        subprocess.Popen([exe, "serve"], **_detached_kwargs(build_ollama_env(manifest)))
    except OSError as exc:
        return False, f"failed to start Ollama server: {exc}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            return True, _http_json(f"{host}/api/tags", timeout=2)
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.25)
    return False, f"Timed out waiting for Ollama at {host}"


def _ensure_strata_server(manifest: dict, skip_preflight: bool = False) -> tuple:
    rt = manifest.get("runtime") or {}
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    basalt_ok, _ = _is_basalt_loaded(host)
    if basalt_ok:
        return (
            False,
            f"Basalt is already serving on {host}; stop Basalt before starting Strata",
        )
    try:
        return True, _http_json(f"{host}/v1/models", timeout=3)
    except (urllib.error.URLError, OSError, ValueError):
        pass
    evicted = bool(_evict_conflicting_vram(manifest))
    if not skip_preflight:
        mem_ok, mem_err = _check_cold_memory_budget(manifest, evicted=evicted)
        if not mem_ok:
            return False, mem_err
    exe = shutil.which("strata")
    if not exe:
        return False, "strata executable not found in PATH"
    profile = str(rt.get("strata_profile") or "qwen4-local")
    try:
        res = subprocess.run(
            [exe, "runtime", "start", "--profile", profile], timeout=120
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"strata runtime start failed for profile {profile}: {exc}"
    if res.returncode != 0:
        return False, f"strata runtime start failed for profile {profile}"
    try:
        return True, _http_json(f"{host}/v1/models", timeout=10)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"strata server unreachable after start at {host}: {exc}"


def _ensure_local_server(
    manifest: dict, skip_preflight: bool = False, lifecycle: dict = None
) -> tuple:
    engine = _engine_kind(manifest)
    if engine == "basalt":
        return _ensure_basalt_server(
            manifest, skip_preflight=skip_preflight, lifecycle=lifecycle
        )
    if engine == "strata":
        return _ensure_strata_server(manifest, skip_preflight=skip_preflight)
    return _ensure_ollama_server(manifest)


def _required_ollama_aliases(manifest: dict) -> list:
    aliases = []
    for role in _LOCAL_SLOTS:
        model_id = str((manifest.get(role) or {}).get("model") or "")
        if not model_id.startswith("ollama/"):
            continue
        alias = _strip_provider_prefix(model_id)
        if alias and alias not in aliases:
            aliases.append(alias)
    return aliases


def _check_ollama_ps_and_vram(vram: dict, ps_models: list, rt: dict) -> list:
    checks = []
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    max_vram = int(rt.get("max_vram_mib", 14100))
    max_loaded = int(rt.get("max_loaded_models", 1))
    ollama_vram = sum(int(m.get("size_vram") or 0) for m in ps_models) // (1024 * 1024)
    if vram:
        reclaimable = min(vram["used_vram_mib"], ollama_vram)
        eff_free = vram["free_vram_mib"] + reclaimable
        checks.append(
            (
                eff_free >= min_vram,
                f"VRAM effective_free={eff_free} MiB (free={vram['free_vram_mib']}, ollama={ollama_vram}, min={min_vram} MiB)",
            )
        )
    else:
        checks.append((False, "nvidia-smi not found or GPU unreadable"))
    if ps_models:
        checks.append(
            (
                len(ps_models) <= max_loaded,
                f"Ollama loaded models={len(ps_models)} (max {max_loaded})",
            )
        )
        no_spill = all(
            int(m.get("size_vram") or 0) == int(m.get("size") or 0) for m in ps_models
        )
        checks.append((no_spill, "Ollama loaded models 100% GPU (0% CPU spill)"))
        checks.append(
            (
                ollama_vram <= max_vram,
                f"Ollama VRAM={ollama_vram} MiB (max {max_vram} MiB)",
            )
        )
    return checks


def _required_external_wire_ids(manifest: dict) -> list:
    ids = []
    for role in _LOCAL_SLOTS:
        slot = manifest.get(role)
        if not isinstance(slot, dict):
            continue
        wid = str(
            slot.get("base_model")
            or _strip_provider_prefix(str(slot.get("model") or ""))
        ).strip()
        if wid and wid not in ids:
            ids.append(wid)
    return ids


def _probe_external_engine(manifest: dict) -> tuple:
    rt = manifest.get("runtime") or {}
    engine = _engine_kind(manifest)
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    loaded, detail, served_ids, models_err = False, "", set(), ""
    if engine == "basalt":
        try:
            h = _http_json(f"{host}/health", timeout=3)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, f"unreachable ({exc})", set(), ""
        loaded = bool(h.get("loaded"))
        detail = f"loaded={loaded}"
        if not loaded:
            return loaded, detail, served_ids, models_err
    try:
        data = _http_json(f"{host}/v1/models", timeout=3).get("data") or []
        served_ids = {str(m.get("id") or "") for m in data if isinstance(m, dict)}
        if engine != "basalt":
            loaded = bool(served_ids)
            detail = f"models={len(served_ids)}"
        elif not served_ids:
            models_err = "empty model list"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        models_err = str(exc)
        if engine != "basalt":
            detail = f"unreachable ({exc})"
    return loaded, detail, served_ids, models_err


def _check_external_engine_preflight(
    manifest: dict, vram: dict, ram: dict, ollama_ps: list
) -> list:
    rt = manifest.get("runtime") or {}
    engine = _engine_kind(manifest)
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    loaded, detail, served_ids, models_err = _probe_external_engine(manifest)
    checks = []
    max_vram = int(rt.get("max_vram_mib", 15100))
    min_vram = int(rt.get("min_free_vram_mib", 13500))
    if not vram:
        checks.append((False, "nvidia-smi not found or GPU unreadable"))
    elif loaded:
        checks.append(
            (
                vram["used_vram_mib"] <= max_vram,
                f"VRAM warm used={vram['used_vram_mib']} MiB (max {max_vram} MiB)",
            )
        )
    else:
        checks.append(
            (
                vram["free_vram_mib"] >= min_vram,
                f"VRAM cold free={vram['free_vram_mib']} MiB (min {min_vram} MiB)",
            )
        )
    min_ram = int(
        rt.get("min_steady_free_ram_mib", 1536)
        if loaded
        else rt.get("min_free_ram_mib", 12288)
    )
    checks.append(
        (
            ram["free_ram_mib"] >= min_ram,
            f"RAM {'warm' if loaded else 'cold'} free={ram['free_ram_mib']} MiB (min {min_ram} MiB)",
        )
    )
    checks.append(
        (not ollama_ps, f"No Ollama VRAM collision (loaded={len(ollama_ps)})")
    )
    checks.append((loaded, f"{engine} server ready at {host} ({detail})"))
    if loaded and engine == "basalt" and (models_err or not served_ids):
        reason = models_err or "empty model list"
        checks.append((False, f"{engine} /v1/models failed: {reason}"))
    if loaded:
        for wid in _required_external_wire_ids(manifest):
            checks.append((wid in served_ids, f"{engine} wire model exposed: {wid}"))
    return checks


def check_preflight(manifest: dict, cfg_path: Path = None) -> tuple:
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    vram = query_gpu_vram_mib()
    ram = query_system_memory_mib()
    ps_models, tags_names, ollama_err = [], set(), ""
    is_external = _engine_kind(manifest) in ("basalt", "strata")
    try:
        if not is_external:
            tags_names = {
                m.get("name", "")
                for m in (
                    _http_json(f"{ollama_host}/api/tags", timeout=1).get("models") or []
                )
            }
        ps_models = _http_json(f"{ollama_host}/api/ps", timeout=1).get("models") or []
    except (urllib.error.URLError, OSError, ValueError) as exc:
        ollama_err = str(exc)
    target_cfg = cfg_path or _local_config_path()
    if is_external:
        checks = _check_external_engine_preflight(manifest, vram, ram, ps_models)
        checks.append((target_cfg.is_file(), f"Local config exists: {target_cfg}"))
        return all(ok for ok, _ in checks), checks
    min_ram = int(rt.get("min_free_ram_mib", 6144))
    checks = _check_ollama_ps_and_vram(vram, ps_models, rt)
    api_host = str(rt.get("api_host") or "").rstrip("/")
    if api_host:
        ext_loaded, _ = _is_basalt_loaded(api_host)
        checks.append(
            (not ext_loaded, f"No external api_host VRAM collision at {api_host}")
        )
    checks.append(
        (
            ram["free_ram_mib"] >= min_ram,
            f"RAM free={ram['free_ram_mib']} MiB / total={ram['total_ram_mib']} MiB (min {min_ram} MiB)",
        )
    )
    checks.append((target_cfg.is_file(), f"Local config exists: {target_cfg}"))
    if ollama_err:
        checks.append((False, f"Ollama unreachable at {ollama_host}: {ollama_err}"))
    else:
        for alias in _required_ollama_aliases(manifest):
            present = alias in tags_names or f"{alias}:latest" in tags_names
            checks.append((present, f"Ollama model ready: {alias}"))
    return all(ok for ok, _ in checks), checks


def _validate_ping_tool_calls(calls: list) -> bool:
    if not calls or not isinstance(calls[0], dict):
        return False
    fn = calls[0].get("function") or {}
    if fn.get("name") != "ping":
        return False
    raw_args = fn.get("arguments")
    try:
        parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except (TypeError, ValueError):
        return False
    return isinstance(parsed, dict) and isinstance(parsed.get("value"), str)


def _smoke_test_tool_call(host: str, model_id: str, effort: str = "none") -> tuple:
    max_tok = (
        2048 if effort in ("high", "xhigh") else (512 if effort != "none" else 256)
    )
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Call ping with value 'ok'."}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "description": "Echo a value",
                    "parameters": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                },
            }
        ],
        "tool_choice": "required",
        "reasoning_effort": effort,
        "stream": False,
        "max_tokens": max_tok,
    }
    try:
        t0 = time.perf_counter()
        res = _http_json(f"{host}/v1/chat/completions", payload=payload, timeout=120)
        dt = round(time.perf_counter() - t0, 2)
        msg = ((res.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        valid = _validate_ping_tool_calls(calls)
        return (
            valid,
            f"{model_id} (effort={effort}): tool_calls={len(calls)} valid={valid} ({dt}s)",
        )
    except Exception as exc:
        return False, f"{model_id} (effort={effort}): tool_call smoke error: {exc}"


def _provision_external_models(
    manifest: dict, skip_preflight: bool = False, sync_cfg: bool = False
) -> int:
    rt = manifest.get("runtime") or {}
    if _engine_kind(manifest) == "basalt":
        _, cfg_path = _resolve_basalt_paths()
        if sync_cfg or not cfg_path.is_file():
            changed, _ = sync_basalt_config(manifest, cfg_path)
            if changed:
                print(f"[UPDATED] Basalt config synced: {cfg_path}")
                _stop_local_servers(manifest)
    ok_srv, err = _ensure_local_server(manifest, skip_preflight=skip_preflight)
    if not ok_srv:
        print(f"[ERROR] {err}", file=sys.stderr)
        return 1
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    worker = manifest.get("worker") or {}
    model_id = str(
        worker.get("base_model")
        or _strip_provider_prefix(str(worker.get("model") or ""))
    )
    efforts = []
    for role in _LOCAL_SLOTS:
        eff = (manifest.get(role) or {}).get("reasoning_effort")
        if isinstance(eff, str) and eff and eff not in efforts:
            efforts.append(eff)
    if not efforts:
        efforts = ["none", "low"]
    all_ok = True
    for effort in efforts:
        ok, detail = _smoke_test_tool_call(host, model_id, effort=effort)
        print(f"[{'PASS' if ok else 'FAIL'}] {detail}")
        all_ok = all_ok and ok
    return 0 if all_ok else 1


def _provision_ollama_alias(
    role: str,
    slot: dict,
    alias: str,
    use_fallback_root: bool,
    ollama_exe: str,
    host: str,
    ollama_env: dict,
    existing: set,
    pull: bool,
) -> int:
    fb = use_fallback_root and role == "orchestrator"
    key = "fallback_base_model" if fb else "base_model"
    base = slot.get(key)
    if not isinstance(base, str) or not base.strip():
        print(f"[ERROR] Missing {key} for slot '{role}'", file=sys.stderr)
        return 1
    if base not in existing and f"{base}:latest" not in existing:
        if not pull:
            print(
                f"[ERROR] Base model missing: {base} (re-run with --pull)",
                file=sys.stderr,
            )
            return 1
        if subprocess.run([ollama_exe, "pull", base], env=ollama_env).returncode != 0:
            return 1
    mf = build_modelfile(slot, use_fallback=fb)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".Modelfile", delete=False
    ) as tmp:
        tmp.write(mf)
        tmp_path = Path(tmp.name)
    try:
        rc = subprocess.run(
            [ollama_exe, "create", alias, "-f", str(tmp_path)], env=ollama_env
        ).returncode
    finally:
        tmp_path.unlink(missing_ok=True)
    if rc != 0:
        return rc
    ok, detail = _smoke_test_tool_call(host, alias)
    print(f"[{'PASS' if ok else 'WARN'}] {detail}")
    return 0


def _provision_ollama_models(
    manifest: dict, pull: bool, use_fallback_root: bool
) -> int:
    rt = manifest.get("runtime") or {}
    host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    ollama_exe = shutil.which("ollama")
    if not ollama_exe:
        print("[ERROR] ollama executable not found in PATH", file=sys.stderr)
        return 1
    ok_srv, tags_or_err = _ensure_ollama_server(manifest)
    if not ok_srv:
        print(f"[ERROR] {tags_or_err}", file=sys.stderr)
        return 1
    ollama_env = build_ollama_env(manifest)
    existing = {m.get("name", "") for m in (tags_or_err.get("models") or [])}
    seen = set()
    for role in _LOCAL_SLOTS:
        slot = manifest.get(role) or {}
        model_id = str(slot.get("model") or "")
        if not model_id.startswith("ollama/"):
            continue
        alias = _strip_provider_prefix(model_id)
        if not alias or alias in seen:
            continue
        seen.add(alias)
        rc = _provision_ollama_alias(
            role,
            slot,
            alias,
            use_fallback_root,
            ollama_exe,
            host,
            ollama_env,
            existing,
            pull,
        )
        if rc != 0:
            return rc
    return 0


def provision_models(
    manifest: dict,
    pull: bool = False,
    use_fallback_root: bool = False,
    skip_preflight: bool = False,
    sync_cfg: bool = False,
) -> int:
    if _engine_kind(manifest) in ("basalt", "strata"):
        return _provision_external_models(
            manifest, skip_preflight=skip_preflight, sync_cfg=sync_cfg
        )
    return _provision_ollama_models(manifest, pull, use_fallback_root)


def _parse_sse_stream(resp, t0: float) -> dict:
    t_first, chunks, comp_tokens = None, 0, 0
    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        ev = json.loads(body)
        usage = ev.get("usage")
        if isinstance(usage, dict) and usage.get("completion_tokens"):
            comp_tokens = int(usage["completion_tokens"])
        choices = ev.get("choices") or []
        if choices:
            delta = choices[0].get("delta") or {}
            if (
                delta.get("content")
                or delta.get("reasoning_content")
                or delta.get("reasoning")
                or delta.get("tool_calls")
            ):
                if t_first is None:
                    t_first = time.perf_counter()
                chunks += 1
    t_end = time.perf_counter()
    ttft = round((t_first - t0) if t_first is not None else (t_end - t0), 3)
    tokens = comp_tokens or chunks
    if chunks <= 1 or t_first is None:
        gen_dt = max(0.001, t_end - t0)
        tok_s = round(tokens / gen_dt, 1)
    else:
        gen_dt = max(0.001, t_end - t_first)
        tok_s = (
            round(max(1, tokens - 1) / gen_dt, 1)
            if tokens > 1
            else round(tokens / gen_dt, 1)
        )
    return {
        "ttft_s": ttft,
        "tok_s": tok_s,
        "tokens": tokens,
        "wall_s": round(t_end - t0, 3),
    }


def _bench_sse_chat(
    host: str, model_id: str, prompt: str, max_tokens: int, effort: str = None
) -> dict:
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
        "temperature": 0.1 if effort not in (None, "none") else 0.2,
    }
    if effort is not None:
        payload["reasoning_effort"] = effort
    req = urllib.request.Request(
        f"{host}/v1/chat/completions",
        data=json.dumps(payload, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=180) as resp:
        return _parse_sse_stream(resp, t0)


def query_gpu_power_info() -> dict:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    cmd = [
        exe,
        "--query-gpu=power.draw,pstate,temperature.gpu",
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
    if len(parts) < 3:
        return {}
    try:
        return {
            "power_w": float(parts[0]),
            "pstate": parts[1],
            "temp_c": int(float(parts[2])),
        }
    except ValueError:
        return {}


def _run_openai_benchmark(manifest: dict, rounds: int) -> int:
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    worker = manifest.get("worker") or {}
    model_id = str(
        worker.get("base_model")
        or _strip_provider_prefix(str(worker.get("model") or ""))
    )
    results = {"root_fast": [], "coder_think": []}
    mem_warm, min_free_ram = None, 10**9
    try:
        for idx in range(rounds + 1):
            tag = "warmup" if idx == 0 else f"round-{idx}"
            r1 = _bench_sse_chat(
                host, model_id, "日本語で1行だけ簡潔に応答せよ。", 96, "none"
            )
            r2 = _bench_sse_chat(
                host,
                model_id,
                "Write a 12-line Python function to compute Fibonacci iteratively with type hints.",
                512,
                "low",
            )
            mem_now = query_system_memory_mib()
            min_free_ram = min(min_free_ram, mem_now["free_ram_mib"])
            if idx == 0:
                mem_warm = mem_now
            else:
                results["root_fast"].append(r1)
                results["coder_think"].append(r2)
            print(f"[{tag}] root_fast={r1} | coder_think={r2}")
        ok_tc, tc_detail = _smoke_test_tool_call(host, model_id, effort="none")
        print(f"[TOOL] {'PASS' if ok_tc else 'FAIL'} {tc_detail}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[ERROR] Benchmark failed: {exc}", file=sys.stderr)
        return 1
    mem_after = query_system_memory_mib()
    vram = query_gpu_vram_mib()
    power = query_gpu_power_info()
    coder_med = (
        statistics.median(x["tok_s"] for x in results["coder_think"])
        if results["coder_think"]
        else 0.0
    )
    for label, items in results.items():
        if items:
            print(
                f"[MEDIAN] {label}: tok/s={statistics.median(x['tok_s'] for x in items)} ttft_s={statistics.median(x['ttft_s'] for x in items)}"
            )
    steady_delta = (
        mem_after["commit_used_mib"] - (mem_warm or mem_after)["commit_used_mib"]
    )
    tok_per_j = round(coder_med / power["power_w"], 2) if power.get("power_w") else 0.0
    print(
        f"[MEM] steady_commit_delta={steady_delta} MiB | min_free_ram={min_free_ram} MiB | vram={vram}"
    )
    print(f"[POWER] {power} | coder_tok_per_joule={tok_per_j}")
    return 0


def run_benchmark(manifest: dict, rounds: int = 2, skip_preflight: bool = False) -> int:
    ok_srv, err = _ensure_local_server(manifest, skip_preflight=skip_preflight)
    if not ok_srv:
        print(f"[ERROR] {err}", file=sys.stderr)
        return 1
    if _engine_kind(manifest) in ("basalt", "strata"):
        return _run_openai_benchmark(manifest, rounds)
    host = str(
        (manifest.get("runtime") or {}).get("ollama_host") or "http://127.0.0.1:11434"
    ).rstrip("/")
    root_alias = _strip_provider_prefix(manifest["orchestrator"]["model"])
    coder_alias = _strip_provider_prefix(manifest["worker"]["model"])
    root_key, coder_key = f"root:{root_alias}", f"coder:{coder_alias}"
    mem_before = query_system_memory_mib()
    results = {root_key: [], coder_key: []}
    try:
        for idx in range(rounds + 1):
            tag = "warmup" if idx == 0 else f"round-{idx}"
            r1 = _bench_sse_chat(
                host, root_alias, "日本語で1行だけ応答せよ。", 64, None
            )
            r2 = _bench_sse_chat(
                host,
                coder_alias,
                "Write a 10-line Python function to compute Fibonacci iteratively.",
                192,
                None,
            )
            if idx > 0:
                results[root_key].append(r1)
                results[coder_key].append(r2)
            print(f"[{tag}] root={r1} | coder={r2}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[ERROR] Benchmark failed: {exc}", file=sys.stderr)
        return 1
    mem_after = query_system_memory_mib()
    for alias, items in results.items():
        if items:
            print(
                f"[MEDIAN] {alias}: tok/s={statistics.median(x['tok_s'] for x in items)} ttft_s={statistics.median(x['ttft_s'] for x in items)}"
            )
    print(
        f"[MEM] commit_delta={mem_after['commit_used_mib'] - mem_before['commit_used_mib']} MiB | free_ram={mem_after['free_ram_mib']} MiB"
    )
    return 0


def _launch_opencode(
    cfg_path: Path, loop_prompt: str = None, extra_args: list = None
) -> int:
    exe = (
        (shutil.which("opencode.exe") or shutil.which("opencode"))
        if sys.platform == "win32"
        else shutil.which("opencode")
    )
    if not exe:
        print("[ERROR] opencode executable not found in PATH", file=sys.stderr)
        return 1
    env = os.environ.copy()
    env["OPENCODE_CONFIG"] = str(cfg_path)
    env["OPENCODE_AUTO_SHARE"] = "false"
    extras = list(extra_args or [])
    if loop_prompt is not None:
        if extras and extras[0] == "--":
            extras = extras[1:]
        msg = _LOCAL_COMMANDS["local-loop"]["template"].replace(
            "$ARGUMENTS", loop_prompt
        )
        cmd = [
            exe,
            "run",
            "--standalone",
            "--auto",
            "--archived",
            "--agent",
            "local-orchestrator",
            *extras,
            "--",
            msg,
        ]
        return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL).returncode
    cmd = [exe, "--standalone", *extras]
    return subprocess.run(cmd, env=env).returncode


def _stop_local_servers(manifest: dict) -> int:
    unloaded = _evict_conflicting_vram(manifest)
    rt = manifest.get("runtime") or {}
    strata_exe = shutil.which("strata")
    if strata_exe:
        profile = str(rt.get("strata_profile") or "qwen4-local")
        try:
            subprocess.run(
                [strata_exe, "runtime", "stop", "--profile", profile],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", "basalt.exe"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        pkill = shutil.which("pkill")
        if pkill:
            try:
                subprocess.run(
                    [pkill, "-f", "basalt serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
    print(f"[OK] Stopped local inference servers (unloaded ollama={unloaded})")
    return 0


def _release_session_server(
    manifest: dict,
    lifecycle: dict,
    stop_on_exit: bool = False,
    keep_server: bool = False,
):
    if stop_on_exit:
        _stop_local_servers(manifest)
        return
    rt = manifest.get("runtime") or {}
    if (
        keep_server
        or not rt.get("auto_stop_on_exit", True)
        or not lifecycle.get("owned")
    ):
        return
    proc = lifecycle.get("proc")
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()


def _build_local_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Opt-in 100% local-only autonomous dev mode"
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
        "--loop",
        dest="loop_prompt",
        default=None,
        help="Run headless autonomous improvement loop",
    )
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help="Skip preflight check before launching",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop local inference servers and release VRAM/RAM",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Launch interactive OpenCode TUI (default: start local server only)",
    )
    parser.add_argument(
        "--keep-server",
        action="store_true",
        help="Keep session-started local server running after exit",
    )
    parser.add_argument(
        "--stop-on-exit",
        action="store_true",
        help="Stop all local inference servers when session exits",
    )
    parser.add_argument(
        "--sync-basalt-config",
        action="store_true",
        help="Sync basalt_config.json from local-mode-models.template.json during --provision",
    )
    return parser


def local_mode_main(argv: list = None) -> int:
    args, extra = _build_local_parser().parse_known_args(argv)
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
    if args.bench:
        return run_benchmark(
            manifest, rounds=max(1, args.rounds), skip_preflight=args.skip_preflight
        )
    lifecycle = {}
    try:
        if not args.doctor:
            ok_srv, srv_err = _ensure_local_server(
                manifest, skip_preflight=args.skip_preflight, lifecycle=lifecycle
            )
            if not ok_srv:
                print(f"[ERROR] {srv_err}", file=sys.stderr)
                if not args.skip_preflight:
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
        if args.loop_prompt or args.tui or extra:
            return _launch_opencode(
                _local_config_path(), loop_prompt=args.loop_prompt, extra_args=extra
            )
        print(
            f"[OK] Local server ready at {manifest.get('runtime', {}).get('api_host', 'http://127.0.0.1:8080')} "
            "(use --tui or --loop to launch OpenCode, --stop to stop)"
        )
        return 0
    finally:
        keep = args.keep_server or (
            not args.loop_prompt and not args.tui and not extra
        )
        _release_session_server(
            manifest,
            lifecycle,
            stop_on_exit=args.stop_on_exit,
            keep_server=keep,
        )


if __name__ == "__main__":
    sys.exit(local_mode_main())
