#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077
exec "${PYTHON_BIN:-python3}" scripts/run_local.py --stop
