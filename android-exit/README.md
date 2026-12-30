# 签到出口（Android）

把一台闲置的大陆 Android 手机（arm64）变成自己的中国大陆 SOCKS5 出口：手机内跑无认证 SOCKS5，再通过 SSH 反向隧道把手机端口映射到服务器的 `127.0.0.1:10808`，给 `miclub-checkin-solver` 当作代理节点（`custom_proxies.txt` 里写 `127.0.0.1:10808`）。这样中继服务器不必在中国大陆也能拿到 `t=7` 极验点选。

```
调用方 → 本仓库 solver (任意地区)
            │ 选到代理 127.0.0.1:10808
            ▼
       sshd 127.0.0.1:10808 ←── SSH 反向隧道 ── 手机「签到出口」App
                                                   ├─ ssh（内置 OpenSSH，自动重连 22/8443）
                                                   └─ microsocks 127.0.0.1:1080 → 手机网络（大陆出口）
```

## 特性

- **单 App 自包含**：APK 内置 OpenSSH、microsocks 与依赖库，不需要 Termux / 其他插件。
- **中继模式（可选）**：手机网络到服务器的 SSH 直连不稳定时，可让 SSH 走 Cloudflare Worker 的 WebSocket 中继（`wss://<host>/relay`），手机端由 `RelayBridge` 把 `127.0.0.1:2222` 转发到中继，再连服务器的 22/8443。
- 界面只有一个开关：状态 +「开启出口 / 关闭出口」，轮询 `127.0.0.1:1080` 显示运行状态。
- 前台服务（`specialUse`）+ `WakeLock` + `START_STICKY`：切到后台、锁屏继续运行；通知栏常驻并带「关闭」快捷按钮。
- 网络断开/切换后自动重连：SSH 依次尝试 `22`、`8443` 端口，`ServerAliveInterval=10 × 3`、`ExitOnForwardFailure=yes`。
- 隧道只监听服务器 `127.0.0.1:10808`（`GatewayPorts no`），不对公网暴露。

## 前置条件

- Android 7.0+、`arm64-v8a` 的真机（本项目未做模拟器与 x86 适配）。
- 服务器（跑 solver 的机器）可用 SSH 登录，账号默认 `root`（可用 `EXIT_USER` 改），`sshd` 允许 `AllowTcpForwarding yes`（默认开启）、`GatewayPorts no`。
- 服务器防火墙/安全组放行 `22`，或者额外开 `8443`（App 会自动回退）。
- 一对专用 ed25519 密钥（**私钥绝不提交到仓库**），公钥写进服务器的 `~/.ssh/authorized_keys`。

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/exit_ed25519 -C phone-exit
ssh-copy-id -i ~/.ssh/exit_ed25519.pub root@<SERVER_IP>
```

## 构建

构建无需 Gradle / Android Studio，只需 JDK 17、Android build-tools 34 与 API 34 的 `android.jar`（或用 Android SDK），以及 `python3`。

```bash
export JAVA_HOME=/path/to/jdk17
export ANDROID_HOME=/path/to/android-sdk        # 或分别设置 ANDROID_BUILD_TOOLS / ANDROID_JAR

EXIT_HOST=<SERVER_IP> \
EXIT_USER=root \
EXIT_KEY_FILE=$HOME/.ssh/exit_ed25519 \
EXIT_RELAY_HOST=test.testmi.708808.xyz \
EXIT_RELAY_TOKEN=<与 Worker 的 Secret RELAY_TOKEN 相同> \
bash android-exit/build_app.sh

