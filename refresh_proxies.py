#!/usr/bin/env python3
"""Collect free SOCKS5 proxies and keep only ones that Xiaomi treats as mainland-China
exits: the captcha config says reCAPTCHA is off AND an actual /captcha/v2/data request
returns a GeeTest click challenge (t=7). Writes cn_proxies.txt next to this script."""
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

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "cn_proxies.txt")
LOCK = os.path.join(BASE, "cn_proxies.lock")
LOCK_STALE_SEC = 900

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


def config_ok(px):
    out = curl(px, TEST_URL, 6, headers=["user-agent: " + CAPTCHA_UA])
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


def data_is_t7(px):
    url = DATA_URL + str(int(time.time() * 1000))
    out = curl(px, url, 10, data=make_body(), headers=DATA_HEADERS)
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
            old = {l.strip() for l in open(OUT) if l.strip()}
        cand_cn = set()
        for src in CN_SOURCES:
            got = parse(fetch(src))
            log("cn-source", src[:78], "->", len(got))
            cand_cn |= got
        cand = set(old) | cand_cn
        for src in SOURCES:
            got = parse(fetch(src))
            log("source", src[:78], "->", len(got))
            cand |= got
        cand.discard("")
        log("candidates:", len(cand), "cn-specific:", len(cand_cn))
        good = []
        if old:
            with cf.ThreadPoolExecutor(max_workers=16) as ex:
                for px in ex.map(check, sorted(old)):
                    if px:
                        good.append(px)
            log("old alive (t=7 verified):", len(good))
        # 1) test all CN-specific candidates (small list)
        cn_rest = sorted(cand_cn - set(good) - old)
        passed = []
        if cn_rest:
            with cf.ThreadPoolExecutor(max_workers=48) as ex:
                for px, ok in zip(cn_rest, ex.map(config_ok, cn_rest)):
                    if ok:
                        passed.append(px)
            log("cn-specific config-passed:", len(passed), "/", len(cn_rest))
        # 2) sample the big unfiltered lists
        rest = [p for p in (cand - set(good) - cand_cn)]
        random.shuffle(rest)
        sample = rest[:900]
        if sample:
            with cf.ThreadPoolExecutor(max_workers=64) as ex:
                for px, ok in zip(sample, ex.map(config_ok, sample)):
                    if ok:
                        passed.append(px)
        log("testing t=7 data for", len(passed), "config-passed")
        with cf.ThreadPoolExecutor(max_workers=16) as ex:
            for px in ex.map(lambda p: p if data_is_t7(p) else None, passed):
                if px and px not in good:
                    good.append(px)
        log("total good (t=7 verified):", len(good), good)
        if good:
            tmp = OUT + ".tmp"
            with open(tmp, "w") as f:
                f.write("\n".join(good) + "\n")
            os.chmod(tmp, 0o644)
            os.replace(tmp, OUT)
        else:
            log("no good proxies found; keep old file")
    except Exception as exc:  # noqa: BLE001
        log("refresh crashed:", repr(exc))
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    main()
