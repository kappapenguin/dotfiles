#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
STATE_FILE="$REPO_ROOT/.dotfiles-state.json"

MODULE_NAMES=("dotagents" "nvim")
MODULE_DESCS=(
  "Agent rules, skills, hooks, and OpenCode defaults"
  "Neovim (LazyVim) configuration"
)

MODULES_ARG=""
ALL_MODE=0
CHECK_ONLY=0
UPDATE_MODE=0
SYNC_SAVED=0
SKIP_HOOK=0
SKIP_CLAUDE=0

show_help() {
  local i
  cat <<'EOF'
setup.sh - cross-platform dotfiles setup and updater (Linux/macOS)

Usage:
  ./setup.sh                          Interactive module selection and apply
  ./setup.sh --all                    Apply all modules without prompt
  ./setup.sh --modules nvim           Apply only selected module(s)
  ./setup.sh --modules dotagents,nvim Apply comma-separated modules
  ./setup.sh --check                  Check status without making changes
  ./setup.sh --update                 git pull --ff-only and sync saved modules
  ./setup.sh --sync-saved             Sync modules listed in .dotfiles-state.json
  ./setup.sh --skip-hook              Do not configure git core.hooksPath
  ./setup.sh --skip-claude            Skip ~/.claude/skills symlink (dotagents)
  -h, --help                          Show this help

Available modules:
EOF
  for i in "${!MODULE_NAMES[@]}"; do
    printf '  - %-12s %s\n' "${MODULE_NAMES[$i]}" "${MODULE_DESCS[$i]}"
  done
}

while [ $# -gt 0 ]; do
  case "$1" in
    -m|--modules)
      if [ $# -lt 2 ]; then
        printf 'Missing value for %s\n' "$1" >&2
        exit 1
      fi
      if [ -n "$MODULES_ARG" ]; then
        MODULES_ARG="$MODULES_ARG,$2"
      else
        MODULES_ARG="$2"
      fi
      shift
      ;;
    --modules=*)
      val="${1#--modules=}"
      if [ -n "$MODULES_ARG" ]; then
        MODULES_ARG="$MODULES_ARG,$val"
      else
        MODULES_ARG="$val"
      fi
      ;;
    -m=*)
      val="${1#-m=}"
      if [ -n "$MODULES_ARG" ]; then
        MODULES_ARG="$MODULES_ARG,$val"
      else
        MODULES_ARG="$val"
      fi
      ;;
    -a|--all)
      ALL_MODE=1
      ;;
    --check)
      CHECK_ONLY=1
      ;;
    -u|--update)
      UPDATE_MODE=1
      ;;
    --sync-saved)
      SYNC_SAVED=1
      ;;
    --skip-hook)
      SKIP_HOOK=1
      ;;
    --skip-claude)
      SKIP_CLAUDE=1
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

if [ "$ALL_MODE" -eq 1 ] && [ -n "$MODULES_ARG" ]; then
  printf 'Cannot combine --all and --modules.\n' >&2
  exit 1
fi
if [ "$SYNC_SAVED" -eq 1 ] && { [ "$ALL_MODE" -eq 1 ] || [ -n "$MODULES_ARG" ] || [ "$UPDATE_MODE" -eq 1 ]; }; then
  printf 'Cannot combine --sync-saved with --all, --modules, or --update.\n' >&2
  exit 1
fi

