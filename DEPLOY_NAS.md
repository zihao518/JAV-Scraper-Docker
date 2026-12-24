# JAV-Scraper-Docker · NAS 部署教程

面向群晖 / 威联通 / 绿联 / 飞牛等支持 Docker 的 NAS。全部刮削与整理能力通过浏览器使用，支持配置局域网出站代理；本仓库仅提供 Docker/Web 部署，不涉及桌面客户端。

---

## 一、部署前确认

| 项目 | 要求 |
|---|---|
| NAS 系统 | 已安装 Docker / Container Manager / Container Station |
| CPU 架构 | `linux/amd64`（x86_64）优先；`linux/arm64` 也支持（少数 ARM 平台 `curl_cffi` 无 wheel 时自动降级为 `requests`，TLS 指纹伪装关闭，其余功能正常） |
| 端口 | 默认 `8080`，若被占用可在 `docker-compose.yml` 改左侧端口，如 `"18080:8080"` |
| 代理 | 若需要代理刮削，先在局域网内准备好代理程序（v2rayN / Clash / OpenClash 等），并开启「允许局域网连接」，记下 **NAS 所在局域网能访问到的代理 IP、端口、协议** |
| 目录 | 规划好三个目录：配置、源影片、整理输出 |

> **关于代理 IP**：填的是「运行代理程序那台设备的局域网 IP」，不是 `127.0.0.1`。容器内 `127.0.0.1` 指向容器自身。若代理程序就跑在 NAS 本机，填 **NAS 自己的局域网 IP**（如 `192.168.1.10`），不能填 `127.0.0.1`。

---

## 二、部署包文件清单

解压后目录结构（`JAV-Scraper-Docker/`）：

| 文件 / 目录 | 作用 |
|---|---|
| `Dockerfile` | 镜像定义（基于 `python:3.12-slim-bookworm`，无 PySide6，无需图形界面） |
| `docker-compose.yml` | 在线构建/启动配置：端口、三个挂载目录、密码环境变量 `WEB_PASSWORD` |
| `docker-compose.offline.yml` | 离线镜像专用启动配置（不含 `build: .`，配合 `docker load -i` 使用） |
| `scripts/nas-build.sh` | 飞牛/国内 NAS 一键在线构建脚本：自动探测可用镜像源、缓存基础镜像、构建并启动 |
| `requirements-web.txt` | Python 依赖（含 `PySocks`，支持 HTTP / SOCKS5 代理） |
| `core/` `web/` `lib/` `helpers/` `gui/` `player/` | 核心层、Web 前后端、在线试看服务（`gui/` 仅作为核心层依赖模块保留，不提供桌面端运行方式） |
| `config.py` `javdb_api.py` `utils.py` | 配置与刮削核心模块 |
| `DEPLOY_NAS.md` | 本教程 |

> `config/`、`media/`、`output/` 均已被 `.dockerignore` 排除，不会打进镜像，也不会上传 GitHub。密码只在 `docker-compose.yml` 的 `WEB_PASSWORD` 中配置，无需额外 `.env` 文件。

---

## 三、安装（选一种方式）

### 方式 A：NAS 上直接构建（推荐，包完整即可）

1. 在 NAS 上新建目录，例如群晖 `/volume1/docker/jav-scraper`（威联通 `/share/Container/jav-scraper`，绿联/飞牛任选共享目录），把整个部署包解压进去。

2. 编辑 `docker-compose.yml` 中的 `WEB_PASSWORD`：

   ```yaml
   environment:
     TZ: Asia/Shanghai
     WEB_PASSWORD: ""        # 留空 → 首次启动随机生成密码并打印在容器日志
     # WEB_PASSWORD: "你的密码"  # 也可直接填写固定密码
   ```

   - **留空直接启动（推荐）**：首次启动会随机生成密码并打印在容器日志中（`docker logs jav-scraper`），登录后在「设置 → 安全」中可自行修改，重启容器不会改变已生成的密码。
   - **填写固定密码**：每次启动以 compose 中的密码为准；此后改密需修改此处并重启容器，网页内不允许改密。

3. 按需修改 `docker-compose.yml` 的挂载路径（见第四节），然后启动：

   ```bash
   docker compose up -d --build
   ```

   > 群晖 Container Manager 图形界面：项目 → 新增 → 从「docker-compose.yml」创建 → 选择项目目录 → 完成。首次构建会下载第三方镜像源的基础镜像与 pip 依赖，国内源下通常需要 1~3 分钟。

