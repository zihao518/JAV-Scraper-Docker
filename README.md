# 🏷️ 基于swlfigo/jav-scraper的项目加入docker部署

<div align="center">
  <p><b>高性能、多线程异步 JAV 影片本地整理与元数据刮削利器</b></p>
  <p>
    <a href="#-开源协议"><img src="https://img.shields.io/badge/License-MIT-gold.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.9+-yellow.svg" alt="Python Version">
    <img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Windows%20%7C%20Linux-blue.svg" alt="Platforms">
  </p>
</div>

---

## 📷 软件截图

![JAV SCRAPER 界面截图](screenshot.png)

---

## 🚀 核心功能

1. **智能番号识别与清洗**：
   * **广告水印清洗**：自动识别并剔除文件名中含有的发布站网址、域名、水印前缀（如 `hhd800.com@`、`www.xxx.net` 等），还原纯净番号。
   * **中文字幕标识别**：智能提取数字后紧跟 `C` / `c` 的字幕标识（如 `CESD194C` -> `CESD-194`），并在 NFO 中写入中文字幕标签。
   * **自动规范格式**：自动将番号中的小写英文字母纠偏转化为规范的大写（如 `ipx-123` -> `IPX-123`）。

2. **多线程异步秒级刮削**：
   * **界面零卡顿**：网络请求和磁盘 I/O 均在独立的后台线程中执行，加载大图自动异步化，软件界面始终保持极速流畅响应。
   * **多源自愈与灾备降级**：首选 JAVDB 刮削，若网络超时、风控 403 阻断或无匹配影片，程序会自动降级切换至 `JAV321` 发起直连灾备抓取，实现无感自愈。

3. **一键物理整理落盘**：
   * **主演二级归档**：提取演员列表的第一位作为首选主演（若无则归入“未知演员”），按照 `保存目标路径/首选主演/[番号] 标题/` 的树状二级目录进行物理移动归档。
   * **跨磁盘/外接盘兼容**：自动绕开跨挂载分区、外接盘（如 exFAT/NTFS 格式）在移动文件时由于 POSIX 权限写入被拒导致的报错，优先使用 `rename`，失败时平滑降级为物理数据流拷贝与源文件抹除组合，确保外接盘整理坚如磐石。

4. **Emby / Jellyfin 兼容元数据**：
   * 自动生成标准的 Emby/Jellyfin 兼容 `.nfo` 元数据 XML 文件。
   * 自动下载 `poster.jpg` 封面，并开启 8 线程高并发下载剧照样品（Sample Photos）至 `extrafanart/` 目录。

5. **极致便捷的交互设计**：
   * **双击自动重刮**：可直接在表格中双击番号进行手动修改，按下回车保存后，后台将立刻自动拉起二次异步刮削。
   * **0 毫秒图片缓存**：部署高性能内存缓存系统，缩放好的本地/网络海报和剧照一次加载后永久缓存，上下切换行时 **0 毫秒秒开** 呈现，绝无重复读取和昂贵的 CPU 缩放计算开销。
   * **一键重试失败任务**：对于因网络抖动、磁盘占用等偶发报错的任务，点击 **“重试失败”** 按钮即可一键将其重归队列并重新投递执行。
   * **文件夹智能安全清理**：移动整理完成后，自动检测已空的原父文件夹，并在确保非系统敏感目录前提下，单次询问并一键安全清理残留空目录（忽略 `.DS_Store` 等隐藏文件）。

---

## 🐳 NAS Docker 部署（Web 版）

Web 版与桌面版共用同一套刮削/整理核心（`core/`、`lib/`、`helpers/`），保留上述全部功能，界面改为浏览器访问，并新增局域网出站代理开关。桌面版（`python main.py`、Windows/macOS 安装包）继续可用。

> 📘 **完整 NAS 部署教程（含离线部署包说明、目录权限、v2rayN/Clash 代理配置与故障排查）见 [DEPLOY_NAS.md](DEPLOY_NAS.md)；Web 界面操作指南见 [USAGE.md](USAGE.md)。**

### 1. 快速启动

在 NAS 上新建目录（如 `/volume1/docker/jav-scraper`），把 `Dockerfile`、`docker-compose.yml`、`requirements-web.txt` 与源码放进去，按需编辑 `docker-compose.yml` 中的 `WEB_PASSWORD`：

```yaml
WEB_PASSWORD: ""            # 留空则首次启动随机生成密码并打印在容器日志
# WEB_PASSWORD: "你的密码"  # 或直接在此填写固定密码
```

然后启动：

```bash
docker compose up -d --build
```

浏览器访问 `http://<NAS 局域网 IP>:8080`。`WEB_PASSWORD` 留空时，首次启动会随机生成密码并打印在容器日志（`docker logs jav-scraper`），登录后在「设置 → 安全」中修改；若填写了固定密码，此后改密需修改 compose 并重启容器。

### 2. 目录挂载与权限

