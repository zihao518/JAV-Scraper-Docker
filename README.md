# JAV-Scraper-Docker

<div align="center">
  <p><b>面向 NAS 的 Docker 部署版 · 通过浏览器使用的 JAV 影片整理与元数据刮削服务</b></p>
  <p>
    <img src="https://img.shields.io/badge/Deploy-Docker%20%7C%20Docker%20Compose-2496ED.svg" alt="Docker">
    <img src="https://img.shields.io/badge/Arch-amd64%20%7C%20arm64-blue.svg" alt="Architectures">
    <img src="https://img.shields.io/badge/Python-3.12-yellow.svg" alt="Python">
    <a href="#-开源协议"><img src="https://img.shields.io/badge/License-MIT-gold.svg" alt="License: MIT"></a>
  </p>
</div>

---

本项目基于 [sangokvip/JAV-Scraper](https://github.com/sangokvip/JAV-Scraper) 的刮削与整理核心，改造为**容器化的 Web 服务**，面向群晖、威联通、绿联、飞牛等支持 Docker 的 NAS。全部功能通过浏览器操作，支持单密码登录与局域网出站代理开关。

> **本仓库只做 Docker 部署，不提供桌面客户端、GUI 安装包或桌面端运行方式。**

> 📘 完整部署教程见 [DEPLOY_NAS.md](DEPLOY_NAS.md)，Web 界面操作见 [USAGE.md](USAGE.md)，接口说明见 [API_DOCUMENTATION.md](API_DOCUMENTATION.md)。

## 🖥 Web 界面预览

![JAV-Scraper-Docker Web 界面](web-preview.png)

---

## 🚀 功能特性

1. **智能番号识别与清洗**
   * 自动剔除文件名中的发布站网址、域名与水印前缀（如 `hhd800.com@`、`www.xxx.net`），还原纯净番号。
   * 识别数字后紧跟 `C` / `c` 的中文字幕标识（如 `CESD194C` → `CESD-194`），并在 NFO 中写入中文字幕标签。
   * 自动统一大小写规范（如 `ipx-123` → `IPX-123`）。

2. **多线程异步刮削**
   * 网络请求与磁盘 I/O 全部在后台线程执行，浏览器端通过 SSE 实时接收进度。
   * 优先 JAVDB 刮削，超时、403 或无匹配时自动降级至 JAV321 灾备；开启代理严格模式后禁止直连降级，避免暴露真实出口 IP。

3. **一键物理整理落盘**
   * 取首位演员作为首选主演（无则归入「未知演员」），按 `/output/<首选主演>/[番号] 标题/` 的二级目录归档。
   * 兼容跨分区与外接盘：优先 `rename`，失败时平滑降级为流拷贝加源文件清理。

4. **Emby / Jellyfin 兼容元数据**
   * 自动生成标准 `.nfo` 元数据 XML、下载 `poster.jpg` 封面，并以 8 线程并发下载剧照至 `extrafanart/`。

5. **Web 交互与任务管理**
   * 从挂载目录树浏览并勾选影片导入，或直接输入番号添加虚拟任务（只刮元数据、不关联文件）。
   * 双击任务表格中的番号单元格改号重刮；一键「重试失败」重投失败任务。
   * 支持「撤销整理」（移回源目录并恢复元数据）与「清理空目录」（列出候选、勾选确认后删除）。
   * 在线试看：与主界面同源鉴权，HLS.js 已本地化，无需外网 CDN。

6. **登录鉴权与访问控制**
   * 单密码保护全部页面、REST API、SSE 进度与在线试看；PBKDF2 口令派生 + 签名 HttpOnly Cookie，连续输错 5 次锁定 60 秒。
   * 密码在 `docker-compose.yml` 的 `WEB_PASSWORD` 中设置；留空则首次启动随机生成并打印在容器日志，登录后可自行修改。

7. **局域网出站代理开关**
   * 在「设置 → 代理」中填入局域网代理的 IP 与端口（支持 `http` / `socks5` / `socks5h` 与用户名密码），统一覆盖 JAVDB、JAV321 灾备、Cookie 登录、图片/剧照下载与在线试看。

---

## 🐳 NAS 快速部署

在 NAS 上新建部署目录（如 `/volume1/docker/jav-scraper`），放入 `Dockerfile`、`docker-compose.yml`、`requirements-web.txt` 与全部源码，按需编辑 `docker-compose.yml` 中的 `WEB_PASSWORD`：

```yaml
WEB_PASSWORD: ""            # 留空则首次启动随机生成密码并打印在容器日志
# WEB_PASSWORD: "你的密码"  # 或直接在此填写固定密码
```

然后启动：

```bash
docker compose up -d --build
```

浏览器访问 `http://<NAS 局域网 IP>:8080`。`WEB_PASSWORD` 留空时，首次启动的随机密码可用 `docker logs jav-scraper` 查看，登录后在「设置 → 安全」中修改；填写固定密码后，改密需修改 compose 并重启容器。

**飞牛 NAS 在线构建**：内置镜像代理 `docker.fnnas.com` 鉴权失效，拉取 `docker.io` 镜像会报 401 或卡住。`Dockerfile` 默认已改用 `docker.m.daocloud.io/library/python:3.12-slim-bookworm`，apt/pip 也走国内源；在部署目录执行 `sudo ./scripts/nas-build.sh` 即可自动实测可用镜像源、缓存基础镜像并完成在线构建启动，详见 [DEPLOY_NAS.md](DEPLOY_NAS.md)。

### 目录挂载与权限

| 容器路径 | 宿主机默认 | 用途 |
|---|---|---|
| `/config` | `./config` | 设置、Cookie、任务备份、日志、鉴权信息（可写） |
| `/media` | `./media` | 源影片目录（「撤销整理」需写回源目录，故默认可写；不需要撤销可加 `:ro`） |
| `/output` | `./output` | 整理落盘目标目录（**必须可写**） |

Web 端只显示挂载根下的**相对路径**，导入从目录树勾选，不支持填写 NAS 宿主机绝对路径。任务备份保存在 `/config/web_tasks.json`；容器重启后任务列表自动恢复，原「运行中」的任务重置为「等待中」待手动重试，不会自动续跑。

> 若整理落盘失败，请检查 `./output` 共享文件夹对容器运行用户的写权限（群晖/威联通可在 File Station 中为对应目录赋予写权限，或把 compose 挂载路径指向实际共享目录）。

#### 两种 compose 部署方式（二选一）

| 文件 | 适用场景 | 移动文件方式 |
|---|---|---|
| `docker-compose.yml`（默认） | 源目录与落盘目录不在同一父目录，或只想暴露两个目录给容器 | `/media`、`/output` 两个独立挂载，跨挂载移动为整文件复制后删源文件，大文件较慢 |
| `docker-compose.single-mount.yml`（单挂载版） | 源目录与落盘目录在同一块盘、同一个父目录下 | 只挂载共同父目录一次（`/data`），子目录间移动为同盘改名，瞬间完成 |

单挂载版用法：编辑 `docker-compose.single-mount.yml`，把父目录路径改成你的实际路径，按子目录名称修改 `JAV_SCRAPER_MEDIA_DIR` / `JAV_SCRAPER_OUTPUT_DIR`，然后启动：

```bash
docker compose -f docker-compose.single-mount.yml up -d --build
```

注意：单挂载版容器可看到父目录下的全部内容，介意的话把待刮削与落盘目录放到一个专用父目录下再挂载；若网页「设置」里保存过旧的输出目录路径，切换后确认输出目录为新子目录路径。

### 局域网代理开关

「设置 → 代理」中打开**启用局域网代理**，填写代理 IP 与端口，点「测试连接」通过后保存即生效。默认开启**严格模式**，代理异常时禁止自动降级直连。

⚠️ IP 请填**宿主机或代理程序所在设备的局域网 IP**（如 `192.168.1.10:10808`），不要填 `127.0.0.1`——在容器内它指向容器自身。本机 Docker Desktop 调试可用 `host.docker.internal`。同时确保代理程序允许局域网连接：v2rayN 的 HTTP 端口为 `10808`、SOCKS 端口为 `10809`，Clash 的 HTTP 端口为 `7890`、SOCKS 端口为 `7891`，协议须与端口对应；选择 SOCKS 协议时建议 `socks5h`。

---

## 📦 镜像构建与发布

* `linux/amd64` 优先，同时支持 `linux/arm64`；缺少 `curl_cffi` wheel 的架构会自动降级到标准 `requests`（TLS 指纹伪装随之关闭）。
* `.github/workflows/docker.yml` 在打 `v*` tag 时自动构建双架构镜像并推送到 GHCR，可直接 `docker pull ghcr.io/zihao518/jav-scraper-docker:latest`；国内 NAS 拉 GHCR 常超时，优先使用在线构建或 `scripts/nas-build.sh`。

---

## 🧪 单元测试

`tests/` 覆盖 javdb 解析层（HTML 结构快照）、番号提取、任务状态机、持久化原子写、代理严格模式、鉴权限流、路径穿越、Web API 等。安装 `pip install pytest` 后运行：

```bash
python3 -m pytest tests/ -v
```

解析层测试基于 `tests/fixtures/` 的页面快照——javdb 改版导致 selector 失效时，测试会先于线上暴露问题。

---

## 📄 开源协议

本项目基于 **[MIT License](LICENSE)** 协议开源。可免费用于个人本地娱乐或进行二次重构和优化。
