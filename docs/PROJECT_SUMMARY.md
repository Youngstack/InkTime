# InkTime × Waveshare RPi Zero PhotoPainter · 项目移植与架构总结

本项目将开源电子墨水屏相框 [InkTime](../README.md)（原版面向 ESP32-S3 + 7.3 寸 4 色屏）完整移植至 **Waveshare RPi Zero PhotoPainter**（Raspberry Pi Zero 2 W + 7.3 寸 E Ink Spectra 6 六色墨水屏 + 板载 INA219 UPS + 板载 DS3231 RTC），并搭配 **Unraid NAS Docker 服务端 + Gemini 视觉大模型** 实现全自动每日策展、写诗与刷屏。

> 相关部署文档：[树莓派端部署指南](../rpi_photopainter/README.md) ｜ [Unraid Docker 部署指南](../docker/README.unraid.md)

---

## 一、视觉预览与核心卡片

| 桌面效果封面 | 系统架构全景 | 核心体验升级 |
| :---: | :---: | :---: |
| ![桌面效果封面](./images/cover_photopainter.jpg) | ![系统架构全景](./images/architecture_card.png) | ![核心体验升级](./images/highlights_card.png) |

| 6 阶段移植与 5 大踩坑实录 | 横/竖屏一键切换与手机控制 |
| :---: | :---: |
| ![避坑实录](./images/pitfalls_card.png) | ![双形态展示](./images/dual_orientation.jpg) |

---

## 二、系统整体架构（C/S 分离模式）

为了兼顾 **Pi Zero 2 W 的轻量低功耗** 与 **NAS 的本地相册算力**，整体采用 **Client / Server 分离架构**：所有重任务（相册扫描、EXIF 解析、Gemini 视觉评分与配文、7.3" E6 6 色抖动渲染）全部在 Unraid NAS 容器中定时完成，树莓派仅拉取 `192,000 B` 的原始 4bpp 显存流直接驱动 SPI 上屏，零二次抖动。

```mermaid
flowchart TB
  subgraph NAS["Unraid NAS · Docker 服务端 (:8765)"]
    A["本地相册只读挂载 (/photos)"] --> B["analyze_photos.py<br/>EXIF/中文城市库 + Gemini 3.5 Flash Lite"]
    B --> C["SQLite 数据库 (/data/photos.db)<br/>回忆分 · 美观分 · 文艺短文案"]
    C --> D["render_daily_photo_73e.py<br/>E6 6色抖动 + 霞鹜文楷 + 横/竖屏双版本"]
    D --> E["Flask 分发服务 (server.py)<br/>/static/inktime/&lt;key&gt;/73e/* + /sim 6色仿真"]
    CRON["Unraid 原生定时任务<br/>dynamix/inktime.cron · 每日 05:00"] -.-> B
    CRON -.-> D
  end

  E -- "LAN HTTP · DOWNLOAD_KEY 鉴权<br/>192,000 B 4bpp 显存直传 + SHA-256 去重" --> F

  subgraph RPI["Waveshare RPi Zero PhotoPainter · 客户端"]
    F["inktime_client.py<br/>flock 互斥锁 · 离线缓存 · 180° &lt;1ms 翻转"] --> G["driver/epd7in3e.py<br/>SPI 直驱 · BCM 27 供电 · 自动休眠断电"]
    H["web_panel.py (:8088)<br/>手机一键切横竖屏 / 换图 / 180° / 清屏"] --> F
    I["hardware/ups_ina219.py<br/>I2C 0x43 电量/充放电 · 低电三连安全关机"] --> H
    J["hardware/rtc_ds3231.py<br/>I2C 0x68 内核 sysfs 免 root 精准读时"] --> H
  end
```

---

## 三、关键技术规格与特性

