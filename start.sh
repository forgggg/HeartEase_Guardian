#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$ROOT_DIR/.run"
LOG_DIR="$RUN_DIR/logs"
PYTHON_BIN="${PYTHON_BIN:-python}"

cd "$ROOT_DIR"
mkdir -p "$LOG_DIR"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "找不到 Python：${PYTHON_BIN}。请先执行 conda activate ai。"
  exit 1
fi

start_service() {
  local name="$1"
  local port="$2"
  shift 2

  local pid_file="$RUN_DIR/$name.pid"
  local log_file="$LOG_DIR/$name.log"

  if [[ -f "$pid_file" ]]; then
    local old_pid
    old_pid="$(cat "$pid_file")"
    if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
      echo "[$name] 已在运行，PID=${old_pid}，端口=$port"
      return 0
    fi
    rm -f "$pid_file"
  fi

  nohup "$PYTHON_BIN" -m uvicorn "$@" >"$log_file" 2>&1 &
  local pid=$!
  echo "$pid" >"$pid_file"
  echo "[$name] 已启动，PID=${pid}，端口=$port"
  echo "        日志：$log_file"
}

check_service() {
  local name="$1"
  local url="$2"
  local i

  for i in $(seq 1 40); do
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      echo "[$name] 已就绪：$url"
      return 0
    fi
    sleep 0.5
  done

  echo "[$name] 尚未就绪，请查看日志：$LOG_DIR/$name.log"
  return 1
}

start_service "xh" 8010 \
  app.main:app --app-dir Backend/xh --host 127.0.0.1 --port 8010
start_service "pc" 8001 \
  app.main:app --app-dir Backend/pc --host 127.0.0.1 --port 8001
start_service "changfeng" 8000 \
  Backend.changfeng.main:app --host 127.0.0.1 --port 8000

echo
echo "正在等待三个服务就绪..."
failed=0
check_service "xh" "http://127.0.0.1:8010/health" || failed=1
check_service "pc" "http://127.0.0.1:8001/health" || failed=1
check_service "changfeng" "http://127.0.0.1:8000/openapi.json" || failed=1

echo
echo "长风页面：http://127.0.0.1:8000/"
echo "实时查看日志：tail -f .run/logs/changfeng.log"
echo "停止服务：./stop.sh"

if [[ "$failed" -ne 0 ]]; then
  echo "至少一个服务没有就绪，请检查上面的日志路径。"
  exit 1
fi
