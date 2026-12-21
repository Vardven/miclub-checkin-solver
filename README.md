# miclub-checkin-solver

自建的小米社区签到人机验证求解与中继服务：把极验「按顺序点选图标」（GeeTest v3 click）识别、中国大陆出口代理调度、无头浏览器走真实验证页并提交小米 verify 的流程封装成两个 HTTP 接口，供 [xiaomi-community-auto](https://github.com/Vardven/xiaomi-community-auto)（独立仓库，CC BY-NC-SA 4.0）通过 HTTP 调用。

> ⚠️ **非商用 / 学习用途**：核心识别依赖的 `bili_ticket_gt_python` 作者明确禁止商业用途，本项目同样不得商用，详见文末「第三方组件与许可证」与「免责声明」。

## 一键安装（Ubuntu 24.04）

在 **Ubuntu 24.04** 服务器（root 账号）上复制下面一行并回车即可，中途会逐项询问配置（直接回车使用默认值）：

```bash
curl -fsSL https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/main/install.sh | bash
```

如果服务器没有 curl 或访问 raw.githubusercontent.com 不稳定，可用 wget 版本：

```bash
wget -qO- https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/install.sh | bash
```

不是 root 账号时用 `... | sudo bash`。脚本会依次完成：安装系统依赖（Python 3.12、Node 20 等）→ 下载程序到 `/opt/miclub-checkin-solver` → 安装一个内核版本 → 创建 venv 并安装 Python / Node 依赖与 Playwright Chromium → 写入 `.env` → 配置 systemd 开机自启并启动 → 输出**管理面板地址**、`SOLVER_TOKEN` 以及 Cloudflare Worker 需要填的 `CAPTCHA_PROVIDER` / `CAPTCHA_API_BASE` / `CAPTCHA_API_KEY`。

安装过程中会询问（均有默认值，直接回车即可）：

| 询问 | 默认值 | 说明 |
|---|---|---|
| 安装目录 | `/opt/miclub-checkin-solver` | 已有安装会自动识别为升级，保留 `.env`、`models/`、代理池、日志、已装内核版本与当前激活版本 |
| 服务端口 | `8880` | 会检查端口是否被占用 |
| 访问令牌 `SOLVER_TOKEN` | 随机 64 位 hex | 自定义则输入 16 位以上字符串 |
| 配置 systemd 开机自启并启动 | `Y` | 没有 systemd 的环境会跳过 |
| 现在预热中国代理池（约 3~8 分钟） | `N` | 选 N 则首次调用 `/xiaomi/checkin-token` 时自动刷新 |

非交互场景可以用环境变量跳过询问：`INSTALL_DIR`、`PORT`、`SOLVER_TOKEN`、`ENABLE_SYSTEMD=y|n`、`PREWARM_PROXY=y|n`、`BRANCH`、`NODE_VERSION`。

## 管理面板与内核版本

安装结束时脚本会输出面板地址，例如：

```
管理面板：http://<SERVER_IP>:8880/   （浏览器打开，用安装时输出的 SOLVER_TOKEN 登录）
内核版本：main-1a2b3c4d（可在面板「内核版本」里切换/回滚，切换不重启服务）
```

浏览器打开后输入 `SOLVER_TOKEN` 登录（令牌换成 HttpOnly 签名 cookie，页面不回显明文）。面板与打码功能是**分离**的：

- **面板 / 网关**（`host_app.py`）：常驻进程，负责鉴权、面板、内核注册表、日志、代理池状态。切换内核版本**不重启它**，systemd 单元不变。
- **内核**（`kernels/<版本>/`）：自包含目录，含 `run_checkin.mjs`、`key.py`、`kernel_solve.py`、`refresh_proxies.py` 与 `kernel.json`；全部以子进程调用。每次请求按 `config/active_kernel.json` 的指针解析版本，所以切换对下一个请求立即生效，在途请求仍用原版本。
- **跨版本共享**：`config/`、`cn_proxies.txt`、`custom_proxies.txt`、`subscriptions.json`、`logs/`、`models/`、`node_modules/`。版本目录里对后两者用软链，避免重复占磁盘。

面板的「内核版本」页可以：查看已装版本与来源分支/提交 → 一键启用新内核或回滚旧内核 → 删除非激活版本 → 编辑**该版本专属参数**（筛查超时/并发、自定义代理节点、订阅周期、日志保留等），保存后下一次求解或刷新即生效，无需重启。参数按版本互相隔离，不会串。

内核有更新时有两种方式拿到新版本，都会装成**新版本目录但不会自动激活**：① 在面板「内核版本」页填分支名点「检查并安装新内核」；② 再次运行同一行安装命令。当前用的版本保持不变，确认新内核正常后再到面板切换，出问题就切回旧版本。版本目录名是 `<分支>-<内核文件内容指纹>`，同内容重复安装不会产生多余版本。

面板 API（均需鉴权，浏览器用 cookie，程序仍可用 `X-Auth-Token`）：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/status`、`/api/metrics` | 内核状态、成功率/耗时趋势、代理池 |
| GET | `/api/kernels` | 已装版本列表与当前激活版本 |
| POST | `/api/kernels/activate` | `{version}` 热切换 / 回滚 |
| POST | `/api/kernels/install` | `{branch}` 从 GitHub 拉取该分支内核文件装成新版本（默认不激活） |
| GET/POST | `/api/kernels/<版本>/params` | 读写该版本专属参数 |
| DELETE | `/api/kernels/<版本>` | 删除非激活版本 |
| GET | `/api/logs/runs?limit=&q=&result=&version=` | 结构化求解记录 |
| POST | `/api/proxies/refresh` | 立即刷新代理池 |
| POST | `/api/login`、`/api/logout` | 令牌换 cookie / 退出 |

## 工作原理

```
调用方 (如 Cloudflare Worker)
   │  POST /xiaomi/checkin-token   (X-Auth-Token)
   ▼
host_app.py (面板 + API 网关，常驻进程，端口 8880)
   ├─ 按 config/active_kernel.json 解析激活内核目录 kernels/<版本>/
   ├─ 从 cn_proxies.txt 选一个可用中国大陆 SOCKS5 代理（偏好最近成功的，暂时标记坏代理）
   ├─ node kernels/<版本>/run_checkin.mjs <代理> <k> <locale> <timeoutMs>
   │      ├─ curl 经代理 POST 小米 /captcha/v2/data 申请挑战（要求 t=7 极验点选）
   │      ├─ 无头 Chromium 经同一代理打开 static-verify.sec.xiaomi.com 的验证页
   │      ├─ python3 kernels/<版本>/key.py <图标图片URL>  ──▶ bili_ticket_gt_python.ClickPy 算点击坐标
   │      ├─ Playwright 模拟鼠标按顺序点选并提交
   │      └─ 监听小米 verify 响应 / /captcha/status?code=0&flag=... 拿到签到 token
   ├─ 失败时在总预算内多轮重试；代理不可用时触发 kernels/<版本>/refresh_proxies.py 刷新代理池
   └─ 返回 {success, token, proxy, elapsedMs, version} 或 {success:false, error, tried}

POST /solve  ──▶ python kernels/<版本>/kernel_solve.py <gt> <challenge>（ClickPy / SlidePy）返回 validate/seccode

所有内核调用都是子进程，路径由激活版本决定，因此面板可以热切换版本而无需重启服务。
```

- 小米按请求出口 IP 决定验证类型：中国大陆出口为 `t=7` 极验点选，境外出口（如 Cloudflare Worker）为 `t=4` reCAPTCHA Enterprise。因此本服务通过中国大陆代理去申请挑战并走完验证，调用方不需要自己处理 t=4。
- 代理池来自公开免费 SOCKS5 列表，可用率很低且易失效；`refresh_proxies.py` 会对候选代理逐个发真实 `/captcha/v2/data` 请求，只保留返回 `t=7` 的出口。
- 免费列表全挂时可以填自己的节点：`custom_proxies.txt`（或 `CUSTOM_PROXIES` 环境变量），这些节点会被优先验证并保底保留，详见「自定义代理节点」。

## 接口

所有 `POST` 接口需要请求头 `X-Auth-Token: <SOLVER_TOKEN>`（即 `.env` 里的 `SOLVER_TOKEN`），错误令牌返回 HTTP 401。

| 方法 | 路径 | 请求体（JSON） | 返回 |
|---|---|---|---|
| GET | `/health` | - | `{ok, warm, proxies, activeVersion}`（无需鉴权） |
| POST | `/solve` | `{gt, challenge, pageUrl?, userAgent?}` | `{success, type, challenge, validate, seccode, elapsed_ms}` |
| POST | `/xiaomi/checkin-token` | `{k?, locale?, timeoutMs?}` | 成功 `{success:true, token, proxy, elapsedMs}`；失败 `{success:false, error, tried:[{proxy,error,ms}]}` |

```bash
# 健康检查
curl http://<SERVER_IP>:8880/health

# 换小米签到 token（timeoutMs 可选，默认 85000，服务端限制 20s~100s）
curl -X POST "http://<SERVER_IP>:8880/xiaomi/checkin-token" \
  -H "content-type: application/json" \
  -H "X-Auth-Token: $SOLVER_TOKEN" \
  -d '{"locale":"zh_CN","timeoutMs":80000}'
```

### 在 Cloudflare Workers 中调用

Workers 的 `fetch()` **不允许直接请求纯 IP**（会返回 `403 error code: 1003`），`CAPTCHA_API_BASE` 必须填解析到服务器 IP 的域名，例如：

- `http://<SERVER_IP>.sslip.io:8880`（sslip.io 通配 DNS，把 IP 写进主机名，无需自己配 DNS）
- 或自己的域名加一条 A 记录指向服务器，再用 `http://solver.example.com:8880`

并确保该地址在 Cloudflare 支持的端口（`8880` 可用）上。调用方示例配置（在 Cloudflare 面板 Variables and Secrets 里配置，不要提交进仓库）：

```
CAPTCHA_PROVIDER = selfhosted
CAPTCHA_API_BASE = http://<SERVER_IP>.sslip.io:8880
CAPTCHA_API_KEY  = <与 SOLVER_TOKEN 相同的随机令牌>
```

## 快速开始

### 环境要求

- Linux x86_64，**Ubuntu 24.04** 或同等环境（`bili_ticket_gt_python==0.3.3` 的 wheel 为 `cp312-manylinux_2_38`，需要 Python 3.12 + glibc >= 2.38）
- Python 3.12 + venv
- Node.js >= 20
- 首次运行需联网下载依赖、Chromium 和模型权重（模型由 ClickPy 自动下载到 `models/`，约 66MB）

### 手动部署（systemd / 裸机）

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

> 首次请求 `/xiaomi/checkin-token` 会自动触发代理刷新（约 3~8 分钟），期间接口会返回失败提示；可手动运行 `python3 refresh_proxies.py` 预热 `cn_proxies.txt`。

systemd 单元示例（路径按实际修改，`WorkingDirectory` 必须是仓库根目录，模型会下载到其下的 `models/`）：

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

### Docker Compose

```bash
cp .env.example .env   # 修改 SOLVER_TOKEN
docker compose up -d --build
```

镜像基于 `ubuntu:24.04`，会安装 Python 3.12、Node 20 和 Playwright Chromium 依赖；`models/` 和 `logs/` 挂载到宿主机。Docker 场景下自定义节点直接写在 `.env` 的 `CUSTOM_PROXIES` 里即可（无需挂文件）。

## 配置

面板「内核版本 → 版本专属参数」里的设置由网关在启动内核子进程时注入环境变量，**优先于 `.env` 里的同名变量；`.env` 又优先于代码默认值**。按版本隔离，参数改动即时生效。

| 环境变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `SOLVER_TOKEN` | 是 | - | API 访问令牌（`X-Auth-Token`）；也可写在同目录 `.env` |
| `PORT` | 否 | `8880` | HTTP 监听端口 |
| `NODE_BIN` | 否 | `node` | Node 可执行文件路径 |
| `PYTHON_BIN` | 否 | 当前解释器 | 调内核目录里 `key.py` / `kernel_solve.py` / `refresh_proxies.py` 用的 Python |
| `PROXY_LOG` | 否 | `logs/cn_proxies.log` | 代理刷新日志 |
| `XIAOMI_K` | 否 | 小米 H5 公共 k 值 | 小米验证公共参数（不是密钥） |
| `CUSTOM_PROXIES` | 否 | 空 | 自定义节点，逗号 / 空格 / 分号分隔；与 `custom_proxies.txt` 合并生效 |
| `CUSTOM_PROXIES_FILE` | 否 | `custom_proxies.txt` | 自定义节点文件路径 |
| `CONFIG_TIMEOUT_SEC` | 否 | `15` | 验证 `/captcha/v2/config` 的超时（秒）；免费代理慢，不建议低于 12 |
| `SAMPLE_CONFIG_TIMEOUT_SEC` | 否 | `10` | 大列表抽样阶段的超时（秒） |
| `DATA_TIMEOUT_SEC` | 否 | `15` | 验证 `/captcha/v2/data` 的超时（秒） |
| `CN_CHECK_WORKERS` / `SAMPLE_CHECK_WORKERS` / `DATA_CHECK_WORKERS` | 否 | `16` / `48` / `8` | 各阶段并发数 |
| `SAMPLE_SIZE` | 否 | `900` | 大列表抽样上限 |

### 自定义代理节点

免费代理列表可用率极低，推荐填自己的节点作为保底。一键安装会生成 `custom_proxies.txt`（升级重装不会覆盖）：

```bash
cp custom_proxies.txt.example custom_proxies.txt   # 手动部署时
vim /opt/miclub-checkin-solver/custom_proxies.txt
```

```
# 每行一个，host:port；支持 socks5:// 前缀、空行与 # 注释
1.2.3.4:1080
socks5://5.6.7.8:2000
```

- 只支持**无认证**的 SOCKS5（Playwright 侧无法透传用户名密码），节点需为大陆出口，否则拿不到 `t=7`。
- 每次刷新时自定义节点**优先做完整验证**（`reCAPTCHA=false` 且 `t=7`），通过验证的排在代理池最前面。
- 即使本轮验证没通过，自定义节点也**保底写入** `cn_proxies.txt`，避免免费源全挂时中继无代理可用；失效节点由服务端的临时降权机制处理。
- Docker / 不想编辑文件时，可在 `.env` 写 `CUSTOM_PROXIES=1.2.3.4:1080,5.6.7.8:2000`；两种方式会合并去重。
- 改完无需重启，等下次刷新（默认 30 分钟）或手动跑 `.venv/bin/python refresh_proxies.py` 立即生效。

运行时文件（均已在 `.gitignore` 忽略，**不要提交这些，尤其不要提交 `.env`**）：

- `cn_proxies.txt`：可用中国大陆代理列表，由 `refresh_proxies.py` 写入
- `custom_proxies.txt`：用户自定义节点（从 `custom_proxies.txt.example` 复制后编辑）
- `models/`：ClickPy 的 ONNX 模型（`yolov11n_captcha.onnx`、`siamese.onnx`）
- `logs/`：代理刷新日志

## 安全提示

- `SOLVER_TOKEN` 是唯一鉴权凭据，请用 32 字节以上随机串；不要提交 `.env`、不要发到公开场合。
- 服务不要直接暴露给不受信任的第三方使用（既有资源滥用风险，也有 AGPL 第 13 条对网络用户的源码提供义务）。
- 服务器 IP 不要写进仓库/README，示例一律使用 `<SERVER_IP>` 占位符。
- 建议限制来源 IP（如仅允许 Cloudflare 出口或你的 Worker），或在前面套一层反向代理做限流。

## 目录结构

```
miclub-checkin-solver/
├── LICENSE                  # AGPL-3.0 全文
├── README.md
├── .env.example             # 环境变量模板
├── .gitignore
├── requirements.txt         # Python 依赖
├── package.json / package-lock.json
├── host_app.py              # 面板 + API 网关（常驻，鉴权/日志/代理池状态/版本注册）
├── kernels.py               # 内核注册表、激活指针、按版本参数、子进程环境
├── kernel_solve.py          # /solve 的一次性内核（复制到各版本目录）
├── key.py                   # 调 ClickPy 算图标点击坐标（内核文件）
├── run_checkin.mjs          # 无头 Chromium 走小米验证页并换 token（内核文件）
├── refresh_proxies.py       # 收集并验证中国大陆 SOCKS5 代理（内核文件）
├── static/                  # 管理面板前端
├── install.sh               # 一键安装脚本（版本化安装，Ubuntu 24.04）
├── Dockerfile
└── docker-compose.yml
```

安装后（由 `install.sh` 生成，均已在 `.gitignore` 忽略）：

```
<安装目录>/
├── kernels/<版本>/         # 每个版本一份内核代码 + kernel.json + 依赖软链
├── config/
│   ├── active_kernel.json   # 当前激活版本指针（面板切换时原子写入）
│   └── kernels/<版本>.json  # 该版本专属参数
├── cn_proxies.txt           # 可用代理池
├── custom_proxies.txt       # 自定义节点（升级不覆盖）
├── logs/runs.jsonl          # 结构化求解记录（面板日志与成功率来源）
├── .venv/  node_modules/  models/
└── .env
```

## 第三方组件与许可证

本项目整体以 **GNU AGPL-3.0** 发布（见 [LICENSE](./LICENSE)）。依赖的第三方组件：

| 组件 | 版本 | 许可证 | 说明 |
|---|---|---|---|
| [bili_ticket_gt_python](https://github.com/Amorter/biliTicker_gt) | 0.3.3 | **AGPL-3.0** | 极验 v3 滑块/点选识别库（Rust/Python 绑定 + ONNX 模型，模型首次运行时从 modelscope 下载）。本服务的 `key.py`、`/solve` 直接调用它 |
| [playwright](https://github.com/microsoft/playwright) | 1.66.x | Apache-2.0 | 无头浏览器自动化，操作小米验证页 |
| Chromium | 随 Playwright 安装 | BSD-style 等开源许可 | Playwright 下载的浏览器 |
| [cryptography](https://github.com/pyca/cryptography) | >=41 | Apache-2.0 / BSD | 仅 `refresh_proxies.py` 用于构造小米 data 请求做代理探测 |
| 公开免费代理列表 | - | 各列表站点条款 | proxifly / proxyscrape / geonode / TheSpeedX 等，仅用于代理发现 |

### bili_ticket_gt_python 作者的额外声明（摘自其 README，请一并遵守）

- 本项目仅可公益性地用于盲人和老年人等操作验证码困难的人群使用，仅可作为人工过验证码的辅助手段，**严禁用于商业目的**
- 本项目无法监管下游项目的功能和用途，如果发现下游项目用于违法犯罪等黑灰产项目，作者会向有关部门和极验官方举报
- 由于极验尚未提供对残障人士的相关技术服务支持，才有了本项目的诞生；如果极验官方推出相关服务，本项目会及时下架
- 作者声明未涉及对服务端加密参数的任何破解，仅涉及普通用户使用正常手段可获取到的代码的逆向分析

按 AGPL-3.0 第 13 条，若你修改本服务并通过网络向他人提供交互，请向这些用户提供对应源码（公开仓库链接即可）。

## 免责声明

- 本项目仅供个人学习、技术研究与辅助无障碍使用，**禁止任何商业用途**，禁止用于违法犯罪、黑灰产或绕过网站安全机制攻击他人。
- 本项目与小米、极验（GeeTest）官方无关；使用自动化完成小米社区任务可能违反相关平台规则，存在账号被限制、成长值清零等风险，一切后果由使用者自行承担。
- 免费代理池来自公开互联网，不保证可用性、速度与安全性；请自行评估代理带来的隐私与安全风险。
- 本项目按「现状」提供，不附带任何明示或暗示的担保。
