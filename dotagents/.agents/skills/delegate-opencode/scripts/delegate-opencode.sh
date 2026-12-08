#!/usr/bin/env sh
set -eu

MODEL='opencode-go/deepseek-v4.1-flash'
STANDALONE_PROMPT='Execute the instructions provided via stdin.'

usage() {
  cat <<'EOF'
delegate-opencode.sh - run an OpenCode Go worker from a self-contained spec
  delegate-opencode.sh -f <path> | -p <text> [-m <model>] [-d <dir>] [--dry-run]
  -f, --spec-file <path>         UTF-8 file (preferred)
  -p, --prompt <text>            Inline prompt text
  -m, --model <model>            Default: opencode-go/deepseek-v4.1-flash (backups in SKILL.md)
  -d, --working-directory <dir>  Default: .
      --dry-run                  Print dir, model, command, and spec bytes
  -h, --help                     Show this help
Notes: deepseek-v4-pro is rejected.
EOF
}

die() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }

spec_file='' prompt='' work_dir='.' dry_run=0 spec_given=0 prompt_given=0
while [ "$#" -gt 0 ]; do
  opt=$1; shift
  case "$opt" in
    -h|--help) usage; exit 0 ;;
    --dry-run) dry_run=1 ;;
    -f|--spec-file) [ "$#" -ge 1 ] || die "Missing value for $opt."; spec_file=$1; spec_given=1; shift ;;
    --spec-file=*) spec_file=${opt#*=}; spec_given=1 ;;
    -p|--prompt) [ "$#" -ge 1 ] || die "Missing value for $opt."; prompt=$1; prompt_given=1; shift ;;
    --prompt=*) prompt=${opt#*=}; prompt_given=1 ;;
    -m|--model) [ "$#" -ge 1 ] || die "Missing value for $opt."; MODEL=$1; shift ;;
    --model=*) MODEL=${opt#*=} ;;
    -d|--working-directory) [ "$#" -ge 1 ] || die "Missing value for $opt."; work_dir=$1; shift ;;
    --working-directory=*) work_dir=${opt#*=} ;;
    *) die "Unknown argument: $opt. Use -h for usage." ;;
  esac
done

if [ -z "$(printf '%s' "$MODEL" | tr -d '[:space:]')" ]; then
  die "Model cannot be empty. Default: 'opencode-go/deepseek-v4.1-flash'; backups in SKILL.md."
fi
if printf '%s' "$MODEL" | grep -Eiq 'deepseek-v4(\.[0-9]+)*-pro'; then
  die "Model '$MODEL' is forbidden (deepseek-v4-pro is rejected). Default: 'opencode-go/deepseek-v4.1-flash'; backups in SKILL.md."
fi
if [ "$spec_given" -eq 1 ] && [ "$prompt_given" -eq 1 ]; then die "Provide either --spec-file or --prompt, not both. Use -h for usage."; fi
if [ "$spec_given" -eq 0 ] && [ "$prompt_given" -eq 0 ]; then die "Provide --spec-file or --prompt. Use -h for usage."; fi
if [ "$spec_given" -eq 1 ] && [ ! -f "$spec_file" ]; then die "Spec file not found: $spec_file"; fi
[ -d "$work_dir" ] || die "Working directory not found: $work_dir"

spec_tmp=''
cleanup() {
  if [ -n "${spec_tmp:-}" ]; then
    rm -f -- "$spec_tmp"
  fi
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
resolved_dir=$(CDPATH='' cd -- "$work_dir" && pwd -P)

if [ "$dry_run" -eq 1 ]; then
  printf 'Working directory: %s\nModel: %s\nCommand: opencode run -m "%s" --auto --standalone "%s"\nSpec bytes: %s\n' \
    "$resolved_dir" "$MODEL" "$MODEL" "$STANDALONE_PROMPT" "$spec_bytes"
  exit 0
fi

command -v opencode >/dev/null 2>&1 || die "The 'opencode' command was not found on PATH."
cd -- "$resolved_dir"
opencode run -m "$MODEL" --auto --standalone "$STANDALONE_PROMPT" < "$spec_tmp"
