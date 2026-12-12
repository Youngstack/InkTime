#!/usr/bin/env bash
set -euo pipefail

# =========================================================
# InkTime 7.3" E6 (RPi Zero PhotoPainter) 每日服务端渲染脚本
# 同时生成横屏 (800x480) 与竖屏 (480x800) 双版本，供树莓派端一键切换
# =========================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${INKTIME_PROJECT_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"

if [[ -x "$PROJECT_DIR/venv/bin/python" ]]; then
  PYTHON_BIN="$PROJECT_DIR/venv/bin/python"
elif [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || true)"
fi

LOG_DIR="$PROJECT_DIR/logs"
LOCK_DIR="$PROJECT_DIR/tmp/inktime_render_73e.lockdir"

mkdir -p "$LOG_DIR" "$PROJECT_DIR/tmp"
cd "$PROJECT_DIR"

if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "[$(date '+%F %T')] another 73e render is running, skip." >> "$LOG_DIR/render_73e.log"
  exit 0
fi

cleanup() {
  rmdir "$LOCK_DIR" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[$(date '+%F %T')] render_73e start" >> "$LOG_DIR/render_73e.log"

if [[ -z "${PYTHON_BIN:-}" || ! -x "$PYTHON_BIN" ]]; then
  echo "[$(date '+%F %T')] ERROR: python3 not found" >> "$LOG_DIR/render_73e.log"
  exit 1
fi

if [[ ! -f "config.py" ]]; then
  echo "[$(date '+%F %T')] ERROR: config.py not found in $PROJECT_DIR" >> "$LOG_DIR/render_73e.log"
  exit 1
fi

"$PYTHON_BIN" render_daily_photo_73e.py "$@" >> "$LOG_DIR/render_73e.log" 2>&1

echo "[$(date '+%F %T')] render_73e done" >> "$LOG_DIR/render_73e.log"
