#!/usr/bin/env bash
# 构建「签到出口」Android App（无需 Gradle / Android Studio）
#
# 需要：JDK 17（javac/java/keytool）、Android build-tools（aapt2 / zipalign / apksigner）、
#       Android platform 的 android.jar（API 34）、python3（仅用于打包 zip）。
#
# 必填环境变量：
#   EXIT_HOST      服务器 IP 或域名（SSH 反向隧道连到这台服务器）
#   EXIT_KEY_FILE  本机 ed25519 私钥文件路径（对应公钥需已加入服务器 root 的 authorized_keys）
# 可选环境变量：
#   EXIT_USER            登录服务器的用户名，默认 root
#   EXIT_RELAY_HOST      可选：Cloudflare Worker 域名（如 test.testmi.708808.xyz），走 wss://<host>/relay 中继
#   EXIT_RELAY_TOKEN     可选：与 Worker 的 Secret RELAY_TOKEN 一致（与 EXIT_RELAY_HOST 同时设置才生效）
#   JAVA_HOME            JDK 目录（未设置时用 PATH 上的 javac/java）
#   ANDROID_HOME         Android SDK 目录（自动找 build-tools/34.0.0 与 platforms/android-34）
#   ANDROID_BUILD_TOOLS  直接指定 build-tools 目录（含 aapt2）
#   ANDROID_JAR          直接指定 android.jar 路径
#   PYTHON               python 解释器，默认 python3
#
# 产物：build/exit.apk（首次构建会在 build/ 下生成签名密钥 exit.jks，请保留它用于后续升级安装）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/app"
OUT="$ROOT/build"

EXIT_HOST="${EXIT_HOST:-}"
EXIT_USER="${EXIT_USER:-root}"
EXIT_KEY_FILE="${EXIT_KEY_FILE:-}"
# 可选：走 Cloudflare Worker WebSocket 中继（不直连服务器）。都设置后 TunnelService 改连本机 RelayBridge。
EXIT_RELAY_HOST="${EXIT_RELAY_HOST:-}"
EXIT_RELAY_TOKEN="${EXIT_RELAY_TOKEN:-}"

if [ -z "$EXIT_HOST" ]; then
  echo "错误：请设置 EXIT_HOST=<服务器 IP 或域名>" >&2
  exit 1
fi
if ! printf '%s' "$EXIT_HOST" | grep -Eq '^[A-Za-z0-9._:-]+$'; then
  echo "错误：EXIT_HOST 含有非法字符：$EXIT_HOST" >&2
  exit 1
fi
if ! printf '%s' "$EXIT_USER" | grep -Eq '^[A-Za-z0-9._-]+$'; then
  echo "错误：EXIT_USER 含有非法字符：$EXIT_USER" >&2
  exit 1
fi
if [ -z "$EXIT_KEY_FILE" ] || [ ! -f "$EXIT_KEY_FILE" ]; then
  echo "错误：请设置 EXIT_KEY_FILE=<ed25519 私钥路径>（文件不存在：$EXIT_KEY_FILE）" >&2
  exit 1
fi

if [ -n "$EXIT_RELAY_HOST" ] || [ -n "$EXIT_RELAY_TOKEN" ]; then
  if [ -z "$EXIT_RELAY_HOST" ] || [ -z "$EXIT_RELAY_TOKEN" ]; then
    echo "错误：EXIT_RELAY_HOST 与 EXIT_RELAY_TOKEN 需同时设置（或都不设置=直连）" >&2
    exit 1
  fi
  if ! printf '%s' "$EXIT_RELAY_HOST" | grep -Eq '^[A-Za-z0-9.-]+$'; then
    echo "错误：EXIT_RELAY_HOST 含有非法字符：$EXIT_RELAY_HOST" >&2
    exit 1
  fi
  if ! printf '%s' "$EXIT_RELAY_TOKEN" | grep -Eq '^[A-Za-z0-9._-]+$'; then
    echo "错误：EXIT_RELAY_TOKEN 含有非法字符" >&2
    exit 1
  fi
fi

pick() {
  if [ -x "$1" ]; then printf '%s' "$1"
  elif [ -x "$1.exe" ]; then printf '%s' "$1.exe"
  else printf '%s' "$1"
  fi
}

if [ -n "${JAVA_HOME:-}" ]; then
  JBIN="$JAVA_HOME/bin"
else
  JAVAC_BIN="$(command -v javac || true)"
  if [ -z "$JAVAC_BIN" ]; then
    echo "错误：找不到 javac，请安装 JDK 17 或设置 JAVA_HOME" >&2
    exit 1
  fi
  JBIN="$(dirname "$JAVAC_BIN")"
fi