| 维度 | 规格 / 实现细节 |
| :--- | :--- |
| **显示屏幕** | 7.3 寸 E Ink Spectra 6（`800×480`），6 色硬件调色盘 `{0:黑, 1:白, 2:黄, 3:红, 5:蓝, 6:绿}` |
| **显存与抖动** | 照片区 Pillow C 加速 Floyd-Steinberg 6 色抖动 + 底部信息栏纯黑白无噪点渲染；4bpp **高半字节在前** `(hw0 << 4) | hw1`，单帧 `192,000 B` |
| **方向与旋转** | 默认横屏 `800×480`，服务端同步生成横/竖两版；手机 Web 面板一键切换；180° 翻转采用字节逆序 + 半字节交换，耗时 `< 1ms` |
| **AI 视觉策展** | 接入 Google AI Studio OpenAI 兼容接口（`gemini-3.5-flash-lite`），输出回忆分、美观分与克制文艺短句；支持自定义中文字体（已实测「霞鹜文楷」） |
| **硬件守护** | 板载 INA219 (`0x43`) 电量计（识别 `charging / external_full / discharging` 三态，低电三连自动安全关机）；板载 DS3231 (`0x68`) 硬件时钟（内核 `dtoverlay` + sysfs 免 root 读取） |
| **自动化调度** | Unraid 端通过 `/boot/config/plugins/dynamix/inktime.cron` + `update_cron` 每日 05:00 增量分析与渲染；树莓派端通过 `systemd` 定时器与常驻服务托管 |

---

## 四、6 阶段开发里程碑与 PR 记录

整个移植按 6 个阶段推进，累计新增/修改 **34 个文件**、**4,613 行代码**、**6 套测试共 17 项用例全通过**：

| 阶段 / PR | 核心交付内容 |
| :--- | :--- |
| **PR #1** · 6 阶段完整移植 | 交付 7.3" E6 渲染器、Flask `/73e` 路由与 6 色仿真器、PhotoPainter 专用 SPI 驱动、C/S 客户端、INA219 UPS & DS3231 RTC 模块、手机 Web 控制台、树莓派一键部署脚本与自动化测试 |
| **PR #2** · 树莓派真机联调修复 | 新增 `/sys/class/rtc/rtc0/since_epoch` 免 root 读 RTC；补全 UPS `external_full` 外接满电状态；为 Debian 13 (Trixie) 补齐 `util-linux-extra`；测试扩展至 17/17 全通过 |
| **PR #3** · Unraid Docker 与 Gemini 兼容 | 新增 `docker/` 部署套件（Dockerfile、自动初始化 `entrypoint.sh`、Compose 与手册）；在 `analyze_photos.py` 中剥离 Gemini 偶发的 Markdown 代码块 JSON 围栏 |
| **PR #4** · Unraid 实测手册完善 | 沉淀实测跑通的 `gemini-3.5-flash-lite` 配置、无 Compose 时的原生 `docker run` + 代理、自定义中文字体挂载与 Unraid `dynamix/*.cron` 持久化定时任务方案 |

---

## 五、核心代码模块索引

- **服务端（NAS / Docker）**
  - [`render_daily_photo_73e.py`](../render_daily_photo_73e.py)：7.3" E6 6 色双方向渲染、4bpp 显存打包与 180° 字节级翻转
  - [`server.py`](../server.py)：`/static/inktime/<key>/73e/*` 鉴权路由与 `/sim` 6 色在线预览仿真
  - [`analyze_photos.py`](../analyze_photos.py)：相册并发 AI 分析、EXIF/中文城市库解析与 Gemini JSON 兼容
  - [`scripts/daily_render_73e.sh`](../scripts/daily_render_73e.sh)：服务端每日定时渲染脚本
  - [`docker/`](../docker/README.unraid.md)：Unraid Docker 镜像与完整部署指南
- **客户端（Raspberry Pi Zero 2 W）**
  - [`rpi_photopainter/driver/epdconfig.py`](../rpi_photopainter/driver/epdconfig.py) & [`epd7in3e.py`](../rpi_photopainter/driver/epd7in3e.py)：适配 `PWR_PIN = BCM 27` 的 SPI 驱动与 `MockEPD7in3E`
  - [`rpi_photopainter/inktime_client.py`](../rpi_photopainter/inktime_client.py) & [`config_store.py`](../rpi_photopainter/config_store.py)：C/S 拉图客户端、SHA-256 去重、文件锁与离线缓存
  - [`rpi_photopainter/hardware/ups_ina219.py`](../rpi_photopainter/hardware/ups_ina219.py) & [`rtc_ds3231.py`](../rpi_photopainter/hardware/rtc_ds3231.py)：板载 UPS 守护与 DS3231 RTC 工具
  - [`rpi_photopainter/web_panel.py`](../rpi_photopainter/web_panel.py) & [`deploy/install_rpi.sh`](../rpi_photopainter/deploy/install_rpi.sh)：手机 Web 控制面板（`:8088`）与一键部署脚本
