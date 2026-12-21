#!/usr/bin/env python3
"""Regression guard: this project must never ship proxy sources or proxy nodes.

The author provides no proxies. All nodes come from the user's own custom_proxies.txt,
CUSTOM_PROXIES env, or subscriptions added in the panel (runtime files, gitignored).
"""
import os
import subprocess
import sys

FAILED = 0
TOTAL = 0


def check(name, got, expected):
    global FAILED, TOTAL
    TOTAL += 1
    ok = got == expected
    FAILED += 0 if ok else 1
    print(("PASS" if ok else "FAIL"), name, "->", repr(got), "(expected", repr(expected), ")")


BASE = os.path.dirname(os.path.abspath(__file__))
SKIP_SELF = "test_no_builtin_proxies.py"

try:
    files = subprocess.check_output(["git", "ls-files"], cwd=BASE, text=True).splitlines()
except Exception:  # noqa: BLE001
    files = []
    for root, dirs, names in os.walk(BASE):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__", "models")]
        for n in names:
            files.append(os.path.relpath(os.path.join(root, n), BASE))

text_files = []
for rel in files:
    if rel.endswith(SKIP_SELF) or rel.endswith("LICENSE"):
        continue
    p = os.path.join(BASE, rel)
    try:
        with open(p, encoding="utf-8") as f:
            text_files.append((rel, f.read()))
    except (OSError, UnicodeDecodeError):
        pass

# Historical built-in free-proxy sources (must never appear in the repo again).
FORBIDDEN = [
    "proxylist.geonode.com", "api.proxyscrape.com", "www.proxy-list.download",
    "proxifly/free-proxy-list", "TheSpeedX/PROXY-List", "monosans/proxy-list",
    "hookzof/socks5_list", "roosterkid/openproxylist", "zloi-user/hideip.me",
    "cdn.jsdelivr.net/gh/proxifly", "free-proxy-list/get",
]
for token in FORBIDDEN:
    hits = [rel for rel, body in text_files if token in body]
    check("no builtin source " + token[:34], hits, [])

# No runtime proxy/subscription data may be committed.
RUNTIME = ["cn_proxies.txt", "custom_proxies.txt", "config/subscriptions.json",
          "config/subscription_nodes.txt", ".env"]
for rel in RUNTIME:
    check("runtime file not tracked: " + rel, rel in files, False)

rp = dict(text_files).get("refresh_proxies.py", "")
check("refresh_proxies has no source lists", "CN_SOURCES" in rp or "SOURCES =" in rp, False)
check("refresh_proxies has no list fetcher", "urllib.request" in rp or "def fetch(" in rp, False)
check("refresh_proxies documents user-only nodes", "NO proxy sources" in rp, True)

inst = dict(text_files).get("install.sh", "")
check("install.sh does not fetch public lists", "抓取公开代理列表" in inst, False)
check("install.sh tells user to add nodes", "不内置任何代理来源或节点" in inst, True)

readme = dict(text_files).get("README.md", "")
check("README declares no builtin proxies", "不内置任何代理来源或代理节点" in readme, True)

print("TOTAL", TOTAL, "FAILED", FAILED)
sys.exit(1 if FAILED else 0)
