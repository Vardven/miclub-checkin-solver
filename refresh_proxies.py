#!/usr/bin/env python3
"""Collect free SOCKS5 proxies and keep only ones that Xiaomi treats as mainland-China
exits: the captcha config says reCAPTCHA is off AND an actual /captcha/v2/data request
returns a GeeTest click challenge (t=7). Writes cn_proxies.txt next to this script.

User-supplied nodes from custom_proxies.txt (or CUSTOM_PROXIES env) are checked first and
always kept in the output, so a bad day for the free lists never leaves the relay with no proxy."""
import base64
import concurrent.futures as cf
import json
import os
import random
import re
import secrets
import subprocess
import time
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import padding as sympad
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# 内核文件位于 kernels/<版本>/，但代理池、自定义节点、日志是跨版本共享的，
# 统一写入 SOLVER_HOME（网关在启动子进程时注入），未注入时退回脚本所在目录。
BASE = os.environ.get("SOLVER_HOME") or os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "cn_proxies.txt")
LOCK = os.path.join(BASE, "cn_proxies.lock")
LOCK_STALE_SEC = 900

# 免费代理普遍响应很慢，6s 超时 + 高并发会把大量其实可用的节点误判为超时。
# 全部可通过环境变量覆盖，便于不同机器按带宽调。
def _int_env(name, default, low, high):
    try:
        return max(low, min(high, int(os.environ.get(name, default))))
    except (TypeError, ValueError):
        return default


CONFIG_TIMEOUT = _int_env("CONFIG_TIMEOUT_SEC", 15, 3, 60)   # /captcha/v2/config 超时
SAMPLE_CONFIG_TIMEOUT = _int_env("SAMPLE_CONFIG_TIMEOUT_SEC", 10, 3, 60)  # 大列表抽样用更短的超时控总时长
DATA_TIMEOUT = _int_env("DATA_TIMEOUT_SEC", 15, 3, 60)       # /captcha/v2/data 超时
CN_WORKERS = _int_env("CN_CHECK_WORKERS", 16, 1, 128)
SAMPLE_WORKERS = _int_env("SAMPLE_CHECK_WORKERS", 48, 1, 256)
DATA_WORKERS = _int_env("DATA_CHECK_WORKERS", 8, 1, 128)
OLD_WORKERS = _int_env("OLD_CHECK_WORKERS", 16, 1, 128)
SAMPLE_SIZE = _int_env("SAMPLE_SIZE", 900, 0, 20000)

# 用户自定义节点：文件每行一个 host:port，也支持 CUSTOM_PROXIES 环境变量（逗号/空白分隔）。
CUSTOM_FILE = os.environ.get("CUSTOM_PROXIES_FILE", os.path.join(BASE, "custom_proxies.txt"))
CUSTOM_ENV = "CUSTOM_PROXIES"
# 面板「代理订阅」拉取并解析好的节点缓存（跨版本共享，由网关写入）。
# 这些节点不保底写入代理池，仍需通过 config_ok + data_is_t7 验证。
SUBS_NODES_FILE = os.environ.get("SUBS_NODES_FILE", os.path.join(BASE, "config", "subscription_nodes.txt"))

CAPTCHA_UA = "Mozilla/5.0 (Linux; Android 17; 24129PN74C Build/CP2A.260605.016; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/152.0.7977.54 Mobile Safari/537.36XiaoMi/HybridView/ app/vipaccount/dev.260301"
TEST_URL = "https://verify.sec.xiaomi.com/captcha/v2/config?type=1&locale=zh_CN&callback=cb"
DATA_URL = "https://verify.sec.xiaomi.com/captcha/v2/data?k=3dc42a135a8d45118034d1ab68213073&locale=zh_CN&_t="
DATA_HEADERS = [
    "user-agent: " + CAPTCHA_UA,
    "origin: https://web.vip.miui.com",
    "referer: https://web.vip.miui.com/",
    "x-requested-with: com.xiaomi.vipaccount",
]

