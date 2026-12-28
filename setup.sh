#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PE_BIN="${PROJECT_ROOT}/bin"
BASHRC="${HOME}/.bashrc"
PATH_LINE="export PATH=\"\$PATH:${PE_BIN}\""

if ! grep -Fqx "$PATH_LINE" "$BASHRC" 2>/dev/null; then
    printf '\n%s\n' "$PATH_LINE" >> "$BASHRC"
fi

export PATH="${PATH}:${PE_BIN}"
exec pe "$@"
