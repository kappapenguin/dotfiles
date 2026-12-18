"""Local inference SSE benchmark and GPU power telemetry."""

import json
import math
import statistics
import subprocess
import sys
import time
import urllib.request

from . import runtime
from .jsonc import strict_json_loads
from .opencode import _strip_provider_prefix


def _parse_sse_stream(resp, t0: float) -> dict:
    t_first, chunks, comp_tokens = None, 0, 0
    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        ev = strict_json_loads(body)
        if not isinstance(ev, dict):
            continue
        usage = ev.get("usage")
        if isinstance(usage, dict):
            completion_tokens = usage.get("completion_tokens")
            if (
                isinstance(completion_tokens, int)
                and not isinstance(completion_tokens, bool)
                and completion_tokens > 0
            ):
                comp_tokens = completion_tokens
        choices = ev.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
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
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=180) as resp:
        return _parse_sse_stream(resp, t0)


def query_gpu_power_info() -> dict:
    lm = runtime.local_mode_mod()
    exe = lm.shutil.which("nvidia-smi")
    if not exe:
        return {}
    cmd = [
        exe,
        "--query-gpu=power.draw,pstate,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        res = lm.subprocess.run(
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
        power_w = float(parts[0])
        temp_f = float(parts[2])
    except (ValueError, OverflowError):
        return {}
    if not math.isfinite(power_w) or power_w < 0 or not math.isfinite(temp_f):
        return {}
    return {
        "power_w": power_w,
        "pstate": parts[1],
        "temp_c": int(temp_f),
    }


def _print_openai_bench_summary(results: dict, mem_warm, min_free_ram: int):
    lm = runtime.local_mode_mod()
    mem_after = lm.query_system_memory_mib()
    vram = lm.query_gpu_vram_mib()
    power = lm.query_gpu_power_info()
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
    power_w = power.get("power_w")
    try:
        valid_power = (
            isinstance(power_w, (int, float))
            and not isinstance(power_w, bool)
            and math.isfinite(power_w)
            and power_w > 0
        )
    except OverflowError:
        valid_power = False
    tok_per_j = round(coder_med / power_w, 2) if valid_power else 0.0
    print(
        f"[MEM] steady_commit_delta={steady_delta} MiB | min_free_ram={min_free_ram} MiB | vram={vram}"
    )
    print(f"[POWER] {power} | coder_tok_per_joule={tok_per_j}")


def _run_openai_benchmark(manifest: dict, rounds: int) -> int:
    lm = runtime.local_mode_mod()
    host = str(
        (manifest.get("runtime") or {}).get("api_host") or "http://127.0.0.1:8080"
    ).rstrip("/")
    worker = manifest.get("worker") or {}
    orchestrator = manifest.get("orchestrator") or worker
    worker_base = str(worker.get("base_model") or "").strip()
    root_base = str(orchestrator.get("base_model") or "").strip()
    root_model_id = root_base or worker_base or "qwen4-35b-a3b"
    coder_model_id = worker_base or root_model_id
    results = {"root_fast": [], "coder_think": []}
    mem_warm, min_free_ram = None, 10**9
    try:
        for idx in range(rounds + 1):
            tag = "warmup" if idx == 0 else f"round-{idx}"
            r1 = lm._bench_sse_chat(
                host, root_model_id, "日本語で1行だけ簡潔に応答せよ。", 96, "none"
            )
            r2 = lm._bench_sse_chat(
                host,
                coder_model_id,
                "Write a 12-line Python function to compute Fibonacci iteratively with type hints.",
                512,
                "low",
            )
            mem_now = lm.query_system_memory_mib()
            min_free_ram = min(min_free_ram, mem_now["free_ram_mib"])
            if idx == 0:
                mem_warm = mem_now
            else:
                results["root_fast"].append(r1)
                results["coder_think"].append(r2)
            print(f"[{tag}] root_fast={r1} | coder_think={r2}")
        ok_tc, tc_detail = lm._smoke_test_tool_call(host, coder_model_id, effort="none")
        print(f"[TOOL] {'PASS' if ok_tc else 'FAIL'} {tc_detail}")
    except lm._HTTP_ERRORS as exc:
        print(f"[ERROR] Benchmark failed: {exc}", file=sys.stderr)
        return 1
    _print_openai_bench_summary(results, mem_warm, min_free_ram)
    return 0


def run_benchmark(manifest: dict, rounds: int = 2, skip_preflight: bool = False) -> int:
    lm = runtime.local_mode_mod()
    ok_srv, err = lm._ensure_local_server(manifest, skip_preflight=skip_preflight)
    if not ok_srv:
        print(f"[ERROR] {err}", file=sys.stderr)
        return 1
    if lm._engine_kind(manifest) in ("basalt", "strata"):
        return lm._run_openai_benchmark(manifest, rounds)
    host = str(
        (manifest.get("runtime") or {}).get("ollama_host") or "http://127.0.0.1:11434"
    ).rstrip("/")
    root_alias = _strip_provider_prefix(manifest["orchestrator"]["model"])
    coder_alias = _strip_provider_prefix(manifest["worker"]["model"])
    root_key, coder_key = f"root:{root_alias}", f"coder:{coder_alias}"
    mem_before = lm.query_system_memory_mib()
    results = {root_key: [], coder_key: []}
    try:
        for idx in range(rounds + 1):
            tag = "warmup" if idx == 0 else f"round-{idx}"
            r1 = lm._bench_sse_chat(
                host, root_alias, "日本語で1行だけ応答せよ。", 64, None
            )
            r2 = lm._bench_sse_chat(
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
    except lm._HTTP_ERRORS as exc:
        print(f"[ERROR] Benchmark failed: {exc}", file=sys.stderr)
        return 1
    mem_after = lm.query_system_memory_mib()
    for alias, items in results.items():
        if items:
            print(
                f"[MEDIAN] {alias}: tok/s={statistics.median(x['tok_s'] for x in items)} ttft_s={statistics.median(x['ttft_s'] for x in items)}"
            )
    print(
        f"[MEM] commit_delta={mem_after['commit_used_mib'] - mem_before['commit_used_mib']} MiB | free_ram={mem_after['free_ram_mib']} MiB"
    )
    return 0