RSA_N = 0xaf17cd2e4b8043f0581f3933570b6e83ed1a6e661105508449c4b31b12483ac7f157372ea9a28ef3b1f6a36c0171a703ddb44784c8d3921484ab13e343f1445ee27571d6e6af7f9bdc4411eb07ff71870cc76e3af3f43256843b0400cb48f79c421b6018e965902f9c2d837a31ddf85228ba53e5497f4a74abfb1ac544d9be147691af5fa89e3ee82e9c3a084879c8cc61034721a356f9e48aba77c5b17554f907cc0f4ab610cf70a36d1a2e7a2cdb8c83cd18e1f4725ceb17ebdfb8d196fd7f6e81bf10004c1bd1674e6df9c56ad54749f0ddca5817b199835dd089c4bf67012c49de07c9ba00aee3312413ef2b725daf8652db76e937471abd6389b01a9957
RSA_PUB = rsa.RSAPublicNumbers(65537, RSA_N).public_key()
CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890!@#$%^&*()-=_+~`{}[]|:<>?/."

CN_SOURCES = [
    "https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols=socks5&country=CN",
    "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=socks5&country=CN&proxy_format=ipport&format=text",
    "https://www.proxy-list.download/api/v1/get?type=socks5&country=CN",
]

SOURCES = [
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/socks5/data.txt",
    "https://cdn.jsdelivr.net/gh/proxifly/free-proxy-list@main/proxies/protocols/socks5/data.txt",
    "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=socks5&proxy_format=ipport&format=text",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
    "https://proxylist.geonode.com/api/proxy-list?limit=500&page=1&sort_by=lastChecked&sort_type=desc&protocols=socks5",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt",
    "https://raw.githubusercontent.com/roosterkid/openproxylist/main/SOCKS5_RAW.txt",
    "https://raw.githubusercontent.com/zloi-user/hideip.me/main/socks5.txt",
    "https://www.proxy-list.download/api/v1/get?type=socks5",
]


def log(*a):
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), *a, flush=True)