4. 浏览器打开 `http://<NAS 局域网 IP>:8080`，输入密码登录。

#### 飞牛 NAS 在线构建（推荐用一键脚本，彻底解决 401 / 卡住）

**为什么飞牛上会卡住或报 401**：飞牛内置 `docker.fnnas.com` 代理的鉴权会失效，导致拉取任何 `docker.io` 镜像都返回 401；而只改 `/etc/docker/daemon.json` 的 `registry-mirrors` 又可能被 dockermgr 写回默认源；部分第三方小源即使能返回 manifest，拉镜像层时也会 403 或长时间无响应，表现就是「卡住不动」。

**本项目的解决办法**：`Dockerfile` 默认基础镜像已改为 `docker.m.daocloud.io/library/python:3.12-slim-bookworm`，apt 与 pip 也默认走阿里云/清华源；再配合 `scripts/nas-build.sh` 自动探测可用源，**不再需要手工猜哪个源能通**。

SSH 登录飞牛，在部署目录执行：

```bash
cd /vol1/1000/docker/jav-scraper    # 改成你自己的部署目录
sudo chmod +x scripts/nas-build.sh
sudo ./scripts/nas-build.sh
```

脚本会自动完成：
1. 依次用 `docker pull` **真实下载镜像层**测试候选源（DaoCloud → 1ms.run → 官方源），自动跳过 401 / 403 / 超时的源；
2. 把选中的基础镜像缓存到本地，再 `docker build --build-arg BASE_IMAGE=...` 构建（不会重复拉取，也不会触碰 `docker.fnnas.com`）；
3. `docker compose up -d --no-build` 启动容器并打印日志中的随机密码。

如果想优先用指定源，可传环境变量：`BASE_IMAGE=docker.1ms.run/library/python:3.12-slim-bookworm sudo ./scripts/nas-build.sh`。飞牛图形界面用户也可直接用默认 Dockerfile 构建；若卡住，改用上面的脚本构建同名 `jav-scraper:latest` 镜像后，回到界面启动容器即可。

- **仍报 `docker.io/library/python:3.12-slim-bookworm ... 401`**：说明部署目录还是旧版 `Dockerfile`，请重新解压完整部署包覆盖，并核对第 6 行是否为 `ARG BASE_IMAGE=docker.m.daocloud.io/library/python:3.12-slim-bookworm`。
- **可选：顺手修好飞牛系统加速源**（所有镜像都受益）：飞牛 Web 管理 → Docker → 设置 → 镜像加速源，关闭「默认加速源」`docker.fnnas.com`，新增 `https://docker.m.daocloud.io` 并重启 Docker 服务；或 SSH 把 `/etc/docker/daemon.json` 的 `registry-mirrors` 改为 `["https://docker.m.daocloud.io"]` 后 `sudo systemctl restart docker`。
- **切回 Docker Hub 官方镜像**：取消 `docker-compose.yml` 中 `build.args` 两行注释，或加 `--build-arg BASE_IMAGE=python:3.12-slim-bookworm`。

> 第三方源实测记录（2026-12-24）：`docker.m.daocloud.io`、`docker.1ms.run` 均可完整拉取 manifest 与镜像层（含 amd64/arm64）；`docker.1panel.live` 只返回清单、拉层 403，请勿使用。

### 方式 B：本地 Windows 构建镜像再导入 NAS（飞牛报 401 时用，最稳妥）

飞牛 NAS 内置镜像加速源 `docker.fnnas.com` 存在鉴权失效问题，拉取任意 `docker.io` 镜像都会返回 `401 Unauthorized`（例如 `python:3.12-slim-bookworm`），这是飞牛系统镜像代理的问题，**与本项目 Dockerfile 无关**。

推荐直接跳过 NAS 上的镜像拉取，用预先导好的离线镜像导入：

```bash
# 1. 把 jav-scraper-image.tar 与 docker-compose.offline.yml 拷到 NAS 部署目录
# 2. 导入镜像（不联网）
docker load -i jav-scraper-image.tar

# 3. 按需编辑 docker-compose.offline.yml 的 WEB_PASSWORD 与挂载路径
# 4. 启动（注意用 -f 指定 offline 文件，它不含 build: .）
docker compose -f docker-compose.offline.yml up -d

# 5. WEB_PASSWORD 留空时，在此查看随机生成的登录密码
docker logs jav-scraper
```

