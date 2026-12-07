#!/usr/bin/env bash
set -euo pipefail

CHECK_ONLY=0
SKIP_CLAUDE=0
BACKUP_EXISTING=0

show_help() {
  cat <<'EOF'
sync.sh - wire this repository's .agents/ into global agent environments (Linux/macOS)

Usage:
  ./scripts/sync.sh [options]

Options:
  --check             Report [OK]/[PENDING]/[ERROR] without writing
  --skip-claude       Do not manage the ~/.claude/skills symlink
  --backup-existing   Back up existing real directories/files before linking
  -h, --help          Show this help

Targets:
  ~/.gemini/config/{skills,rules,hooks}.json, ~/.agents/skills, ~/.claude/skills,
  ${XDG_CONFIG_HOME:-~/.config}/opencode/opencode.jsonc
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --check)
      CHECK_ONLY=1
      ;;
    --skip-claude)
      SKIP_CLAUDE=1
      ;;
    --backup-existing)
      BACKUP_EXISTING=1
      ;;
    -h|--help)
      show_help
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$1" >&2
      show_help >&2
      exit 1
      ;;
  esac
  shift
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
XDG_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"

RESULTS_COMP=()
RESULTS_TARGET=()
RESULTS_STATUS=()
RESULTS_DETAIL=()
HAS_ERROR=0

add_result() {
  RESULTS_COMP+=("$1")
  RESULTS_TARGET+=("$2")
  RESULTS_STATUS+=("$3")
  RESULTS_DETAIL+=("$4")
  if [ "$3" = "[ERROR]" ]; then
    HAS_ERROR=1
  fi
}

