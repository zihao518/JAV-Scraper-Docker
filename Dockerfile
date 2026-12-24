# 支持 linux/amd64 与 linux/arm64（群晖/威联通/绿联/飞牛等 NAS）
# 不使用语法前端指令，避免部分 NAS 镜像代理（如飞牛 docker.fnnas.com）拉取 docker/dockerfile:1 报 401
# 默认使用实测可用的第三方镜像源，绕开部分 NAS（如飞牛 docker.fnnas.com）对 docker.io 的 401；
# 如需切回 Docker Hub 官方镜像，构建时加 --build-arg BASE_IMAGE=python:3.12-slim-bookworm
ARG BASE_IMAGE=docker.1ms.run/library/python:3.12-slim-bookworm
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    JAV_SCRAPER_DATA_DIR=/config \
    JAV_SCRAPER_OUTPUT_DIR=/output \
    JAV_SCRAPER_MEDIA_DIR=/media \
    WEB_PORT=8080

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY requirements-web.txt .
# 强制使用预编译 wheel，避免 NAS 上缺少编译工具链；
# curl_cffi 单独安装，个别 arm64 平台无 wheel 时自动回退到标准 requests（core/http_compat.py）
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-web.txt \
 && (pip install --no-cache-dir --only-binary=:all: "curl_cffi>=0.7.0" \
     || echo "WARNING: curl_cffi wheel unavailable on this arch, falling back to requests")

COPY . .
RUN mkdir -p /config /media /output

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/auth/status', timeout=3)" || exit 1

CMD ["python", "-m", "web"]