如果你需要自己重新导出镜像（例如 NAS 是 ARM 架构），在有 Docker Desktop 的 Windows 机器上进入部署包目录执行：

```bash
# x86_64 NAS
docker build -t jav-scraper:latest .
docker save -o jav-scraper-image.tar jav-scraper:latest

# ARM64 NAS（需开启 buildx / QEMU）
docker buildx build --platform linux/arm64 -t jav-scraper:latest --load .
docker save -o jav-scraper-image.tar jav-scraper:latest
```

> 架构必须与 NAS 一致，可在 NAS 上执行 `uname -m` 查看：`x86_64` 对应 amd64，`aarch64` 对应 arm64。导入后用 `docker compose -f docker-compose.offline.yml up -d`，不要再执行 `up -d --build`，否则会尝试重新拉取基础镜像。

**若想根治飞牛的 401（可选，修好后可正常用方式 A 在线构建）**：
- 飞牛 Web 管理 → Docker → 设置 → 镜像加速源，关闭/移除「默认加速源」`docker.fnnas.com`，换用可用的自定义加速源或直连 Docker Hub；
- 或 SSH 登录 NAS 编辑 `/etc/docker/daemon.json`，从 `registry-mirrors` 数组中删除 `"https://docker.fnnas.com"`，保存后执行 `sudo systemctl restart docker`；
- 飞牛部分版本会在重启后由 dockermgr 重新写回默认加速源，若反复出现 401，直接用方式 B 离线导入最省心。

### 方式 C：GHCR 在线镜像（可选）

仓库打 `v*` tag 时会自动构建并推送双架构镜像到 `ghcr.io/zihao518/jav-scraper-docker:latest`。若 NAS 能顺畅访问 GHCR，可把 compose 中的 `build: .` 删除、把 `image` 改为该地址，直接 `docker compose pull && docker compose up -d`。国内 NAS 拉 GHCR 常超时，优先用方式 A 或 B。

---

## 四、目录挂载与权限

默认 `docker-compose.yml`：

```yaml
volumes:
  - ./config:/config   # 设置、Cookie、任务备份、鉴权信息（必须可写）
  - ./media:/media     # 源影片目录（撤销整理需写回，默认可写）
  - ./output:/output   # 整理落盘目标（必须可写）
```

NAS 上建议直接映射到已有的影片库与共享文件夹，例如群晖：

```yaml
volumes:
  - /volume1/docker/jav-scraper/config:/config
  - /volume1/影视/待整理:/media
  - /volume1/影视/已整理:/output
```

- Web 端只显示 `/media` 与 `/output` 下的**相对路径**，导入时从目录树勾选，不能填宿主机绝对路径。
- 任务备份在 `/config/web_tasks.json`，只保存挂载根下的相对路径，不会写入 NAS 宿主机绝对路径。
- 容器默认以 root 运行，一般无需配置 PUID/PGID；若整理落盘报权限错误，请检查 NAS 共享文件夹的写权限（群晖 File Station / 控制面板 → 共享文件夹 → 权限，给 Docker 运行用户写权限）。
- 若只用导入、不需要「撤销整理」把文件移回源目录，可把 `/media` 改为 `./media:/media:ro`。

---

## 五、配置局域网代理（关键）

代理是**出站代理**：让容器里的刮削请求经局域网代理出网（例如 NAS 上或电脑上运行的 v2rayN / Clash）。

1. 确保代理程序已开启「允许来自局域网的连接」，并放行防火墙端口。
2. 浏览器进入 Web 界面 → **设置 → 代理**：
   - 打开「启用局域网代理」
   - 协议：`http` 或 `socks5h`（推荐 `socks5h`，由代理服务器解析域名）
   - 代理 IP / 主机：运行代理程序的设备局域网 IP（如 `192.168.1.10`）
   - 端口：与协议对应，例如 v2rayN 的 HTTP `10808`、SOCKS `10809`；Clash 的 HTTP `7890`、SOCKS `7891`
   - 有账号密码时填「用户名 / 密码」
   - 保持「严格模式」勾选：代理失败时禁止自动降级直连，避免暴露真实出口 IP
3. 点击「测试连接」，提示 `连接正常 (requests + curl_cffi 均通过 ... 出网)` 即成功，再点「保存代理设置」（保存后也会自动测试一次）。

常见错误对照：

