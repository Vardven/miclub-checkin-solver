#!/usr/bin/env bash
# miclub-checkin-solver 一键安装脚本（Ubuntu 24.04）
# 用法：
#   curl -fsSL https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/main/install.sh | bash
# 或：
#   wget -qO- https://raw.githubusercontent.com/Vardven/miclub-checkin-solver/main/install.sh | bash
set -euo pipefail

REPO="Vardven/miclub-checkin-solver"
BRANCH="${BRANCH:-main}"
DEFAULT_INSTALL_DIR="/opt/miclub-checkin-solver"
DEFAULT_PORT="8880"
UNIT_NAME="miclub-checkin-solver"
SERVICE_FILE="/etc/systemd/system/${UNIT_NAME}.service"

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '[警告] %s\n' "$*" >&2; }
die() { printf '[错误] %s\n' "$*" >&2; exit 1; }

# 从 /dev/tty 读取交互输入（兼容 curl | bash：stdin 被脚本占用时仍可读取键盘）
CAN_PROMPT=0
if { : < /dev/tty; } 2>/dev/null; then CAN_PROMPT=1; fi

prompt_value() {
  local prompt="$1" def="${2:-}" envname="${3:-}" ans=""
  if [ -n "$envname" ] && [ -n "${!envname:-}" ]; then
    printf '%s' "${!envname}"
    return 0
  fi
  if [ "$CAN_PROMPT" = 1 ]; then
    printf '%s [%s]: ' "$prompt" "$def" >&2
    IFS= read -r ans < /dev/tty || ans=""
  fi
  printf '%s' "${ans:-$def}"
}

confirm() {
  local prompt="$1" def="${2:-Y}" envname="${3:-}" ans=""
  if [ -n "$envname" ] && [ -n "${!envname:-}" ]; then
    ans="${!envname}"
  elif [ "$CAN_PROMPT" = 1 ]; then
    printf '%s [%s]: ' "$prompt" "$def" >&2
    IFS= read -r ans < /dev/tty || ans=""
  fi
  ans="${ans:-$def}"
  case "$ans" in y|Y|yes|YES|Yes|是) return 0 ;; *) return 1 ;; esac
}

port_in_use() {
  local p="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltnH 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${p}$"
  else
    (exec 3<>"/dev/tcp/127.0.0.1/${p}") >/dev/null 2>&1
  fi
}

printf '\n'
printf '==============================================\n'
printf '  miclub-checkin-solver 一键安装\n'
printf '  某米社区签到自动验证服务（AGPL-3.0）\n'
printf '==============================================\n\n'
info "安装过程会询问：安装目录、服务端口、访问令牌、是否配置 systemd、是否立即验证已添加的节点。"
info "每一步直接回车即可使用括号里的默认值。"
if [ "$CAN_PROMPT" = 0 ]; then
  info "当前没有交互终端，将使用环境变量或默认值（也可用 INSTALL_DIR / PORT / SOLVER_TOKEN / ENABLE_SYSTEMD / PREWARM_PROXY 预先指定）。"
fi

# ---------- 基础检查 ----------
if [ "$(id -u)" -ne 0 ]; then
  die "需要 root 权限。请用 root 执行，或改用：curl -fsSL https://raw.githubusercontent.com/${REPO}/main/install.sh | sudo bash"
fi

if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
else
  die "无法识别系统版本（缺少 /etc/os-release）"
fi
if [ "${ID:-}" != "ubuntu" ] || [ "${VERSION_ID:-}" != "24.04" ]; then
  die "仅支持 Ubuntu 24.04（当前：${PRETTY_NAME:-未知}）。原因：bili_ticket_gt_python 0.3.3 的 Linux wheel 需要 Python 3.12 + glibc >= 2.38。其他系统可改用 Docker 部署：git clone https://github.com/${REPO}.git && cd miclub-checkin-solver && cp .env.example .env && docker compose up -d --build"
fi
info "系统：Ubuntu 24.04（$(uname -m)）"

