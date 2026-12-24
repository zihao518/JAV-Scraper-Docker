#!/usr/bin/env bash
# 飞牛 / 国内 NAS 一键在线构建并启动（自动探测可用基础镜像源）
# 用法：
#   chmod +x scripts/nas-build.sh
#   sudo ./scripts/nas-build.sh
# 也可手动指定源：BASE_IMAGE=docker.1ms.run/library/python:3.12-slim-bookworm sudo ./scripts/nas-build.sh
set -euo pipefail

cd "$(dirname "$0")/.."

CANDIDATES=(
  "${BASE_IMAGE:-}"
  "docker.m.daocloud.io/library/python:3.12-slim-bookworm"
  "docker.1ms.run/library/python:3.12-slim-bookworm"
  "python:3.12-slim-bookworm"
)

SELECTED=""
for img in "${CANDIDATES[@]}"; do
  [ -z "$img" ] && continue
  echo "==> 探测基础镜像: $img"
  # docker pull 会真实下载镜像层，能过滤掉「只返回 manifest、拉层 403/超时」的假可用源
  if timeout 180 docker pull "$img" >/dev/null 2>&1; then
    SELECTED="$img"
    echo "==> 可用，已缓存到本地: $SELECTED"
    break
  fi
  echo "==> 不可用或超时，换下一个源..."
done

if [ -z "$SELECTED" ]; then
  echo "错误：所有候选镜像源都不可用。请检查 NAS 网络/DNS，或参考 DEPLOY_NAS.md 的离线导入方式。" >&2
  exit 1
fi

echo "==> 开始构建镜像（使用本地已缓存的 $SELECTED）"
docker build --build-arg "BASE_IMAGE=$SELECTED" -t jav-scraper:latest .

if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
else
  COMPOSE="docker-compose"
fi

echo "==> 启动容器"
$COMPOSE up -d --no-build

echo "==> 容器状态"
$COMPOSE ps
echo "==> 启动日志（WEB_PASSWORD 留空时在此查看随机密码）"
docker logs --tail=20 jav-scraper