- **自动化测试（`python3 -m unittest discover -s tests -v`）**
  - [`test_render_73e.py`](../tests/test_render_73e.py) · [`test_server_73e.py`](../tests/test_server_73e.py) · [`test_epd_driver.py`](../tests/test_epd_driver.py) · [`test_rpi_client.py`](../tests/test_rpi_client.py) · [`test_hardware.py`](../tests/test_hardware.py) · [`test_web_panel.py`](../tests/test_web_panel.py)

---

## 六、真机实测踩坑复盘

1. **PhotoPainter 供电引脚与官方驱动隐藏 Bug**：PhotoPainter PCB 供电脚为 `BCM 27`（非普通微雪 HAT 的 `BCM 18`），且官方参考驱动 `digital_read` 存在错误 → 重写干净驱动，并用上下文管理器保证刷屏后自动休眠断电。
2. **6 色显存字节序与原项目相反**：7.3" E6 要求 4bpp 高半字节在前 `(p0 << 4) | p1`，而原版 13.3" 脚本为低半字节在前 → 严格按 E6 时序重构打包与 `< 1ms` 180° 字节翻转，并通过单元测试锁定。
3. **Debian 13 (Trixie) 读取 DS3231 报 Busy**：开启内核 `dtoverlay=i2c-rtc,ds3231` 后非 root 直读 I2C 会报 `[Errno 16] Device or resource busy`，且 Trixie 默认不含 `hwclock` → 优先读取 `/sys/class/rtc/rtc0/since_epoch` 实现免 root 秒级精准读取，安装脚本自动补装 `util-linux-extra`。
4. **Gemini 模型迭代与 JSON 包裹**：`gemini-2.5-flash` 返回 404，新模型偶发用 Markdown 代码块包裹 JSON → 切换 `gemini-3.5-flash-lite` 并在解析层自动剥离代码围栏，单张实测耗时约 8 秒。
5. **Unraid 无 Compose 且定时任务重启失效**：精简版 Unraid 未带 `docker compose`，自定义目录 `.cron` 也不会被系统加载 → 改用原生 `docker build`/`docker run` + 将定时任务写入 `/boot/config/plugins/dynamix/inktime.cron` 并执行 `update_cron` 持久化。

---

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
🔹 **手机一键切横/竖屏**：内置本地 Web 控制台，手机浏览器打开就能一键切换横屏/竖屏、180° 倒置翻转、换下一张、清屏保养，再也不用 SSH 敲命令。
🔹 **硬件能力全吃满**：接管了板载 **INA219 电量计**（低电三连自动安全关机防过放）和 **DS3231 高精度时钟**（断网重启走时依然精确到秒）。

🛠️ **顺便分享几个真机踩出来的硬核大坑（详见图 4）**
1. PhotoPainter 的屏幕供电脚是 **BCM 27**，不是普通微雪 HAT 的 BCM 18，而且原厂示例里 `digital_read` 藏着小 Bug；
2. 7.3" E6 是 4bpp **高半字节在前** 打包，和原项目 13.3 寸屏字节序刚好相反；
3. 树莓派 Debian 13 (Trixie) 默认没装 `hwclock`，而且开启 `i2c-rtc` 后非 root 读 I2C 会报 `Device or resource busy`，改读内核 `/sys/class/rtc/rtc0/since_epoch` 完美免 root 解决；
4. Unraid 没装 Compose 且普通目录的 `.cron` 重启不生效，改用原生 `docker run` + 写入 `/boot/config/plugins/dynamix/*.cron` 再 `update_cron` 彻底持久化。

前后分 6 个阶段推进，写了 4,600+ 行代码、合入 4 个 PR、补齐了 17 项自动化测试，现在终于稳稳摆在书桌上跑起来了！

💬 你们家里的 NAS 照片平时都是怎么展示的？如果大家感兴趣，评论区扣「1」，后面我把部署教程和开源仓库整理发出来～

#墨水屏相框 #树莓派 #NAS折腾日记 #Unraid #桌面改造 #极简桌搭 #电子墨水屏 #AI生活 #DIY数码 #电子相框 #智能家居 #开源项目

</details>