| 容器路径 | 宿主机默认 | 用途 |
|---|---|---|
| `/config` | `./config` | 设置、Cookie、任务备份、日志、鉴权信息（可写） |
| `/media` | `./media` | 源影片目录（「撤销整理」需写回源目录，故默认可写；若不需要撤销可加 `:ro`） |
| `/output` | `./output` | 整理落盘目标目录（**必须可写**） |

Web 端只显示挂载根下的**相对路径**，导入改为「从挂载目录浏览并勾选文件/目录」，不再依赖桌面拖放与系统文件对话框。容器内的任务备份保存在 `/config/web_tasks.json`，与桌面端 `settings_backup.json`/`tasks_backup.json` 完全隔离，不会混用宿主机绝对路径。

> NAS 上若出现整理落盘失败，请检查 `./output` 共享文件夹对容器运行用户的写权限（群晖/威联通可在 File Station 中为对应目录赋予 `Everyone` 写权限，或把 compose 中目录指向实际共享路径）。

### 3. 局域网代理开关

「设置 → 代理」中打开**启用局域网代理**，填写代理的 IP 与端口（可选 `http`/`socks5` 协议与用户名密码），点击「测试连接」后保存即生效。容器内的 JAVDB、JAV321 灾备、Cookie 登录、图片/剧照下载与在线试看均统一经该代理出网；默认开启**严格模式**，代理异常时禁止自动降级直连，避免代理开关失效或暴露真实出口 IP。

⚠️ 这里的 IP 请填**宿主机在局域网中的 IP**（如 `192.168.1.10:7890`），不要填 `127.0.0.1`——在容器内它指向容器自己。本机用 Docker Desktop 调试时也可填 `host.docker.internal`。同时确保宿主机上的代理程序允许局域网连接（Clash 开启「允许局域网连接」；v2rayN 开启「允许来自局域网的连接」，其 HTTP 端口为 `10808`、SOCKS 端口为 `10809`，协议需与端口对应）。选择 `socks5` 协议时，请使用 `socks5h` 以由代理服务器解析域名。

### 4. 其他说明

- **实时进度**：通过 SSE 推送，容器重启后恢复任务列表，运行中的任务重置为「等待中」待手动重试，不自动续跑。
- **在线试看**：与主界面同源鉴权，访问 `/player/?code=<番号>`；HLS.js 已本地化，无需外网 CDN。
- **架构**：`linux/amd64` 优先，同时支持 `linux/arm64`；缺少 `curl_cffi` wheel 的架构会自动降级到标准 `requests`（TLS 指纹伪装能力随之关闭）。
- **飞牛 NAS 报 401**：内置镜像代理 `docker.fnnas.com` 鉴权失效会导致拉取任何 `python:*` 基础镜像失败。本仓库 `Dockerfile` 默认已改用实测可用的 `docker.1ms.run/library/python:3.12-slim-bookworm`，飞牛上无需额外配置即可在线构建（若仍报 `docker.io/library/python` 说明部署目录还是旧文件，重新解压覆盖即可）；也可用 `jav-scraper-image.tar` + `docker-compose.offline.yml` 离线导入，详见 [DEPLOY_NAS.md](DEPLOY_NAS.md)。
- **镜像发布**：打 `v*` tag 时，`.github/workflows/docker.yml` 会自动构建双架构镜像并推送到 GHCR；NAS 也可直接 `docker pull ghcr.io/zihao518/jav-scraper-docker:latest`。

---

## 📦 多版本 GUI 支持

本软件提供两种版本以适配不同用户的需求：

### 1. Python 开发版 (跨平台)
* **适用平台**：macOS、Windows、Linux
* **运行方式**：安装 Python 3.9+ 环境和依赖库后，在终端中直接运行入口脚本：
  ```bash
  python3 main.py
  ```
* **特点**：适合开发者与高级用户，方便随时进行二次重构和功能扩展。