def fetch(url):
    try:
        req = urllib.request.Request(url, headers={"user-agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as exc:
        log("source failed", url[:70], repr(exc)[:100])
        return ""


def parse(text):
    ips = set()
    if text.lstrip().startswith("{") or text.lstrip().startswith("["):
        try:
            data = json.loads(text)
            items = data.get("data") if isinstance(data, dict) else data
            for item in items or []:
                ip, port = item.get("ip"), item.get("port")
                if ip and port:
                    ips.add("%s:%s" % (ip, port))
            if ips:
                return ips
        except Exception:
            pass
    for m in re.finditer(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})", text):
        ip, port = m.group(1), int(m.group(2))
        if all(0 <= int(x) <= 255 for x in ip.split(".")) and 0 < port < 65536:
            ips.add("%s:%d" % (ip, port))
    return ips


def normalize_proxy(line):
    """把用户输入规范化成 host:port；不支持带用户名密码的 SOCKS5（Playwright 侧无法透传认证）。"""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    s = re.sub(r"^socks5h?://", "", s, flags=re.I)
    s = s.split("#", 1)[0].strip()
    m = re.fullmatch(r"([A-Za-z0-9._-]+):(\d{1,5})", s)
    if not m:
        return None
    host, port = m.group(1), int(m.group(2))
    if "@" in host or not (0 < port < 65536):
        return None
    return "%s:%d" % (host, port)


def load_custom_proxies():
    """读取用户自定义节点（文件 + 环境变量），去重并保持填写顺序。"""
    raw = []
    try:
        with open(os.environ.get("CUSTOM_PROXIES_FILE", CUSTOM_FILE)) as f:
            raw += list(f)
    except OSError:
        pass
    raw += re.split(r"[,\s;]+", os.environ.get(CUSTOM_ENV, ""))
    out = []
    for line in raw:
        px = normalize_proxy(line)
        if px and px not in out:
            out.append(px)
    return out


def load_subscription_nodes():
    """订阅拉取到的节点，只作为筛查候选，不保底写入代理池。"""
    try:
        with open(os.environ.get("SUBS_NODES_FILE", SUBS_NODES_FILE)) as f:
            raw = list(f)
    except OSError:
        return []
    out = []
    for line in raw:
        px = normalize_proxy(line)
        if px and px not in out:
            out.append(px)
    return out


def compose_output(verified, custom):
    """自定义节点即使本轮没通过验证也保留（用户显式配置，信任用户），
    但把通过 t=7 验证的节点排在前面，坏节点由 host_app 的 DEAD_UNTIL 机制降权。"""
    out = [p for p in custom if p in verified]
    out += [p for p in verified if p not in out]
    out += [p for p in custom if p not in out]
    return out


def make_body():
    key = "".join(secrets.choice(CHARS) for _ in range(16))
    now = int(time.time() * 1000)
    start = now - (1500 + random.randint(0, 1999))
    href = "https://web.vip.miui.com/page/info/mio/mio/checkIn?app_version=dev.260301"
    sha1 = "da39a3ee5e6b4b0d3255bfef95601890afd80709"
    env = {
        "p1": "0.1", "p2": "mobile", "p3": "Linux aarch64", "p4": "Gecko", "p5": "zh-CN",
        "p6": "Netscape", "p7": "Mozilla", "p8": True, "p9": CAPTCHA_UA, "p10": 480,
        "p11": start, "p12": 400, "p13": 889, "p14": 400, "p15": 889, "p16": 400, "p17": 889,
        "p18": href, "p19": "", "p20": sha1, "p21": [], "p22": 0, "p23": sha1, "p24": [],
        "p25": "7aa15835f0fb66193cee09677a16773e39acee87",
        "p26": "49cef82d48f24a7d036c4ce9344570dd3a09e71c",
        "p27": "", "p28": "", "p29": 8 + random.randint(0, 27), "p30": "", "p31": "",
        "p32": "0.74", "p33": [], "p34": href,
    }
    action = {"a%d" % i: ([400, 889] if i == 1 else []) for i in range(1, 15)}
    payload = json.dumps({
        "type": 1, "startTs": start, "endTs": now, "env": env, "action": action,
        "force": False, "talkBack": False, "uid": "",
        "nonce": {"t": now // 1000, "r": random.randint(0, 9007199254740991)},
        "version": "2.0", "scene": "GROW_UP_CHECKIN",
    }, separators=(",", ":"))
    padder = sympad.PKCS7(128).padder()
    data = padder.update(payload.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(key.encode("ascii")), modes.CBC(b"0102030405060708")).encryptor()
    d = base64.b64encode(enc.update(data) + enc.finalize()).decode()
    s = base64.b64encode(RSA_PUB.encrypt(base64.b64encode(key.encode()), padding.PKCS1v15())).decode()
    return urllib.parse.urlencode({"s": s, "d": d, "a": "GROW_UP_CHECKIN"})


def curl(px, url, timeout=6, data=None, headers=None):
    cmd = ["curl", "-sS", "--max-time", str(timeout), "--noproxy", "", "-x", "socks5h://" + px]
    if data is not None:
        cmd += ["-X", "POST", "-H", "content-type: application/x-www-form-urlencoded", "--data-binary", data]
    for h in headers or []:
        cmd += ["-H", h]
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 3)
        return p.stdout or ""
    except Exception:
        return ""


def config_ok(px, timeout=None):
    out = curl(px, TEST_URL, timeout or CONFIG_TIMEOUT, headers=["user-agent: " + CAPTCHA_UA])
    # 兼容 JSONP 包装（cb({...})）、字段大小写与空格差异；不再依赖字符串字面匹配。
    try:
        start = out.find("(")
        end = out.rfind(")")
        body = out[start + 1:end] if start != -1 and end > start else out
        cfg = json.loads(body)
        if isinstance(cfg, dict):
            for wrapper in ("data", "entity"):
                if isinstance(cfg.get(wrapper), dict):
                    cfg = cfg[wrapper]
                    break
        if isinstance(cfg, dict):
            val = cfg.get("reCAPTCHA")
            if val is None:
                val = cfg.get("recaptcha")
            return val is False or (isinstance(val, str) and val.lower() == "false")
    except Exception:
        pass
    compact = out.replace(" ", "").lower()
    return '"recaptcha":false' in compact


def data_is_t7(px, timeout=None):
    url = DATA_URL + str(int(time.time() * 1000))
    out = curl(px, url, timeout or DATA_TIMEOUT, data=make_body(), headers=DATA_HEADERS)
    try:
        j = json.loads(out)
        cu = (j.get("data") or j.get("entity") or {}).get("url") or ""
        if not cu:
            return False
        q = parse_qs(urlparse(cu).query)
        return q.get("t", [""])[0] == "7" and bool(q.get("c", [""])[0]) and bool(q.get("l", [""])[0])
    except Exception:
        return False


def check(px):
    try:
        return px if (config_ok(px) and data_is_t7(px)) else None
    except Exception:
        return None


def main():
    now = time.time()
    if os.path.exists(LOCK):
        try:
            if now - os.path.getmtime(LOCK) < LOCK_STALE_SEC:
                log("another refresh running; exit")
                return
        except OSError:
            pass
    open(LOCK, "w").write(str(now))
    try:
        old = set()
        if os.path.exists(OUT):
            old = {l.strip() for l in open(OUT) if l.strip() and not l.startswith("#")}
        custom = load_custom_proxies()
        log("custom proxies:", len(custom), custom)
        sub_nodes = load_subscription_nodes()
        log("subscription nodes:", len(sub_nodes))
        cand_cn = set(sub_nodes)
        for src in CN_SOURCES:
            got = parse(fetch(src))
            log("cn-source", src[:78], "->", len(got))
            cand_cn |= got
        cand = set(old) | cand_cn | set(custom)
        for src in SOURCES:
            got = parse(fetch(src))
            log("source", src[:78], "->", len(got))
            cand |= got
        cand.discard("")
        log("candidates:", len(cand), "cn-specific:", len(cand_cn))
        verified = []
        # 自定义节点与上次存活节点优先做完整验证（config_ok + data_is_t7）。
        priority = list(dict.fromkeys(list(custom) + sorted(old)))
        if priority:
            with cf.ThreadPoolExecutor(max_workers=OLD_WORKERS) as ex:
                for px in ex.map(check, priority):
                    if px and px not in verified:
                        verified.append(px)
            log("priority alive (t=7 verified):", len(verified))
        # 1) CN 专属候选（小列表，超时放宽、并发降低，避免把慢节点误判为超时）
        cn_rest = sorted(cand_cn - set(verified) - set(custom) - old)
        passed = []
        if cn_rest:
            with cf.ThreadPoolExecutor(max_workers=CN_WORKERS) as ex:
                for px, ok in zip(cn_rest, ex.map(config_ok, cn_rest)):
                    if ok:
                        passed.append(px)
            log("cn-specific config-passed:", len(passed), "/", len(cn_rest))
        # 2) 大列表抽样（用更短超时控制整轮刷新耗时）
        rest = [p for p in (cand - set(verified) - cand_cn - set(custom) - old)]
        random.shuffle(rest)
        sample = rest[:SAMPLE_SIZE]
        if sample:
            with cf.ThreadPoolExecutor(max_workers=SAMPLE_WORKERS) as ex:
                for px, ok in zip(sample, ex.map(lambda p: config_ok(p, SAMPLE_CONFIG_TIMEOUT), sample)):
                    if ok:
                        passed.append(px)
        log("testing t=7 data for", len(passed), "config-passed")
        with cf.ThreadPoolExecutor(max_workers=DATA_WORKERS) as ex:
            for px in ex.map(lambda p: p if data_is_t7(p) else None, passed):
                if px and px not in verified:
                    verified.append(px)
        log("total good (t=7 verified):", len(verified), verified)
        # 用户自定义节点即使本轮没通过验证也保底写入，避免免费源全挂时无代理可用。
        good = compose_output(verified, custom)
        log("final proxy list:", len(good), good)
        if good:
            tmp = OUT + ".tmp"
            with open(tmp, "w") as f:
                f.write("\n".join(good) + "\n")
            os.chmod(tmp, 0o644)
            os.replace(tmp, OUT)
        else:
            log("no proxies at all; keep old file")
    except Exception as exc:  # noqa: BLE001
        log("refresh crashed:", repr(exc))
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    main()
