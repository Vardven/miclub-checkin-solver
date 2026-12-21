#!/usr/bin/env python3
"""自定义代理节点解析 / 保底逻辑的离线单测：stub 掉 cryptography 后加载模块，不触发任何网络。"""
import os
import sys
import types
import tempfile
import shutil

# --- stub cryptography（本机未安装，只为让模块可导入）---
class _Dummy:
    def public_key(self):
        return self
    def encryptor(self):
        return self
    def decryptor(self):
        return self
    def update(self, data):
        return data
    def finalize(self):
        return b""

mods = {}
for name in (
    "cryptography", "cryptography.hazmat", "cryptography.hazmat.primitives",
    "cryptography.hazmat.primitives.padding",
    "cryptography.hazmat.primitives.asymmetric",
    "cryptography.hazmat.primitives.asymmetric.padding",
    "cryptography.hazmat.primitives.asymmetric.rsa",
    "cryptography.hazmat.primitives.ciphers",
    "cryptography.hazmat.primitives.ciphers.algorithms",
    "cryptography.hazmat.primitives.ciphers.modes",
):
    mods[name] = types.ModuleType(name)
mods["cryptography.hazmat.primitives.padding"].PKCS7 = lambda n: _Dummy()
mods["cryptography.hazmat.primitives.asymmetric.padding"].PKCS1v15 = lambda: _Dummy()
mods["cryptography.hazmat.primitives.asymmetric.rsa"].RSAPublicNumbers = lambda e, n: _Dummy()
mods["cryptography.hazmat.primitives.ciphers"].Cipher = lambda a, m: _Dummy()
mods["cryptography.hazmat.primitives.ciphers.algorithms"].AES = lambda k: _Dummy()
mods["cryptography.hazmat.primitives.ciphers.modes"].CBC = lambda iv: _Dummy()
sys.modules.update(mods)

import refresh_proxies as rp  # noqa: E402

failed = 0
total = 0


def check(name, got, expected):
    global failed, total
    total += 1
    ok = got == expected
    failed += 0 if ok else 1
    print(("PASS" if ok else "FAIL"), name, "->", repr(got), "(expected", repr(expected), ")")


NORM = [
    ("plain", "1.2.3.4:1080", "1.2.3.4:1080"),
    ("socks5 prefix", "socks5://1.2.3.4:1080", "1.2.3.4:1080"),
    ("socks5h prefix", "socks5h://1.2.3.4:1080", "1.2.3.4:1080"),
    ("domain", "proxy.example.com:2000", "proxy.example.com:2000"),
    ("inline comment", "1.2.3.4:1080 # my node", "1.2.3.4:1080"),
    ("comment", "# 1.2.3.4:1080", None),
    ("blank", "   ", None),
    ("no port", "1.2.3.4", None),
    ("port zero", "1.2.3.4:0", None),
    ("port too big", "1.2.3.4:99999", None),
    ("auth not supported", "user:pass@1.2.3.4:1080", None),
    ("http url not supported", "http://1.2.3.4:1080/x", None),
]
for name, raw, expected in NORM:
    check("normalize " + name, rp.normalize_proxy(raw), expected)

# 放宽后的筛查参数（代理 6 秒超时会大量误杀）
check("config timeout >= 12s", rp.CONFIG_TIMEOUT >= 12, True)
check("data timeout >= 12s", rp.DATA_TIMEOUT >= 12, True)
check("CN workers <= 24", rp.CN_WORKERS <= 24, True)
# 项目不内置任何代理来源，也不保留抓取公开列表的能力
check("no builtin source lists", hasattr(rp, "CN_SOURCES") or hasattr(rp, "SOURCES"), False)
check("no public-list fetcher", hasattr(rp, "fetch") or hasattr(rp, "parse"), False)

