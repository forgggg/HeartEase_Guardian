#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077
if [[ $# -eq 0 ]]; then
  set -- --background
fi
exec "${PYTHON_BIN:-python3}" scripts/run_local.py "$@"
