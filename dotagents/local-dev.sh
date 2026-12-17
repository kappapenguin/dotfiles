#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
REPO_ROOT=$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd -P)
PY_CHECK='import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'

has_py() {
  cmd="$1"
  shift
  command -v "$cmd" >/dev/null 2>&1 && "$cmd" ${1+"$@"} -c "$PY_CHECK" >/dev/null 2>&1
}

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    if command -v cygpath >/dev/null 2>&1; then
      REPO_ROOT="$(cygpath -w "$REPO_ROOT")"
    fi
    PY_CHECK='import sys; sys.exit(0 if sys.platform == "win32" and sys.version_info >= (3, 12) else 1)'
    PYTHONPATH="$REPO_ROOT${PYTHONPATH:+;$PYTHONPATH}"
    export PYTHONPATH
    for ver in -3 -3.15 -3.14 -3.13 -3.12; do
      has_py py "$ver" && exec py "$ver" -m dotsetup.local_mode ${1+"$@"}
    done
    for cand in python python3; do
      has_py "$cand" && exec "$cand" -m dotsetup.local_mode ${1+"$@"}
    done
    printf 'Python 3.12+ not found. Install via: winget install -e --id Python.Python.3.15\n' >&2
    exit 1
    ;;
  *)
    PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    export PYTHONPATH
    for cand in python3 python python3.15 python3.14 python3.13 python3.12; do
      has_py "$cand" && exec "$cand" -m dotsetup.local_mode ${1+"$@"}
    done
    printf 'Python 3.12+ not found. Please install python3.\n' >&2
    exit 1
    ;;
esac