canonical_module_name() {
  local needle_lc cand
  needle_lc="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  for cand in "${MODULE_NAMES[@]}"; do
    if [ "$cand" = "$needle_lc" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

array_contains() {
  local target="$1"
  shift || true
  local item
  for item in "$@"; do
    if [ "$item" = "$target" ]; then
      return 0
    fi
  done
  return 1
}

SELECTED_MODULES=()

resolve_modules_csv() {
  local raw="$1"
  local part trimmed canonical
  local IFS=','
  SELECTED_MODULES=()
  for part in $raw; do
    trimmed="${part#"${part%%[![:space:]]*}"}"
    trimmed="${trimmed%"${trimmed##*[![:space:]]}"}"
    [ -z "$trimmed" ] && continue
    if ! canonical="$(canonical_module_name "$trimmed")"; then
      printf 'Unknown module '\''%s'\''. Valid modules: %s\n' "$trimmed" "${MODULE_NAMES[*]}" >&2
      exit 1
    fi
    if ! array_contains "$canonical" ${SELECTED_MODULES[@]+"${SELECTED_MODULES[@]}"}; then
      SELECTED_MODULES+=("$canonical")
    fi
  done
  if [ "${#SELECTED_MODULES[@]}" -eq 0 ]; then
    printf 'No valid modules specified.\n' >&2
    exit 1
  fi
}

SAVED_MODULES=()
read_saved_modules() {
  SAVED_MODULES=()
  if [ ! -f "$STATE_FILE" ]; then
    return 1
  fi
  local flat inner item canonical
  flat="$(tr -d '\r\n' < "$STATE_FILE")"
  if [[ "$flat" =~ \"modules\"[[:space:]]*:[[:space:]]*\[([^\]]*)\] ]]; then
    inner="${BASH_REMATCH[1]}"
    while [[ "$inner" =~ \"([A-Za-z0-9_-]+)\"(.*) ]]; do
      item="${BASH_REMATCH[1]}"
      inner="${BASH_REMATCH[2]}"
      if canonical="$(canonical_module_name "$item")"; then
        if ! array_contains "$canonical" ${SAVED_MODULES[@]+"${SAVED_MODULES[@]}"}; then
          SAVED_MODULES+=("$canonical")
        fi
      fi
    done
  elif [[ "$flat" =~ \"modules\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_-]+)\" ]]; then
    item="${BASH_REMATCH[1]}"
    if canonical="$(canonical_module_name "$item")"; then
      SAVED_MODULES+=("$canonical")
    fi
  fi
  [ "${#SAVED_MODULES[@]}" -gt 0 ]
}

save_modules_state() {
  local i
  {
    printf '{\n  "modules": [\n'
    for i in "${!SELECTED_MODULES[@]}"; do
      if [ "$i" -lt $((${#SELECTED_MODULES[@]} - 1)) ]; then
        printf '    "%s",\n' "${SELECTED_MODULES[$i]}"
      else
        printf '    "%s"\n' "${SELECTED_MODULES[$i]}"
      fi
    done
    printf '  ]\n}\n'
  } > "$STATE_FILE"
}

select_modules_interactive() {
  local -a initial=("$@")
  local -a flags=()
  local i j line eof tok num had_input=0 any_selected
  for i in "${!MODULE_NAMES[@]}"; do
    if array_contains "${MODULE_NAMES[$i]}" ${initial[@]+"${initial[@]}"}; then
      flags+=(1)
    else
      flags+=(0)
    fi
  done

  while true; do
    printf '\nDotfiles setup (%s)\n' "$REPO_ROOT"
    for i in "${!MODULE_NAMES[@]}"; do
      local mark="[ ]"
      [ "${flags[$i]}" -eq 1 ] && mark="[x]"
      printf '  [%d] %s %-12s - %s\n' "$((i + 1))" "$mark" "${MODULE_NAMES[$i]}" "${MODULE_DESCS[$i]}"
    done
    printf "Select modules (1-%d to toggle, 'a'=all, 'n'=none, 'q'=quit, Enter=apply): " "${#MODULE_NAMES[@]}"
    eof=0
    if ! IFS= read -r line; then
      eof=1
    fi
    if [ "$eof" -eq 1 ] && [ -z "${line:-}" ]; then
      printf '\n'
      if [ "$had_input" -eq 0 ]; then
        printf 'Interactive input ended immediately (EOF). Use --all or --modules.\n' >&2
        exit 1
      fi
      any_selected=0
      for i in "${!flags[@]}"; do
        [ "${flags[$i]}" -eq 1 ] && any_selected=1
      done
      if [ "$any_selected" -eq 1 ]; then
        break
      fi
      printf 'No modules selected at EOF; cancelled.\n'
      exit 0
    fi
    had_input=1
    line="${line//$'\r'/}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"

    if [ -z "$line" ]; then
      any_selected=0
      for i in "${!flags[@]}"; do
        [ "${flags[$i]}" -eq 1 ] && any_selected=1
      done
      if [ "$any_selected" -eq 0 ]; then
        printf "At least one module must be selected (or enter 'q' to cancel).\n"
        continue
      fi
      break
    fi

    case "$line" in
      q|quit|Q|QUIT)
        printf 'Cancelled.\n'
        exit 0
        ;;
      a|all|A|ALL)
        for i in "${!flags[@]}"; do flags[$i]=1; done
        continue
        ;;
      n|none|N|NONE)
        for i in "${!flags[@]}"; do flags[$i]=0; done
        continue
        ;;
    esac

    line="${line//,/ }"
    for tok in $line; do
      if [[ "$tok" =~ ^[0-9]+$ ]] && [ "$tok" -ge 1 ] && [ "$tok" -le "${#MODULE_NAMES[@]}" ]; then
        j=$((tok - 1))
        if [ "${flags[$j]}" -eq 1 ]; then
          flags[$j]=0
        else
          flags[$j]=1
        fi
      else
        printf "Invalid selection '%s'. Enter 1-%d, 'a', 'n', 'q', or Enter.\n" "$tok" "${#MODULE_NAMES[@]}"
      fi
    done
  done

  SELECTED_MODULES=()
  for i in "${!MODULE_NAMES[@]}"; do
    if [ "${flags[$i]}" -eq 1 ]; then
      SELECTED_MODULES+=("${MODULE_NAMES[$i]}")
    fi
  done
}

resolve_link_target() {
  local link_path="$1"
  local raw_target link_parent candidate cand_dir cand_base
  raw_target="$(readlink "$link_path" 2>/dev/null || true)"
  [ -z "$raw_target" ] && return 0
  link_parent="$(cd -- "$(dirname -- "$link_path")" && pwd -P 2>/dev/null || true)"
  [ -z "$link_parent" ] && return 0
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

SUMMARY_ROWS=()
HAS_ERROR=0

sync_nvim() {
  local src="$REPO_ROOT/nvim"
  local xdg_config="${XDG_CONFIG_HOME:-$HOME/.config}"
  local link_path="$xdg_config/nvim"
  local expected resolved raw_target bak_path

  if [ ! -d "$src" ]; then
    SUMMARY_ROWS+=("nvim config|$link_path|[ERROR]|Source missing: $src")
    HAS_ERROR=1
    return
  fi
  expected="$(cd -- "$src" && pwd -P)"

  if [ -L "$link_path" ]; then
    resolved="$(resolve_link_target "$link_path")"
    if [ -n "$resolved" ] && [ "$resolved" = "$expected" ]; then
      SUMMARY_ROWS+=("nvim config|$link_path|[OK]|Symlink points to target")
      return
    fi
    raw_target="$(readlink "$link_path" 2>/dev/null || true)"
    if [ "$CHECK_ONLY" -eq 1 ]; then
      if [ -n "$raw_target" ]; then
        SUMMARY_ROWS+=("nvim config|$link_path|[PENDING]|Symlink points elsewhere: $raw_target")
      else
        SUMMARY_ROWS+=("nvim config|$link_path|[PENDING]|Symlink points elsewhere")
      fi
      return
    fi
    if rm -f -- "$link_path" && ln -s -- "$src" "$link_path"; then
      SUMMARY_ROWS+=("nvim config|$link_path|[UPDATED]|Symlink -> $src")
    else
      SUMMARY_ROWS+=("nvim config|$link_path|[ERROR]|Failed to replace symlink")
      HAS_ERROR=1
    fi
    return
  fi

  if [ -e "$link_path" ]; then
    if [ "$CHECK_ONLY" -eq 1 ]; then
      SUMMARY_ROWS+=("nvim config|$link_path|[PENDING]|Real directory/file exists; will back up to *.bak.<timestamp> and link")
      return
    fi
    bak_path="$(make_unique_backup_path "$link_path")"
    if mv -- "$link_path" "$bak_path" && ln -s -- "$src" "$link_path"; then
      SUMMARY_ROWS+=("nvim config|$link_path|[UPDATED]|Backed up to $bak_path; Symlink -> $src")
    else
      SUMMARY_ROWS+=("nvim config|$link_path|[ERROR]|Failed to back up and create symlink")
      HAS_ERROR=1
    fi
    return
  fi

  if [ "$CHECK_ONLY" -eq 1 ]; then
    SUMMARY_ROWS+=("nvim config|$link_path|[PENDING]|Symlink missing")
    return
  fi
  if mkdir -p -- "$(dirname -- "$link_path")" && ln -s -- "$src" "$link_path"; then
    SUMMARY_ROWS+=("nvim config|$link_path|[UPDATED]|Symlink -> $src")
  else
    SUMMARY_ROWS+=("nvim config|$link_path|[ERROR]|Failed to create symlink")
    HAS_ERROR=1
  fi
}

sync_dotagents() {
  local sync_sh="$REPO_ROOT/dotagents/scripts/sync.sh"
  local -a args=("--backup-existing")
  if [ "$CHECK_ONLY" -eq 1 ]; then
    args+=("--check")
  fi
  if [ "$SKIP_CLAUDE" -eq 1 ]; then
    args+=("--skip-claude")
  fi
  if [ ! -f "$sync_sh" ]; then
    SUMMARY_ROWS+=("dotagents|$sync_sh|[ERROR]|sync.sh missing")
    HAS_ERROR=1
    return
  fi
  if bash "$sync_sh" "${args[@]}"; then
    SUMMARY_ROWS+=("dotagents|$REPO_ROOT/dotagents|[DONE]|dotagents sync completed")
  else
    SUMMARY_ROWS+=("dotagents|$REPO_ROOT/dotagents|[ERROR]|dotagents sync failed")
    HAS_ERROR=1
  fi
}

if [ "$UPDATE_MODE" -eq 1 ]; then
  if [ ! -d "$REPO_ROOT/.git" ]; then
    printf 'Not a git repository: %s\n' "$REPO_ROOT" >&2
    exit 1
  fi
  if ! command -v git >/dev/null 2>&1; then
    printf 'git command not found in PATH.\n' >&2
    exit 1
  fi
  if ! DOTFILES_SKIP_HOOK=1 git -C "$REPO_ROOT" pull --ff-only; then
    printf 'git pull --ff-only failed. Resolve conflicts before syncing.\n' >&2
    exit 1
  fi
fi

if [ "$SYNC_SAVED" -eq 1 ]; then
  if ! read_saved_modules; then
    exit 0
  fi
  SELECTED_MODULES=("${SAVED_MODULES[@]}")
elif [ "$ALL_MODE" -eq 1 ]; then
  SELECTED_MODULES=("${MODULE_NAMES[@]}")
elif [ -n "$MODULES_ARG" ]; then
  resolve_modules_csv "$MODULES_ARG"
elif [ "$UPDATE_MODE" -eq 1 ]; then
  if ! read_saved_modules; then
    printf 'Pull succeeded, but no saved selection (.dotfiles-state.json) was found. Run ./setup.sh to choose modules.\n'
    exit 0
  fi
  SELECTED_MODULES=("${SAVED_MODULES[@]}")
elif [ "$CHECK_ONLY" -eq 1 ]; then
  if read_saved_modules; then
    SELECTED_MODULES=("${SAVED_MODULES[@]}")
  else
    SELECTED_MODULES=("${MODULE_NAMES[@]}")
  fi
else
  if read_saved_modules; then
    select_modules_interactive "${SAVED_MODULES[@]}"
  else
    select_modules_interactive "${MODULE_NAMES[@]}"
  fi
fi

for mod in "${SELECTED_MODULES[@]}"; do
  case "$mod" in
    dotagents) sync_dotagents ;;
    nvim) sync_nvim ;;
    *)
      SUMMARY_ROWS+=("$mod||[ERROR]|No handler registered")
      HAS_ERROR=1
      ;;
  esac
done

if [ "$CHECK_ONLY" -eq 0 ] && [ "$HAS_ERROR" -eq 0 ]; then
  if [ "$SYNC_SAVED" -eq 0 ]; then
    save_modules_state
  fi
  if [ "$SKIP_HOOK" -eq 0 ] && [ -d "$REPO_ROOT/.git" ] && command -v git >/dev/null 2>&1; then
    if [ "$(git -C "$REPO_ROOT" config --local --get core.hooksPath 2>/dev/null || true)" != ".githooks" ]; then
      if ! git -C "$REPO_ROOT" config --local core.hooksPath .githooks; then
        printf '[WARN] Failed to configure git core.hooksPath = .githooks\n' >&2
      fi
    fi
  fi
fi

MODE_LABEL="apply"
[ "$CHECK_ONLY" -eq 1 ] && MODE_LABEL="check-only"
printf '\nDotfiles setup summary (%s) - modules: %s\n\n' "$MODE_LABEL" "${SELECTED_MODULES[*]}"
for row in "${SUMMARY_ROWS[@]}"; do
  IFS='|' read -r comp target status detail <<< "$row"
  printf '  %-14s %-8s %s (%s)\n' "$comp" "$status" "$target" "$detail"
done
printf '\n'

if [ "$HAS_ERROR" -ne 0 ]; then
  exit 1
fi
exit 0