# ---------- 交互输入 ----------
step "安装配置"
INSTALL_DIR=$(prompt_value "安装目录" "${INSTALL_DIR:-$DEFAULT_INSTALL_DIR}" INSTALL_DIR)
case "$INSTALL_DIR" in
  /*) ;;
  *) die "安装目录必须是绝对路径：$INSTALL_DIR" ;;
esac
[ "$INSTALL_DIR" != "/" ] || die "安装目录不能是 /"
INSTALL_DIR="${INSTALL_DIR%/}"
mkdir -p "$INSTALL_DIR" "$INSTALL_DIR/logs" "$INSTALL_DIR/models"
LOG_FILE="$INSTALL_DIR/logs/install.log"
: > "$LOG_FILE"

IS_UPDATE=0
EXISTING_TOKEN=""
EXISTING_PORT=""
if [ -f "$INSTALL_DIR/.env" ]; then
  IS_UPDATE=1
  EXISTING_TOKEN=$(sed -n 's/^SOLVER_TOKEN=//p' "$INSTALL_DIR/.env" | tail -n 1 | tr -d "\"' \r\n")
  EXISTING_PORT=$(sed -n 's/^PORT=//p' "$INSTALL_DIR/.env" | tail -n 1 | tr -d "\"' \r\n")
  info "检测到已有安装（$INSTALL_DIR/.env），将保留配置并升级程序（.env / models / 代理池 / 日志保留）。"
fi

PORT_DEFAULT="${EXISTING_PORT:-$DEFAULT_PORT}"
while :; do
  if [ -n "${PORT:-}" ]; then
    p="$PORT"
  else
    p=$(prompt_value "服务端口" "$PORT_DEFAULT")
  fi
  if ! [[ "$p" =~ ^[0-9]+$ ]] || [ "$p" -lt 1 ] || [ "$p" -gt 65535 ]; then
    warn "端口无效：$p（需要 1-65535 的数字）"
    if [ -n "${PORT:-}" ]; then die "PORT 环境变量无效：$PORT"; fi
    if [ "$CAN_PROMPT" = 0 ]; then die "无交互终端且端口无效"; fi
    continue
  fi
  if [ "$IS_UPDATE" = 0 ] && port_in_use "$p"; then
    warn "端口 $p 已被占用，请换一个端口"
    if [ -n "${PORT:-}" ]; then die "端口 $p 已被占用，请设置 PORT=其他端口"; fi
    if [ "$CAN_PROMPT" = 0 ]; then die "端口 $p 已被占用，请用 PORT=xxxx 指定其他端口"; fi
    continue
  fi
  PORT="$p"
  break
done

GEN_TOKEN=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
TOKEN_DEFAULT="${EXISTING_TOKEN:-$GEN_TOKEN}"
if [ -n "${SOLVER_TOKEN:-}" ]; then
  TOKEN="$SOLVER_TOKEN"
else
  TOKEN=$(prompt_value "访问令牌 SOLVER_TOKEN（回车使用随机生成）" "$TOKEN_DEFAULT")
fi
TOKEN=$(printf '%s' "$TOKEN" | tr -d '[:space:]')
if [ "${#TOKEN}" -lt 16 ]; then
  die "SOLVER_TOKEN 太短（至少 16 个字符），请重新运行并输入更长的令牌"
fi
info "已选择：目录 $INSTALL_DIR，端口 $PORT，令牌长度 ${#TOKEN}"

# ---------- 系统依赖 ----------
step "安装系统依赖（python3 / venv / curl / xz 等）"
export DEBIAN_FRONTEND=noninteractive
if ! apt-get update -y >>"$LOG_FILE" 2>&1; then
  warn "apt-get update 失败，日志末尾："
  tail -n 20 "$LOG_FILE" >&2
  die "系统依赖安装失败（详见 $LOG_FILE）"
fi
if ! apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip curl ca-certificates xz-utils tar >>"$LOG_FILE" 2>&1; then
  warn "apt-get install 失败，日志末尾："
  tail -n 20 "$LOG_FILE" >&2
  die "系统依赖安装失败（详见 $LOG_FILE）"
fi
PYVER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "?")
if [ "$PYVER" != "3.12" ]; then
  die "需要 Python 3.12（当前 $PYVER），请使用 Ubuntu 24.04"
fi
info "Python $(python3 --version 2>&1 | awk '{print $2}')"

step "检查 Node.js（需要 >= 20）"
NEED_NODE=0
if command -v node >/dev/null 2>&1; then
  NODE_MAJOR=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
  if [ "${NODE_MAJOR:-0}" -lt 20 ] || ! command -v npm >/dev/null 2>&1; then
    NEED_NODE=1
  fi
else
  NEED_NODE=1
fi
if [ "$NEED_NODE" = 1 ]; then
  NODE_VER="${NODE_VERSION:-20.18.0}"
  info "下载并安装 Node.js v${NODE_VER} 到 /usr/local ..."
  TMPN=$(mktemp -d)
  if ! curl -fsSL --retry 3 "https://nodejs.org/dist/v${NODE_VER}/node-v${NODE_VER}-linux-x64.tar.xz" -o "$TMPN/node.tar.xz" >>"$LOG_FILE" 2>&1; then
    rm -rf "$TMPN"
    die "下载 Node.js 失败，请检查服务器网络（日志：$LOG_FILE）"
  fi
  if ! tar -xJf "$TMPN/node.tar.xz" -C /usr/local --strip-components=1 >>"$LOG_FILE" 2>&1; then
    rm -rf "$TMPN"
    die "解压 Node.js 失败（日志：$LOG_FILE）"
  fi
  rm -rf "$TMPN"
  hash -r
fi
info "Node $(node -v 2>/dev/null || echo 未知) / npm $(npm -v 2>/dev/null || echo 未知)"

# ---------- 下载代码 ----------
step "下载程序文件（${REPO}@${BRANCH}）"
TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT
TARBALL_URL="https://codeload.github.com/${REPO}/tar.gz/refs/heads/${BRANCH}"
FALLBACK_URL="https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz"
if ! curl -fsSL --retry 3 --connect-timeout 15 "$TARBALL_URL" -o "$TMPD/repo.tar.gz" >>"$LOG_FILE" 2>&1; then
  warn "主下载地址失败，尝试备用地址..."
  if ! curl -fsSL --retry 3 --connect-timeout 15 "$FALLBACK_URL" -o "$TMPD/repo.tar.gz" >>"$LOG_FILE" 2>&1; then
    die "下载代码失败，请确认服务器能访问 github.com（日志：$LOG_FILE）"
  fi
fi
mkdir -p "$TMPD/src"
if ! tar -xzf "$TMPD/repo.tar.gz" -C "$TMPD/src" >>"$LOG_FILE" 2>&1; then
  die "解压代码包失败（日志：$LOG_FILE）"
fi
SRC_DIR=$(find "$TMPD/src" -mindepth 1 -maxdepth 1 -type d | head -n 1)
if [ -z "$SRC_DIR" ] || [ ! -f "$SRC_DIR/host_app.py" ]; then
  die "下载的代码包不完整（缺少 host_app.py）"
fi

# 面板与打码内核分离：面板文件放根目录（升级覆盖），内核文件装成独立版本目录（旧版保留）。
KERNEL_FILES="run_checkin.mjs key.py kernel_solve.py refresh_proxies.py"
for f in $KERNEL_FILES; do
  [ -f "$SRC_DIR/$f" ] || die "下载的代码包不完整（缺少内核文件 $f）"
done
KERNEL_HASH=$( (cd "$SRC_DIR" && cat $KERNEL_FILES) | sha256sum | cut -c1-8)
VERSION="${BRANCH}-${KERNEL_HASH}"
VERSION=$(printf '%s' "$VERSION" | tr -c 'A-Za-z0-9._-' '-')
VERSION_DIR="$INSTALL_DIR/kernels/$VERSION"
info "本次内核版本：$VERSION"

info "更新面板与网关文件到 $INSTALL_DIR ..."
(cd "$SRC_DIR" && tar -cf - \
  --exclude='./.git' \
  --exclude='./.env' \
  --exclude='./models' \
  --exclude='./logs' \
  --exclude='./config' \
  --exclude='./kernels' \
  --exclude='./cn_proxies.txt' \
  --exclude='./custom_proxies.txt' \
  --exclude='./node_modules' \
  --exclude='./.venv' \
  .) | (cd "$INSTALL_DIR" && tar -xf -)

info "安装内核版本目录 $VERSION_DIR ..."
mkdir -p "$VERSION_DIR"
for f in $KERNEL_FILES; do cp "$SRC_DIR/$f" "$VERSION_DIR/$f"; done
# 体积大的依赖与模型跨版本共享，版本目录内用软链，保持自包含又不重复占用磁盘。
ln -sfn "$INSTALL_DIR/node_modules" "$VERSION_DIR/node_modules"
ln -sfn "$INSTALL_DIR/models" "$VERSION_DIR/models"
COMMIT=$(curl -fsS --max-time 8 "https://api.github.com/repos/${REPO}/commits/${BRANCH}" 2>/dev/null \
  | grep -m1 '"sha":' | sed -E 's/.*"sha": "([0-9a-f]{7,40})".*/\1/' | cut -c1-8 || true)
