# miclub-checkin-solver

> 自建的小米社区签到**验证码求解 + 中继服务**：把「极验点选（`t=7`）识别、中国大陆出口代理调度、无头浏览器走真实验证页并换签到 token」封装成 HTTP 接口，供 [xiaomi-community-auto](https://github.com/Vardven/xiaomi-community-auto)（独立仓库，CC BY-NC-SA 4.0）或任意调用方通过 HTTP 调用。

![License](https://img.shields.io/badge/license-AGPL--3.0-blue) ![Python](https://img.shields.io/badge/python-3.12-3776AB) ![Node](https://img.shields.io/badge/node-%E2%89%A520-339933) ![Ubuntu](https://img.shields.io/badge/Ubuntu-24.04-E95420)

> ⚠️ **非商用 / 学习用途**：核心识别依赖的 `bili_ticket_gt_python` 作者明确禁止商业用途，详见文末[「第三方组件与许可证」](#第三方组件与许可证)。

![整体架构](docs/images/architecture.svg)

## 核心特性

- 🧩 **面板 / 内核分离**：`host_app.py` 常驻（网关 + 管理面板 + 日志 + 订阅），求解代码按版本放在 `kernels/<版本>/` 里以子进程调用；**切换内核不用重启服务**。
- 🔄 **3 个版本槽位**：`上一版（可回滚）/ 当前（激活）/ 下一版（可更新）`；装新版本不自动启用，随时可更新或回滚，多余版本自动清理。
- 🖥️ **自带 Web 管理面板**：概览、内核版本、代理节点、代理订阅、打码日志、设置、关于 7 个页面。
- 🌏 **只用你自己的大陆出口**：不内置任何代理来源、订阅或节点；出口来自 `custom_proxies.txt`、你的代理订阅，或仓库自带的[手机出口 App](#手机出口-app可选)（一台闲置 Android 手机就能当大陆出口）。
- 🎯 **两阶段识别**：无头 Chromium 走真实验证页 + [bili_ticket_gt_python](https://github.com/Amorter/biliTicker_gt) 点选识别；`/solve` 可单独返回识别出的点击坐标。
- 🪶 **一行安装**：Ubuntu 24.04 上自动装依赖、初始化、systemd 开机自启，并输出面板地址与令牌。

## 一览：它是怎么工作的

![一次求解流程](docs/images/flow.svg)

- 目标站点按**出口 IP** 决定验证类型：**中国大陆出口**才会拿到 `t=7`（极验点选）；境外出口（如 Cloudflare Worker）拿到的是 `t=4`（reCAPTCHA Enterprise）。所以必须经大陆出口申请挑战并完成验证。
- 本项目**不内置任何代理来源或代理节点**：没有添加任何节点时求解必然失败，请先到面板「代理节点 / 代理订阅」添加自己的节点。
- 网关对每个请求按 `config/active_kernel.json` 解析激活版本，再以子进程执行内核；重试、降权、日志都在网关层完成。

<details>
<summary><b>一次 /xiaomi/checkin-token 的内部步骤（点开）</b></summary>

1. `host_app.py` 校验 `X-Auth-Token`，解析激活内核，按代理池选出可用出口（偏好最近成功的节点，临时标记坏节点）。
2. 子进程 `run_checkin.mjs`：用 `curl` 经该 SOCKS5 出口申请挑战数据，确认返回类型为 `t=7`。
3. 同一个出口启动无头 Chromium 打开真实验证页，等待验证码控件与图标加载。
4. `key.py` 调用 ClickPy 模型识别图标，输出点击坐标序列。
5. 浏览器按坐标逐个点击并提交，监听验证响应。
6. 拿到 token 即返回；本轮失败则在预算内换出口 / 重跑（每轮默认最长 70 秒、页面与控件等待留有余量；总时长受请求参数 `timeoutMs` 限制）。
7. `/solve` 只复用第 4 步的坐标识别（不启动浏览器）。

</details>

## 快速开始

在 **Ubuntu 24.04** 服务器（root 账号）上复制下面一行并回车（中途逐项询问，直接回车用默认值）：

```bash
curl -fsSL https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/main/install.sh | bash
```

没有 curl 或访问 GitHub 不稳定时用 wget 版本：

```bash
wget -qO- https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/main/install.sh | bash
```

不是 root 账号就在前面加 `sudo`。脚本会依次完成：安装系统依赖（Python 3.12、Node 20 等）→ 下载程序到 `/opt/miclub-checkin-solver` → 安装一个内核版本 → 创建 venv 并安装 Python / Node 依赖与 Playwright Chromium → 写入 `.env` → 配置 systemd 开机自启并启动 → 输出**面板地址**、`SOLVER_TOKEN` 以及 Worker 侧要填的 `CAPTCHA_PROVIDER` / `CAPTCHA_API_BASE` / `CAPTCHA_API_KEY`。

<details>
<summary><b>安装询问项 / 非交互环境变量（点开）</b></summary>

| 询问 | 默认值 | 说明 |
|---|---|---|
| 安装目录 | `/opt/miclub-checkin-solver` | 已有安装会被识别为升级，保留 `.env`、`models/`、代理池、日志、已装内核与激活版本 |
| 服务端口 | `8880` | 会检查端口是否被占用 |
| 访问令牌 `SOLVER_TOKEN` | 随机 64 位 hex | 自定义则输入 16 位以上字符串 |
| 配置 systemd 开机自启并启动 | `Y` | 没有 systemd 的环境会跳过 |
| 现在预热中国代理池（约 3~8 分钟） | `N` | 选 N 则首次调用 `/xiaomi/checkin-token` 时自动刷新 |

非交互场景可用环境变量跳过询问：`INSTALL_DIR`、`PORT`、`SOLVER_TOKEN`、`ENABLE_SYSTEMD=y|n`、`PREWARM_PROXY=y|n`、`BRANCH`、`NODE_VERSION`。

</details>

## 管理面板（已并入 xiaomi-community-auto）

本仓库**不再自带前端页面**（`static/` 已删除）。所有管理动作都在
`xiaomi-community-auto` 面板的「求解服务」页里：看状态、登记/探活出口、拉取与激活内核、
刷新代理、改订阅、试跑换 token。

auto 服务端通过 `/api/solver/admin/*` 转发到本服务的 `/api/*`，`SOLVER_TOKEN` 只存在于
auto 的服务端，浏览器拿不到。本服务的 `/api/*` 仍然保留，脚本可以直接调。

## /v1 协议（auto 面板用的就是它）

统一信封：`{"ok":true,"data":{...}}` / `{"ok":false,"error":{"code","message","detail"}}`，
认证头 `X-Auth-Token: <SOLVER_TOKEN>`。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/v1/health` | 内核 / 出口 / 作业队列概况 |
| GET | `/v1/egress` | 出口列表 |
| POST | `/v1/egress/register` | 登记出口 `{name,endpoint,kind,ttlSec}` |
| POST | `/v1/egress/probe` | 探活（全部或 `{name}`） |
| DELETE | `/v1/egress/{name}` | 注销出口 |
| POST | `/v1/jobs` | 提交作业 `{type,params}`（可带 `Idempotency-Key`） |
| GET | `/v1/jobs/{id}` | 查作业状态 |
| DELETE | `/v1/jobs/{id}` | 取消作业 |

作业类型：`xiaomi.checkin-token`、`egress.probe`、`egress.refresh`。
错误码：`E_NO_EGRESS` / `E_EGRESS_FAIL` / `E_KERNEL` / `E_CAPTCHA_TYPE` / `E_TIMEOUT` / `E_AUTH`。

**手机出口自动发现**：手机出口 App 的 SSH 反向隧道落在 `127.0.0.1:10808` 时，
求解端每 60 秒自动探活并登记成 `auto:127.0.0.1:10808`，手机端不需要改任何代码、
也不用把令牌打进 APK。端口不同就设环境变量 `PHONE_EGRESS=127.0.0.1:10808,...`。

## 管理面板

安装结束会输出面板地址，例如 `http://<SERVER_IP>:8880/`；用安装时输出的 `SOLVER_TOKEN` 登录（令牌换成 HttpOnly 签名 cookie，页面不回显明文）。

![面板 - 概览](docs/images/panel-overview.png)

- **概览**：今日求解次数 / 成功率 / 平均耗时、当前内核、代理池摘要、最近求解记录。
- **内核版本**：3 个版本槽位、启用 / 回滚 / 更新、从 GitHub 分支安装新版本、按版本专属参数。
- **代理节点**：自定义节点增删改、代理池状态表（来源 / 最近成功 / 临时降权）、立即刷新。
- **代理订阅**：订阅 URL 增删改、拉取间隔、上次拉取时间 / 节点数 / 失败原因、手动拉取、节点预览。
- **打码日志**：求解记录 / 服务日志 / 代理日志，关键字与结果筛选、实时跟随（SSE）、下载、清空。
- **设置**：访问安全（对外开放 / 仅本机 / IP 白名单）、当前内核参数。
- **关于**：版本、许可证与源码链接。

<details>
<summary><b>更多面板截图（内核版本 / 代理节点 / 打码日志 / 设置）</b></summary>

![内核版本](docs/images/panel-kernels.png)
![代理节点](docs/images/panel-proxies.png)
![打码日志](docs/images/panel-logs.png)
![设置](docs/images/panel-settings.png)

</details>

<details>
<summary><b>面板 API 一览（均需鉴权：cookie 或 <code>X-Auth-Token</code>）</b></summary>

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/status`、`/api/metrics` | 内核状态、成功率 / 耗时趋势、代理池 |
| GET / POST | `/api/settings` | 读 / 写安全设置（`securityMode` / `ipWhitelist`） |
| GET | `/api/kernels` | 3 个版本槽位、已装版本列表与激活版本 |
| POST | `/api/kernels/activate` | `{version}` 热切换 / 回滚 / 更新 |
| POST | `/api/kernels/install` | `{branch}` 从 GitHub 拉取该分支内核装成新版本（默认不激活） |
| GET / POST | `/api/kernels/<版本>/params` | 读写该版本专属参数 |
| DELETE | `/api/kernels/<版本>` | 删除非激活版本 |
| GET | `/api/proxies`、`/api/proxies/custom` | 代理池状态 / 自定义节点原文 |
| POST | `/api/proxies/custom` | `{text}` 覆盖保存自定义节点 |
| POST | `/api/proxies/refresh` | 立即刷新代理池 |
| GET | `/api/subscriptions` | 订阅列表、间隔、缓存节点 |
| POST | `/api/subscriptions`、`/api/subscriptions/interval`、`/api/subscriptions/pull` | 新增订阅 / 设置周期 / 拉取全部 |
| POST | `/api/subscriptions/<id>/refresh`、`/api/subscriptions/<id>/toggle` | 单项拉取 / 启停 |
| DELETE | `/api/subscriptions/<id>` | 删除订阅 |
| GET | `/api/logs?type=&q=&result=`、`/api/logs/runs` | 日志查询（runs / service / proxy） |
| GET | `/api/logs/stream?type=`、`/api/logs/download?type=` | SSE 实时跟随 / 下载 |
| DELETE | `/api/logs?type=` | 清空该类日志 |
| POST | `/api/login`、`/api/logout` | 令牌换 cookie / 退出 |

</details>

## 内核版本与热切换

![内核 3 槽位](docs/images/kernel-slots.svg)

- 版本目录名 `<分支>-<内核文件内容 sha256 前 8 位>`；同内容重复安装不会产生多余版本。
- **只保留 3 个槽位**：装新版本成为 `next`（替换旧 `next`）；激活 `next` 时旧 `current` 变成 `previous`；回滚 `previous` 时与 `current` 互换，随时可再更新或回滚；多余版本自动清理。
- 切换 / 激活 / 回滚**不重启服务**：新请求按 `config/active_kernel.json` 指针立即使用新版本，在途请求仍用原版本。
- 拿新版本的两种方式（都不自动激活）：① 面板「内核版本」填分支名点「检查并安装新内核」；② 再次运行一行安装命令。
- 内核目录自包含 `run_checkin.mjs`、`key.py`、`kernel_solve.py`、`refresh_proxies.py` 与 `kernel.json`；跨版本共享 `config/`、`cn_proxies.txt`、`custom_proxies.txt`、`logs/`、`models/`、`node_modules/`（版本目录内用软链）。
- 版本专属参数（config / data 超时、并发数、订阅抽样上限、公共 k 值、自定义节点文本等）按版本隔离，由网关启动子进程时注入；优先级：**面板参数 > `.env` > 代码默认值**，改动即时生效。

## 接口

所有 `POST` 接口需请求头 `X-Auth-Token: <SOLVER_TOKEN>`（即 `.env` 里的 `SOLVER_TOKEN`），错误令牌返回 HTTP 401：

| 方法 | 路径 | 请求体（JSON） | 返回 |
|---|---|---|---|
| GET | `/health` | - | `{ok, warm, proxies, activeVersion}`（无需鉴权） |
| POST | `/solve` | `{gt, challenge, pageUrl?, userAgent?}` | `{success, type, challenge, validate, seccode, elapsed_ms}` |
| POST | `/xiaomi/checkin-token` | `{k?, locale?, timeoutMs?}` | 成功 `{success:true, token, proxy, elapsedMs}`；失败 `{success:false, error, tried:[{proxy,error,ms}]}` |

```bash
# 健康检查
curl http://<SERVER_IP>:8880/health

# 换签到 token（timeoutMs 可选，默认 85000，服务端限制 20s~100s）
curl -X POST "http://<SERVER_IP>:8880/xiaomi/checkin-token" \
  -H "content-type: application/json" \
  -H "X-Auth-Token: $SOLVER_TOKEN" \
  -d '{"locale":"zh_CN","timeoutMs":85000}'
```

<details>
<summary><b>在 Cloudflare Workers 中调用（不能直接请求纯 IP）</b></summary>

Workers 的 `fetch()` **不允许直接请求纯 IP**（会返回 `403 error code: 1003`），`CAPTCHA_API_BASE` 必须填解析到服务器 IP 的域名，例如：

- `http://<SERVER_IP>.sslip.io:8880`（sslip.io 通配 DNS，把 IP 写进主机名，无需自己配 DNS）
- 或自己的域名加一条 A 记录指向服务器，再用 `http://solver.example.com:8880`

并确保该地址在 Cloudflare 支持的端口（`8880` 可用）上。Worker 侧配置（放 Cloudflare 面板 Variables and Secrets，不要提交进仓库）：

```
CAPTCHA_PROVIDER = selfhosted
CAPTCHA_API_BASE = http://<SERVER_IP>.sslip.io:8880
CAPTCHA_API_KEY  = <与 SOLVER_TOKEN 相同的随机令牌>
```

</details>

## 代理出口（必须自己添加）

本项目**不内置任何代理来源、订阅链接或节点**，作者也不提供代理，程序不会抓取公开代理列表。出口池只来自：

1. **自定义节点** `custom_proxies.txt`（每行一个 `host:port`，支持 `socks5://` 前缀与 `#` 注释）。
2. **代理订阅**：在面板「代理订阅」添加你自己的订阅链接，拉取到的节点经筛查验证后才会入池。
3. **手机出口 App**（可选）：用一台闲置大陆 Android 手机当出口，见下图与 [`android-exit/README.md`](android-exit/README.md)。

### 手机出口 App（可选）

![手机出口 App 方案](docs/images/phone-exit.svg)

<details>
<summary><b>手机出口 App 使用要点（构建 / 使用 / 保活）</b></summary>

不想买租大陆服务器、也没有大陆节点时，可用闲置大陆 Android 手机（arm64）：仓库自带 `android-exit/` 源码，可构建出**单 App 自包含**的「签到出口」（内置 OpenSSH + microsocks + 依赖库，不需要 Termux），手机把自身网络经 SSH 反向隧道映射为服务器上的 `127.0.0.1:10808`。

```bash
# 需要 JDK 17 + Android build-tools 34 + android.jar；首次构建会在 build/ 下生成签名密钥
EXIT_HOST=<SERVER_IP> EXIT_KEY_FILE=~/.ssh/exit_ed25519 bash android-exit/build_app.sh
adb install -r android-exit/build/exit.apk
```

- `EXIT_KEY_FILE` 是已加入服务器 `root` 的 `~/.ssh/authorized_keys` 的**专用 ed25519 私钥**；服务器地址与私钥只在构建时注入 APK，仓库不含真实 IP / 私钥 / 已签名 APK。
- 手机打开 App 点「开启出口」，通知栏出现常驻通知（含「关闭」按钮），状态变绿即已开启；服务器上确认 `ss -lntp | grep 10808`，再把 `127.0.0.1:10808` 写进 `custom_proxies.txt`（或面板「代理节点」）并刷新代理池。
- 锁屏 / 切后台保持在线，换网络（WiFi ↔ 流量）自动重连；重启或强停后需重新打开 App 点一次开启。
- 手机不要开全局 VPN / 代理类 App，否则出口 IP 被改成境外，拿不到 `t=7`。小米 / 澎湃 OS 需允许自启动、省电策略「无限制」，详见 [`android-exit/README.md`](android-exit/README.md)。

</details>

<details>
<summary><b>自定义节点 / 代理订阅 / 节点验证规则（详细）</b></summary>

**自定义节点**

```bash
cp custom_proxies.txt.example custom_proxies.txt   # 手动部署时
vim /opt/miclub-checkin-solver/custom_proxies.txt
```

```
# 每行一个 host:port，支持 socks5:// 前缀、空行与 # 注释
1.2.3.4:1080
socks5://5.6.7.8:2000
```

- 只支持**无认证**的 SOCKS5（Playwright 侧无法透传用户名密码）；节点必须是大陆出口，否则拿不到 `t=7`。
- 每次刷新时自定义节点**优先做完整验证**（`reCAPTCHA=false` 且 `t=7`），通过的排在代理池最前面；本轮没通过的也会**保底写入** `cn_proxies.txt`，失效节点靠临时降权机制处理。
- Docker / 不想编辑文件时可在 `.env` 写 `CUSTOM_PROXIES=1.2.3.4:1080,5.6.7.8:2000`，与文件合并去重。
- 也可在面板「代理节点」页编辑、查看代理池状态（来源 / 最近成功 / 临时降权）并立即刷新；改完无需重启。

**代理订阅**

- 面板「代理订阅」添加**你自己的**订阅 URL，拉取间隔默认 30 分钟，可手动立即拉取、启停与删除。仓库与安装脚本不预置任何订阅链接。
- 支持纯文本 `ip:port`、Clash YAML（`server` + `port`）、base64 三种格式；拉取后写入 `config/subscription_nodes.txt`，仅作为激活内核 `refresh_proxies.py` 的**筛查候选**（不保底入池，仍需通过 `reCAPTCHA=false` 且 `t=7` 验证）。
- 仅允许 http/https 公网地址：10 秒超时、2MB 上限、禁止重定向与内网 / 环回 / 保留地址（防 SSRF），解析结果也会过滤内网 IP。
- 订阅配置存 `config/subscriptions.json`（含每个订阅上次拉取时间、节点数、失败原因）。

</details>

## 安装与运行

**环境要求**：Linux x86_64，**Ubuntu 24.04** 或同等环境（`bili_ticket_gt_python==0.3.3` 的 wheel 为 `cp312-manylinux_2_38`，需要 Python 3.12 + glibc >= 2.38）；Node.js >= 20；首次运行需联网下载依赖、Chromium 和模型权重（约 66MB，自动下载到 `models/`）。

<details>
<summary><b>手动部署（systemd / 裸机）</b></summary>

```bash
sudo apt-get update && sudo apt-get install -y python3 python3-venv curl xz-utils
# 安装 Node 20（按需替换版本）
curl -fsSL https://nodejs.org/dist/v20.18.0/node-v20.18.0-linux-x64.tar.xz | sudo tar -xJ -C /usr/local --strip-components=1

git clone <本仓库地址> && cd miclub-checkin-solver
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
npm ci
npx playwright install --with-deps chromium

cp .env.example .env
sed -i "s/^SOLVER_TOKEN=.*/SOLVER_TOKEN=$(openssl rand -hex 32)/" .env
python -u host_app.py
```

> 首次请求 `/xiaomi/checkin-token` 会自动验证一次你已添加的节点（耗时取决于节点数量），期间接口可能返回失败提示；**尚未添加任何节点时求解会失败**。

systemd 单元示例（`WorkingDirectory` 必须是仓库根目录，模型会下载到其下的 `models/`）：

```ini
[Unit]
Description=miclub-checkin-solver
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/miclub-checkin-solver
EnvironmentFile=/opt/miclub-checkin-solver/.env
ExecStart=/opt/miclub-checkin-solver/.venv/bin/python -u host_app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

</details>

<details>
<summary><b>Docker Compose</b></summary>

```bash
cp .env.example .env   # 修改 SOLVER_TOKEN
docker compose up -d --build
```

镜像基于 `ubuntu:24.04`，会安装 Python 3.12、Node 20 和 Playwright Chromium 依赖；`models/` 和 `logs/` 挂载到宿主机。Docker 场景下自定义节点写在 `.env` 的 `CUSTOM_PROXIES` 里即可（无需挂文件）。

</details>

## 配置

<details>
<summary><b>环境变量与安全设置（点开完整表）</b></summary>

面板「内核版本 → 版本专属参数」里的设置由网关在启动内核子进程时注入环境变量，**优先于 `.env` 里的同名变量；`.env` 又优先于代码默认值**，按版本隔离，参数改动即时生效。

| 环境变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `SOLVER_TOKEN` | 是 | - | API 访问令牌（`X-Auth-Token`）；也可写在同目录 `.env` |
| `PORT` | 否 | `8880` | HTTP 监听端口 |
| `NODE_BIN` | 否 | `node` | Node 可执行文件路径 |
| `PYTHON_BIN` | 否 | 当前解释器 | 调内核目录里 `key.py` / `kernel_solve.py` / `refresh_proxies.py` 用的 Python |
| `PROXY_LOG` | 否 | `logs/cn_proxies.log` | 代理刷新日志 |
| `XIAOMI_K` | 否 | 公共 k 值 | 小米验证公共参数（不是密钥） |
| `CUSTOM_PROXIES` | 否 | 空 | 自定义节点，逗号 / 空格 / 分号分隔；与 `custom_proxies.txt` 合并生效 |
| `CUSTOM_PROXIES_FILE` | 否 | `custom_proxies.txt` | 自定义节点文件路径 |
| `CONFIG_TIMEOUT_SEC` | 否 | `15` | 验证挑战 config 的超时（秒）；代理普遍较慢，不建议低于 12 |
| `DATA_TIMEOUT_SEC` | 否 | `15` | 验证挑战 data 的超时（秒） |
| `CN_CHECK_WORKERS` / `DATA_CHECK_WORKERS` | 否 | `16` / `8` | 订阅节点 config / data 阶段并发数 |
| `SAMPLE_SIZE` | 否 | `900` | 订阅节点每轮参与筛查的上限，防止大订阅拖慢整轮 |

面板「设置」页还能改**访问安全**：`securityMode`（`all` 对外开放 / `localhost` 仅本机 / `whitelist` IP 白名单）与 `ipWhitelist`，存 `config/settings.json`。它**只限制管理面板与 `/api/` 管理接口**，两个求解接口不受影响；本机 `127.0.0.1` 始终允许。公网部署建议「仅本机 + SSH 隧道」或反向代理 + HTTPS。

</details>

## 安全提示

- `SOLVER_TOKEN` 是唯一鉴权凭据，请用 32 字节以上随机串；不要提交 `.env`、不要发到公开场合。
- 服务不要直接暴露给不受信任的第三方（既有资源滥用风险，也有 AGPL 第 13 条对网络用户的源码提供义务）。
- **服务器 IP 不要写进仓库 / README**，示例一律用 `<SERVER_IP>` 占位。
- 建议限制来源 IP（如仅允许 Cloudflare 出口或你的 Worker），或前面加反向代理做限流。
- 运行时敏感文件（均已 `.gitignore`，**不要提交**）：`cn_proxies.txt`、`custom_proxies.txt`、`config/`（`active_kernel.json`、`settings.json`、`subscriptions.json`、`subscription_nodes.txt`、`kernels/*.json`）、`logs/`、`models/`、`.env`。

<details>
<summary><b>目录结构（仓库 & 安装后运行时）</b></summary>

```
miclub-checkin-solver/
├── LICENSE                  # AGPL-3.0 全文
├── README.md
├── .env.example             # 环境变量模板
├── .gitignore
├── requirements.txt         # Python 依赖
├── package.json / package-lock.json
├── host_app.py              # 薄启动器（import gateway.server 后起线程）
├── gateway/                 # 网关：/v1/* 协议 + /api/* 管理接口 + 作业队列 + 出口池
├── kernels.py               # 内核注册表、3 版本槽位、按版本参数、全局设置、子进程环境
├── subscriptions.py         # 代理订阅拉取/解析/缓存/周期任务（SSRF 防护）
├── kernel_solve.py          # /solve 的一次性内核（复制到各版本目录）
├── key.py                   # 调 ClickPy 算图标点击坐标（内核文件）
├── run_checkin.mjs          # 无头 Chromium 走验证页并换 token（内核文件）
├── refresh_proxies.py       # 收集并验证大陆 SOCKS5 代理（内核文件）
├── docs/images/             # README 示意图（SVG）与面板截图
├── android-exit/            # 可选：手机出口 App 源码、预编译库与构建脚本（自带 ssh + microsocks）
├── install.sh               # 一键安装脚本（版本化安装，Ubuntu 24.04）
├── Dockerfile
└── docker-compose.yml
```

安装后（`install.sh` 生成，运行时文件均被 `.gitignore` 忽略）：

```
<安装目录>/
├── kernels/<版本>/          # 每个版本一份内核代码 + kernel.json + 依赖软链（最多 3 个版本）
├── config/
│   ├── active_kernel.json   # previous / current / next 三个槽位（原子写入）
│   ├── kernels/<版本>.json  # 该版本专属参数
│   ├── settings.json        # 面板访问安全设置
│   ├── subscriptions.json   # 订阅列表与状态
│   └── subscription_nodes.txt# 订阅节点缓存（筛查候选）
├── cn_proxies.txt           # 用户节点筛查结果（可用代理池）
├── custom_proxies.txt       # 自定义节点（升级不覆盖）
├── logs/runs.jsonl          # 结构化求解记录（面板日志与成功率来源）
├── logs/service.log、logs/cn_proxies.log
├── .venv/  node_modules/  models/
└── .env
```

</details>

## 第三方组件与许可证

<details>
<summary><b>许可证表格与 bili_ticket_gt_python 作者额外声明（点开）</b></summary>

本项目整体以 **GNU AGPL-3.0** 发布（见 [LICENSE](./LICENSE)）。依赖的第三方组件：

| 组件 | 版本 | 许可证 | 说明 |
|---|---|---|---|
| [bili_ticket_gt_python](https://github.com/Amorter/biliTicker_gt) | 0.3.3 | **AGPL-3.0** | 极验 v3 滑块/点选识别库（Rust/Python 绑定 + ONNX 模型，模型首次运行从 modelscope 自动下载到 `models/`）。本服务 `key.py`、`/solve` 直接调用 |
| [playwright](https://github.com/microsoft/playwright) | 1.66.x | Apache-2.0 | 无头浏览器自动化，操作真实验证页 |
| Chromium | 随 Playwright 安装 | BSD-style 等开源许可 | Playwright 下载的浏览器 |
| [cryptography](https://github.com/pyca/cryptography) | >=41 | Apache-2.0 / BSD | 仅 `refresh_proxies.py` 用于构造验证数据请求做节点验证 |

`android-exit/` 里 `app/lib/arm64-v8a/` 随附的预编译二进制取自 Termux 官方仓库对应包（OpenSSH 10.6p2、OpenSSL、MIT Kerberos、ldns、microsocks 1.0.5 与 Termux 基础库），按各自上游许可证分发（OpenSSH BSD-style、OpenSSL Apache-2.0、krb5 MIT、ldns BSD-3-Clause、microsocks MIT）；清单与用途见 [`android-exit/README.md`](android-exit/README.md)。

本项目不随附任何第三方代理列表、订阅地址或节点数据，相关许可与可用性由添加节点的用户自行负责。

### bili_ticket_gt_python 作者的额外声明（摘自其 README，请一并遵守）

- 本项目仅可公益性地用于盲人和老年人等操作验证码困难的人群使用，仅可作为人工过验证码的辅助手段，**严禁用于商业目的**
- 本项目无法监管下游项目的功能和用途，如果发现下游项目用于违法犯罪等黑灰产项目，作者会向有关部门和极验官方举报
- 由于极验尚未提供对残障人士的相关技术服务支持，才有了本项目的诞生；如果极验官方推出相关服务，本项目会及时下架
- 作者声明未涉及对服务端加密参数的任何破解，仅涉及普通用户使用正常手段可获取到的代码的逆向分析

按 AGPL-3.0 第 13 条，若你修改本服务并通过网络向他人提供交互，请向这些用户提供对应源码（公开仓库链接即可）。

</details>

<details>
<summary><b>免责声明</b></summary>

- 本项目仅供个人学习、技术研究与辅助无障碍使用，**禁止任何商业用途**，禁止用于违法犯罪、黑灰产或绕过网站安全机制攻击他人。
- 本项目与小米、极验（GeeTest）官方无关；使用自动化完成小米社区任务可能违反相关平台规则，存在账号被限制、成长值清零等风险，一切后果由使用者自行承担。
- 作者不提供任何代理、订阅或节点；节点由使用者自行添加，其可用性、合法性、速度与安全性由使用者自行评估并承担全部责任。
- 本项目按「现状」提供，不附带任何明示或暗示的担保。

</details>

---

以 **AGPL-3.0** 发布 · 源码：[github.com/Vardven/miclub-checkin-solver](https://github.com/Vardven/miclub-checkin-solver)