resolve_link_target() {
  local link_path="$1"
  local raw_target link_parent candidate cand_dir cand_base
  raw_target="$(readlink "$link_path" 2>/dev/null || true)"
  if [ -z "$raw_target" ]; then
    return 0
  fi
  link_parent="$(cd -- "$(dirname -- "$link_path")" && pwd -P 2>/dev/null || true)"
  if [ -z "$link_parent" ]; then
    return 0
  fi
  if [[ "$raw_target" != /* ]]; then
    candidate="$link_parent/$raw_target"
  else
    candidate="$raw_target"
  fi
  if [ -d "$candidate" ]; then
    cd -- "$candidate" && pwd -P 2>/dev/null || true
  elif [ -e "$candidate" ]; then
    cand_dir="$(dirname -- "$candidate")"
    cand_base="$(basename -- "$candidate")"
    if [ -d "$cand_dir" ]; then
      printf '%s/%s\n' "$(cd -- "$cand_dir" && pwd -P 2>/dev/null || true)" "$cand_base"
    fi
  fi
}

make_unique_backup_path() {
  local orig="$1"
  local stamp candidate suffix
  stamp="$(date +%Y%m%d-%H%M%S)"
  candidate="${orig}.bak.${stamp}"
  suffix=1
  while [ -e "$candidate" ] || [ -L "$candidate" ]; do
    candidate="${orig}.bak.${stamp}-${suffix}"
    suffix=$((suffix + 1))
  done
  printf '%s\n' "$candidate"
}

sync_symlink() {
  local component="$1"
  local link_path="$2"
  local target_path="$3"
  local expected_target="$4"
  local resolved raw_target bak_path

  if [ -L "$link_path" ]; then
    resolved="$(resolve_link_target "$link_path")"
    if [ -n "$resolved" ] && [ "$resolved" = "$expected_target" ]; then
      add_result "$component" "$link_path" "[OK]" "Symlink points to target"
      return
    fi
    raw_target="$(readlink "$link_path" 2>/dev/null || true)"
    if [ "$CHECK_ONLY" -eq 1 ]; then
      if [ -n "$raw_target" ]; then
        add_result "$component" "$link_path" "[PENDING]" "Symlink points elsewhere: $raw_target"
      else
        add_result "$component" "$link_path" "[PENDING]" "Symlink points elsewhere"
      fi
      return
    fi
    if rm -f -- "$link_path" && ln -s -- "$target_path" "$link_path"; then
      add_result "$component" "$link_path" "[UPDATED]" "Symlink -> $target_path"
    else
      add_result "$component" "$link_path" "[ERROR]" "Failed to replace symlink"
    fi
    return
  fi

  if [ -e "$link_path" ]; then
    if [ "$BACKUP_EXISTING" -ne 1 ]; then
      add_result "$component" "$link_path" "[ERROR]" "Real directory/file exists; refusing to delete"
      return
    fi
    if [ "$CHECK_ONLY" -eq 1 ]; then
      add_result "$component" "$link_path" "[PENDING]" "Real directory/file exists; will back up to *.bak.<timestamp> and link"
      return
    fi
    bak_path="$(make_unique_backup_path "$link_path")"
    if mv -- "$link_path" "$bak_path" && ln -s -- "$target_path" "$link_path"; then
      add_result "$component" "$link_path" "[UPDATED]" "Backed up to $bak_path; Symlink -> $target_path"
    else
      add_result "$component" "$link_path" "[ERROR]" "Failed to back up and create symlink"
    fi
    return
  fi

  if [ "$CHECK_ONLY" -eq 1 ]; then
    add_result "$component" "$link_path" "[PENDING]" "Symlink missing"
    return
  fi
  if mkdir -p -- "$(dirname -- "$link_path")" && ln -s -- "$target_path" "$link_path"; then
    add_result "$component" "$link_path" "[UPDATED]" "Symlink -> $target_path"
  else
    add_result "$component" "$link_path" "[ERROR]" "Failed to create symlink"
  fi
}

SKILLS_TARGET_PATH="$REPO_ROOT/.agents/skills"
if [ ! -d "$SKILLS_TARGET_PATH" ]; then
  add_result "Skills source" "$SKILLS_TARGET_PATH" "[ERROR]" "Directory missing"
else
  EXPECTED_SKILLS_TARGET="$(cd -- "$SKILLS_TARGET_PATH" && pwd -P)"
  sync_symlink "Generic agents skill link" "$HOME/.agents/skills" "$SKILLS_TARGET_PATH" "$EXPECTED_SKILLS_TARGET"
  if [ "$SKIP_CLAUDE" -ne 1 ]; then
    sync_symlink "Claude skill link" "$HOME/.claude/skills" "$SKILLS_TARGET_PATH" "$EXPECTED_SKILLS_TARGET"
  fi
fi

if ! command -v node >/dev/null 2>&1; then
  printf '[WARN] node command not found in PATH; Antigravity SessionStart hook (.agents/hooks/session-start.mjs) requires Node.js at runtime.\n' >&2
fi

if ! command -v python3 >/dev/null 2>&1; then
  add_result "Antigravity skills.json" "$HOME/.gemini/config/skills.json" "[ERROR]" "python3 is required for JSON/JSONC targets"
  add_result "Antigravity rules.json" "$HOME/.gemini/config/rules.json" "[ERROR]" "python3 is required for JSON/JSONC targets"
  add_result "Antigravity hooks.json" "$HOME/.gemini/config/hooks.json" "[ERROR]" "python3 is required for JSON/JSONC targets"
  add_result "OpenCode instructions" "$XDG_CONFIG/opencode/opencode.jsonc" "[ERROR]" "python3 is required for JSON/JSONC targets"
else
  while IFS=$'\t' read -r comp target status detail; do
    [ -z "$comp" ] && continue
    add_result "$comp" "$target" "$status" "$detail"
  done < <(
    SYNC_REPO_ROOT="$REPO_ROOT" \
    SYNC_HOME="$HOME" \
    SYNC_XDG_CONFIG="$XDG_CONFIG" \
    SYNC_CHECK_ONLY="$CHECK_ONLY" \
    python3 - <<'PYEOF'
import copy
import json
import os
import re
import shutil

repo_root = os.environ["SYNC_REPO_ROOT"].replace("\\", "/").rstrip("/")
home_dir = os.environ["SYNC_HOME"]
xdg_config = os.environ["SYNC_XDG_CONFIG"]
check_only = os.environ.get("SYNC_CHECK_ONLY", "0") == "1"

results = []

def emit(comp, target, status, detail):
    results.append((comp, target, status, detail))

def remove_jsonc_extras(text):
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        return ""
    comment_re = re.compile(r'("(?:\\.|[^"\\])*")|(?://[^\r\n]*|/\*.*?\*/)', re.DOTALL)
    no_comments = comment_re.sub(lambda m: m.group(1) if m.group(1) is not None else "", text)
    comma_re = re.compile(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', re.DOTALL)
    return comma_re.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), no_comments)

def get_json_state(path):
    state = {"exists": False, "has_bom": False, "obj": None, "error": ""}
    if not os.path.isfile(path):
        return state
    state["exists"] = True
    try:
        with open(path, "rb") as f:
            raw = f.read()
        state["has_bom"] = raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8-sig")
        cleaned = remove_jsonc_extras(text)
        if not cleaned.strip():
            state["obj"] = {}
        else:
            parsed = json.loads(cleaned)
            if parsed is None:
                parsed = {}
            if not isinstance(parsed, dict):
                state["error"] = "Top-level JSON value must be an object"
            else:
                state["obj"] = parsed
    except Exception as exc:
        state["error"] = str(exc)
    return state

def sync_json_object(
    comp,
    path,
    desired_obj,
    state,
    ok_detail="Content matches",
    create_detail="Written (UTF-8, no BOM)",
    update_detail="Written (UTF-8, no BOM)",
):
    if state["error"]:
        emit(comp, path, "[ERROR]", f"Cannot parse existing JSON: {state['error']}")
        return
    exists = state["exists"]
    if exists:
        up_to_date = (not state["has_bom"]) and (state["obj"] == desired_obj)
        if up_to_date:
            emit(comp, path, "[OK]", ok_detail)
            return
        if check_only:
            detail = "Unexpected BOM" if state["has_bom"] else "Content differs"
            emit(comp, path, "[PENDING]", detail)
            return
    elif check_only:
        emit(comp, path, "[PENDING]", "File missing")
        return

    detail = update_detail if exists else create_detail
    try:
        parent = os.path.dirname(path)
        os.makedirs(parent, exist_ok=True)
        if exists:
            shutil.copyfile(path, path + ".bak")
        text = json.dumps(desired_obj, indent=2, ensure_ascii=False) + "\n"
        json.loads(text)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        emit(comp, path, "[UPDATED]", detail)
    except Exception as exc:
        emit(comp, path, "[ERROR]", f"Failed to write JSON: {exc}")

# --- Step A: Antigravity global manifests and SessionStart hook ---
gemini_dir = os.path.join(home_dir, ".gemini", "config")
skills_path = os.path.join(gemini_dir, "skills.json")
rules_path = os.path.join(gemini_dir, "rules.json")
hooks_path = os.path.join(gemini_dir, "hooks.json")

skills_desired = {"entries": [{"path": f"{repo_root}/.agents/skills"}]}
rules_desired = {
    "entries": [
        {"path": f"{repo_root}/.agents/rules/common"},
        {"path": f"{repo_root}/.agents/rules/commander"},
    ]
}

sync_json_object("Antigravity skills.json", skills_path, skills_desired, get_json_state(skills_path))
sync_json_object("Antigravity rules.json", rules_path, rules_desired, get_json_state(rules_path))

hooks_state = get_json_state(hooks_path)
if hooks_state["error"]:
    sync_json_object("Antigravity hooks.json", hooks_path, {}, hooks_state)
else:
    hooks_desired = copy.deepcopy(hooks_state["obj"]) if hooks_state["obj"] is not None else {}
    hooks_desired.pop("agentcontrol-session-start", None)
    hooks_desired["dotagents-session-start"] = {
        "SessionStart": [
            {
                "type": "command",
                "command": f'node "{repo_root}/.agents/hooks/session-start.mjs"',
                "timeout": 5,
            }
        ]
    }
    sync_json_object(
        "Antigravity hooks.json",
        hooks_path,
        hooks_desired,
        hooks_state,
        ok_detail="SessionStart hook already current",
        create_detail="Created with SessionStart hook",
        update_detail="Upserted SessionStart hook (backup written)",
    )

# --- Step C: OpenCode global opencode.jsonc defaults and rules/common instructions ---
common_rules_dir = os.path.join(repo_root, ".agents", "rules", "common")
common_rule_paths = []
if os.path.isdir(common_rules_dir):
    for name in sorted(os.listdir(common_rules_dir)):
        full_path = os.path.join(common_rules_dir, name)
        if name.endswith(".md") and os.path.isfile(full_path):
            common_rule_paths.append(full_path.replace("\\", "/"))

opencode_path = os.path.join(xdg_config, "opencode", "opencode.jsonc")
defaults_path = os.path.join(repo_root, ".agents", "opencode.defaults.json")

defaults = None
defaults_error = ""
if not os.path.isfile(defaults_path):
    defaults_error = "File missing"
else:
    try:
        with open(defaults_path, "r", encoding="utf-8-sig") as f:
            defaults = json.load(f)
        if not isinstance(defaults, dict):
            defaults_error = "Empty or non-object JSON document"
    except Exception as exc:
        defaults_error = f"Invalid JSON: {exc}"

if defaults_error:
    emit("OpenCode defaults", defaults_path, "[ERROR]", defaults_error)
else:
    opencode_state = get_json_state(opencode_path)
    if opencode_state["error"]:
        emit("OpenCode instructions", opencode_path, "[ERROR]", f"Cannot parse existing JSONC: {opencode_state['error']}")
    else:
        opencode_desired = (
            copy.deepcopy(opencode_state["obj"])
            if opencode_state["obj"] is not None
            else {"$schema": "https://opencode.ai/config.json"}
        )
        try:
            rules_prefix = repo_root + "/.agents/rules/"
            instructions = []
            seen_norm = set()
            existing_instructions = opencode_desired.get("instructions")
            if isinstance(existing_instructions, list):
                for entry in existing_instructions:
                    if entry is None:
                        continue
                    entry_text = str(entry)
                    norm = entry_text.replace("\\", "/")
                    if norm.lower().startswith(rules_prefix.lower()):
                        continue
                    if not re.match(r"^https?://", norm):
                        if re.search(r"(?:^|/)\.agents/rules/(?:common|commander)/[^/]+\.md$", norm):
                            resolved = entry_text
                            if resolved.startswith("~/") or resolved.startswith("~\\"):
                                resolved = os.path.join(home_dir, resolved[2:])
                            if not os.path.isfile(resolved):
                                continue
                    if norm not in seen_norm:
                        instructions.append(entry_text)
                        seen_norm.add(norm)
            for rule_path in common_rule_paths:
                if rule_path not in seen_norm:
                    instructions.append(rule_path)
                    seen_norm.add(rule_path)
            opencode_desired["instructions"] = instructions

            for key in ("model", "formatter", "tool_output"):
                if key in defaults:
                    opencode_desired[key] = copy.deepcopy(defaults[key])

            agents_obj = opencode_desired.get("agents")
            if not isinstance(agents_obj, dict):
                agents_obj = {}
            default_agents = defaults.get("agents")
            if isinstance(default_agents, dict):
                for agent_name, agent_val in default_agents.items():
                    agents_obj[agent_name] = copy.deepcopy(agent_val)
            opencode_desired["agents"] = agents_obj

            policies = []
            existing_policies = opencode_desired.get("policies")
            if isinstance(existing_policies, list):
                for p in existing_policies:
                    if isinstance(p, dict):
                        policies.append(p)
            default_policies = defaults.get("policies")
            if isinstance(default_policies, list):
                for p in default_policies:
                    if not isinstance(p, dict):
                        continue
                    sig = (str(p.get("action", "")), str(p.get("resource", "")), str(p.get("effect", "")))
                    if not any(
                        (str(m.get("action", "")), str(m.get("resource", "")), str(m.get("effect", ""))) == sig
                        for m in policies
                    ):
                        policies.append(copy.deepcopy(p))
            opencode_desired["policies"] = policies

            sync_json_object(
                "OpenCode instructions",
                opencode_path,
                opencode_desired,
                opencode_state,
                ok_detail="defaults/instructions already current",
                create_detail="Created with defaults and rules/common instructions",
                update_detail="Updated defaults and rules/common instructions (backup written)",
            )
        except Exception as exc:
            emit("OpenCode instructions", opencode_path, "[ERROR]", f"Failed to build JSON: {exc}")

for comp, target, status, detail in results:
    print(f"{comp}\t{target}\t{status}\t{detail}")
PYEOF
  )
