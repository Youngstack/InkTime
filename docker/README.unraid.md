# InkTime 服务端 Unraid Docker 部署指南（搭配 RPi Zero PhotoPainter）

本指南适用于在 **Unraid** 上通过 Docker 运行 InkTime 服务端，为局域网内的 **Waveshare RPi Zero PhotoPainter** 树莓派相框供图。

---

## 一、快速部署（Unraid 终端 / SSH）

### 1. 拉取代码并构建启动容器
```bash
mkdir -p /mnt/user/appdata/inktime
cd /mnt/user/appdata/inktime
git clone https://github.com/Youngstack/InkTime.git repo
cd repo/docker
```

编辑 `docker-compose.unraid.yml`，把 `/mnt/user/photos:/photos:ro` 改成你真实的相册路径：
- 若照片在 Unraid 本地共享文件夹：例如 `/mnt/user/photos:/photos:ro`
- 若照片在群晖 NAS 上：先在 Unraid 安装 **Unassigned Devices** 插件挂载群晖 SMB 共享，再填挂载路径如 `/mnt/remotes/SYNOLOGY_photo:/photos:ro`

启动容器（首次会自动构建镜像并在 `/mnt/user/appdata/inktime/config.py` 生成初始配置）：
```bash
docker compose -f docker-compose.unraid.yml up -d --build
```

---

## 二、配置 VLM 视觉模型与下载口令

编辑 `/mnt/user/appdata/inktime/config.py`：

1. **修改下载口令 `DOWNLOAD_KEY`**（需与树莓派 Web 控制台里填的一致）：
   ```python
   DOWNLOAD_KEY = "换成你自己的随机口令"
   ```

2. **配置视觉模型 `API_CHANNELS`**（支持多渠道自动故障切换）：

   > **重要说明**：
   > - ChatGPT / Gemini 网页订阅账号的 **OAuth 登录态**无法直接用于服务端批量调用；推荐使用 **Google AI Studio 官方免费/低价 API Key**（原生支持 OpenAI 兼容接口）。
   > - DeepSeek 官方 API 目前为纯文本模型，**不支持图片输入**；如需国产低成本/免费视觉模型，可作为备选接入 **智谱 `glm-4v-flash`（免费）** 或 **阿里云百炼 `qwen-vl-plus`**。

   ```python
   API_CHANNELS = [
       # 渠道 1（推荐）：Google Gemini AI Studio 官方 OpenAI 兼容接口
       # 获取 Key：https://aistudio.google.com/apikey
       {
           "api_url":    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
           "api_key":    "AIzaSyXXXXXXXXXXXX",
           "model_name": "gemini-2.5-flash",
       },
       # 渠道 2（可选备选）：智谱 GLM-4V-Flash（免费视觉模型）或阿里云百炼 Qwen-VL
       # {
       #     "api_url":    "https://open.bigmodel.cn/api/paas/v4/chat/completions",
       #     "api_key":    "你的智谱Key",
       #     "model_name": "glm-4v-flash",
       # },
   ]
   ```

3. 修改后重启容器生效：
   ```bash
   docker restart inktime
   ```

---

## 三、首次分析照片、渲染并打通树莓派

```bash
# 1) 首次小批量试跑（可在 config.py 临时设 BATCH_LIMIT = 20 验证 API 联通，通了再改回 None 全量跑）
docker exec -it inktime inktime-analyze -j 2 --debug

# 2) 生成今日 7.3" E6 六色横屏 + 竖屏双版本产物
docker exec -it inktime inktime-render
```

1. 电脑浏览器打开 `http://<Unraid_IP>:8765/review`，即可浏览打分结果并在 `/sim` 预览 **7.3" E6 六色横/竖屏** 效果。
2. 打开树莓派控制台 `http://192.168.1.195:8088/`：
   - **InkTime 服务端地址**填：`http://<Unraid_IP>:8765`
   - **下载口令**填：与上面一致的 `DOWNLOAD_KEY`
   - 点击 **保存配置** → 点击 **强制重新拉取刷新** → 等待约 12 秒，第一张真实回忆照片就会出现在 7.3 寸 E6 墨水屏上！

---

## 四、Unraid 每日自动更新（User Scripts 插件）

在 Unraid 应用市场安装 **User Scripts** 插件，新建脚本设为 **Custom (`0 5 * * *`)**（每天凌晨 5 点执行，早于树莓派 8 点刷新）：

```bash
#!/bin/bash
# 增量分析新增照片 + 生成今日 E6 横/竖屏照片
docker exec inktime inktime-analyze -j 2
docker exec inktime inktime-render
```
