#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Waveshare RPi Zero PhotoPainter (7.3" E6) 一键安装与部署脚本
# 适用平台：Raspberry Pi OS (64-bit / Bookworm / Trixie) on Raspberry Pi Zero 2 W
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RPI_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_DIR="$(cd "$RPI_DIR/.." && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
VENV_DIR="$REPO_DIR/venv-rpi"
PYTHON_BIN="$VENV_DIR/bin/python"

echo "=== InkTime -> Waveshare RPi Zero PhotoPainter 一键部署 ==="
echo "项目路径: $REPO_DIR"
echo "运行用户: $RUN_USER"
echo ""

# 1) 检查 SPI / I2C / RTC 内核接口
echo "[1/6] 检查硬件接口状态（SPI / I2C / RTC）..."
BOOT_CFG="/boot/firmware/config.txt"
[[ -f "$BOOT_CFG" ]] || BOOT_CFG="/boot/config.txt"

if [[ -e /dev/spidev0.0 ]]; then
  echo "  [OK] SPI 已启用 (/dev/spidev0.0)"
else
  echo "  [WARN] 未检测到 /dev/spidev0.0！请运行 'sudo raspi-config' -> Interface Options -> SPI -> Enable 并重启。"
fi

if [[ -e /dev/i2c-1 ]]; then
  echo "  [OK] I2C 已启用 (/dev/i2c-1)"
else
  echo "  [WARN] 未检测到 /dev/i2c-1！如需 UPS(0x43) 与 RTC(0x68)，请开启 I2C 接口并重启。"
fi

if [[ -f "$BOOT_CFG" ]] && grep -q "dtoverlay=i2c-rtc,ds3231" "$BOOT_CFG"; then
  echo "  [OK] 已配置 DS3231 RTC 内核驱动 ($BOOT_CFG)"
else
  echo "  [TIP] 若要启用开机离线 RTC 校时，可在 $BOOT_CFG 末尾追加：dtoverlay=i2c-rtc,ds3231"
fi

# 2) 安装系统预编译依赖（避免 Zero 2 W 本地编译 Pillow/lgpio 耗尽内存）
echo "[2/6] 安装系统依赖包..."
sudo apt-get update -qq
sudo apt-get install -y \
  python3-venv python3-pip python3-pil python3-requests python3-flask \
  python3-spidev python3-gpiozero python3-lgpio python3-smbus i2c-tools util-linux-extra

# 3) 创建共享系统预编译包的轻量虚拟环境
echo "[3/6] 初始化 Python 虚拟环境 ($VENV_DIR)..."
if [[ ! -d "$VENV_DIR" ]]; then
  python3 -m venv --system-site-packages "$VENV_DIR"
fi
"$VENV_DIR/bin/pip" install --quiet --no-build-isolation smbus2 2>/dev/null || true

# 4) 初始化设备端配置文件
echo "[4/6] 检查客户端配置文件..."
CFG_FILE="$RPI_DIR/client_config.json"
if [[ ! -f "$CFG_FILE" ]]; then
  cp "$RPI_DIR/client_config.example.json" "$CFG_FILE"
  echo "  [NEW] 已生成配置文件: $CFG_FILE"
  echo "        请务必编辑其中的 server_url 与 download_key！"
else
  echo "  [OK] 保留现有配置文件: $CFG_FILE"
fi

# 5) 赋予用户 SPI / I2C / GPIO 组权限
echo "[5/6] 检查用户组权限..."
for grp in spi i2c gpio; do
  if getent group "$grp" >/dev/null 2>&1; then
    sudo usermod -aG "$grp" "$RUN_USER" || true
  fi
done

# 6) 渲染并安装 systemd 单元（定时刷屏 + UPS 保护守护 + 本地 Web 控制台）
echo "[6/6] 安装 systemd 服务与定时器..."
install_unit() {
  local src="$1"
  local name="$(basename "$src")"
  local dst="/etc/systemd/system/$name"
  sed \
    -e "s|__USER__|$RUN_USER|g" \
    -e "s|__INSTALL_DIR__|$REPO_DIR|g" \
    -e "s|__PYTHON_BIN__|$PYTHON_BIN|g" \
    "$src" | sudo tee "$dst" >/dev/null
  echo "  [OK] 已安装 $dst"
}

install_unit "$SCRIPT_DIR/inktime-refresh.service"
install_unit "$SCRIPT_DIR/inktime-refresh.timer"
install_unit "$SCRIPT_DIR/inktime-ups.service"
install_unit "$SCRIPT_DIR/inktime-panel.service"

sudo systemctl daemon-reload
sudo systemctl enable inktime-refresh.timer inktime-ups.service inktime-panel.service
sudo systemctl restart inktime-refresh.timer inktime-ups.service inktime-panel.service

echo ""
echo "=== 部署完成！下一步操作 ==="
echo "1. 编辑客户端配置（填入服务端 IP 和 DOWNLOAD_KEY）："
echo "   nano $CFG_FILE"
echo "2. 手动测试首次刷新（默认横屏 800x480）："
echo "   $PYTHON_BIN -m rpi_photopainter.inktime_client refresh --force"
echo "3. 一键切换横/竖屏（CLI 方式）："
echo "   $PYTHON_BIN -m rpi_photopainter.inktime_client toggle-orientation"
echo "4. 手机/电脑打开树莓派本地控制页："
echo "   http://$(hostname -I | awk '{print $1}'):8088/"
echo "5. 检查硬件 I2C 设备（应看到 0x43 INA219 与 0x68/UU DS3231）："
echo "   i2cdetect -y 1"
