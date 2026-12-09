#!/usr/bin/env sh
set -eu

STANDALONE_PROMPT='Execute the instructions provided via stdin.'

usage() {
  cat <<'EOF'
delegate-opencode.sh - run an OpenCode worker (single-shot or recursive autonomous loop)
  delegate-opencode.sh -f <path> | -p <text> [--profile <name>] [-m <model|auto>] [-d <dir>] [--loop] [--verify <cmd>] [--max-iterations <N>] [--max-failures <N>] [--allow-main] [--dry-run]
  -f, --spec-file <path>         UTF-8 file (preferred)
  -p, --prompt <text>            Inline prompt text
      --profile <name>           Model profile (default, deepseek-max, local-max, auto)
  -m, --model <model|auto>       Default from resolved profile; 'auto' uses OpenCode default
  -d, --working-directory <dir>  Default: .
      --loop                     Run recursive autonomous completion loop until DONE / hard stop
      --verify <cmd>             Shell verification command run after each loop iteration
      --max-iterations <N>       Max loop iterations (default: 10)
      --max-failures <N>         Consecutive failures before hard stop for Neon (default: 2)
      --allow-main               Allow --loop on main/master branch
      --dry-run                  Print dir, profile, model, command, and spec bytes
  -h, --help                     Show this help
Notes: precedence is -m > DOTAGENTS_WORKER_MODEL > resolved profile (models.local.json > models.json);
       forbidden regexes are enforced from the merged profile.
       Loop exit codes: 0=DONE, 1=usage/guard error, 2=ESCALATE/max-failures stop for Neon, 3=max-iterations.
EOF
}

die() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }

is_pos_int() {
  case "$1" in
    ''|*[!0-9]*) return 1 ;;
    *) [ "$1" -ge 1 ] ;;
  esac
}

MODEL='' model_given=0 PROFILE='' profile_given=0 spec_file='' prompt='' work_dir='.' dry_run=0 spec_given=0 prompt_given=0
loop_mode=0 verify_cmd='' max_iterations=10 max_failures=2 allow_main=0
while [ "$#" -gt 0 ]; do
  opt=$1; shift
  case "$opt" in
    -h|--help) usage; exit 0 ;;
    --dry-run) dry_run=1 ;;
    --loop) loop_mode=1 ;;
    --allow-main) allow_main=1 ;;
    --verify) [ "$#" -ge 1 ] || die "Missing value for $opt."; verify_cmd=$1; shift ;;
    --verify=*) verify_cmd=${opt#*=} ;;
    --max-iterations) [ "$#" -ge 1 ] || die "Missing value for $opt."; max_iterations=$1; shift ;;
    --max-iterations=*) max_iterations=${opt#*=} ;;
    --max-failures) [ "$#" -ge 1 ] || die "Missing value for $opt."; max_failures=$1; shift ;;
    --max-failures=*) max_failures=${opt#*=} ;;
    -f|--spec-file) [ "$#" -ge 1 ] || die "Missing value for $opt."; spec_file=$1; spec_given=1; shift ;;
    --spec-file=*) spec_file=${opt#*=}; spec_given=1 ;;
    -p|--prompt) [ "$#" -ge 1 ] || die "Missing value for $opt."; prompt=$1; prompt_given=1; shift ;;
    --prompt=*) prompt=${opt#*=}; prompt_given=1 ;;
    --profile) [ "$#" -ge 1 ] || die "Missing value for $opt."; PROFILE=$1; profile_given=1; shift ;;
    --profile=*) PROFILE=${opt#*=}; profile_given=1 ;;
    -m|--model) [ "$#" -ge 1 ] || die "Missing value for $opt."; MODEL=$1; model_given=1; shift ;;
    --model=*) MODEL=${opt#*=}; model_given=1 ;;
    -d|--working-directory) [ "$#" -ge 1 ] || die "Missing value for $opt."; work_dir=$1; shift ;;
    --working-directory=*) work_dir=${opt#*=} ;;
    *) die "Unknown argument: $opt. Use -h for usage." ;;
  esac
