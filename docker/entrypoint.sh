#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${INKTIME_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR/output" "$DATA_DIR/logs" "$DATA_DIR/fonts"

# 首次启动若 /data/config.py 不存在，自动基于模板生成容器适配版配置
if [[ ! -f "$DATA_DIR/config.py" ]]; then
  echo "[InkTime-Docker] 未检测到 $DATA_DIR/config.py，自动生成初始配置..."
  cp /app/config-example.py "$DATA_DIR/config.py"
  sed -i \
    -e 's|^IMAGE_DIR = .*|IMAGE_DIR = "/photos"|' \
    -e 's|^DB_PATH = .*|DB_PATH = "/data/photos.db"|' \
    -e 's|^BIN_OUTPUT_DIR = .*|BIN_OUTPUT_DIR = "/data/output"|' \
    "$DATA_DIR/config.py"
  echo "[InkTime-Docker] 请编辑宿主机上的 config.py 填入 API_CHANNELS 与 DOWNLOAD_KEY 后重启容器！"
fi

# 软链 /app/config.py -> /data/config.py
ln -sf "$DATA_DIR/config.py" /app/config.py

# 如用户在 /data/fonts 放了自定义字体，软链至 /app/resources/fonts 供自动识别
if [[ -d "$DATA_DIR/fonts" ]]; then
  mkdir -p /app/resources
  ln -sfn "$DATA_DIR/fonts" /app/resources/fonts
fi

cd /app
exec "$@"