### 2. macOS 独立运行版 (免安装 DMG)
* **适用平台**：Apple Silicon / Intel macOS 12+
* **获取方式**：到 [Releases](https://github.com/sangokvip/JAV-Scraper/releases) 下载对应芯片的 DMG：Apple Silicon 选 `_macOS_arm64.dmg`，Intel 选 `_macOS_x86_64.dmg`。双击打开后拖入“应用程序”文件夹即可使用。
* **特点**：**无需配置 Python 环境，零依赖，双击即用**。已在打包中配置了 CFBundle 描述信息，完美适配 macOS 隐私权限管理（支持文档、下载、桌面、网络共享卷/NAS 和移动硬盘的物理访问）。

### 3. Windows 独立运行版 (.exe，免安装绿色版)
* **适用平台**：Windows 10 / 11（64 位）
* **获取方式**：到本仓库的 [Releases](https://github.com/sangokvip/JAV-Scraper/releases) 页面下载 `JAV_SCRAPER_v<版本>_windows_x64.zip`，解压后双击 `JAV SCRAPER.exe` 即可，**无需安装 Python**。
* **首次运行提示**：程序未做代码签名，SmartScreen 可能弹出「Windows 已保护你的电脑」，点击「更多信息 → 仍要运行」即可。
* **数据目录**：设置、任务备份、日志保存在 `%APPDATA%\JAV SCRAPER\`（日志在其下 `logs\app.log`，反馈问题时可附上）。

---

## 🛠 快速开始 (Python 版本)

### 1. 安装依赖
确保您的系统已安装 Python 3.9+。在终端中运行以下命令安装必要的 GUI 框架和网络组件：
```bash
pip install -r requirements.txt
```

### 2. 启动应用
在项目根目录下直接运行主入口脚本：
```bash
python3 main.py
```

### 3. 一分钟上手指南
1. **设定目标路径**：点击左下角 **“浏览并选择路径...”** 选定您希望归档到的硬盘根目录（软件会自动记住选择，下次打开无需重复设定）。
2. **填入 Cookie (可选)**：如果您有 JAVDB 账号，可直接粘贴 Cookie 字符串并点击 **“保存”**。输入框内容会在输入时自动静默持久化。
3. **导入视频**：
   * **方法 A**：将任意视频文件或包含视频的文件夹，直接鼠标拖入中部的虚线金边提示区。
   * **方法 B**：点击虚线提示区任一处，在弹出的文件浏览器中多选视频导入。
   * **方法 C (虚拟刮削)**：点击 **“手动输入番号...”** 直接添加无视频的虚拟任务，仅刮削元数据、海报与剧照样品。
4. **即时刮削与编辑**：
   * 导入视频后，后台会自动识别号码并在后台线程池中**自动拉起多线程刮削**，秒级呈现场景细节。
   * 若提取不准确，可直接双击番号列，修改完成后按下回车，程序会**立刻自动为您拉起二次多线程刮削**。
5. **一键整理落盘**：
   * 点击底部醒目的金色 **“执行整理落盘”** 按钮，开始重命名、移动并生成本地 `.nfo` 和图片。
   * 整理成功后，点击列表行，右下角将自适应回显其**整理后物理绝对路径**，方便快速定位和欣赏。
6. **重试失败**：
   * 若个别任务因网络波动等原因报错，点击控制栏的 **“重试失败”** 按钮即可一键重新投递执行！

---

## 📦 编译与打包

### 云端自动构建（推荐，三平台一次出包）

仓库内置 [`.github/workflows/build.yml`](.github/workflows/build.yml)，会并行产出：

| 产物 | 运行器 |
|---|---|
| `JAV_SCRAPER_v<版本>_windows_x64.zip` | windows-latest |
| `JAV_SCRAPER_v<版本>_macOS_arm64.dmg`（Apple Silicon） | macos-15 |
| `JAV_SCRAPER_v<版本>_macOS_x86_64.dmg`（Intel） | macos-15-intel |

每个平台都会先跑单元测试，再打包并冒烟启动一次。触发方式：
* **发版**：修改 `config.py` 里的 `APP_VERSION` 后推送 tag，三个包全部成功后自动创建 Release 并附上：
  ```bash
  git tag v2.3.2 && git push origin v2.3.2
  ```
* **试构建**：GitHub 的 **Actions → Build → Run workflow**，产物在该次运行的 **Artifacts** 里；Pull Request 也会自动构建。

### macOS 本机打包 (生成 DMG)
在 macOS 本地终端运行以下命令：
1. **编译应用**：
   ```bash
   bash build_mac.sh
   ```
   该脚本会自动转换生成 `.icns` 图标并在 `dist/` 目录下生成 `JAV SCRAPER.app` 应用程序。
2. **制作 DMG 安装包**：
   ```bash
   bash build_dmg.sh
   ```
   打包成功后，可在 **`dist/`** 目录下获取 **`JAV_SCRAPER_macOS.dmg`** 映像文件（可用环境变量 `DMG_NAME` 改名）。本机只能打出当前 CPU 架构的包。

### Windows 本机打包
在 Windows 上安装 Python 3.10 ~ 3.12（64 位，勾选 Add to PATH）后，双击或在终端运行：
```bat
build_win.bat
```
脚本会自动安装依赖与 PyInstaller，生成图标，按 [`JAV_SCRAPER_win.spec`](JAV_SCRAPER_win.spec) 打包到 `dist\JAV SCRAPER\`，并压缩出同名 zip。exe 的「属性 → 详细信息」中会显示与 `config.APP_VERSION` 一致的版本号。

---

## 🧪 开发者单元测试

`tests/` 覆盖 javdb 解析层（HTML 结构快照）、番号提取、任务状态机、持久化原子写、限速器与磁盘缓存。安装 `pip install pytest` 后运行：
```bash
python3 -m pytest tests/ -v
```
解析层测试基于 `tests/fixtures/` 的页面结构快照——javdb 改版导致 selector 失效时，测试会先于线上报错暴露问题。

---

## 📄 开源协议

本项目基于 **[MIT License](LICENSE)** 协议开源。可免费用于个人本地娱乐或进行二次重构和优化。
