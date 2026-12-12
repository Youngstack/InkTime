FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# 安装 exiftool（完整解析 HEIC/JPG GPS）、中文字体、基础构建库
RUN apt-get update -qq && apt-get install -y --no-install-recommends \
    libimage-exiftool-perl \
    fonts-wqy-zenhei \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# 容器内快捷命令：Unraid 定时任务可直接 docker exec inktime inktime-render
RUN printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/render_daily_photo_73e.py "$@"\n' > /usr/local/bin/inktime-render \
    && printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/analyze_photos.py "$@"\n' > /usr/local/bin/inktime-analyze \
    && chmod +x /usr/local/bin/inktime-render /usr/local/bin/inktime-analyze /app/docker/entrypoint.sh

EXPOSE 8765

VOLUME ["/data", "/photos"]

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["python3", "/app/server.py"]
