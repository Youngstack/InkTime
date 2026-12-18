FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# 安装 exiftool（完整解析 HEIC/JPG GPS）、libfreetype6（供 freetype-py 单色 Hinting 使用）、中文字体
RUN apt-get update -qq && apt-get install -y --no-install-recommends \
    libimage-exiftool-perl \
    libfreetype6 \
    fonts-wqy-zenhei \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# 容器内快捷命令：Unraid 定时任务可直接 docker exec inktime inktime-render / inktime-paintings-sync
RUN printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/render_daily_photo_73e.py "$@"\n' > /usr/local/bin/inktime-render \
    && printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/analyze_photos.py "$@"\n' > /usr/local/bin/inktime-analyze \
    && printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/scripts/font_benchmark.py "$@"\n' > /usr/local/bin/inktime-font-bench \
    && printf '#!/usr/bin/env bash\nset -euo pipefail\ncd /app\nexec python3 /app/oil_painting_gallery.py "$@"\n' > /usr/local/bin/inktime-paintings-sync \
    && chmod +x /usr/local/bin/inktime-render /usr/local/bin/inktime-analyze /usr/local/bin/inktime-font-bench /usr/local/bin/inktime-paintings-sync /app/docker/entrypoint.sh

EXPOSE 8765

VOLUME ["/data", "/photos"]

HEALTHCHECK --interval=60s --timeout=5s --start-period=15s --retries=3 \
  CMD python3 -c "import urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open('http://127.0.0.1:8765/healthz', timeout=3); assert r.status==200"

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["python3", "/app/server.py"]