COMMIT=$(printf '%s' "$COMMIT" | tr -c 'A-Za-z0-9' '-')
cat > "$VERSION_DIR/kernel.json" <<EOF
{
  "version": "$VERSION",
  "branch": "$BRANCH",
  "commit": "$COMMIT",
  "installedAt": $(date +%s)
}
EOF
mkdir -p "$INSTALL_DIR/config"
if [ ! -f "$INSTALL_DIR/config/active_kernel.json" ]; then
  printf '{"version":"%s","activatedAt":%s}\n' "$VERSION" "$(date +%s)" > "$INSTALL_DIR/config/active_kernel.json"
  info "首次安装，已激活内核 $VERSION"
else
  ACTIVE_NOW=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$INSTALL_DIR/config/active_kernel.json" | head -n 1)
  info "新内核 $VERSION 已安装但未启用（当前激活：$ACTIVE_NOW）；可在管理面板里切换或回滚。"
fi

# ---------- Python 依赖 ----------
step "安装 Python 依赖（bili_ticket_gt_python 等，首次需下载 wheel 与模型）"
if [ ! -x "$INSTALL_DIR/.venv/bin/python" ]; then
  if ! python3 -m venv "$INSTALL_DIR/.venv" >>"$LOG_FILE" 2>&1; then
    die "创建 Python 虚拟环境失败（日志：$LOG_FILE）"
  fi