fi

MODE_LABEL="apply"
if [ "$CHECK_ONLY" -eq 1 ]; then
  MODE_LABEL="check-only"
fi

printf '\nSync summary (%s)\n\n' "$MODE_LABEL"
w_comp=9
w_target=6
w_status=6
for i in "${!RESULTS_COMP[@]}"; do
  [ "${#RESULTS_COMP[$i]}" -gt "$w_comp" ] && w_comp="${#RESULTS_COMP[$i]}"
  [ "${#RESULTS_TARGET[$i]}" -gt "$w_target" ] && w_target="${#RESULTS_TARGET[$i]}"
  [ "${#RESULTS_STATUS[$i]}" -gt "$w_status" ] && w_status="${#RESULTS_STATUS[$i]}"
done

printf '%-*s  %-*s  %-*s  %s\n' "$w_comp" "Component" "$w_target" "Target" "$w_status" "Status" "Detail"
printf '%-*s  %-*s  %-*s  %s\n' "$w_comp" "---------" "$w_target" "------" "$w_status" "------" "------"
for i in "${!RESULTS_COMP[@]}"; do
  printf '%-*s  %-*s  %-*s  %s\n' \
    "$w_comp" "${RESULTS_COMP[$i]}" \
    "$w_target" "${RESULTS_TARGET[$i]}" \
    "$w_status" "${RESULTS_STATUS[$i]}" \
    "${RESULTS_DETAIL[$i]}"
done
printf '\n'

if [ "$HAS_ERROR" -ne 0 ]; then
  exit 1
fi
exit 0