tmpd = tempfile.mkdtemp(prefix="solver-custom-")
saved = {k: os.environ.get(k) for k in ("CUSTOM_PROXIES_FILE", "CUSTOM_PROXIES")}
try:
    p = os.path.join(tmpd, "nodes.txt")
    with open(p, "w") as f:
        f.write("# comment\n1.2.3.4:1080\n\nsocks5://5.6.7.8:2000\n1.2.3.4:1080\nbad-line\n")
    os.environ["CUSTOM_PROXIES_FILE"] = p
    os.environ["CUSTOM_PROXIES"] = "9.9.9.9:3000, 5.6.7.8:2000"
    check("file+env merged, deduped, ordered",
          rp.load_custom_proxies(), ["1.2.3.4:1080", "5.6.7.8:2000", "9.9.9.9:3000"])

    os.environ["CUSTOM_PROXIES_FILE"] = os.path.join(tmpd, "missing.txt")
    check("missing file falls back to env", rp.load_custom_proxies(), ["9.9.9.9:3000", "5.6.7.8:2000"])

    os.environ["CUSTOM_PROXIES"] = ""
    check("no custom nodes at all", rp.load_custom_proxies(), [])
finally:
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(tmpd, ignore_errors=True)

# 输出编排：验证通过的优先，自定义节点保底保留，且不重复
check("verified custom first",
      rp.compose_output(["a:1", "b:2"], ["b:2", "c:3"]), ["b:2", "a:1", "c:3"])
check("custom kept when nothing verified",
      rp.compose_output([], ["c:3"]), ["c:3"])
check("no duplicates",
      rp.compose_output(["a:1"], ["a:1"]), ["a:1"])
check("verified only",
      rp.compose_output(["a:1", "b:2"], []), ["a:1", "b:2"])

# 回归：完整跑一次 main（全部验证函数 mock 掉），候选只来自用户自定义节点与订阅缓存，
# 确保 data 阶段写进代理池的只有地址字符串，不会把 data_is_t7 的布尔返回值混进去。
tmpd2 = tempfile.mkdtemp(prefix="solver-main-")
saved2 = {k: os.environ.get(k) for k in ("CUSTOM_PROXIES_FILE", "CUSTOM_PROXIES", "SUBS_NODES_FILE")}
_state = (rp.OUT, rp.LOCK, rp.config_ok, rp.data_is_t7, rp.SAMPLE_SIZE)
try:
    rp.OUT = os.path.join(tmpd2, "cn_proxies.txt")
    rp.LOCK = os.path.join(tmpd2, "cn_proxies.lock")
    custom_path = os.path.join(tmpd2, "custom.txt")
    with open(custom_path, "w") as f:
        f.write("1.2.3.4:1080\n")
    subs_path = os.path.join(tmpd2, "subscription_nodes.txt")
    with open(subs_path, "w") as f:
        f.write("5.6.7.8:2000\n9.9.9.9:3000\n")
    os.environ["CUSTOM_PROXIES_FILE"] = custom_path
    os.environ["SUBS_NODES_FILE"] = subs_path
    os.environ.pop("CUSTOM_PROXIES", None)
    rp.SAMPLE_SIZE = 2000
    rp.config_ok = lambda px, timeout=None: True
    rp.data_is_t7 = lambda px, timeout=None: True
    rp.main()
    try:
        with open(rp.OUT) as f:
            lines = [l.strip() for l in f if l.strip()]
    except OSError:
        lines = []
    check("main writes only proxy strings", all(rp.normalize_proxy(l) == l for l in lines) and bool(lines), True)
    check("main keeps custom node", "1.2.3.4:1080" in lines, True)
    check("main adds verified subscription node", "5.6.7.8:2000" in lines, True)
    # 没有任何用户节点时也不应崩溃，且不写出新代理池
    rp.OUT = os.path.join(tmpd2, "empty_pool.txt")
    os.environ["SUBS_NODES_FILE"] = os.path.join(tmpd2, "no_such_file.txt")
    os.environ["CUSTOM_PROXIES_FILE"] = os.path.join(tmpd2, "no_such_custom.txt")
    rp.main()
    check("empty user input creates no pool", os.path.exists(rp.OUT), False)
finally:
    (rp.OUT, rp.LOCK, rp.config_ok, rp.data_is_t7, rp.SAMPLE_SIZE) = _state
    for k, v in saved2.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(tmpd2, ignore_errors=True)

print("TOTAL", total, "FAILED", failed)
sys.exit(1 if failed else 0)