# 产物：android-exit/build/exit.apk
adb install -r android-exit/build/exit.apk       # 系统拦截时：push 到 /data/local/tmp 后 pm install -r -g
```

- `EXIT_HOST` / `EXIT_USER` / `EXIT_RELAY_HOST` / `EXIT_RELAY_TOKEN` 只是**打包默认值**：装好后在 App 底部「出口配置」里可以随时改，保存后自动重启出口生效，**不用重新打包或重装 APK**（详见下文「运行时配置」）。`EXIT_RELAY_HOST` / `EXIT_RELAY_TOKEN` 两个都设置时 APK 走 WebSocket 中继（见下文「中继模式」），都不设置则 SSH 直连 `EXIT_HOST`；只设一个会报错退出。中继端点由 [xiaomi-community-auto](https://github.com/Vardven/xiaomi-community-auto) 的 Worker 提供（`src/relay.js`，路径 `/relay`）。
- 私钥仍然是在**构建时**打进 APK 的（`BuildCfg.java` 生成在工作目录、密钥复制到临时 assets `id_ed25519`），仓库里不含任何真实服务器地址或私钥；换私钥才需要重新构建。
- 首次构建会在 `android-exit/build/exit.jks` 生成自签名密钥（口令在脚本里，仅本地调试用）；**后续升级要保留这个 keystore**（同一签名才能覆盖安装）；想彻底隔离请换自己的 keystore 并改脚本。
- manifest 里 `android:extractNativeLibs="true"` 是必须的：`ssh`/`microsocks` 以 `lib*.so` 形式打进 APK，安装时释放到 native 库目录并直接执行。

## 运行时配置（App 内，不用重新打包）

App 首页底部「出口配置」卡片，保存后自动重启出口生效：

| 字段 | 说明 | 默认值 |
| --- | --- | --- |
| 服务器 | SSH 目标服务器 IP 或域名 | 打包时的 `EXIT_HOST` |
| SSH 用户 | 登录用户名 | 打包时的 `EXIT_USER`（root） |
| SSH 端口 | 逗号分隔；每次重连轮流尝试 | `22,8443` |
| Relay 域名 | 走 Cloudflare Worker 中继时填 Worker 域名；留空 = 直连 | 打包时的 `EXIT_RELAY_HOST` |
| Relay 口令 | 与 Worker 的 Secret `RELAY_TOKEN` 一致 | 打包时的 `EXIT_RELAY_TOKEN` |
| 转发端口 | 服务器 `127.0.0.1:<端口>` 反向转发到手机 1080 | `10808` |

- 配置存在 SharedPreferences（`exit_cfg`）；「清除配置，恢复打包默认」会清掉并回填 `BuildCfg` 的值。
- 保存时如果出口正在运行，会自动停掉旧隧道并重新开启；不运行时下次点「开启出口」生效。`TunnelService` 每轮重连都会重新读一次配置。
- Relay 域名和口令要么都填（走中继），要么都空（直连）；只填一个会提示错误不保存。
- 转发端口改了之后，求解服务的出口节点也要对应改成 `127.0.0.1:<新端口>`（默认 `10808`）。

### 目录

```
android-exit/
├── build_app.sh                 # 构建脚本（本文件所述用法）
└── app/
    ├── AndroidManifest.xml
    ├── res/drawable/            # 应用图标与通知小图标
    ├── res/values/strings.xml
    ├── src/com/midaily/exit/
    │   ├── Cfg.java             # 运行时配置：SharedPreferences，缺省回退 BuildCfg
    │   ├── MainActivity.java    # 界面：状态卡 + 开启/关闭按钮 + 出口配置
    │   ├── RelayBridge.java     # 中继模式：本地 TCP ↔ wss://<host>/relay 双向转发
    │   └── TunnelService.java   # 前台服务：microsocks + ssh 反向隧道循环
    └── lib/arm64-v8a/           # 预编译二进制（见「第三方组件与许可证」）
```

## 使用

1. 打开「签到出口」，点 **开启出口** → 状态变绿「运行中」，通知栏出现「签到出口运行中」常驻通知。
2. 在服务器确认隧道已建立：`ss -lntp | grep 10808` 应看到 `127.0.0.1:10808`。
3. 把节点加进 solver：`custom_proxies.txt` 写入 `127.0.0.1:10808`（或面板「代理节点」里添加），再在面板点「立即刷新代理池」；之后中继即经这台手机的大陆网络访问小米。
4. 不用时点 **关闭出口**（或通知里的「关闭」），进程与隧道立即停止。

### 中继模式（SSH over Cloudflare WebSocket）

手机所在网络到服务器 `22/8443` 的 TCP 经常握手超时（随身 WiFi、运营商 QoS 等）时，构建时设置 `EXIT_RELAY_HOST` + `EXIT_RELAY_TOKEN`（或装好后在 App 的「出口配置」里填 Relay 域名/口令）即可让 SSH 走 Cloudflare 边缘节点：

```
ssh → 127.0.0.1:2222 (RelayBridge) → wss://<EXIT_RELAY_HOST>/relay?token=<TOKEN>&port=<22|8443>
      → Cloudflare Worker (src/relay.js) → 服务器 sshd
