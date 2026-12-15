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
    path = root / "dotagents" / ".agents" / "models.local.json"
    obj = json.loads(path.read_text(encoding="utf-8"))
    errs = _validate_local_models_schema(obj, "dotagents/.agents/models.local.json")
    if errs:
        raise ValueError("; ".join(errs))
    return obj


def _local_config_path() -> Path:
    return get_generated_local_opencode_config_path(Path.home())


def _engine_kind(manifest: dict) -> str:
    return str((manifest.get("runtime") or {}).get("engine") or "ollama").strip()


def _http_json(url: str, payload: dict = None, timeout: int = 30) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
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


def _evict_conflicting_vram(manifest: dict) -> list:
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    unloaded = []
    try:
        ps_models = _http_json(f"{ollama_host}/api/ps", timeout=3).get("models") or []
    except (urllib.error.URLError, OSError, ValueError):
        return unloaded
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
    return unloaded


def _resolve_basalt_paths() -> tuple:
    env_bin = os.environ.get("BASALT_BIN", "").strip()
    env_cfg = os.environ.get("BASALT_CONFIG", "").strip()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    base_dir = (
        Path(local_app) / "Basalt"
        if (sys.platform == "win32" and local_app)
        else (Path.home() / ".local" / "share" / "basalt")
    )
    exe = Path(env_bin) if env_bin else None
    if not exe or not exe.is_file():
        found = shutil.which("basalt")
        if found:
            exe = Path(found)
        elif base_dir.is_dir():
            name = "basalt.exe" if sys.platform == "win32" else "basalt"
            hits = sorted(
                base_dir.rglob(name), key=lambda p: p.stat().st_mtime, reverse=True
            )
            exe = hits[0] if hits else None
    cfg = Path(env_cfg) if env_cfg else (base_dir / "basalt_config.json")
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


def _ensure_basalt_server(manifest: dict, timeout_s: float = 120.0) -> tuple:
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    try:
        h = _http_json(f"{host}/health", timeout=3)
        if h.get("loaded"):
            return True, h
    except (urllib.error.URLError, OSError, ValueError):
        pass
    _evict_conflicting_vram(manifest)
    exe, cfg = _resolve_basalt_paths()
    if not exe or not exe.is_file():
        return (
            False,
            "basalt executable not found (set BASALT_BIN or install under LocalAppData/Basalt)",
        )
    if not cfg.is_file():
        return False, f"Basalt config not found: {cfg}"
    subprocess.Popen(
        [str(exe), "serve", "--config", str(cfg)], **_detached_kwargs(_basalt_env())
    )
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            h = _http_json(f"{host}/health", timeout=3)
            if h.get("loaded"):
                return True, h
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(1.0)
    return False, f"Timed out waiting for Basalt /health loaded=true at {host}"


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
    subprocess.Popen([exe, "serve"], **_detached_kwargs(build_ollama_env(manifest)))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            return True, _http_json(f"{host}/api/tags", timeout=2)
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.25)
    return False, f"Timed out waiting for Ollama at {host}"


def _ensure_strata_server(manifest: dict) -> tuple:
    rt = manifest.get("runtime") or {}
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    try:
        return True, _http_json(f"{host}/v1/models", timeout=3)
    except (urllib.error.URLError, OSError, ValueError):
        pass
    _evict_conflicting_vram(manifest)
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


def _ensure_local_server(manifest: dict) -> tuple:
    engine = _engine_kind(manifest)
    if engine == "basalt":
        return _ensure_basalt_server(manifest)
    if engine == "strata":
        return _ensure_strata_server(manifest)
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


def _check_external_engine_preflight(
    manifest: dict, vram: dict, ram: dict, ollama_ps: list
) -> list:
    rt = manifest.get("runtime") or {}
    engine = _engine_kind(manifest)
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    loaded, detail = False, ""
    try:
        if engine == "basalt":
            h = _http_json(f"{host}/health", timeout=3)
            loaded = bool(h.get("loaded"))
            detail = f"loaded={loaded}"
        else:
            models = _http_json(f"{host}/v1/models", timeout=3).get("data") or []
            loaded = bool(models)
            detail = f"models={len(models)}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        detail = f"unreachable ({exc})"
    checks = []
    max_vram = int(rt.get("max_vram_mib", 14800))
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
    return checks


