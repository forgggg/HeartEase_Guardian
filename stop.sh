#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$ROOT_DIR/.run"

cd "$ROOT_DIR"

for name in xh pc changfeng; do
  pid_file="$RUN_DIR/$name.pid"

  if [[ ! -f "$pid_file" ]]; then
    echo "[$name] 未发现 PID 文件"
    continue
  fi

  pid="$(cat "$pid_file")"
  if [[ ! "$pid" =~ ^[0-9]+$ ]] || ! kill -0 "$pid" 2>/dev/null; then
    echo "[$name] 没有运行中的进程，清理过期 PID 文件"
    rm -f "$pid_file"
    continue
  fi

  kill "$pid"
  for i in $(seq 1 20); do
    if ! kill -0 "$pid" 2>/dev/null; then
      break
    fi
    sleep 0.25
  done

  if kill -0 "$pid" 2>/dev/null; then
    echo "[$name] 停止超时，PID=$pid"
  else
    echo "[$name] 已停止，PID=$pid"
    rm -f "$pid_file"
  fi
done