fi
if ! "$INSTALL_DIR/.venv/bin/pip" install --no-cache-dir -q -r "$INSTALL_DIR/requirements.txt" >>"$LOG_FILE" 2>&1; then
  warn "pip 安装失败，日志末尾："
  tail -n 30 "$LOG_FILE" >&2
  die "Python 依赖安装失败（日志：$LOG_FILE）"
fi
info "Python 依赖安装完成"

# ---------- Node 依赖 + Chromium ----------
step "安装 Node 依赖并下载 Chromium（Playwright，可能需要 1~2 分钟）"
if ! (cd "$INSTALL_DIR" && npm ci --no-audit --no-fund >>"$LOG_FILE" 2>&1); then
  warn "npm ci 失败，日志末尾："
  tail -n 30 "$LOG_FILE" >&2
  die "Node 依赖安装失败（日志：$LOG_FILE）"
fi
if ! (cd "$INSTALL_DIR" && npx playwright install --with-deps chromium >>"$LOG_FILE" 2>&1); then
  warn "Playwright 安装 Chromium 失败，日志末尾："
  tail -n 30 "$LOG_FILE" >&2
  die "Chromium 安装失败（日志：$LOG_FILE）"
fi
info "Playwright Chromium 安装完成"

# ---------- 写入配置 ----------
step "写入配置 $INSTALL_DIR/.env"
EXTRA_ENV=""
if [ -f "$INSTALL_DIR/.env" ]; then
  cp "$INSTALL_DIR/.env" "$INSTALL_DIR/logs/env.bak.$(date +%Y%m%d%H%M%S)"
  # 升级时保留用户自己追加的变量（如 CUSTOM_PROXIES / 各类筛查超时），避免被重建的 .env 覆盖
  EXTRA_ENV=$(grep -E '^[A-Z_][A-Z0-9_]*=' "$INSTALL_DIR/.env" \
    | grep -vE '^(SOLVER_TOKEN|PORT|NODE_BIN|PYTHON_BIN)=' || true)
