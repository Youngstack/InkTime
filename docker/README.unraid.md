# InkTime 服务端 Unraid Docker 部署指南（搭配 RPi Zero PhotoPainter）

本指南适用于在 **Unraid** 上通过 Docker 运行 InkTime 服务端，为局域网内的 **Waveshare RPi Zero PhotoPainter** 树莓派相框供图。

---

## 一、快速部署（Unraid 终端 / SSH）

### 1. 拉取代码
```bash
mkdir -p /mnt/user/appdata/inktime
cd /mnt/user/appdata/inktime
git clone https://github.com/Youngstack/InkTime.git repo
```
> 若 Unraid 需通过局域网代理访问 GitHub（如 `http://192.168.1.64:20808`），可使用：
> ```bash
> git -c http.proxy="http://192.168.1.64:20808" -c https.proxy="http://192.168.1.64:20808" clone https://github.com/Youngstack/InkTime.git repo
> ```

### 2. 构建并启动容器

#### 方式 A：原生 Docker 命令（推荐，Unraid 无需额外安装 Compose Manager）
将下方 `PHOTO_DIR` 替换为你的实际相册路径（例如 `/mnt/user/Unraid/Pics`；若照片在群晖 NAS，可先用 Unassigned Devices 挂载 SMB 共享再填 `/mnt/remotes/<挂载名>`）：

```bash
cd /mnt/user/appdata/inktime/repo
PHOTO_DIR="/mnt/user/photos"

# 如无需代理，可省略 --build-arg 与 -e *_PROXY 参数
PROXY="http://192.168.1.64:20808"

docker build \
  --build-arg HTTP_PROXY="$PROXY" \
  --build-arg HTTPS_PROXY="$PROXY" \
  --build-arg http_proxy="$PROXY" \
  --build-arg https_proxy="$PROXY" \
  -t inktime:latest \
  -f docker/Dockerfile .

docker rm -f inktime 2>/dev/null || true
docker run -d \
  --name inktime \
  --restart unless-stopped \
  -p 8765:8765 \
  -e TZ=Asia/Shanghai \
  -e HTTP_PROXY="$PROXY" \
  -e HTTPS_PROXY="$PROXY" \
  -e http_proxy="$PROXY" \
  -e https_proxy="$PROXY" \
  -e NO_PROXY="localhost,127.0.0.1,192.168.0.0/16" \
  -v /mnt/user/appdata/inktime:/data \
  -v "${PHOTO_DIR}:/photos:ro" \
  inktime:latest
```

#### 方式 B：Docker Compose（如已安装 Compose Manager 插件）
编辑 `docker/docker-compose.unraid.yml` 中的相册挂载路径后执行：
```bash
cd /mnt/user/appdata/inktime/repo/docker
docker compose -f docker-compose.unraid.yml up -d --build
```

---

## 二、配置 VLM 视觉模型、字体与下载口令

容器首次启动会自动生成 `/mnt/user/appdata/inktime/config.py`，编辑它：

1. **修改下载口令 `DOWNLOAD_KEY`**（需与树莓派 Web 控制台里填的一致）：
   ```python
   DOWNLOAD_KEY = "换成你自己的随机口令"
   ```

2. **配置视觉模型 `API_CHANNELS`**（支持多渠道自动故障切换）：

   > **重要说明**：
   > - 推荐使用 **Google AI Studio 官方 Gemini API Key**（Google AI Pro 主订阅账号每月可领 \$10 API 抵扣金，且 Paid Tier 不用于模型训练，更保护相册隐私）。
   > - `gemini-2.5-flash` 已下线，请使用 **`gemini-3.5-flash-lite`** 或 **`gemini-4-hydrogen`**。
   > - DeepSeek 官方 API 目前为纯文本模型，**不支持图片输入**；如需国产低成本/免费视觉备选，可接入 **智谱 `glm-4v-flash`** 或 **阿里云百炼 `qwen-vl-plus`**。

   ```python
   API_CHANNELS = [
       # 渠道 1（推荐）：Google Gemini AI Studio 官方 OpenAI 兼容接口
       # 获取 Key：https://aistudio.google.com/apikey
       {
           "api_url":    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
           "api_key":    "AIzaSyXXXXXXXXXXXX",
           "model_name": "gemini-3.5-flash-lite",
       },
   ]
   ```