BT="${ANDROID_BUILD_TOOLS:-${ANDROID_HOME:-$HOME/Android/Sdk}/build-tools/34.0.0}"
JAR="${ANDROID_JAR:-${ANDROID_HOME:-$HOME/Android/Sdk}/platforms/android-34/android.jar}"

JAVAC="$(pick "$JBIN/javac")"
JAVA="$(pick "$JBIN/java")"
KEYTOOL="$(pick "$JBIN/keytool")"
AAPT2="$(pick "$BT/aapt2")"
ZIPALIGN="$(pick "$BT/zipalign")"
D8JAR="$BT/lib/d8.jar"
APKSIGNER="$BT/lib/apksigner.jar"

for f in "$JAVAC" "$JAVA" "$KEYTOOL" "$AAPT2" "$ZIPALIGN" "$D8JAR" "$APKSIGNER" "$JAR"; do
  if [ ! -f "$f" ]; then
    echo "错误：缺少构建文件：$f" >&2
    echo "      请设置 JAVA_HOME / ANDROID_BUILD_TOOLS / ANDROID_JAR 后重试" >&2
    exit 1
  fi
done

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  PY=python
fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "错误：需要 python3 用于打包 APK" >&2
  exit 1
fi

cd "$APP"
rm -rf build_tmp
mkdir -p build_tmp/gen build_tmp/classes build_tmp/dex build_tmp/assets build_tmp/src/com/midaily/exit

# 构建期注入服务器地址/用户（不提交到仓库），并放入私钥
cp "$EXIT_KEY_FILE" build_tmp/assets/id_ed25519
cat > build_tmp/src/com/midaily/exit/BuildCfg.java <<EOF
package com.midaily.exit;

final class BuildCfg {
    static final String HOST = "$EXIT_HOST";
    static final String USER = "$EXIT_USER";
    static final String RELAY_HOST = "$EXIT_RELAY_HOST";
    static final String RELAY_TOKEN = "$EXIT_RELAY_TOKEN";

    private BuildCfg() {
    }
}
EOF

# 中间文件都用相对路径：aapt2 对非 ASCII 绝对路径不太友好
echo "[1/6] aapt2 compile"
"$AAPT2" compile --dir res -o build_tmp/res.zip

echo "[2/6] aapt2 link"
"$AAPT2" link -o build_tmp/base.apk -I "$JAR" --manifest AndroidManifest.xml \
  --java build_tmp/gen build_tmp/res.zip -A build_tmp/assets \
  --min-sdk-version 24 --target-sdk-version 34

echo "[3/6] javac"
"$JAVAC" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$JAR" -d build_tmp/classes \
  $(find src build_tmp/src build_tmp/gen -name "*.java")

echo "[4/6] d8"
"$JAVA" -cp "$D8JAR" com.android.tools.r8.D8 --release --lib "$JAR" --min-api 24 \
  --output build_tmp/dex $(find build_tmp/classes -name "*.class")

echo "[5/6] package"
"$PY" - "$APP" <<'PY'
import os, sys, zipfile

app = sys.argv[1]
work = os.path.join(app, "build_tmp")
base = os.path.join(work, "base.apk")
out = os.path.join(work, "unsigned.apk")
dex = os.path.join(work, "dex", "classes.dex")
libdir = os.path.join(app, "lib", "arm64-v8a")
with zipfile.ZipFile(base) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        data = zin.read(item.filename)
        zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
        zi.compress_type = item.compress_type
        zi.external_attr = item.external_attr
        zout.writestr(zi, data)
    zout.write(dex, "classes.dex", compress_type=zipfile.ZIP_DEFLATED)
    for f in sorted(os.listdir(libdir)):
        if f.endswith(".so"):
            zout.write(os.path.join(libdir, f), "lib/arm64-v8a/" + f, compress_type=zipfile.ZIP_DEFLATED)
print("unsigned apk written")
PY

echo "[6/6] zipalign + sign"
mkdir -p "$OUT"
"$ZIPALIGN" -f 4 build_tmp/unsigned.apk build_tmp/aligned.apk
if [ ! -f "$OUT/exit.jks" ]; then
  "$KEYTOOL" -genkeypair -keystore "$OUT/exit.jks" -alias exit -keyalg RSA -keysize 2048 -validity 10000 \
    -storepass exit2026 -keypass exit2026 -dname "CN=Midaily Exit, O=Midaily, C=CN" >/dev/null 2>&1
fi
"$JAVA" -jar "$APKSIGNER" sign --ks "$OUT/exit.jks" --ks-pass pass:exit2026 --key-pass pass:exit2026 \
  --ks-key-alias exit --out build_tmp/exit.apk build_tmp/aligned.apk
"$JAVA" -jar "$APKSIGNER" verify build_tmp/exit.apk
cp build_tmp/exit.apk "$OUT/exit.apk"

rm -rf build_tmp
echo "完成：$OUT/exit.apk"
ls -la "$OUT/exit.apk"