fi
NODE_BIN_PATH=$(command -v node)
cat > "$INSTALL_DIR/.env" <<EOF
# 由 install.sh 生成于 $(date '+%Y-%m-%d %H:%M:%S')
SOLVER_TOKEN=$TOKEN
PORT=$PORT
NODE_BIN=$NODE_BIN_PATH
PYTHON_BIN=$INSTALL_DIR/.venv/bin/python
EOF
if [ -n "$EXTRA_ENV" ]; then
  printf '%s\n' "$EXTRA_ENV" >> "$INSTALL_DIR/.env"
fi
chmod 600 "$INSTALL_DIR/.env"
info "配置已写入（SOLVER_TOKEN 长度 ${#TOKEN}）"

# 内核注册表只保留 3 个版本：上一版（回滚）/ 当前（激活）/ 下一版（更新候选）。
# 命令行安装也走和面板一样的收敛逻辑，避免版本目录无限堆积。
if ! (cd "$INSTALL_DIR" && "$INSTALL_DIR/.venv/bin/python" -c \
      "import kernels; kernels.after_install('$VERSION')" >>"$LOG_FILE" 2>&1); then
  warn "内核版本收敛失败（不影响本次安装），详见 $LOG_FILE"
fi

# ---------- 自定义代理节点（升级时不覆盖用户已填的内容） ----------
if [ ! -f "$INSTALL_DIR/custom_proxies.txt" ]; then
  if [ -f "$INSTALL_DIR/custom_proxies.txt.example" ]; then
    cp "$INSTALL_DIR/custom_proxies.txt.example" "$INSTALL_DIR/custom_proxies.txt"
    info "已生成自定义代理模板：$INSTALL_DIR/custom_proxies.txt（按需填入自己的节点）"
  fi
fi

# ---------- systemd ----------
USE_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  if confirm "配置 systemd 开机自启并立即启动服务？" "Y" ENABLE_SYSTEMD; then
    USE_SYSTEMD=1
  fi
else
  warn "当前环境没有 systemd，跳过开机自启配置"
fi

if [ "$USE_SYSTEMD" = 1 ]; then
  step "配置 systemd 服务 ${UNIT_NAME}.service"
  cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=miclub-checkin-solver (Xiaomi check-in verification relay)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=$INSTALL_DIR/.env
ExecStart=$INSTALL_DIR/.venv/bin/python -u host_app.py
Restart=always
RestartSec=3
StandardOutput=append:$INSTALL_DIR/logs/service.log
StandardError=append:$INSTALL_DIR/logs/service.log

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload >>"$LOG_FILE" 2>&1 || true
  systemctl enable "${UNIT_NAME}.service" >>"$LOG_FILE" 2>&1 || warn "systemctl enable 失败"
  if ! systemctl restart "${UNIT_NAME}.service"; then
    warn "服务启动失败，最近日志："
    tail -n 30 "$INSTALL_DIR/logs/service.log" >&2 || true
    journalctl -u "${UNIT_NAME}.service" -n 20 --no-pager >&2 || true
    die "systemd 服务启动失败"
  fi
  step "等待服务就绪"
  READY=0
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done
  if [ "$READY" = 1 ]; then
    info "健康检查通过：$(curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/health")"
  else
    warn "30 秒内健康检查未通过，请查看 $INSTALL_DIR/logs/service.log"
  fi
else
  info "未启用 systemd。手动启动命令：cd $INSTALL_DIR && .venv/bin/python -u host_app.py"
fi

# ---------- 可选：立即验证用户已添加的节点 ----------
# 项目不内置也不抓取任何公开代理列表；这里只验证用户自己在面板/文件里填的节点。
if confirm "现在立即验证你已添加的代理节点？（还没添加节点可选 N，装好后到面板添加）" "N" PREWARM_PROXY; then
  step "验证用户节点（逐个发真实请求，只保留 t=7 可用出口）"
  if (cd "$VERSION_DIR" && SOLVER_HOME="$INSTALL_DIR" CUSTOM_PROXIES_FILE="$INSTALL_DIR/custom_proxies.txt" \
        "$INSTALL_DIR/.venv/bin/python" refresh_proxies.py >>"$LOG_FILE" 2>&1); then
    PROXY_COUNT=$(grep -cve '^[[:space:]]*$' "$INSTALL_DIR/cn_proxies.txt" 2>/dev/null || echo 0)
    info "验证完成，当前可用代理：${PROXY_COUNT} 个（为 0 表示尚未添加节点或节点暂不可用）"
  else
    warn "节点验证失败（节点可能暂时不可用，服务运行后会自动重试），详见 $LOG_FILE"
  fi