| 现象 | 原因 / 处理 |
|---|---|
| 提示不能填 `127.0.0.1` | 容器内它指向容器自身；填宿主机局域网 IP |
| 连接被拒绝 | 代理程序没开「允许局域网连接」、端口填错、Windows/NAS 防火墙未放行 |
| `Missing dependencies for SOCKS support` | 镜像版本过旧，需 `PySocks`（本部署包已包含，重建镜像即可） |
| 协议与端口不匹配 | v2rayN 的 `10808` 是 HTTP、不是 SOCKS；SOCKS 用 `10809` + `socks5h` |
| 测试通过但刮削失败 | 代理节点本身不可用或触发风控；检查代理程序日志与 JAVDB Cookie |

代理配置统一覆盖 JAVDB、JAV321 灾备、Cookie 自动登录、图片/剧照下载、在线试看提取与流代理，没有绕过缺口。

---

## 六、使用流程与验证

> 📘 界面各项功能的详细操作与常见问题见 [USAGE.md](USAGE.md)。

1. **导入**：把影片放到 `/media` 对应目录，在 Web 端「导入」里浏览勾选文件或目录；也可「添加虚拟任务」输入番号先试刮。
2. **刮削**：任务自动排队，进度通过 SSE 实时推送；失败可「重试失败」，双击番号可改番号重刮。
3. **整理**：刮削成功后点「整理落盘」，按命名模板输出到 `/output`；支持「撤销整理」和「空目录清理」。
4. **在线试看**：任务行点击试看，打开与主界面同源鉴权的 `/player/?code=<番号>`，HLS.js 已本地化。
5. **Cookie / 安全**：设置页可粘贴 JAVDB Cookie；若 `WEB_PASSWORD` 留空可直接修改密码，若填写了固定密码则需改 compose 并重启容器。

验证容器正常：

```bash
docker compose ps                  # STATUS 应为 Up (healthy)
docker compose logs -f             # 查看实时日志
```

---

## 七、升级、备份与常用命令

```bash
# 备份配置与任务数据（升级前建议执行）
tar -czf jav-scraper-config-backup.tgz config/

# 更新代码后重建并重启（保留 /config /media /output 数据）
docker compose down
# 用新版部署包覆盖源码文件，或 git pull
docker compose up -d --build
```

| 命令 | 作用 |
|---|---|
| `docker compose up -d --build` | 构建并后台启动 |
| `docker compose down` | 停止并移除容器（不删挂载目录数据） |
| `docker compose restart` | 重启容器 |
| `docker compose logs -f` | 跟踪日志 |
| `docker compose pull` | 拉取远程镜像（使用 GHCR 镜像时） |

容器重启后任务列表会从 `/config/web_tasks.json` 恢复，原「运行中」的任务重置为「等待中」等待手动重试，不会自动续跑，避免半截文件或重复落盘。

---

## 八、故障排查

| 问题 | 排查方向 |
|---|---|
| 打不开页面 | `docker compose ps` 看容器是否 healthy；`docker compose logs` 看报错；确认端口未被占用、NAS 防火墙放行 |
| 飞牛报 `401 Unauthorized` 或拉取镜像卡住 | 飞牛内置代理 `docker.fnnas.com` 鉴权失效 / 第三方源拉层超时。SSH 执行 `sudo ./scripts/nas-build.sh` 自动探测可用源并构建；若报 `docker.io/library/python` 说明部署目录是旧文件，需重新完整解压覆盖。仍不行再按方式 B 离线导入 |
| 忘记密码 | `docker logs jav-scraper` 查随机密码；若设置过固定 `WEB_PASSWORD`，修改 compose 后 `docker compose up -d`，或删除 `config/web_auth.json` 重启以重新生成随机密码 |
| 代理测试失败 | 见第五节对照表；确认代理 IP 是局域网 IP、协议和端口匹配、代理允许局域网连接 |
| 刮削不到 / 频繁失败 | 检查代理节点与 JAVDB Cookie；日志中若出现 `strict` 相关提示说明严格模式拦截了直连降级 |
| 整理落盘失败 | 检查 `/output` 写权限、目标路径是否被 NAS 共享文件夹只读限制 |
| 在线试看无画面 | 确认代理可用（部分站点需代理），查看浏览器控制台与 `docker compose logs` |
| ARM NAS 安装 `curl_cffi` 失败 | Dockerfile 已做降级处理，日志出现 `WARNING: curl_cffi wheel unavailable` 属正常，将自动使用 `requests` |
