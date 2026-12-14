# InkTime × Waveshare RPi Zero PhotoPainter (7.3" E6)

![Platform](https://img.shields.io/badge/Hardware-Waveshare%20RPi%20Zero%20PhotoPainter-2b6cb0)
![Display](https://img.shields.io/badge/Display-7.3%22%20E%20Ink%20Spectra%206%20(6--Color)-2f855a)
![Server](https://img.shields.io/badge/Server-Unraid%20NAS%20Docker-c05621)
![AI](https://img.shields.io/badge/VLM-Gemini%203.5%20Flash%20Lite-6b46c1)
![Tests](https://img.shields.io/badge/Tests-29%2F29%20Passing-38a169)

本项目基于开源项目 [dai-hongtao/InkTime](https://github.com/dai-hongtao/InkTime) 深度重构与全栈移植，将其从原版 **ESP32-S3 + 4 色墨水屏** 全面升级为 **Waveshare RPi Zero PhotoPainter（Raspberry Pi Zero 2 W + 7.3 寸 E Ink Spectra 6 六色墨水屏 + 板载 INA219 UPS + 板载 DS3231 RTC）**，并搭配 **Unraid NAS Docker 服务端 + Gemini 视觉大模型** 实现全自动每日 AI 选片、写诗、6 色渲染、手机一键切横竖屏、全库随机抽片、Web 端实时分析入库与远程运行日志诊断中心。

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
├── README.md                      # 🌟 项目架构与移植总结首页（本文档）
├── config-example.py              # [增强] 服务端配置模板（内置 7.3" E6 参数与 Gemini 渠道示例）
├── analyze_photos.py              # [增强] 相册并发 AI 视觉分析（兼容 Gemini Markdown 代码块 JSON）
├── analyze_task_manager.py        # [新增] 服务端后台照片分析任务管理（单实例锁、实时进度解析与取消）
├── device_telemetry_store.py      # [新增] 树莓派远程运行日志/遥测存储与 Unraid /device 诊断中心
├── render_daily_photo_73e.py      # [新增] 7.3" E6 6 色双方向渲染器 + 全库按需随机渲染引擎
├── server.py                      # [增强] Waitress/Flask 服务（/73e 下载、全库随机、分析 API、/device 日志中心）
├── rpi_photopainter/              # [新增] Waveshare RPi Zero PhotoPainter 完整客户端套件
│   ├── driver/                    #   7.3" Spectra 6 SPI 驱动（BCM 27 供电脚）+ Mock 仿真
│   ├── hardware/                  #   INA219 UPS 守护、DS3231 RTC、系统诊断与自动日志上报
│   ├── deploy/                    #   一键安装脚本 install_rpi.sh + systemd 服务/定时器单元
│   ├── inktime_client.py          #   C/S 拉图客户端、低电保护、全库随机去重、横/竖屏与 180° 切换
│   ├── web_panel.py               #   手机/局域网轻量控制面板 (:8088，含实时分析进度与日志上报)
│   └── README.md                  #   树莓派端详细部署手册
├── docker/                        # [新增] Unraid NAS Docker 服务端套件（Dockerfile / entrypoint / 手册）
├── scripts/                       # [新增] 服务端每日 7.3" E6 渲染脚本 daily_render_73e.sh
├── tests/                         # [新增] 8 套单元与全链路集成测试（29/29 全通过）
├── docs/images/                   # [新增] 项目架构与宣传配图素材
├── data/                          # 离线中文城市坐标库
└── legacy/                        # [归档] 原上游 ESP32 固件、PCB、4色/13.3"旧脚本与原版 README
```

### 核心新增与改造亮点
- **ESP32 4 色 → 树莓派 6 色 Spectra 6**：专研 `800×480` 6 色硬件调色盘抖动 + 纯黑白锐利文字栏，4bpp **高半字节在前** 直出 `192,000 B` 显存流，零二次抖动；`< 1ms` 字节级 180° 翻转。
- **固定竖屏 → 默认横屏 + 手机一键无感切横/竖屏**：服务端同步生成 `landscape` / `portrait` 双版本，手机打开 `:8088` 控制台一键切换方向并实时刷屏。
- **仅限今日 5 张 → 新增「全库随机换一张」实时渲染**：服务端新增线程安全按需随机接口 `POST /static/inktime/<key>/73e/random`，客户端维护最近 50 张去重队列，切横竖屏或翻转 180° 时无缝保持当前随机照片。
- **裸机脚本 → Unraid NAS Docker + 原生持久 Cron**：开箱即用镜像（内置 `exiftool`、中文字体、`inktime-analyze` / `inktime-render`），支持自定义中文字体挂载（已实测霞鹜文楷）与 `/boot/config/plugins/dynamix/inktime.cron` 持久化定时调度。
- **全硬件护航**：完整接入板载 **INA219 UPS (`0x43`)**（充电/外接满电/放电三态监测 + 低电三连自动安全关机）与 **DS3231 RTC (`0x68`)**（`/sys/class/rtc/rtc0/since_epoch` 免 root 精准读时）。

---

## 三、系统整体架构（C/S 分离模式）

重计算（相册扫描、EXIF 解析、Gemini 视觉评分与配文、6 色抖动渲染）全部交给 **Unraid NAS**，**RPi Zero 2 W** 只负责轻量拉图、SPI 直驱上屏、Web 遥控与 UPS/RTC 硬件守护：

```mermaid
flowchart TB
  subgraph NAS["Unraid NAS · Docker 服务端 (:8765)"]
    A["本地相册只读挂载 (/photos)"] --> B["analyze_photos.py<br/>EXIF/中文城市库 + Gemini 3.5 Flash Lite"]
    B --> C["SQLite 数据库 (/data/photos.db)<br/>回忆分 · 美观分 · 文艺短文案"]
    C --> D["render_daily_photo_73e.py<br/>今日双方向批量渲染 + 全库按需随机渲染"]
    D --> E["Flask 分发服务 (server.py)<br/>/73e/meta.json · /73e/random · /sim 6色仿真"]
    CRON["Unraid 原生定时任务<br/>dynamix/inktime.cron · 每日 05:00"] -.-> B
    CRON -.-> D
  end

  E -- "LAN HTTP · DOWNLOAD_KEY 鉴权<br/>192,000 B 4bpp 显存直传 + SHA-256 去重" --> F

  subgraph RPI["Waveshare RPi Zero PhotoPainter · 客户端"]
    F["inktime_client.py<br/>flock 锁 · 离线缓存 · 随机50张去重 · 180° &lt;1ms翻转"] --> G["driver/epd7in3e.py<br/>SPI 直驱 · BCM 27 供电 · 自动休眠断电"]
    H["web_panel.py (:8088)<br/>全库随机 / 一键切横竖屏 / 换下一张 / 180° / 清屏"] --> F
    I["hardware/ups_ina219.py<br/>I2C 0x43 三态电源监测 · 低电三连安全关机"] --> H
    J["hardware/rtc_ds3231.py<br/>I2C 0x68 内核 sysfs 免 root 精准读时"] --> H
  end
```

---

## 四、关键技术规格

| 维度 | 规格 / 实现细节 |
| :--- | :--- |
| **显示屏幕** | 7.3 寸 E Ink Spectra 6（`800×480`），6 色硬件索引 `{0:黑, 1:白, 2:黄, 3:红, 5:蓝, 6:绿}` |
| **显存与抖动** | 照片区 Pillow C 加速 Floyd-Steinberg 6 色抖动 + 底栏纯黑白无噪点文字；4bpp 高半字节在前 `(hw0 << 4) \| hw1`，单帧 `192,000 B` |
| **方向与旋转** | 默认横屏 `800×480`，服务端同步输出横/竖两版；手机 Web 面板一键切换；180° 翻转采用字节逆序 + 半字节交换，耗时 `< 1ms` |
| **选片模式** | ① 每日定时「历史上的今天」高分精选；② 随时点击「全库随机换一张」按需实时渲染（自动避开最近 50 张） |
| **AI 视觉策展** | Google AI Studio OpenAI 兼容接口（`gemini-3.5-flash-lite`），输出回忆分、美观分与克制文艺短句；支持自定义字体（实测「霞鹜文楷」） |
| **硬件守护** | 板载 INA219 (`0x43`) 电量计（`charging / external_full / discharging` 三态 + 低电三连自动安全关机）；DS3231 (`0x68`) 内核 `dtoverlay` + sysfs 免 root 读时 |
| **质量保障** | 6 套自动化单元与全链路集成测试，**18/18 全部通过**（`python3 -m unittest discover -s tests -v`） |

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
部署完成后在手机或电脑浏览器打开 `http://<树莓派IP>:8088/` 即可进行**全库随机换图、一键切横/竖屏、180° 倒置翻转、查看电量与 RTC 时钟**。

---

## 六、开发里程碑（PR 迭代记录）

| PR | 核心交付内容 | 验证状态 |
| :---: | :--- | :---: |
| **PR #1** | 6 阶段完整移植：7.3" E6 渲染器、Flask `/73e` 路由与 6 色仿真器、PhotoPainter 专用 SPI 驱动、C/S 客户端、INA219 UPS & DS3231 RTC、手机 Web 控制台、一键部署脚本与 6 套自动化测试 | 已合入 & 真机验证 |
| **PR #2** | 树莓派真机联调修复：`/sys/class/rtc/rtc0/since_epoch` 免 root 读 RTC；补全 UPS `external_full` 三态；Debian 13 补齐 `util-linux-extra` | 已合入 & 真机验证 |
| **PR #3** | Unraid Docker 套件与 Gemini 兼容：新增 `docker/` 容器化方案，修复 `analyze_photos.py` 兼容 Gemini Markdown 代码块 JSON | 已合入 & 真机验证 |
| **PR #4** | Unraid 实测手册沉淀：补齐 `gemini-3.5-flash-lite`、原生 `docker run` + 代理、自定义字体与 `dynamix/*.cron` 持久化定时任务 | 已合入 |
| **PR #5** | 项目视觉与总结沉淀：补充 5 张 3:4 架构/亮点/避坑配图与小红书发布素材 | 已合入 |
| **PR #6** | 全库随机抽片升级：服务端新增按需全库随机 6 色渲染接口、客户端 50 张去重队列与横竖屏无缝保持、Web 面板「全库随机换一张」主按钮 | 已合入 & 真机验证 |
| **PR #7** | 仓库结构重构与新首页 README：原上游 ESP32/旧屏脚本归档至 `legacy/`，项目总结与 5 张配图升级为根目录首页 | 已合入 |
| **PR #8** | Web 端手动照片分析与实时进度：新增后台分析管理器、进度条/ETA/AI 文案实时展示，以及 Unraid 离线渲染解耦 Cron | 已合入 & 真机验证 |
| **PR #9** | 全栈稳定性深度优化：跨相册高分混选、Waitress 生产 WSGI + Docker HEALTHCHECK、UPS 低电免密关机与防欠压重启保护、WiFi 禁用省电、Web 硬件/网络/欠压诊断与口令遮罩 | 已合入 & 测试通过 |
| **PR #10** | 树莓派运行日志自动上报与 Unraid `/device` 诊断中心：每 15 分钟心跳 + 定时刷屏后 + 低电关机前最后一次日志脱敏上报，树莓派离线后也能在 Unraid 一眼回溯电量/WiFi 轨迹与服务日志（**29/29 测试通过**） | 已合入 & 测试通过 |

---

## 七、真机实测踩坑复盘

1. **PhotoPainter 供电引脚与官方驱动隐藏 Bug**：PhotoPainter PCB 供电脚为 `BCM 27`（非普通微雪 HAT 的 `BCM 18`），且原厂参考驱动 `digital_read` 存在错误 → 重写干净驱动，使用上下文管理器确保刷屏后自动休眠断电。
2. **6 色显存字节序与原项目相反**：7.3" E6 要求 4bpp 高半字节在前 `(p0 << 4) | p1`，与原版 13.3" 相反 → 按字节级重构打包与 `< 1ms` 180° 翻转算法并通过单测锁定。
3. **Debian 13 (Trixie) 读取 DS3231 报 Busy**：开启内核 `dtoverlay=i2c-rtc,ds3231` 后非 root 直读 I2C 报 `[Errno 16] Device or resource busy`，且 Trixie 默认无 `hwclock` → 优先免 root 读取 `/sys/class/rtc/rtc0/since_epoch`，安装脚本补装 `util-linux-extra`。
4. **Gemini 模型迭代与 JSON 代码围栏**：`gemini-2.5-flash` 返回 404，新模型偶发用 Markdown 代码块包裹 JSON → 切换 `gemini-3.5-flash-lite` 并剥离围栏，单张实测耗时约 8 秒。
5. **Unraid 无 Compose 且定时任务重启失效**：精简 Unraid 未带 `docker compose`，非官方目录 `.cron` 重启后不会加载 → 采用原生 `docker build`/`docker run` + 写入 `/boot/config/plugins/dynamix/inktime.cron` 并执行 `update_cron` 持久化。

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
