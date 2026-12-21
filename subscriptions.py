#!/usr/bin/env python3
"""Proxy subscriptions: fetch nodes from user-supplied URLs, parse common formats,
cache them for refresh_proxies.py to verify, and pull on a configurable interval.

Stored in config/subscriptions.json (never in the repo). Fetched node addresses go to
config/subscription_nodes.txt, which the active kernel's refresh_proxies.py reads as
additional candidates. Subscription nodes are NOT trusted blindly: they still have to
pass config_ok + data_is_t7 before entering cn_proxies.txt.
"""
import base64
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

import kernels

SUBS_FILE = kernels.SUBS_FILE
NODES_FILE = os.path.join(kernels.CONFIG_DIR, "subscription_nodes.txt")
DEFAULT_INTERVAL_MIN = 30
MAX_BYTES = 2 * 1024 * 1024
FETCH_TIMEOUT = 10
MAX_ITEMS = 50

_lock = threading.Lock()


def _atomic_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read():
    try:
        with open(SUBS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"intervalMin": DEFAULT_INTERVAL_MIN, "lastPull": 0, "items": []}


def _write(data):
    with _lock:
        _atomic_json(SUBS_FILE, data)
    return data


def data():
    d = _read()
    try:
        with open(NODES_FILE, encoding="utf-8") as f:
            nodes = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except OSError:
        nodes = []
    return {
        "intervalMin": int(d.get("intervalMin") or DEFAULT_INTERVAL_MIN),
        "lastPull": int(d.get("lastPull") or 0),
        "items": list(d["items"]),
        "nodes": nodes,
        "nodeCount": len(nodes),
    }


def normalize_proxy(line):
    """Normalize one subscription entry to host:port, mirroring refresh_proxies.py."""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    s = re.sub(r"^[a-z0-9+.-]+://", "", s, flags=re.I)
    s = s.split("#", 1)[0].strip()
    s = s.split("/", 1)[0].strip()
    m = re.fullmatch(r"([A-Za-z0-9._-]+):(\d{1,5})", s)
    if not m:
        return None
    host, port = m.group(1), int(m.group(2))
    if "@" in host or not (0 < port < 65536):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return None
    except ValueError:
        pass  # hostname, keep
    return "%s:%d" % (host, port)


def parse_nodes(text):
    """Parse plain ip:port, Clash YAML, base64 and JSON proxy lists."""
    if not text:
        return []
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            d = json.loads(stripped)
            items = d.get("data") if isinstance(d, dict) else d
            if isinstance(items, dict):
                items = items.get("proxies") or items.get("data") or []
            found = []
            for it in items or []:
                if isinstance(it, dict) and it.get("ip") and it.get("port"):
                    px = normalize_proxy("%s:%s" % (it["ip"], it["port"]))
                    if px and px not in found:
                        found.append(px)
            if found:
                return found
        except (ValueError, TypeError):
            pass
    compact = re.sub(r"\s+", "", text)
    if len(compact) > 16 and re.fullmatch(r"[A-Za-z0-9+/=]+", compact):
        try:
            decoded = base64.b64decode(compact + "=" * (-len(compact) % 4)).decode("utf-8", "replace")
            if sum(c.isprintable() or c in "\r\n\t" for c in decoded) / max(1, len(decoded)) > 0.9:
                text = decoded
        except Exception:  # noqa: BLE001
            pass
    out = []

    def add(host, port):
        px = normalize_proxy("%s:%s" % (host, port))
        if px and px not in out:
            out.append(px)

    # Clash / YAML: pair server + port in the same proxy block
    for block in re.split(r"(?m)^\s*-+\s", text):
        sm = re.search(r"\bserver\s*:\s*['\"]?([A-Za-z0-9._-]+)", block)
        pm = re.search(r"\bport\s*:\s*['\"]?(\d{1,5})", block)
        if sm and pm:
            add(sm.group(1), pm.group(1))
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Za-z0-9._-]+:\d{1,5}", line):
            host, port = line.split(":", 1)
            add(host, port)
    for host, port in re.findall(r"(?<![\w.])([A-Za-z0-9._-]+):(\d{2,5})", text):
        add(host, port)
    return out