done

is_pos_int "$max_iterations" || die "--max-iterations must be an integer >= 1."
is_pos_int "$max_failures" || die "--max-failures must be an integer >= 1."

if [ "$model_given" -eq 1 ] && [ -z "$(printf '%s' "$MODEL" | tr -d '[:space:]')" ]; then
  die "Model cannot be empty. Pass a model ID, 'auto', or omit -m to use models.json."
fi
if [ "$profile_given" -eq 1 ] && [ -z "$(printf '%s' "$PROFILE" | tr -d '[:space:]')" ]; then
  die "Profile cannot be empty. Pass a profile name or omit --profile."
fi

[ -d "$work_dir" ] || die "Working directory not found: $work_dir"
resolved_dir=$(CDPATH='' cd -- "$work_dir" && pwd -P)

script_dir=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd -P)
if [ -n "${DOTAGENTS_MODELS_FILE:-}" ]; then
  base_models_file=$DOTAGENTS_MODELS_FILE
elif [ -d "$script_dir/../../.." ]; then
  base_models_file="$(CDPATH='' cd -P -- "$script_dir/../../.." && pwd -P)/models.json"
else
  base_models_file=''
fi
xdg_config=${XDG_CONFIG_HOME:-$HOME/.config}
local_models_file="$xdg_config/dotagents/models.local.json"
proj_models_file="$resolved_dir/.agents/models.json"
proj_local_models_file="$resolved_dir/.agents/models.local.json"
if [ "$proj_models_file" = "$base_models_file" ]; then
  proj_models_file=''
fi
if [ "$proj_local_models_file" = "$local_models_file" ]; then
  proj_local_models_file=''
fi

to_native_path() {
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      if [ -n "$1" ] && command -v cygpath >/dev/null 2>&1; then
        cygpath -w "$1"
        return 0
      fi
      ;;
  esac
  printf '%s' "$1"
}

