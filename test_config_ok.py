#!/usr/bin/env python3
"""针对 refresh_proxies.config_ok 的离线单测：stub 掉 cryptography 后加载模块，mock curl。"""
import sys
import types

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

CASES = [
    # (name, mocked curl output, expected)
    ("jsonp no space", 'cb({"reCAPTCHA":false,"gt":"x"})', True),
    ("jsonp with space", 'cb({"reCAPTCHA": false})', True),
    ("jsonp nested data", 'cb({"data":{"reCAPTCHA":false}})', True),
    ("jsonp nested entity", 'cb({"entity":{"reCAPTCHA": false}})', True),
    ("lowercase key", 'cb({"recaptcha":false})', True),
    ("string value", 'cb({"reCAPTCHA":"false"})', True),
    ("bare json", '{"reCAPTCHA":false}', True),
    ("true -> reject", 'cb({"reCAPTCHA":true})', False),
    ("missing -> reject", 'cb({"gt":"x"})', False),
    ("garbage -> reject", 'not json at all', False),
    ("empty -> reject", '', False),
]

failed = 0
for name, out, expected in CASES:
    rp.curl = lambda *a, **k: out  # noqa: E731
    got = rp.config_ok("1.2.3.4:1080")
    ok = got == expected
    failed += 0 if ok else 1
    print(("PASS" if ok else "FAIL"), name, "->", got, "(expected", expected, ")")

print("TOTAL", len(CASES), "FAILED", failed)
sys.exit(1 if failed else 0)