def check_preflight(manifest: dict, cfg_path: Path = None) -> tuple:
    rt = manifest.get("runtime") or {}
    ollama_host = str(rt.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/")
    vram = query_gpu_vram_mib()
    ram = query_system_memory_mib()
    ps_models, tags_names, ollama_err = [], set(), ""
    try:
        tags_names = {
            m.get("name", "")
            for m in (
                _http_json(f"{ollama_host}/api/tags", timeout=3).get("models") or []
            )
        }
        ps_models = _http_json(f"{ollama_host}/api/ps", timeout=3).get("models") or []
    except (urllib.error.URLError, OSError, ValueError) as exc:
        ollama_err = str(exc)
    target_cfg = cfg_path or _local_config_path()
    if _engine_kind(manifest) in ("basalt", "strata"):
        checks = _check_external_engine_preflight(manifest, vram, ram, ps_models)
        checks.append((target_cfg.is_file(), f"Local config exists: {target_cfg}"))
        return all(ok for ok, _ in checks), checks
    min_ram = int(rt.get("min_free_ram_mib", 6144))
    checks = _check_ollama_ps_and_vram(vram, ps_models, rt)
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


def _smoke_test_tool_call(host: str, model_id: str, effort: str = "none") -> tuple:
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
        "max_tokens": 512 if effort != "none" else 256,
    }
    try:
        t0 = time.perf_counter()
        res = _http_json(f"{host}/v1/chat/completions", payload=payload, timeout=120)
        dt = round(time.perf_counter() - t0, 2)
        msg = ((res.get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        return bool(
            calls
        ), f"{model_id} (effort={effort}): tool_calls={len(calls)} ({dt}s)"
    except Exception as exc:
        return False, f"{model_id} (effort={effort}): tool_call smoke error: {exc}"


def _provision_external_models(manifest: dict) -> int:
    rt = manifest.get("runtime") or {}
    ok_srv, err = _ensure_local_server(manifest)
    if not ok_srv:
        print(f"[ERROR] {err}", file=sys.stderr)
        return 1
    host = str(rt.get("api_host") or "http://127.0.0.1:8080").rstrip("/")
    model_id = str(manifest["worker"]["base_model"])
    all_ok = True
    for effort in ("none", "low"):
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
    manifest: dict, pull: bool = False, use_fallback_root: bool = False
) -> int:
    if _engine_kind(manifest) in ("basalt", "strata"):
        return _provision_external_models(manifest)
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
                or delta.get("tool_calls")
            ):
                if t_first is None:
                    t_first = time.perf_counter()
                chunks += 1
    t_end = time.perf_counter()
    ttft = round((t_first - t0) if t_first is not None else (t_end - t0), 3)
    tokens = comp_tokens or chunks
    gen_dt = max(0.001, (t_end - t_first) if t_first is not None else (t_end - t0))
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
    host: str, model_id: str, prompt: str, max_tokens: int, effort: str
) -> dict:
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
        "reasoning_effort": effort,
        "temperature": 0.1 if effort != "none" else 0.2,
    }
    req = urllib.request.Request(
        f"{host}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=180) as resp:
        return _parse_sse_stream(resp, t0)


def _run_openai_benchmark(manifest: dict, rounds: int) -> int:
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    model_id = str(manifest["worker"]["base_model"])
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
    for label, items in results.items():
        if items:
            print(
                f"[MEDIAN] {label}: tok/s={statistics.median(x['tok_s'] for x in items)} ttft_s={statistics.median(x['ttft_s'] for x in items)}"
            )
    steady_delta = (
        mem_after["commit_used_mib"] - (mem_warm or mem_after)["commit_used_mib"]
    )
    print(
        f"[MEM] steady_commit_delta={steady_delta} MiB | min_free_ram={min_free_ram} MiB | vram={vram}"
    )
    return 0


def run_benchmark(manifest: dict, rounds: int = 2) -> int:
    ok_srv, err = _ensure_local_server(manifest)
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
    mem_before = query_system_memory_mib()
    results = {root_alias: [], coder_alias: []}
    try:
        for idx in range(rounds + 1):
            tag = "warmup" if idx == 0 else f"round-{idx}"
            r1 = _bench_sse_chat(
                host, root_alias, "日本語で1行だけ応答せよ。", 64, "none"
            )
            r2 = _bench_sse_chat(
                host,
                coder_alias,
                "Write a 10-line Python function to compute Fibonacci iteratively.",
                192,
                "low",
            )
            if idx > 0:
                results[root_alias].append(r1)
                results[coder_alias].append(r2)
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
        shutil.which("opencode.cmd")
        if sys.platform == "win32"
        else shutil.which("opencode")
    )
    exe = exe or shutil.which("opencode")
    if not exe:
        print("[ERROR] opencode executable not found in PATH", file=sys.stderr)
        return 1
    env = os.environ.copy()
    env["OPENCODE_CONFIG"] = str(cfg_path)
    env["OPENCODE_AUTO_SHARE"] = "false"
    if loop_prompt is not None:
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
            *list(extra_args or []),
            "--",
            msg,
        ]
        return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL).returncode
    cmd = [exe, "--standalone", *list(extra_args or [])]
    return subprocess.run(cmd, env=env).returncode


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
    return parser


def local_mode_main(argv: list = None) -> int:
    args, extra = _build_local_parser().parse_known_args(argv)
    manifest = _load_local_manifest()
    if args.provision:
        return provision_models(
            manifest, pull=args.pull, use_fallback_root=args.use_fallback_root
        )
    if args.bench:
        return run_benchmark(manifest, rounds=max(1, args.rounds))
    if not args.doctor:
        _ensure_local_server(manifest)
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
    return _launch_opencode(
        _local_config_path(), loop_prompt=args.loop_prompt, extra_args=extra
    )


if __name__ == "__main__":
    sys.exit(local_mode_main())
