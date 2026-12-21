#!/usr/bin/env python3
"""Offline tests for proxy subscriptions: parsing, SSRF guard, CRUD and pull."""
import base64
import os
import shutil
import sys
import tempfile

import subscriptions as sub

FAILED = 0
TOTAL = 0


def check(name, got, expected):
    global FAILED, TOTAL
    TOTAL += 1
    ok = got == expected
    FAILED += 0 if ok else 1
    print(("PASS" if ok else "FAIL"), name, "->", repr(got), "(expected", repr(expected), ")")


tmp = tempfile.mkdtemp(prefix="solver-subs-test-")
sub.SUBS_FILE = os.path.join(tmp, "config", "subscriptions.json")
sub.NODES_FILE = os.path.join(tmp, "config", "subscription_nodes.txt")
os.makedirs(os.path.dirname(sub.SUBS_FILE), exist_ok=True)
try:
    # ---- normalize ----
    check("normalize plain", sub.normalize_proxy("1.2.3.4:1080"), "1.2.3.4:1080")
    check("normalize socks5", sub.normalize_proxy("socks5://1.2.3.4:1080"), "1.2.3.4:1080")
    check("normalize uri path", sub.normalize_proxy("socks5h://1.2.3.4:1080/?a=1"), "1.2.3.4:1080")
    check("normalize domain", sub.normalize_proxy("proxy.example.com:2000"), "proxy.example.com:2000")
    check("normalize comment", sub.normalize_proxy("# 1.2.3.4:1080"), None)
    check("normalize bad port", sub.normalize_proxy("1.2.3.4:99999"), None)
    check("normalize private", sub.normalize_proxy("192.168.1.1:1080"), None)
    check("normalize loopback", sub.normalize_proxy("127.0.0.1:1080"), None)
    check("normalize auth", sub.normalize_proxy("user:pass@1.2.3.4:1080"), None)

    # ---- parse formats ----
    plain = "# nodes\n1.2.3.4:1080\n5.6.7.8:2000\nsocks5://9.10.11.12:3000\n"
    check("parse plain", sub.parse_nodes(plain), ["1.2.3.4:1080", "5.6.7.8:2000", "9.10.11.12:3000"])
    clash = ("proxies:\n"
             "  - {name: a, server: 11.22.33.44, port: 1080, type: socks5}\n"
             "  - name: b\n    server: 55.66.77.88\n    port: 2000\n    type: socks5\n")
    check("parse clash yaml", sub.parse_nodes(clash), ["11.22.33.44:1080", "55.66.77.88:2000"])
    b64 = base64.b64encode(b"8.8.4.4:1080\n1.1.2.2:2000\n").decode()
    check("parse base64", sub.parse_nodes(b64), ["8.8.4.4:1080", "1.1.2.2:2000"])
    check("parse empty", sub.parse_nodes(""), [])
    check("parse dedupe", sub.parse_nodes("1.2.3.4:1080\n1.2.3.4:1080"), ["1.2.3.4:1080"])
    import json as _json
    json_obj = _json.dumps({"data": [{"ip": "11.22.33.44", "port": 1080},
                                     {"ip": "55.66.77.88", "port": "2000"},
                                     {"ip": "192.168.1.1", "port": 8080}]})
    check("parse json object", sub.parse_nodes(json_obj), ["11.22.33.44:1080", "55.66.77.88:2000"])
    check("parse json array", sub.parse_nodes(_json.dumps([{"ip": "8.8.4.4", "port": 1080}])),
          ["8.8.4.4:1080"])
    check("parse json invalid falls through", sub.parse_nodes("{not json}\n1.2.3.4:1080"), ["1.2.3.4:1080"])

    # ---- SSRF guard (no network) ----
    for url in ("http://127.0.0.1/x", "http://192.168.1.1/x", "http://10.0.0.1/x",
                "file:///etc/passwd", "ftp://1.2.3.4/x", "http://user:pw@example.com/x",
                "http://169.254.169.254/latest/meta-data", "http://[::1]/x"):
        ok, why = sub._safe_url(url)
        check("ssrf reject " + url[:34], ok, False)

    # ---- CRUD / interval ----
    check("initial empty", sub.data()["items"], [])
    a = sub.add("https://example.com/subs.txt")
    check("add ok", a["success"], True)
    check("add duplicate rejected", sub.add("https://example.com/subs.txt")["success"], False)
    check("add reject bad url", sub.add("http://127.0.0.1/x")["success"], False)
    check("add reject empty", sub.add("")["success"], False)
    sid = a["id"]
    check("one item", len(sub.data()["items"]), 1)
    check("default interval", sub.data()["intervalMin"], 30)
    check("set interval", sub.set_interval(90), {"success": True, "intervalMin": 90})
    check("set interval clamp", sub.set_interval(1)["intervalMin"], 5)
    check("set interval invalid", sub.set_interval("abc")["success"], False)
    check("toggle off", sub.set_enabled(sid, False)["success"], True)
    check("toggle state", sub.data()["items"][0]["enabled"], False)
    check("toggle unknown", sub.set_enabled("nope", True)["success"], False)

    # ---- pull with mocked fetch ----
    saved = sub.fetch
    sub.fetch = lambda url: ("1.2.3.4:1080\n5.6.7.8:2000\n", "")
    try:
        r = sub.pull_one(sid)
        check("pull one success", r["success"], True)
        check("pull count", r["results"][0]["count"], 2)
        check("pull nodeCount", r["nodeCount"], 2)
        check("node cache written", sub.data()["nodes"], ["1.2.3.4:1080", "5.6.7.8:2000"])
        check("item lastFetch set", sub.data()["items"][0]["lastFetch"] > 0, True)
        sub.fetch = lambda url: ("", "connection refused")
        r2 = sub.pull_one(sid)
        check("pull error recorded", r2["results"][0]["error"], "connection refused")
        sub.fetch = lambda url: ("", "")
        r3 = sub.pull_one(sid)
        check("pull empty body", r3["results"][0]["error"], "no valid socks5 nodes in response")
    finally:
        sub.fetch = saved

    check("remove ok", sub.remove(sid)["success"], True)
    check("items empty after remove", sub.data()["items"], [])
    check("nodes cleared after remove", sub.data()["nodes"], [])
    check("remove unknown", sub.remove("nope")["success"], False)

    print("TOTAL", TOTAL, "FAILED", FAILED)
    sys.exit(1 if FAILED else 0)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