def _safe_url(url):
    """SSRF guard: only http(s), no private/loopback/reserved targets, resolve DNS first."""
    try:
        p = urlparse(url)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:120]
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return False, "only http/https URLs without credentials are allowed"

    def bad(ip_str):
        try:
            ip = ipaddress.ip_address(ip_str)
            return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved \
                or ip.is_multicast or ip.is_unspecified
        except ValueError:
            return False

    host = p.hostname
    try:
        if bad(host):
            return False, "private/loopback address is not allowed"
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80))
        for info in infos:
            if bad(info[4][0]):
                return False, "DNS resolves to a private/loopback address"
    except socket.gaierror:
        return False, "cannot resolve host"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:120]
    return True, ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    ok, why = _safe_url(url)
    if not ok:
        return "", why
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(url, headers={"user-agent": "miclub-checkin-solver-subscriptions/1.0"})
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            return "", "response larger than 2MB"
        return body.decode("utf-8", "replace"), ""
    except Exception as exc:  # noqa: BLE001
        return "", str(exc)[:180]


def _write_nodes(items):
    merged = []
    for it in items:
        for px in it.get("nodes") or []:
            if px not in merged:
                merged.append(px)
    os.makedirs(os.path.dirname(NODES_FILE), exist_ok=True)
    tmp = NODES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(merged) + ("\n" if merged else ""))
    os.replace(tmp, NODES_FILE)
    return merged


def add(url):
    url = str(url or "").strip()
    if not url:
        return {"success": False, "error": "empty url"}
    ok, why = _safe_url(url)
    if not ok:
        return {"success": False, "error": why}
    d = _read()
    if len(d["items"]) >= MAX_ITEMS:
        return {"success": False, "error": "too many subscriptions"}
    if any(it.get("url") == url for it in d["items"]):
        return {"success": False, "error": "subscription already exists"}
    item = {"id": "s_" + secrets.token_hex(4), "url": url, "enabled": True,
            "lastFetch": 0, "count": 0, "error": "", "nodes": []}
    d["items"].append(item)
    _write(d)
    return {"success": True, "id": item["id"]}


def remove(sub_id):
    d = _read()
    before = len(d["items"])
    d["items"] = [it for it in d["items"] if it.get("id") != sub_id]
    if len(d["items"]) == before:
        return {"success": False, "error": "subscription not found"}
    _write(d)
    _write_nodes(d["items"])
    return {"success": True}


def set_enabled(sub_id, enabled):
    d = _read()
    hit = False
    for it in d["items"]:
        if it.get("id") == sub_id:
            it["enabled"] = bool(enabled)
            hit = True
    if not hit:
        return {"success": False, "error": "subscription not found"}
    _write(d)
    _write_nodes(d["items"])
    return {"success": True}


def set_interval(minutes):
    try:
        v = max(5, min(1440, int(minutes)))
    except (TypeError, ValueError):
        return {"success": False, "error": "invalid interval"}
    d = _read()
    d["intervalMin"] = v
    _write(d)
    return {"success": True, "intervalMin": v}


def pull_one(sub_id=None):
    """Fetch one (or all enabled) subscriptions, refresh the node cache."""
    d = _read()
    targets = [it for it in d["items"]
               if (sub_id is None and it.get("enabled")) or it.get("id") == sub_id]
    if sub_id and not targets:
        return {"success": False, "error": "subscription not found"}
    results = []
    for it in targets:
        body, err = fetch(it["url"])
        nodes = parse_nodes(body) if not err else []
        it["lastFetch"] = int(time.time())
        it["count"] = len(nodes)
        it["error"] = err or ("" if nodes else "no valid socks5 nodes in response")
        it["nodes"] = nodes
        results.append({"id": it["id"], "url": it["url"], "count": len(nodes), "error": it["error"]})
    d["lastPull"] = int(time.time())
    _write(d)
    merged = _write_nodes(d["items"])
    return {"success": True, "results": results, "nodeCount": len(merged), "lastPull": d["lastPull"]}


def watcher(stop_event=None):
    """Background periodic pull (started by the gateway)."""
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        time.sleep(30)
        try:
            d = _read()
            interval = int(d.get("intervalMin") or DEFAULT_INTERVAL_MIN) * 60
            if d["items"] and time.time() - int(d.get("lastPull") or 0) >= interval:
                pull_one()
        except Exception:  # noqa: BLE001
            pass