resolve_model() {
  base_arg=$1 local_arg=$2 proj_arg=$3 proj_local_arg=$4 explicit_arg=$5 given_arg=$6 env_arg=$7 prof_arg=$8 prof_given_arg=$9
  shift 9
  env_prof_arg=$1
  py_check='import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'
  is_win_posix=0
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      is_win_posix=1
      py_check='import sys; sys.exit(0 if sys.platform == "win32" and sys.version_info >= (3, 8) else 1)'
      ;;
  esac
  if [ "$is_win_posix" -eq 1 ]; then
    base_arg=$(to_native_path "$base_arg")
    local_arg=$(to_native_path "$local_arg")
    proj_arg=$(to_native_path "$proj_arg")
    proj_local_arg=$(to_native_path "$proj_local_arg")
  fi

  py_code='import json, os, re, sys
base_p, local_p, proj_p, proj_local_p, explicit, given, env_m, prof, prof_given, env_prof = sys.argv[1:11]
def load_obj(p):
    if not p or not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:
        sys.stderr.write(f"ERROR: Invalid JSON in \x27{p}\x27: {exc}\n")
        sys.exit(1)
    if not isinstance(data, dict):
        sys.stderr.write(f"ERROR: Expected a JSON object in \x27{p}\x27.\n")
        sys.exit(1)
    return data
base_d = load_obj(base_p) or {}
override_docs = [load_obj(p) or {} for p in (local_p, proj_p, proj_local_p)]
prof_name = ""
layers = []
if isinstance(base_d.get("profiles"), dict):
    base_profs = base_d["profiles"]
    req = str(base_d.get("active") or "").strip()
    for d in override_docs:
        if isinstance(d.get("active"), str) and d["active"].strip():
            req = d["active"].strip()
    if env_prof.strip():
        req = env_prof.strip()
    if prof_given == "1":
        req = prof.strip()
    prof_layers = []
    if isinstance(base_profs.get(req), dict):
        prof_layers.append(base_profs[req])
    avail_set = set(base_profs.keys())
    for d in override_docs:
        dp = d.get("profiles")
        if isinstance(dp, dict):
            avail_set.update(dp.keys())
            if isinstance(dp.get(req), dict):
                prof_layers.append(dp[req])
    if not prof_layers:
        avail = ", ".join(sorted(avail_set))
        sys.stderr.write(f"ERROR: Unknown model profile \x27{req}\x27 (available: {avail}).\n")
        sys.exit(1)
    prof_name = req
    layers = prof_layers + override_docs
else:
    if prof_given == "1":
        sys.stderr.write("ERROR: models.json does not define named \x27profiles\x27.\n")
        sys.exit(1)
    layers = [base_d] + override_docs
worker_m = "auto"
forbidden = []
verify_c = ""
for d in layers:
    w = d.get("worker")
    if isinstance(w, dict) and "model" in w:
        worker_m = "" if w["model"] is None else str(w["model"])
    if "forbidden" in d:
        forbidden = list(d.get("forbidden") or [])
    if isinstance(d.get("verify"), str) and d["verify"].strip():
        verify_c = d["verify"].strip()
if given == "1":
    eff = explicit.strip()
elif env_m.strip():
    eff = env_m.strip()
else:
    eff = worker_m.strip()
if not eff or eff.lower() == "auto":
    print(f"{prof_name}\tauto\t{verify_c}")
    sys.exit(0)
for pat in forbidden:
    if pat is None or not str(pat).strip():
        continue
    try:
        if re.search(str(pat), eff, re.IGNORECASE):
            sys.stderr.write(f"ERROR: Model \x27{eff}\x27 is forbidden (matches \x27{pat}\x27). Update models.json / models.local.json or pass another -m.\n")
            sys.exit(1)
    except re.error as exc:
        sys.stderr.write(f"ERROR: Invalid forbidden regex \x27{pat}\x27: {exc}\n")
        sys.exit(1)
print(f"{prof_name}\t{eff}\t{verify_c}")
'

  if [ "$is_win_posix" -eq 1 ]; then
    if command -v py >/dev/null 2>&1 && py -3 -c "$py_check" >/dev/null 2>&1; then
      py -3 -c "$py_code" "$base_arg" "$local_arg" "$proj_arg" "$proj_local_arg" "$explicit_arg" "$given_arg" "$env_arg" "$prof_arg" "$prof_given_arg" "$env_prof_arg"
      return $?
    fi
    for cand in python python3; do
      if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "$py_check" >/dev/null 2>&1; then
        "$cand" -c "$py_code" "$base_arg" "$local_arg" "$proj_arg" "$proj_local_arg" "$explicit_arg" "$given_arg" "$env_arg" "$prof_arg" "$prof_given_arg" "$env_prof_arg"
        return $?
      fi
    done
  else
    for cand in python3 python; do
      if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "$py_check" >/dev/null 2>&1; then
        "$cand" -c "$py_code" "$base_arg" "$local_arg" "$proj_arg" "$proj_local_arg" "$explicit_arg" "$given_arg" "$env_arg" "$prof_arg" "$prof_given_arg" "$env_prof_arg"
        return $?
      fi
    done
  fi

  if command -v node >/dev/null 2>&1; then
    node -e '
const fs = require("fs");
const [baseP, localP, projP, projLocalP, explicit, given, envM, prof, profGiven, envProf] = process.argv.slice(1);
function loadObj(p) {
  if (!p || !fs.existsSync(p) || !fs.statSync(p).isFile()) return null;
  let data;
  try {
    data = JSON.parse(fs.readFileSync(p, "utf8").replace(/^\uFEFF/, ""));
  } catch (e) {
    process.stderr.write(`ERROR: Invalid JSON in \x27${p}\x27: ${e.message}\n`);
    process.exit(1);
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    process.stderr.write(`ERROR: Expected a JSON object in \x27${p}\x27.\n`);
    process.exit(1);
  }
  return data;
}
const baseD = loadObj(baseP) || {};
const overrideDocs = [localP, projP, projLocalP].map((p) => loadObj(p) || {});
let profName = "";
let layers = [];
if (baseD.profiles && typeof baseD.profiles === "object" && !Array.isArray(baseD.profiles)) {
  const baseProfs = baseD.profiles;
  let req = String(baseD.active || "").trim();
  for (const d of overrideDocs) {
    if (typeof d.active === "string" && d.active.trim()) req = d.active.trim();
  }
  if (envProf.trim()) req = envProf.trim();
  if (profGiven === "1") req = prof.trim();
  const profLayers = [];
  const availSet = new Set(Object.keys(baseProfs));
  if (baseProfs[req] && typeof baseProfs[req] === "object") profLayers.push(baseProfs[req]);
  for (const d of overrideDocs) {
    if (d.profiles && typeof d.profiles === "object" && !Array.isArray(d.profiles)) {
      for (const k of Object.keys(d.profiles)) availSet.add(k);
      if (d.profiles[req] && typeof d.profiles[req] === "object") profLayers.push(d.profiles[req]);
    }
  }
  if (!profLayers.length) {
    const avail = Array.from(availSet).sort().join(", ");
    process.stderr.write(`ERROR: Unknown model profile \x27${req}\x27 (available: ${avail}).\n`);
    process.exit(1);
  }
  profName = req;
  layers = [...profLayers, ...overrideDocs];
} else {
  if (profGiven === "1") {
    process.stderr.write("ERROR: models.json does not define named \x27profiles\x27.\n");
    process.exit(1);
  }
  layers = [baseD, ...overrideDocs];
}
let workerM = "auto";
let forbidden = [];
let verifyC = "";
for (const d of layers) {
  if (d.worker && typeof d.worker === "object" && Object.prototype.hasOwnProperty.call(d.worker, "model")) {
    workerM = d.worker.model == null ? "" : String(d.worker.model);
  }
  if (Object.prototype.hasOwnProperty.call(d, "forbidden")) {
    forbidden = Array.isArray(d.forbidden) ? [...d.forbidden] : [];
  }
  if (typeof d.verify === "string" && d.verify.trim()) {
    verifyC = d.verify.trim();
  }
}
const eff = given === "1" ? explicit.trim() : (envM.trim() ? envM.trim() : workerM.trim());
if (!eff || eff.toLowerCase() === "auto") {
  process.stdout.write(`${profName}\tauto\t${verifyC}\n`);
  process.exit(0);
}
for (const pat of forbidden) {
  if (pat == null || !String(pat).trim()) continue;
  let rx;
  try {
    rx = new RegExp(String(pat), "i");
  } catch (e) {
    process.stderr.write(`ERROR: Invalid forbidden regex \x27${pat}\x27: ${e.message}\n`);
    process.exit(1);
  }
  if (rx.test(eff)) {
    process.stderr.write(`ERROR: Model \x27${eff}\x27 is forbidden (matches \x27${pat}\x27). Update models.json / models.local.json or pass another -m.\n`);
    process.exit(1);
  }
}
process.stdout.write(`${profName}\t${eff}\t${verifyC}\n`);
' "$base_arg" "$local_arg" "$proj_arg" "$proj_local_arg" "$explicit_arg" "$given_arg" "$env_arg" "$prof_arg" "$prof_given_arg" "$env_prof_arg"
    return $?
  fi

  die "Python 3.8+ or Node.js is required to read models.json."
}

