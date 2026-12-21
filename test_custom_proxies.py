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


def check(name, got, expected):
    global failed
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

# 放宽后的筛查参数（免费代理 6 秒超时会大量误杀）
check("config timeout >= 12s", rp.CONFIG_TIMEOUT >= 12, True)
check("data timeout >= 12s", rp.DATA_TIMEOUT >= 12, True)
check("CN workers <= 24", rp.CN_WORKERS <= 24, True)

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
check("custom kept when free lists empty",
      rp.compose_output([], ["c:3"]), ["c:3"])
check("no duplicates",
      rp.compose_output(["a:1"], ["a:1"]), ["a:1"])
check("verified only",
      rp.compose_output(["a:1", "b:2"], []), ["a:1", "b:2"])

print("TOTAL", len(NORM) + 3 + 4 + 4, "FAILED", failed)
sys.exit(1 if failed else 0)
