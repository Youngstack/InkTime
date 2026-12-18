# InkTime × Waveshare RPi Zero PhotoPainter (7.3" E6)

![Platform](https://img.shields.io/badge/Hardware-Waveshare%20RPi%20Zero%20PhotoPainter-2b6cb0)
![Display](https://img.shields.io/badge/Display-7.3%22%20E%20Ink%20Spectra%206%20(6--Color)-2f855a)
![Server](https://img.shields.io/badge/Server-Unraid%20NAS%20Docker-c05621)
![AI](https://img.shields.io/badge/VLM-Gemini%203.5%20Flash%20Lite-6b46c1)
![Tests](https://img.shields.io/badge/Tests-61%2F61%20Passing-38a169)

本项目基于开源项目 [dai-hongtao/InkTime](https://github.com/dai-hongtao/InkTime) 深度重构与全栈移植，将其从原版 **ESP32-S3 + 4 色墨水屏** 全面升级为 **Waveshare RPi Zero PhotoPainter（Raspberry Pi Zero 2 W + 7.3 寸 E Ink Spectra 6 六色墨水屏 + 板载 INA219 UPS + 板载 DS3231 RTC）**，并搭配 **Unraid NAS Docker 服务端 + Gemini 视觉大模型** 实现全自动每日 AI 选片、写诗、6 色渲染、**世界油画展（自动拉取馆藏名画 + 美术馆智能装裱防硬切 + 底部中文导览）**、**中文字体渲染优化 V2**、**Spectra 6 艺术风格重绘 & 懂天气选片**、**现代化 4 分区 Web 控制台**、手机一键切横竖屏、全库随机抽片、Web 端实时分析入库与远程运行日志诊断中心。

> 快速导航：[Unraid Docker 服务端部署手册](./docker/README.unraid.md) ｜ [树莓派端部署与控制手册](./rpi_photopainter/README.md) ｜ [原上游 ESP32 文档归档](./legacy/README.upstream.md)

---

## 一、视觉预览与核心卡片

| 桌面效果封面 | 系统架构全景 | 核心体验升级 |
| :---: | :---: | :---: |
| ![桌面效果封面](./docs/images/cover_photopainter.jpg) | ![系统架构全景](./docs/images/architecture_card.png) | ![核心体验升级](./docs/images/highlights_card.png) |

| 6 阶段移植与 5 大踩坑实录 | 横/竖屏一键切换与手机控制 |
| :---: | :---: |
| ![避坑实录](./docs/images/pitfalls_card.png) | ![双形态展示](./docs/images/dual_orientation.jpg) |

---

## 二、相对上游 InkTime 的核心改动与仓库结构

为突出 **RPi Zero PhotoPainter + Unraid NAS + Gemini AI** 主线，本仓库已将原上游 ESP32 固件、PCB 及旧屏脚本归档至 [`legacy/`](./legacy/)，顶层目录全面聚焦新架构：

```text
InkTime/
├── README.md                      # 🌟 项目架构、功能与 PR 迭代记录首页（本文档）
├── config-example.py              # [增强] 服务端配置模板（7.3" E6、字体 V2、油画展/智能装裱、艺术风格与懂天气）
├── analyze_photos.py              # [增强] 相册并发 AI 视觉分析（兼容 Gemini Markdown 代码块 JSON）
├── analyze_task_manager.py        # [新增] 服务端后台照片分析任务管理（单实例锁、实时进度解析与取消）
├── device_telemetry_store.py      # [新增] 树莓派远程运行日志/遥测存储与 Unraid /device 诊断中心
├── text_renderer.py               # [新增] Spectra 6 E6 中文字体渲染 V2（5 种渲染引擎 + Typography System + Web 产品化预设）
├── oil_painting_gallery.py        # [新增] 世界油画展（AIC/Met 21 幅精选 CC0 馆藏 + 动态发现 + E6 油画显色 + 美术馆智能装裱）
├── art_stylizer.py                # [新增] Spectra 6 艺术风格重绘引擎（孔版印刷/浮世绘/波普漫画本地引擎 + Gemini AI 图生图缓存）
├── weather_curator.py             # [新增] 懂天气选片引擎（Open-Meteo 免 Key 实时天气 + 语义氛围打分 + Gemini 免费策展）
├── render_daily_photo_73e.py      # [新增] 7.3" E6 6 色双方向渲染器（图/文分离 + 智能装裱 + 油画展/相册混播 + 按需随机）
├── server.py                      # [增强] Waitress/Flask 服务（/73e 下载、油画展 API、实时预览、分析进度、/device 日志中心）
├── rpi_photopainter/              # [新增] Waveshare RPi Zero PhotoPainter 完整客户端套件
│   ├── driver/                    #   7.3" Spectra 6 SPI 驱动（BCM 27 供电脚，彻底释放 lgpio 句柄）+ Mock 仿真
│   ├── hardware/                  #   INA219 UPS 守护、DS3231 RTC、系统诊断与自动日志上报
│   ├── deploy/                    #   一键安装脚本 install_rpi.sh + systemd 服务/定时器单元
│   ├── inktime_client.py          #   C/S 拉图客户端、世界油画一键换画、低电保护、全库随机去重、横/竖屏与 180° 切换
│   ├── web_panel.py               #   现代化 4 分区 Web 控制台 (:8088：画面与遥控 / 画廊与视觉 / 相册与同步 / 设备与系统)
│   └── README.md                  #   树莓派端详细部署手册
├── docker/                        # [新增] Unraid NAS Docker 服务端套件（Dockerfile / entrypoint / 手册）
├── scripts/                       # [新增] 每日渲染脚本 daily_render_73e.sh 与字体评测脚本 font_benchmark.py
├── tests/                         # [新增] 全链路单元与集成测试套件（56/56 全通过）
├── docs/images/                   # [新增] 项目架构与宣传配图素材
├── data/                          # 离线中文城市坐标库
└── legacy/                        # [归档] 原上游 ESP32 固件、PCB、4色/13.3"旧脚本与原版 README
```

### 核心新增与改造亮点
- **世界油画展 & 美术馆智能装裱（告别生硬裁切）**：内置 21 幅经核验的 **芝加哥艺术博物馆 (AIC) / 纽约大都会博物馆 (Met)** CC0 公有领域油画真迹（支持永久本地缓存与动态发现更多馆藏），配备 E6 专属暗部提亮与笔触增强，并在底部展示「《画名》· 画家 ｜ 年代 · 博物馆 + 简短中文导览」。独创 **智能装裱引擎（`smart_mat / museum_mat / smart_cover`）**：比例接近时用显著性焦点自动找主体裁切；比例悬殊时自动切换温润纯白美术馆卡纸 + 双层细框完整呈现 100% 画作，油画与个人照片（含浮世绘/漫画）均可受益。
- **现代化 4 分区 Web App 控制台**：将原有冗长的单页堆叠卡片全面重构为顶部常驻导航 + **「画面与遥控 / 画廊与视觉（4 子标签）/ 相册与同步 / 设备与系统」** 4 大功能分区，桌面双栏工作室布局 + 手机自适应，视觉清爽一目了然。
- **ESP32 4 色 → 树莓派 6 色 Spectra 6**：专研 `800×480` 6 色硬件调色盘抖动 + 独立 1-bit 多色文字图层合成，4bpp **高半字节在前** 直出 `192,000 B` 显存流，零二次抖动；`< 1ms` 字节级 180° 翻转。
- **中文字体渲染优化 V2 + Web 实时调参**：引入 `legacy / pillow_mono / freetype_mono / supersample (2×/4×/8×) / bitmap` 5 种文字引擎，并在 Web 控制台提供「经典默认 / 锐利清晰 / 高精均衡 / 极简纤细 / 复古像素点阵」等浅显预设、1×/2× 像素预览与一键保存刷屏。
- **Spectra 6 艺术风格重绘 & 懂天气选片**：支持零费用纯本地 **孔版印刷（Risograph）/ 浮世绘版画（Ukiyo-e + 朱红落款小印）/ 复古波普漫画** 以及可选 **Gemini 图生图永久缓存重绘**；同时结合 Open-Meteo 实时天气与照片画面描述自动挑选最应景的回忆。
- **Unraid NAS Docker + 远程诊断中心**：开箱即用镜像（内置 `exiftool`、`libfreetype6`、中文字体、Waitress 生产 WSGI），配合树莓派定时日志脱敏上报与 Unraid `/device` 远程诊断中心，离线也能回溯电量、WiFi、欠压与刷屏故障。

---

## 三、系统整体架构（C/S 分离模式）

重计算（相册扫描、EXIF 解析、Gemini 视觉评分与配文、世界油画拉取缓存与智能装裱、懂天气选片、艺术风格重绘、6 色抖动与高清中文字体渲染）全部交给 **Unraid NAS**，**RPi Zero 2 W** 只负责轻量拉图、SPI 直驱上屏、Web 遥控、UPS/RTC 硬件守护与运行日志上报：

```mermaid
flowchart TB
  subgraph NAS["Unraid NAS · Docker 服务端 (:8765)"]
    A["本地相册只读挂载 (/photos)"] --> B["analyze_photos.py<br/>EXIF/中文城市库 + Gemini 3.5 Flash Lite"]
    B --> C["SQLite 数据库 (/data/photos.db)<br/>回忆分 · 美观分 · 画面描述 · 文艺短文案"]
    OIL["oil_painting_gallery.py<br/>AIC/Met CC0 油画拉取缓存 + 美术馆智能装裱"] --> D
    W["weather_curator.py<br/>Open-Meteo 实时天气 + 语义/AI 选片"] --> D
    ART["art_stylizer.py + text_renderer.py<br/>孔版画/浮世绘/AI 重绘 + 1-bit 超清中文字体"] --> D
    C --> D["render_daily_photo_73e.py<br/>今日双方向批量渲染 + 油画/全库按需随机渲染"]
    D --> E["Waitress / Flask 服务 (server.py)<br/>/73e 下载 · 油画展 API · 实时预览 · /device 日志中心"]
    CRON["Unraid 原生定时任务<br/>05:00 离线渲染 · 22:00 错峰分析"] -.-> B
    CRON -.-> D
  end

  E -- "LAN HTTP · DOWNLOAD_KEY 鉴权<br/>192,000 B 4bpp 显存直传 + 心跳/日志上报" --> F

  subgraph RPI["Waveshare RPi Zero PhotoPainter · 客户端"]
    F["inktime_client.py<br/>flock 锁 · 离线缓存 · 油画/照片去重 · 180° &lt;1ms翻转"] --> G["driver/epd7in3e.py<br/>SPI 直驱 · BCM 27 供电 · 退出即释放 lgpio"]
    H["web_panel.py (:8088)<br/>4 分区 Web App（遥控 / 画廊与视觉 / 相册同步 / 设备系统）"] --> F
    I["hardware/ups_ina219.py<br/>I2C 0x43 三态监测 · 低电安全关机 · 定时上报"] --> H
    J["hardware/rtc_ds3231.py<br/>I2C 0x68 内核 sysfs 免 root 精准读时"] --> H
  end
```

---

## 四、关键技术规格

| 维度 | 规格 / 实现细节 |
| :--- | :--- |
| **显示屏幕** | 7.3 寸 E Ink Spectra 6（`800×480`），6 色硬件索引 `{0:黑, 1:白, 2:黄, 3:红, 5:蓝, 6:绿}` |
| **世界油画与装裱** | 内置 21 幅 AIC/Met CC0 精选世界油画（永久缓存至 `/data/paintings_cache/`，支持动态发现更多馆藏），E6 暗部提亮与笔触增强 + 底部中文展签导览；智能装裱（`smart_mat / museum_mat / smart_cover`）彻底告别生硬裁切 |
| **图/文分离管线** | 照片/油画层执行校准六色 Floyd-Steinberg 抖动；文字层在原生分辨率上渲染 1-bit 掩码后直接合成 E6 原生色索引，合成后绝不再缩放或抖动；4bpp 高半字节在前 `(hw0 << 4) \| hw1`，单帧 `192,000 B` |
| **字体渲染 V2** | 支持 `legacy / pillow_mono / freetype_mono / supersample (2×/4×/8×) / bitmap` 五引擎与多角色 Typography System；Web 端提供 1×/2× 像素预览，配置持久化在 `/data/typography_settings.json` |
| **艺术重绘 & 懂天气** | 本地纯 Pillow 极速引擎（孔版印刷 Risograph / 浮世绘版画 / 波普漫画）+ 可选 Gemini 图生图永久缓存与限额兜底；Open-Meteo 免 Key 天气 + 本地语义/Gemini 免费策展，配置持久化在 `/data/creative_settings.json` |
| **方向与旋转** | 默认横屏 `800×480`，服务端同步输出横/竖两版；手机 Web 面板一键切换；180° 翻转采用字节逆序 + 半字节交换，耗时 `< 1ms` |
| **硬件守护与诊断** | 板载 INA219 (`0x43`) 电量计（`charging / external_full / discharging` 三态 + 低电保护关机）；DS3231 (`0x68`) 内核 sysfs 免 root 读时；每 15 分钟脱敏上报日志至 Unraid `/device` 诊断中心 |
| **质量保障** | 覆盖渲染、驱动、客户端、服务端、遥测、字体 V2、艺术风格、懂天气、世界油画展与 4 分区 Web 控制台的全链路自动化测试，**56/56 全部通过**（`python3 -m unittest discover -s tests -v`） |

---

## 五、快速部署

### 1. 服务端（Unraid NAS Docker）
详见完整实测指南：[**`docker/README.unraid.md`**](./docker/README.unraid.md)

```bash
git clone https://github.com/Youngstack/InkTime.git /mnt/user/appdata/inktime/repo
cd /mnt/user/appdata/inktime/repo
docker build -t inktime:latest -f docker/Dockerfile .
docker run -d --name inktime --restart unless-stopped -p 8765:8765 \
  -e TZ=Asia/Shanghai \
  -v /mnt/user/appdata/inktime:/data \
  -v /mnt/user/Unraid/Pics:/photos:ro \
  inktime:latest
```

### 2. 客户端（Waveshare RPi Zero PhotoPainter）
详见完整硬件与一键安装手册：[**`rpi_photopainter/README.md`**](./rpi_photopainter/README.md)

```bash
git clone https://github.com/Youngstack/InkTime.git ~/InkTime
cd ~/InkTime
chmod +x rpi_photopainter/deploy/install_rpi.sh
./rpi_photopainter/deploy/install_rpi.sh
```
部署完成后在手机或电脑浏览器打开 `http://<树莓派IP>:8088/` 即可在 4 分区 Web 控制台完成**世界油画展一键换画与装裱预览、照片风格与防硬切调节、懂天气选片、字体清晰度调节、全库随机换图、一键切横/竖屏、相册 AI 分析与硬件健康监测**。

---

## 六、开发里程碑与 PR 变更记录（#1 ~ #17）

> 下表完整记录本仓库自 Fork 移植以来的每一个 PR，重点标明 **新增了什么功能** 以及 **解决了什么实际问题**。

| PR | 标题 | 新增功能 / 解决的问题 | 状态 |
| :---: | :--- | :--- | :---: |
| **[#1](https://github.com/Youngstack/InkTime/pull/1)** | 移植 InkTime 至 Waveshare RPi Zero PhotoPainter (7.3" E6) | **新增**：完成 6 阶段全栈移植——7.3" E6 六色双方向渲染器（`800×480` 横屏 / `480×800` 竖屏、4bpp 高半字节在前、`<1ms` 180° 翻转）、Flask `/73e` 分发与 6 色仿真器、PhotoPainter 专用 SPI 驱动（`BCM 27` 供电）、C/S 客户端、INA219 UPS & DS3231 RTC 接入、手机 Web 控制台、一键安装脚本与 6 套自动化测试。<br/>**解决**：原版仅支持 ESP32-S3 + 4 色竖屏且官方驱动存在 `BCM 18/27` 供电脚差异与 `digital_read` Bug 的问题。 | 已合入 |
| **[#2](https://github.com/Youngstack/InkTime/pull/2)** | 免 root 读取 DS3231 sysfs 并优化 INA219 外接供电状态 | **新增**：优先通过 `/sys/class/rtc/rtc0/since_epoch` 免 root 读取 DS3231 时间；UPS 状态细分为 `charging / external_full / discharging` 三态；Debian 13 安装脚本补齐 `util-linux-extra`。<br/>**解决**：开启内核 `i2c-rtc` 后非 root 直读 I2C 报 `Device or resource busy`、Debian 13 缺少 `hwclock`，以及外接满电微电流误判为“电池放电”的问题。 | 已合入 |
| **[#3](https://github.com/Youngstack/InkTime/pull/3)** | Unraid Docker 部署套件与 Gemini JSON 兼容 | **新增**：`docker/` 完整 Unraid Docker 部署套件（内置 `exiftool`、中文字体、`inktime-analyze` / `inktime-render` 快捷命令与首次启动自动生成 `config.py`）。<br/>**解决**：Unraid 宿主机部署繁琐，以及新版 Gemini 模型返回 Markdown 代码块包裹 JSON 导致 `analyze_photos.py` 解析失败的问题。 | 已合入 |
| **[#4](https://github.com/Youngstack/InkTime/pull/4)** | 实测验证后的 Unraid 部署、自定义字体与原生 Cron 指南 | **新增**：沉淀完整的 Unraid 原生 `docker build/run` + 局域网代理、自定义中文字体挂载（霞鹜文楷）与 `/boot/config/plugins/dynamix/inktime.cron` 持久化定时任务手册。<br/>**解决**：精简版 Unraid 无 `docker compose` 以及普通目录 `.cron` 重启后丢失的问题。 | 已合入 |
| **[#5](https://github.com/Youngstack/InkTime/pull/5)** | RPi Zero PhotoPainter 移植项目总结文档与配图 | **新增**：整理完整架构文档、5 张 3:4 视觉卡片与小红书发布素材包。 | 已合入 |
| **[#6](https://github.com/Youngstack/InkTime/pull/6)** | 全库随机抽片实时渲染与 Web 面板一键随机按钮 | **新增**：服务端线程安全按需随机接口 `POST /static/inktime/<key>/73e/random`、客户端最近 50 张去重队列、Web 面板「全库随机换一张」主按钮。<br/>**解决**：连续点击换图只在当天 5 张候选里循环重复、无法随机浏览整个相册库，以及切横竖屏/180° 翻转丢失当前随机图的问题。 | 已合入 |
| **[#7](https://github.com/Youngstack/InkTime/pull/7)** | 仓库目录结构重构与根目录首页 README 升级 | **新增**：将原上游 ESP32 固件、PCB 与旧屏脚本归档至 `legacy/`，将 PhotoPainter 架构总结升级为仓库首页 README。<br/>**解决**：仓库根目录新旧文件混杂、核心改造点不够直观的问题。 | 已合入 |
| **[#8](https://github.com/Youngstack/InkTime/pull/8)** | Web 端手动触发照片分析、实时进度展示与 Cron 解耦 | **新增**：`analyze_task_manager.py` 后台分析任务管理器（单实例锁、进度条、ETA、最新文案实时回显与取消）；Web 端「上传新照片后一键分析入库」卡片；Unraid Cron 拆分为凌晨 5 点纯离线渲染 + 晚间 22 点错峰分析。<br/>**解决**：夜间代理电脑关机时 `&&` 串联分析失败连带导致凌晨 5 点停更，以及新增照片必须 SSH 手动敲命令分析的问题。 | 已合入 |
| **[#9](https://github.com/Youngstack/InkTime/pull/9)** | 服务端、树莓派客户端与 Web 管理页面全栈深度优化 | **新增**：跨拍摄日期/相册高分混选策略（`diverse`）、Waitress 多线程生产 WSGI + Docker `HEALTHCHECK`、定时刷屏低电保护（≤20% 跳过）与联网等待、UPS 免密关机 sudoers 配置、WiFi 禁用省电模式、Web 硬件/网络/欠压诊断与口令遮罩。<br/>**解决**：相册日期稀疏时连续多天停在同一组老照片、Flask 开发服务器并发薄弱、树莓派 WiFi 省电假死失联、低电刷屏触发欠压重启以及配置页明文暴露口令等问题。 | 已合入 |
| **[#10](https://github.com/Youngstack/InkTime/pull/10)** | 树莓派运行日志自动上报与 Unraid `/device` 远程诊断中心 | **新增**：`device_telemetry_store.py` 遥测日志存储、Unraid `/device` 可视化诊断中心、树莓派每 15 分钟心跳 + 定时刷屏后 + 低电关机前最后一次脱敏日志上报，以及 Web 端「立即上报日志」按钮。<br/>**解决**：树莓派一旦掉线或关机就无法 SSH 排查死因的排障黑盒问题。 | 已合入 |
| **[#11](https://github.com/Youngstack/InkTime/pull/11)** | 释放 `gpiozero/lgpio` 句柄修复定时刷屏 `GPIO busy` + 优化日志保留 | **新增**：按次创建独立 `LGPIOFactory` 并在刷屏结束时显式 `factory.close()`；`scheduled_refresh()` 增加 `finally` 异常自动上报；UPS 稳态日志降频至 10 分钟并专门保留 20 行 `inktime-refresh.service` 日志。<br/>**解决**：Debian 13 下 `inktime-panel.service` 长期持有 `/dev/gpiochip0` 句柄导致凌晨定时刷屏 `inktime-refresh.service` 报 `'GPIO busy'` 失败，以及频繁 UPS 日志把刷屏报错刷出窗口的问题（实机验证次日凌晨已自动正常刷新）。 | 已合入 |
| **[#12](https://github.com/Youngstack/InkTime/pull/12)** | Spectra 6 E6 中文字体渲染优化 V2（5 渲染引擎 / Typography System / Benchmark） | **新增**：`text_renderer.py` 独立 1-bit 文字图层合成管线（`legacy / pillow_mono / freetype_mono / supersample / bitmap` 5 种模式，支持 `FT_LOAD_TARGET_MONO` Hinting、逐字回退与点阵整数倍约束）、可配置 Typography System 及 `scripts/font_benchmark.py` 自动化评测工具。<br/>**解决**：128 PPI 无原生灰阶 E6 墨水屏下中文笔画锯齿明显、笔画粗细不均与断笔发虚的问题，同时完整保留 `legacy` 基线支持回退。 | 已合入 |
| **[#13](https://github.com/Youngstack/InkTime/pull/13)** | 产品化字体与文字样式配置页面（实时 E6 像素预览 + 一键保存刷屏） | **新增**：将字体引擎参数产品化为「经典默认 / 锐利清晰 / 高精均衡 / 极简纤细 / 复古像素点阵」等浅显中文选项，支持 1×/2× 实时 E6 像素预览、笔画深浅/字号/日期颜色/字体自由组合与「保存并刷上相框」，配置持久化至 `/data/typography_settings.json` 免重启生效。<br/>**解决**：手动改 `config.py` 参数过于工程化、调一次字体效果要反复改配置重启容器的门槛问题。 | 已合入 |
| **[#14](https://github.com/Youngstack/InkTime/pull/14)** | Spectra 6 艺术风格重绘（孔版画 / 浮世绘 / AI）与懂天气选片 | **新增**：`art_stylizer.py`（纯 Pillow 零依赖免费本地 **孔版印刷 Risograph / 浮世绘版画 + 朱红方印 / 复古波普漫画** + 可选 Gemini 图生图永久缓存与限额降级）、`weather_curator.py`（Open-Meteo 免 Key 实时天气 + 画面语义打分 + 可选 Gemini 免费 AI 策展 + 可选底部天气标签），并在 Web 控制台新增所见即所得实时预览与「测天气」卡片。<br/>**解决**：传统照片在 6 色屏上易显抖动颗粒、未充分利用 `photos.db` 中已存的详细画面描述与季节语义，以及缺乏与当日窗外天气呼应感的问题。 | 已合入 |
| **[#15](https://github.com/Youngstack/InkTime/pull/15)** | 世界油画展、智能柔和构图装裱与 4 分区 Web 控制台全面重构 | **新增**：`oil_painting_gallery.py`（内置 21 幅芝加哥艺术博物馆 AIC + 大都会博物馆 Met CC0 精选世界油画、永久本地缓存与动态馆藏发现、E6 油画暗部提亮与笔触显色优化、底部中文展签导览）；独创 **智能柔和构图装裱引擎**（`smart_mat` 智能切换焦点铺满/美术馆双线卡纸画框、`museum_mat`、`smart_cover`）；新增 `photos / paintings / mixed` 内容源切换与 `/paintings/*` 全套 API；全面重构 `web_panel.py` 为 **4 分区现代化 Web App**（画面与遥控 / 画廊与视觉 4 子标签 / 相册与同步 / 设备与系统）。<br/>**解决**：竖图或异比例画面在横屏直接 `cover` 居中裁切生硬（尤其在浮世绘/波普/油画上易切掉主体），以及 Web 控制台 7 张卡片纵向堆叠过于杂乱的问题。 | 已合入 |
| **[#16](https://github.com/Youngstack/InkTime/pull/16)** | 世界油画 NAS 每日自动淘新画、按画名搜索拉取与 Web 喜欢/删除策展 | **新增**：容器快捷命令 `inktime-paintings-sync`（适配 Unraid Cron 每日自动从 AIC/Met 10 大主题淘新油画）；支持中英文输入油画名/画家名（如 `星月夜` / `莫奈 睡莲` / `向日葵`）经内置名画词典 + 免费 Gemini 自动翻译并双博物馆检索拉取；Web 端新增 **「我的油画策展画廊」** 缩略图网格与首页快捷反馈栏，支持 **❤️ 喜欢（轮播加权优先展示）**、**🖼️ 单幅直接上屏** 与 **👎 不喜欢即物理删除并永久屏蔽**。<br/>**解决**：仅靠内置 21 幅看久易腻、缺乏按个人喜好主动搜画与淘汰不合口味画作的策展闭环问题。 | 已合入 |
| **[#17](https://github.com/Youngstack/InkTime/pull/17)** | 竖版图片 100% 原比例完整显示（纯白留空零裁切）与 `contain` 构图模式 | **新增**：新增并默认启用 `portrait_contain`（「竖图原比例留空 / 横图智能铺满」）与 `contain`（「全部原比例完整显示·零裁切纯白留空」）两档构图模式并开放至 Web 控制台实时预览；重构 `render_e6_indexed` 使浮世绘/孔版画/波普漫画在留白模式下仅作用于原画区域，两侧纯白留空零噪点污染，测试增至 **59/59 全通过**。<br/>**解决**：竖版照片或竖构图油画被裁切掉头脚或画框占空间导致观感不佳的问题。 | 已合入 |
| **[#18](https://github.com/Youngstack/InkTime/pull/18)** | 修复世界油画拉取失败（接入克利夫兰艺术博物馆 + Met v1.1 + 维基共享自动兜底） | **新增**：接入 **克利夫兰艺术博物馆 (CMA) CC0 开放 API**（单次请求直出高清 CDN 图、无盾极速）与 **Wikimedia Commons API**（覆盖卢浮宫/奥赛/MoMA/芝加哥等全球名作）；将 Met 检索迁移至新版 `/public/collection/v1.1/search` 并加入温和节流与退避重试；为全部 21 幅内置精选名画配置 `fallback_query`，当 AIC IIIF 图床触发 Cloudflare 403 时自动熔断并无缝切换维基共享下载；Web 控制台与 CLI 透出具体失败原因，测试增至 **60/60 全通过**。<br/>**解决**：芝加哥博物馆 `www.artic.edu/iiif/` Cloudflare 403 拦截、大都会博物馆 `/v1/search` 于 2026-10 下线返回 410、`sync_paintings_cache` 仅遍历前 `budget` 条遇失败即卡死以及多词 AND 检索无结果，导致本地油画反复拉取仍只停留在 2 幅的问题。 | 已合入 |
| **[#19](https://github.com/Youngstack/InkTime/pull/19)** | 优化按油画名搜索精准度（维基百科权威名画主图直出 + 博物馆标题相关性过滤） | **新增**：按画名检索优先调用 **Wikipedia PageImages API（`pilicense=free` 仅限公有领域/开放许可）**，支持中英文维基 1 秒精准直出《戴珍珠耳环的少女》《星月夜》《蒙娜丽莎》《维纳斯的诞生》《清明上河图》等跨馆世界名画真迹（自动过滤电影/小说条目）；新增 `_is_title_or_artist_relevant` 校验 CMA 与 Met 标题/画家相关性；扩展中英文名画词典并优化 Wikimedia Commons 过滤词与 960px 标准缩略图，测试增至 **61/61 全通过**。<br/>**解决**：搜索《戴珍珠耳环的少女》等跨馆名画时，因 Met 全文检索误命中无关肖像（如《益斋妻肖像》）、图片下载超时以及 Wikimedia 误过滤 `museum`/`gallery` 文件名导致搜不到真迹的问题。 | 待合入 |

---

## 七、真机实测踩坑复盘

1. **PhotoPainter 供电引脚与官方驱动隐藏 Bug**：PhotoPainter PCB 供电脚为 `BCM 27`（非普通微雪 HAT 的 `BCM 18`），且原厂参考驱动 `digital_read` 存在错误 → 重写干净驱动，使用上下文管理器确保刷屏后自动休眠断电。
2. **6 色显存字节序与原项目相反**：7.3" E6 要求 4bpp 高半字节在前 `(p0 << 4) | p1`，与原版 13.3" 相反 → 按字节级重构打包与 `< 1ms` 180° 翻转算法并通过单测锁定。
3. **Debian 13 (Trixie) 读取 DS3231 报 Busy**：开启内核 `dtoverlay=i2c-rtc,ds3231` 后非 root 直读 I2C 报 `[Errno 16] Device or resource busy`，且 Trixie 默认无 `hwclock` → 优先免 root 读取 `/sys/class/rtc/rtc0/since_epoch`，安装脚本补装 `util-linux-extra`。
4. **Debian 13 下 `gpiozero` 跨进程 `'GPIO busy'`**：长驻 Web 面板刷过一次屏后，默认全局 `LGPIOFactory` 仍持有 `/dev/gpiochip0`，导致次日凌晨定时任务 `inktime-refresh.service` 报 `'GPIO busy'` → 改为按次创建 `LGPIOFactory` 并在退出时 `factory.close()` 彻底释放内核句柄。
5. **128 PPI 1-bit 墨水屏中文锯齿**：普通抗锯齿渲染经高阈值（`165`）二值化后易产生锯齿与断笔 → 构建图/文独立合成管线 + FreeType 单色 Hinting / 超采样 / 点阵多引擎，并产品化到 Web 端支持 1×/2× 实时预览微调。
6. **Gemini 模型迭代与 JSON 代码围栏**：`gemini-2.5-flash` 返回 404，新模型偶发用 Markdown 代码块包裹 JSON → 切换 `gemini-3.5-flash-lite` 并剥离围栏，单张实测耗时约 8 秒。
7. **Unraid 无 Compose 且定时任务重启失效**：精简 Unraid 未带 `docker compose`，非官方目录 `.cron` 重启后不会加载 → 采用原生 `docker build`/`docker run` + 写入 `/boot/config/plugins/dynamix/inktime.cron` 并执行 `update_cron` 持久化，且 Docker 构建需同时传入大小写代理变量（`apt-get` 仅识别小写 `http_proxy`）。

---

## 八、致谢与上游说明

- 原版项目创意、相册打分 Prompt 及 ESP32 方案来自 [**dai-hongtao/InkTime**](https://github.com/dai-hongtao/InkTime)，原版中文/英文文档及 ESP32 固件与 PCB 文件完整保留在 [`legacy/`](./legacy/) 目录中（[原版中文 README](./legacy/README.upstream.md) ｜ [Original English README](./legacy/README.upstream.en.md)）。
- 硬件参考：Waveshare [RPi Zero PhotoPainter Wiki](https://www.waveshare.net/wiki/RPi_Zero_PhotoPainter)。

<details>
<summary><b>附：小红书分享版文案（点击展开直接复制）</b></summary>

### 标题备选
1. `把 NAS 里的老照片，交给 AI 每天挑一张写句诗，刷在 6 色墨水屏上🖼️`
2. `这才是理想中的桌搭相框！7.3寸彩色墨水屏+树莓派+Unraid全自动选片✨`
3. `手搓 AI 墨水屏相框全记录：Unraid Docker + 树莓派 6 色 E6 移植避坑指南🛠️`
4. `相册里躺着几千张照片从不翻？我用树莓派+Gemini做了一个会挑回忆的相框🌿`

### 正文
手机和 NAS 里存了成百上千张照片，拍完就再也没点开过？
最近把开源项目 **InkTime**（原版跑在 ESP32-S3 + 4 色屏上）完整移植到了 **微雪 Waveshare RPi Zero PhotoPainter（树莓派 Zero 2 W + 7.3 寸 Spectra 6 六色墨水屏）**，再配合家里的 **Unraid NAS + Gemini AI**，终于做出了我心目中「最省心、最有温度」的桌面相框！

🖼️ **每天早上会发生什么？**
每天凌晨 5 点，Unraid 里的 Docker 容器自动扫描本地相册里的新照片：
1️⃣ 调用 **Gemini 3.5 Flash Lite** 给每张照片打「回忆分 + 美观分」，自动过滤糊片和随手拍；
2️⃣ 替照片写一句不矫情的文艺短句（比如我拍的一组春天二月兰，AI 配的文案是 *“有些花开得漫不经心，却把整片林子都染紫了”* 🌿）；
3️⃣ 用 **霞鹜文楷** 字体 + 6 色专研抖动算法，同时渲染好横屏（800×480）和竖屏（480×800）两套显存图；
4️⃣ 桌上的树莓派相框按计划轻轻一刷，12 秒换上一幅像印刷画一样的新回忆，刷完彻底断电休眠，零反光、零蓝光、不费电！

✨ **这次移植我最满意的 4 个升级**
🔹 **C/S 极简架构**：AI 分析、挑图、6 色抖动全部丢给 Unraid NAS 干，树莓派 Zero 2 W 只负责拉取 192KB 原始显存流直驱上屏，流畅不卡顿，断网还能自动回退本地缓存。
🔹 **照片抖动 + 文字纯黑不糊边**：针对 7.3 寸 E6 六色屏（黑白黄红蓝绿）单独做了照片区 C 加速 Floyd-Steinberg 抖动、底栏文字纯黑白锐利渲染，彻底告别二次抖动发糊。
🔹 **手机一键切横/竖屏 + 全库随机抽片**：内置本地 Web 控制台，手机浏览器打开就能一键全库随机抽一张新回忆（自动避开最近 50 张）、一键切换横/竖屏、180° 倒置翻转、清屏保养，再也不用 SSH 敲命令。
🔹 **硬件能力全吃满**：接管了板载 **INA219 电量计**（低电三连自动安全关机防过放）和 **DS3231 高精度时钟**（断网重启走时依然精确到秒）。

🛠️ **顺便分享几个真机踩出来的硬核大坑（详见图 4）**
1. PhotoPainter 的屏幕供电脚是 **BCM 27**，不是普通微雪 HAT 的 BCM 18，而且原厂示例里 `digital_read` 藏着小 Bug；
2. 7.3" E6 是 4bpp **高半字节在前** 打包，和原项目 13.3 寸屏字节序刚好相反；
3. 树莓派 Debian 13 (Trixie) 默认没装 `hwclock`，而且开启 `i2c-rtc` 后非 root 读 I2C 会报 `Device or resource busy`，改读内核 `/sys/class/rtc/rtc0/since_epoch` 完美免 root 解决；
4. Unraid 没装 Compose 且普通目录的 `.cron` 重启不生效，改用原生 `docker run` + 写入 `/boot/config/plugins/dynamix/*.cron` 再 `update_cron` 彻底持久化。

前后分 6 个阶段推进，合入 6 个 PR、补齐了 18 项自动化测试，现在终于稳稳摆在书桌上跑起来了！

💬 你们家里的 NAS 照片平时都是怎么展示的？如果大家感兴趣，评论区扣「1」，后面我把部署教程和开源仓库整理发出来～

#墨水屏相框 #树莓派 #NAS折腾日记 #Unraid #桌面改造 #极简桌搭 #电子墨水屏 #AI生活 #DIY数码 #电子相框 #智能家居 #开源项目

</details>