resolved_triple=$(resolve_model "$base_models_file" "$local_models_file" "$proj_models_file" "$proj_local_models_file" "$MODEL" "$model_given" "${DOTAGENTS_WORKER_MODEL:-}" "$PROFILE" "$profile_given" "${DOTAGENTS_MODEL_PROFILE:-}") || exit 1
resolved_profile=${resolved_triple%%	*}
rest_triple=${resolved_triple#*	}
resolved_model=${rest_triple%%	*}
config_verify=${rest_triple#*	}
if [ -z "$verify_cmd" ] && [ -n "$config_verify" ]; then
  verify_cmd=$config_verify
fi
is_auto=0
if [ "$resolved_model" = "auto" ]; then
  is_auto=1
fi

if [ "$spec_given" -eq 1 ] && [ "$prompt_given" -eq 1 ]; then die "Provide either --spec-file or --prompt, not both. Use -h for usage."; fi
if [ "$spec_given" -eq 0 ] && [ "$prompt_given" -eq 0 ]; then die "Provide --spec-file or --prompt. Use -h for usage."; fi
if [ "$spec_given" -eq 1 ] && [ ! -f "$spec_file" ]; then die "Spec file not found: $spec_file"; fi

spec_tmp='' iter_spec_tmp='' iter_log_tmp='' verify_log_tmp='' last_fail_tmp=''
cleanup() {
  for f in "${spec_tmp:-}" "${iter_spec_tmp:-}" "${iter_log_tmp:-}" "${verify_log_tmp:-}" "${last_fail_tmp:-}"; do
    if [ -n "$f" ]; then
      rm -f -- "$f"
    fi
  done
}
trap cleanup EXIT
trap 'cleanup; exit 129' HUP
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

spec_tmp=$(mktemp "${TMPDIR:-/tmp}/delegate-opencode.XXXXXX") || die "Failed to create a temporary file."
spec_tmp="$(CDPATH='' cd -- "$(dirname -- "$spec_tmp")" && pwd -P)/$(basename -- "$spec_tmp")"

if [ "$spec_given" -eq 1 ]; then cat -- "$spec_file" > "$spec_tmp"; else printf '%s' "$prompt" > "$spec_tmp"; fi
grep -q '[^[:space:]]' "$spec_tmp" || die "The spec / prompt is empty."
spec_bytes=$(wc -c < "$spec_tmp" | tr -d ' ')

if [ "$loop_mode" -eq 1 ]; then
  current_branch=''
  if command -v git >/dev/null 2>&1; then
    current_branch=$(git -C "$resolved_dir" symbolic-ref --short HEAD 2>/dev/null || git -C "$resolved_dir" rev-parse --abbrev-ref HEAD 2>/dev/null || true)
  fi
  if [ "$allow_main" -eq 0 ] && { [ "$current_branch" = "main" ] || [ "$current_branch" = "master" ]; }; then
    die "Refusing to run --loop on branch '$current_branch'. Switch to a dedicated branch/worktree or pass --allow-main."
  fi
fi

if [ "$dry_run" -eq 1 ]; then
  printf 'Working directory: %s\n' "$resolved_dir"
  if [ -n "$resolved_profile" ]; then
    printf 'Profile: %s\n' "$resolved_profile"
  fi
  if [ "$is_auto" -eq 1 ]; then
    printf 'Model: auto (opencode default)\nCommand: opencode run --auto --standalone "%s"\n' "$STANDALONE_PROMPT"
  else
    printf 'Model: %s\nCommand: opencode run -m "%s" --auto --standalone "%s"\n' \
      "$resolved_model" "$resolved_model" "$STANDALONE_PROMPT"
  fi
  if [ "$loop_mode" -eq 1 ]; then
    printf 'Loop: enabled (max_iterations=%s, max_failures=%s)\n' "$max_iterations" "$max_failures"
    if [ -n "$verify_cmd" ]; then
      printf 'Verify: %s\n' "$verify_cmd"
    fi
  fi
  printf 'Spec bytes: %s\n' "$spec_bytes"
  exit 0
fi

command -v opencode >/dev/null 2>&1 || die "The 'opencode' command was not found on PATH."

ensure_strata_ready() {
  case "$1" in
    strata/*) ;;
    *) return 0 ;;
  esac
  strata_profile=${1#strata/}
  health_url=${STRATA_HEALTH_URL:-http://127.0.0.1:8080/health}
  if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 "$health_url" >/dev/null 2>&1; then
    return 0
  fi
  strata_cmd=''
  if command -v strata >/dev/null 2>&1; then
    strata_cmd=$(command -v strata)
  elif [ -n "${LOCALAPPDATA:-}" ] && [ -f "$LOCALAPPDATA/Strata/terminal/current/bin/strata.cmd" ]; then
    strata_cmd="$LOCALAPPDATA/Strata/terminal/current/bin/strata.cmd"
  fi
  [ -n "$strata_cmd" ] || die "Strata server is not reachable at $health_url and 'strata' was not found."
  printf 'Starting Strata background runtime for %s...\n' "$strata_profile" >&2
  case "$strata_cmd" in
    *.cmd|*.bat)
      native_cmd=$(to_native_path "$strata_cmd")
      cmd.exe //c "$native_cmd" runtime start --profile "$strata_profile" --wait 180 || die "Failed to auto-start Strata profile '$strata_profile'."
      ;;
    *)
      "$strata_cmd" runtime start --profile "$strata_profile" --wait 180 || die "Failed to auto-start Strata profile '$strata_profile'."
      ;;
  esac
}

if [ "$is_auto" -eq 0 ]; then
  ensure_strata_ready "$resolved_model"
fi
cd -- "$resolved_dir"

if [ "$loop_mode" -eq 0 ]; then
  if [ "$is_auto" -eq 1 ]; then
    opencode run --auto --standalone "$STANDALONE_PROMPT" < "$spec_tmp"
  else
    opencode run -m "$resolved_model" --auto --standalone "$STANDALONE_PROMPT" < "$spec_tmp"
  fi
  exit $?
fi

iter_spec_tmp=$(mktemp "${TMPDIR:-/tmp}/delegate-loop-spec.XXXXXX") || die "Failed to create a temporary file."
iter_log_tmp=$(mktemp "${TMPDIR:-/tmp}/delegate-loop-out.XXXXXX") || die "Failed to create a temporary file."
verify_log_tmp=$(mktemp "${TMPDIR:-/tmp}/delegate-loop-ver.XXXXXX") || die "Failed to create a temporary file."
last_fail_tmp=$(mktemp "${TMPDIR:-/tmp}/delegate-loop-fail.XXXXXX") || die "Failed to create a temporary file."
: > "$last_fail_tmp"

build_iter_spec() {
  iter_num=$1
  {
    printf '[Autonomous Recursive Loop - Iteration %s / %s]\n' "$iter_num" "$max_iterations"
    printf 'Complete the goal incrementally with clean, verifiable edits. Never git push, force-reset, or touch secrets/outside workspace.\n'
    printf 'Update HANDOFF.md with current status and remaining work.\n'
    printf 'End your final message with exactly one status line:\n'
    printf '  LOOP_STATUS: DONE              (only when all acceptance criteria are verified)\n'
    printf '  LOOP_STATUS: CONTINUE          (progress made, more subtasks remain)\n'
    printf '  LOOP_STATUS: ESCALATE: <why>   (architecture/public-API/DB/security/ambiguity needing Orchestrator/Neon review)\n'
    if command -v git >/dev/null 2>&1 && git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      printf '\n[Workspace Git State]\n'
      lg=$(git log -n 5 --oneline 2>/dev/null || true)
      if [ -n "$lg" ]; then
        printf 'Recent commits:\n%s\n' "$lg"
      fi
      st=$(git status --short 2>/dev/null | head -n 20 || true)
      printf 'Dirty files:\n%s\n' "${st:-(clean)}"
    fi
    if [ -f "HANDOFF.md" ]; then
      printf '\n[Current HANDOFF.md]\n'
      head -c 4000 HANDOFF.md
      printf '\n'
    fi
    if [ -s "$last_fail_tmp" ]; then
      printf '\n[Previous Iteration Failure Output - Fix This First]\n'
      tail -c 3000 "$last_fail_tmp"
      printf '\n'
    fi
    printf '\n[Goal / Specification]\n'
    cat -- "$spec_tmp"
  } > "$iter_spec_tmp"
}

display_model=$resolved_model
if [ "$is_auto" -eq 1 ]; then
  display_model='auto (opencode default)'
fi

consecutive_failures=0
iter=1
while [ "$iter" -le "$max_iterations" ]; do
  printf '=== Recursive Loop Iteration %s / %s (%s) ===\n' "$iter" "$max_iterations" "$display_model"
  build_iter_spec "$iter"
  iter_rc=0
  if [ "$is_auto" -eq 1 ]; then
    opencode run --auto --standalone "$STANDALONE_PROMPT" < "$iter_spec_tmp" > "$iter_log_tmp" 2>&1 || iter_rc=$?
  else
    opencode run -m "$resolved_model" --auto --standalone "$STANDALONE_PROMPT" < "$iter_spec_tmp" > "$iter_log_tmp" 2>&1 || iter_rc=$?
  fi
  cat -- "$iter_log_tmp"

  status_line=$(grep -Ei '^[[:space:]]*LOOP_STATUS:[[:space:]]*(DONE|CONTINUE|ESCALATE)' "$iter_log_tmp" | tail -n 1 | tr -d '\r' || true)
  loop_status=''
  escalate_reason=''
  if [ -n "$status_line" ]; then
    after_colon=${status_line#*:}
    trimmed=$(printf '%s' "$after_colon" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    case "$(printf '%s' "$trimmed" | tr '[:lower:]' '[:upper:]')" in
      DONE*) loop_status='DONE' ;;
      CONTINUE*) loop_status='CONTINUE' ;;
      ESCALATE*)
        loop_status='ESCALATE'
        case "$trimmed" in
          *:*) escalate_reason=$(printf '%s' "${trimmed#*:}" | sed 's/^[[:space:]]*//') ;;
        esac
        ;;
    esac
  fi

  if [ "$loop_status" = "ESCALATE" ]; then
    printf 'LOOP HARD STOP (ESCALATE for Orchestrator/Neon review): %s\n' "$escalate_reason" >&2
    exit 2
  fi

  iter_failed=0
  if [ "$iter_rc" -ne 0 ]; then
    iter_failed=1
    {
      printf 'Worker exited with code %s.\n' "$iter_rc"
      cat -- "$iter_log_tmp"
    } > "$last_fail_tmp"
  elif [ -n "$verify_cmd" ]; then
    printf -- '--- Running verify command: %s ---\n' "$verify_cmd"
    v_rc=0
    sh -c "$verify_cmd" > "$verify_log_tmp" 2>&1 || v_rc=$?
    cat -- "$verify_log_tmp"
    if [ "$v_rc" -ne 0 ]; then
      iter_failed=1
      {
        printf 'Verify command failed (exit %s): %s\n' "$v_rc" "$verify_cmd"
        cat -- "$verify_log_tmp"
      } > "$last_fail_tmp"
    fi
  fi

  if [ "$iter_failed" -eq 1 ]; then
    consecutive_failures=$((consecutive_failures + 1))
    printf 'Iteration %s failed (%s / %s consecutive failures).\n' "$iter" "$consecutive_failures" "$max_failures" >&2
    if [ "$consecutive_failures" -ge "$max_failures" ]; then
      printf 'LOOP HARD STOP: reached %s consecutive failures. Review git diff and HANDOFF.md with Orchestrator (Neon).\n' "$max_failures" >&2
      exit 2
    fi
    iter=$((iter + 1))
    continue
  fi

  consecutive_failures=0
  : > "$last_fail_tmp"
  if [ "$loop_status" = "DONE" ]; then
    printf '=== Recursive Loop DONE at iteration %s / %s ===\n' "$iter" "$max_iterations"
    exit 0
  fi

  iter=$((iter + 1))
done

printf 'LOOP STOPPED: reached --max-iterations (%s) without DONE. Review git diff and HANDOFF.md with Orchestrator (Neon).\n' "$max_iterations" >&2
exit 3