3. **（可选）配置自定义中文字体**（如霞鹜文楷 `LXGWWenKai-Regular.ttf`）：
   - 将 `.ttf` / `.otf` / `.ttc` 字体文件放入 `/mnt/user/appdata/inktime/fonts/`（容器内映射为 `/data/fonts/`）。
   - 若目录中只有一个字体文件，`FONT_PATH = ""` 会自动识别加载；若放入多个字体，可在 `config.py` 中指定容器内路径：
     ```python
     FONT_PATH = "/data/fonts/LXGWWenKai-Regular.ttf"
     ```

4. 修改后重启容器生效：
   ```bash
   docker restart inktime
   ```

---

## 三、首次分析照片、渲染并打通树莓派

```bash
# 1) 首次小批量试跑（可在 config.py 临时设 BATCH_LIMIT = 10 验证联通，通了再改回 None 全量跑）
docker exec -it inktime inktime-analyze -j 4 --debug

# 2) 生成今日 7.3" E6 六色横屏 + 竖屏双版本产物
docker exec -it inktime inktime-render
```

1. 电脑浏览器打开 `http://<Unraid_IP>:8765/review`，即可浏览打分结果并在 `/sim` 预览 **7.3" E6 六色横/竖屏** 效果。
2. 打开树莓派控制台 `http://<树莓派IP>:8088/`：
   - **InkTime 服务端地址**填：`http://<Unraid_IP>:8765`
   - **下载口令**填：与上面一致的 `DOWNLOAD_KEY`
   - 点击 **保存配置** → 点击 **强制重新拉取刷新** → 等待约 12 秒，第一张真实回忆照片就会出现在 7.3 寸 E6 墨水屏上！

---

## 四、Unraid 每日自动更新（推荐：原生持久化 Cron + 离线渲染解耦）

Unraid 6.4+ 会自动加载 `/boot/config/plugins/dynamix/*.cron` 并写入 `/etc/cron.d/root`（重启永久生效）。

> **重要提示**：`inktime-render`（每日选片 + 6 色渲染）**100% 离线运行**，不依赖外网或代理电脑；只有 `inktime-analyze`（调用 Gemini 分析新增照片）需要联网。因此强烈建议将两者**解耦或错峰**，避免夜间代理电脑休眠导致凌晨无法换图：

```bash
cat <<'EOF' > /boot/config/plugins/dynamix/inktime.cron
# 每天凌晨 5:00：纯离线渲染当日 7.3" E6 横/竖屏照片（不依赖外网/代理，100% 准时生效）
0 5 * * * /usr/bin/docker exec inktime inktime-render >> /mnt/user/appdata/inktime/logs/cron.log 2>&1
# 每天晚间 22:00：错峰增量分析新上传的照片（使用 ; 分隔，分析失败也不影响任何渲染）
0 22 * * * /usr/bin/docker exec inktime inktime-analyze -j 2 >> /mnt/user/appdata/inktime/logs/cron.log 2>&1 ; /usr/bin/docker exec inktime inktime-render >> /mnt/user/appdata/inktime/logs/cron.log 2>&1
EOF
update_cron && grep inktime /etc/cron.d/root
```

此外，平时上传完新照片后，也可以直接打开树莓派 Web 控制台（`http://<树莓派IP>:8088/`），点击 **「扫描并分析新照片」** 手动触发 Unraid 分析并实时查看入库进度、剩余时间与最新 AI 文案，无需 SSH 登录 NAS。
