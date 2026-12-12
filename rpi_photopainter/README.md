# InkTime · Waveshare RPi Zero PhotoPainter (7.3" E6) 移植版部署指南

本套件将 [InkTime](../README.md) 完整移植至 **Waveshare RPi Zero PhotoPainter**（Raspberry Pi Zero 2 W + 7.3 寸 Spectra 6 E6 六色墨水屏 + 板载 INA219 UPS + 板载 DS3231 RTC），采用 **C/S 架构**：

- **服务端（NAS / 电脑 / 家庭服务器）**：运行照片 AI 分析、`render_daily_photo_73e.py` 每日六色双方向渲染（同时生成横屏 `800×480` 与竖屏 `480×800`）与 `server.py`。
- **设备端（RPi Zero PhotoPainter）**：轻量 Python 客户端定时拉取 192KB 的 4bpp E6 帧数据直接上屏，支持**默认横屏**及**一键无感切换横/竖屏与 180° 翻转**、**离线缓存兜底**、**INA219 低电量安全关机**、**DS3231 RTC 校时**以及**手机局域网 Web 控制面板**。

> 延伸阅读：[项目架构与移植总结（含架构图与踩坑复盘）](../docs/PROJECT_SUMMARY.md) ｜ [Unraid Docker 服务端部署指南](../docker/README.unraid.md)

---

## 一、服务端部署（NAS / PC）

### 1. 配置 `config.py`
在项目根目录基于 `config-example.py` 创建 `config.py`，重点确认以下配置：

```python
IMAGE_DIR = "/path/to/your/photos"
DOWNLOAD_KEY = "请替换成随机复杂口令"

# 默认横屏，但同时生成横/竖两版，确保树莓派端一键切换秒级生效
E6_DEFAULT_ORIENTATION = "landscape"
E6_RENDER_ORIENTATIONS = ["landscape", "portrait"]
E6_PALETTE_MODE = "calibrated"  # 推荐：按 E6 实测色值校准
```

### 2. 照片分析与每日 E6 渲染
```bash
# 1) AI 分析相册（如已完成可跳过）
python3 analyze_photos.py -j 4

# 2) 手动生成当日 7.3" E6 六色双方向产物
python3 render_daily_photo_73e.py

# 3) 启动服务端（提供 /static/inktime/<key>/73e/... 与 6 色 /sim 模拟器）
python3 server.py
```

在浏览器访问 `http://<服务端IP>:8765/review`，点击任意照片进入 `/sim`，可在顶部下拉框实时切换预览 **7.3" E6 六色横屏 (800×480)** 与 **竖屏 (480×800)** 效果。

### 3. 配置服务端每日定时渲染（cron）
```bash
chmod +x scripts/daily_render_73e.sh
crontab -e
# 每天凌晨 05:00 自动生成当日 E6 照片
0 5 * * * /path/to/InkTime/scripts/daily_render_73e.sh
```

---

## 二、树莓派端准备（RPi Zero PhotoPainter）

### 1. 开启 SPI 与 I2C 接口，并配置时区
```bash
sudo raspi-config
# 1) Interface Options -> SPI -> Yes
# 2) Interface Options -> I2C -> Yes
# 3) Localisation Options -> Timezone -> Asia -> Shanghai / Taipei
```

### 2. 配置板载 DS3231 RTC（推荐）
编辑 `/boot/firmware/config.txt`（老系统为 `/boot/config.txt`），在末尾追加：
```ini
dtoverlay=i2c-rtc,ds3231
```
保存后重启：`sudo reboot`。

重启后验证硬件接口：
```bash
ls /dev/spidev0.0          # 应存在 SPI0 CE0
i2cdetect -y 1             # 应看到 0x43 (INA219 UPS) 与 0x68 或 UU (DS3231 RTC)
sudo hwclock -w            # 联网后首次将准确系统时间写入 DS3231
sudo hwclock -r            # 读取硬件时钟确认
```

> **引脚说明**：PhotoPainter PCB 的墨水屏电源控制脚为 **BCM GPIO 27（物理引脚 13）**，`rpi_photopainter/driver/epdconfig.py` 已内置锁定，无需手动改引脚。

---

## 三、树莓派端一键安装

在树莓派拉取本仓库并执行一键安装脚本：

```bash
cd /home/pi/InkTime
chmod +x rpi_photopainter/deploy/install_rpi.sh
./rpi_photopainter/deploy/install_rpi.sh
```

安装完成后编辑客户端配置：
```bash
nano rpi_photopainter/client_config.json
```
将 `server_url`（如 `http://192.168.1.100:8765`）与 `download_key` 修改为与服务端一致即可。

---

## 四、日常使用与一键切换横/竖屏

### 方式 A：手机/电脑浏览器控制面板（推荐）
打开浏览器访问：`http://<树莓派IP>:8088/`
- **全库随机换一张**：请求服务端从全部已分析相册里随机抽取一张近期未重复的照片实时渲染并上屏（横/竖屏双版本同步生成）
- **一键切换横/竖屏**：自动持久化配置并立即用同一张照片（含当前随机照片）按新方向刷新墨水屏
- **换下一张今日精选** / **强制刷新今日精选** / **翻转 180°** / **清屏保养**
- **实时查看**当前上屏预览图、INA219 电池电量/充放电功率、DS3231 RTC 状态

### 方式 B：命令行快捷操作
```bash
PY=/home/pi/InkTime/venv-rpi/bin/python

# 立即刷新（默认横屏 800x480）
$PY -m rpi_photopainter.inktime_client refresh --force

# 从服务端全库随机抽一张近期未看过的照片并立即刷屏
$PY -m rpi_photopainter.inktime_client random

# 一键切换横屏 <-> 竖屏并立即刷屏
$PY -m rpi_photopainter.inktime_client toggle-orientation

# 明确指定方向
$PY -m rpi_photopainter.inktime_client set-orientation landscape
$PY -m rpi_photopainter.inktime_client set-orientation portrait

# 一键翻转 180°（相框倒放/改电源线出线方向时使用）
$PY -m rpi_photopainter.inktime_client toggle-rotate180

# 换下一张今日精选照片
$PY -m rpi_photopainter.inktime_client next

# 查看综合状态（配置 + 电池 + RTC + 最近刷新）
$PY -m rpi_photopainter.inktime_client status
```

---

## 五、后台服务管理与排查

安装脚本已自动启用三个 `systemd` 单元：
- `inktime-refresh.timer`：每天 08:00 及开机 45 秒后自动刷新
- `inktime-ups.service`：每 60 秒读取 INA219，未充电且连续 3 次电量 `≤10%` 或电压 `≤3.30V` 时自动执行安全关机
- `inktime-panel.service`：局域网 Web 控制面板（端口 `8088`）

常用排查命令：
```bash
systemctl status inktime-refresh.timer inktime-ups.service inktime-panel.service
journalctl -u inktime-refresh.service -n 50 --no-pager
journalctl -u inktime-ups.service -n 30 --no-pager
```
