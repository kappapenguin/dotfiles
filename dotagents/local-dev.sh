#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
DOTFILES_PY_MODULE=dotsetup.local_mode exec "$SCRIPT_DIR/../setup" ${1+"$@"}