fi

# ---------- 输出结果 ----------
PUBLIC_IP=""
if command -v curl >/dev/null 2>&1; then
  PUBLIC_IP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || curl -fsS --max-time 5 https://ifconfig.me/ip 2>/dev/null || true)
  PUBLIC_IP=$(printf '%s' "$PUBLIC_IP" | tr -d '[:space:]')
fi
if ! [[ "$PUBLIC_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
  PUBLIC_IP=""
fi

HEALTH_TEXT=$(curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/health" 2>/dev/null || echo "未就绪")

printf '\n'
printf '================ 安装完成 ================\n'
info "安装目录：$INSTALL_DIR"
info "监听端口：$PORT"
if [ "$USE_SYSTEMD" = 1 ]; then
  info "服务状态：$(systemctl is-active "${UNIT_NAME}.service" 2>/dev/null || echo unknown)（systemd 单元：${UNIT_NAME}）"
  info "常用命令：systemctl status ${UNIT_NAME} | systemctl restart ${UNIT_NAME} | tail -f $INSTALL_DIR/logs/service.log"
else
  info "启动命令：cd $INSTALL_DIR && .venv/bin/python -u host_app.py"
fi
info "健康检查：http://127.0.0.1:${PORT}/health → ${HEALTH_TEXT}"
info "访问令牌 SOLVER_TOKEN：${TOKEN}"
if [ -n "$PUBLIC_IP" ]; then
  info "管理面板：http://${PUBLIC_IP}:${PORT}/   （浏览器打开，用上面的令牌登录）"
else
  info "管理面板：http://<服务器IP>:${PORT}/   （浏览器打开，用上面的令牌登录）"
fi
info "内核版本：$VERSION（面板「内核版本」里可回滚上一版 / 更新下一版，切换不重启服务）"
info "版本策略：只保留 3 个版本（上一版 / 当前 / 下一版），其余自动清理"
printf '\n'
info "填到 Cloudflare Worker 的变量/密钥（或调用方配置）："
info "  CAPTCHA_PROVIDER = selfhosted"
if [ -n "$PUBLIC_IP" ]; then
  info "  CAPTCHA_API_BASE  = http://${PUBLIC_IP}.sslip.io:${PORT}"
else
  info "  CAPTCHA_API_BASE  = http://<服务器IP>.sslip.io:${PORT}"
fi
info "  CAPTCHA_API_KEY   = ${TOKEN}"
info "注意：Workers 的 fetch 不能直接请求裸 IP（会 403 error code: 1003），请使用上面的域名形式（sslip.io 会把 IP 解析回你的服务器；也可换成自己的域名 + A 记录）。"
printf '\n'
warn "本项目不内置任何代理来源或节点，作者也不提供代理。请自行到管理面板「代理节点」填入自己的 SOCKS5 节点，或在「代理订阅」添加订阅；未添加节点前求解接口会失败。"
info "也可编辑 $INSTALL_DIR/custom_proxies.txt（每行 host:port），节点会被优先使用并保底保留；首次调用 /xiaomi/checkin-token 会自动验证一次。"
info "升级：再次运行同一行安装命令即可（安装新内核版本但不会自动切换；保留 .env / models / 代理池 / 自定义节点 / 订阅 / 日志 / 当前激活版本）。"
info "面板功能：代理节点、代理订阅、打码日志、设置、内核版本热切换都在管理面板里完成。"
info "安装日志：$LOG_FILE"
warn "请妥善保管 SOLVER_TOKEN，不要发给他人；不要把 .env 或服务器 IP 提交到仓库。"
printf '==========================================\n\n'