```

- 走中继时 `ssh` 的目标改为 `127.0.0.1`，并用 `-o HostKeyAlias=<EXIT_HOST>` 沿用直连时的 known_hosts 校验；反向转发 `-R 127.0.0.1:10808:127.0.0.1:1080` 不变。
- 中继只允许 `22` / `8443` 两个端口，`EXIT_RELAY_TOKEN` 与 Worker 的 Secret `RELAY_TOKEN`（`npx wrangler secret put RELAY_TOKEN` 设置）一致；Worker 的 `RELAY_HOST` 默认是 solver 服务器 IP（见 `src/relay.js`）。
- 直连可用时不建议开中继：多一跳 WS 会增加握手耗时；中继适合直连超时的网络环境。

### 保持在线

- App 使用前台服务 + 部分 WakeLock，切后台/锁屏不会断；建议在系统设置里允许它**自启动**、电池策略设为**不限制**（MIUI / HyperOS / ColorOS 等默认会限制后台）。
- 手机重启、App 被强行停止后不会自动恢复，需要重新打开 App 点一次「开启出口」。
- 手机所在网络若对 SSH 握手不友好（个别随身 WiFi），隧道会每 ~15 秒在 22/8443 之间重试；换网络（WiFi ↔ 流量）会自动重连，无需手动操作。
- **小米 / Redmi（MIUI / HyperOS）额外注意事项**：系统自带的 `greezer` 冻结服务可能在息屏或切后台时把 App 冻住（此时界面/通知看起来正常，但隧道会断开，回到 App 点一下才恢复）。请依次设置：
  1. 设置 → 应用设置 → 应用管理 → 签到出口 → **自启动** 打开；
  2. 同页 → **省电策略** → **无限制**（会写入 HyperOS 的 `MILLET_NO_RESTRICT_APP` 免冻结名单）；
  3. 如果息屏一段时间后隧道仍会断开，用 adb 追加一次白名单并重新打开 App：
     ```bash
     adb shell dumpsys greezer LM add com.midaily.exit
     ```
     然后在「省电策略」里把无限制保持选中，并重新打开一次 App（让已冻结的旧进程解冻）。
- 其他厂商（ColorOS / OriginOS 等）同理：允许自启动、电池/耗电管理设为「允许后台行为 / 无限制」。

### 常见问题

- **状态一直是「未开启」/开启超时**：看通知栏是否有常驻通知；确认没被系统清理后台；重新点一次开启。
- **App 显示运行中但服务器 10808 没监听**：手机网络连不上服务器 22/8443；检查服务器防火墙/安全组，或换一个网络再试。
- **服务器连 10808 但拿不到 `t=7`**：确认手机网络本身是大陆出口（关闭手机上的 VPN / 代理类 App，它们可能劫持流量）；服务器 `custom_proxies.txt` 只保留 `127.0.0.1:10808` 并刷新代理池。

## 权限说明

| 权限 | 用途 |
|---|---|
| `INTERNET` | SSH 隧道与本地端口检测 |
| `WAKE_LOCK` | 保持 CPU 唤醒，锁屏时隧道不断 |
| `FOREGROUND_SERVICE` / `FOREGROUND_SERVICE_SPECIAL_USE` | 常驻前台服务（Android 14+ 要求声明类型） |
| `POST_NOTIFICATIONS` | 显示常驻运行通知（Android 13+） |

## 第三方组件与许可证

本目录代码随仓库整体以 **AGPL-3.0** 发布。`app/lib/arm64-v8a/` 中的预编译二进制取自 Termux 官方仓库对应版本包（`openssh`、`openssl`、`krb5`、`ldns`、`microsocks` 及 Termux 基础库），文件名按 soname 需要做了重命名（运行时在 App 私有目录建符号链接还原）：

| 组件 | 版本 | 许可证 | 说明 |
|---|---|---|---|
| [OpenSSH](https://www.openssh.com/)（`libssh.so`） | 10.6p2 | BSD-style | `ssh -N -R` 反向隧道客户端 |
| [OpenSSL](https://www.openssl.org/)（`libcrypto_4.so`、`libssl_4.so`） | 3.x | Apache-2.0 | SSH 加密库 |
| [MIT Kerberos](https://www.mit.edu/~kerberos/)（`libkrb5*`、`libk5crypto*`、`libgssapi_krb5_2.so`、`libcom_err_3.so`） | 1.21 | MIT | OpenSSH 依赖 |
| [ldns](https://nlnetlabs.nl/projects/ldns/about/)（`libldns.so`） | 1.8.x | BSD-3-Clause | OpenSSH 依赖 |
| [microsocks](https://github.com/rofl0r/microsocks) | 1.0.5 | MIT | 手机端无认证 SOCKS5 服务 |
| Termux 基础库（`libandroid-support.so`、`libandroid-glob.so`、`libresolv_wrapper.so`） | 取自 Termux | 见 termux-packages 包定义 | 运行依赖（`libz_1.so` 为 zlib，zlib 许可证） |

仅作个人自用；重新分发这些二进制时请保留各自上游的许可证与声明。

## 安全提示

- 私钥只放在本机与 APK 内（构建注入），**不要提交 `android-exit/build/`、私钥或真实服务器 IP 到仓库**（`.gitignore` 已忽略构建目录）。
- 建议给这台手机用一把专用密钥，方便随时从服务器 `authorized_keys` 撤销。
- 本 App 只把出口暴露到服务器的 `127.0.0.1:10808`（`GatewayPorts no`），不会对公网开放；也不要在手机开启 VPN/代理类 App，以免出口 IP 被改成境外。
