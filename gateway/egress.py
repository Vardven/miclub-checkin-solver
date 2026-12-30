"""出口池（egress pool）：求解服务唯一知道「从哪条大陆线路出去」的地方。

两条来源合并成一个池：
  1. cn_proxies.txt —— refresh_proxies.py / 代理订阅写入的节点（host:port 或 socks5://...）。
  2. 手机出口注册 —— android-exit 的 SSH 反向隧道在服务器上落成 127.0.0.1:10808，
     App 启动隧道后 POST /v1/egress/register 把它登记进来（kind=phone，带 ttl）。

auto 仓库永远不碰代理：它只调用 /v1/jobs，由本池决定走哪条出口。
"""
import json
import os
import socket
import struct
import threading
import time

from . import protocol

KINDS = ("proxy", "phone", "node")
DEFAULT_DEAD_TTL = 900
DEFAULT_TTL = 600


def _parse(endpoint):
    """'socks5://user:pass@h:p' / 'http://h:p' / 'h:p' -> dict"""
    raw = str(endpoint or "").strip()
    scheme, auth, host, port = "socks5", "", "", 0
    if "://" in raw:
        scheme, raw = raw.split("://", 1)
        scheme = scheme.lower()
    if "@" in raw:
        auth, raw = raw.rsplit("@", 1)
    if raw.startswith("["):  # [v6]:port
        host, _, rest = raw[1:].partition("]")
        port = int(rest.lstrip(":") or 0) if rest.lstrip(":") else 0
    else:
        host, _, p = raw.rpartition(":")
        port = int(p) if p.isdigit() else 0
    return {"scheme": scheme, "auth": auth, "host": host, "port": port, "raw": str(endpoint).strip()}


def probe_endpoint(endpoint, timeout=6.0, target=("www.baidu.com", 80)):
    """做一次真实握手，判断这条出口是否还能用。返回 (ok, ms, error)。"""
    started = time.time()
    p = _parse(endpoint)
    if not p["host"] or not p["port"]:
        return False, 0, "endpoint 格式不对，应为 host:port"
    try:
        sock = socket.create_connection((p["host"], p["port"]), timeout=timeout)
    except OSError as exc:
        return False, int((time.time() - started) * 1000), "connect: %s" % exc
    try:
        sock.settimeout(timeout)
        if p["scheme"].startswith("socks"):
            sock.sendall(b"\x05\x01\x00")
            head = sock.recv(2)
            if len(head) < 2 or head[0] != 5 or head[1] != 0:
                return False, int((time.time() - started) * 1000), "socks5 握手被拒绝"
            host_b = target[0].encode()
            req = b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + struct.pack("!H", target[1])
            sock.sendall(req)
            reply = sock.recv(4)
            if len(reply) < 2 or reply[1] != 0:
                return False, int((time.time() - started) * 1000), "socks5 CONNECT 失败 code=%s" % (reply[1] if len(reply) > 1 else "?")
            return True, int((time.time() - started) * 1000), ""
        # http 代理：CONNECT 目标
        req = ("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (target[0], target[1], target[0], target[1])).encode()
        sock.sendall(req)
        line = sock.recv(64).split(b"\r\n", 1)[0]
        if b" 200" in line:
            return True, int((time.time() - started) * 1000), ""
        return False, int((time.time() - started) * 1000), "http CONNECT 失败: %s" % line.decode("latin1", "replace")
    except OSError as exc:
        return False, int((time.time() - started) * 1000), str(exc)
    finally:
        try:
            sock.close()
        except OSError:
            pass


class EgressPool:
    def __init__(self, proxy_file, registry_file, dead_ttl=DEFAULT_DEAD_TTL):
        self.proxy_file = proxy_file
        self.registry_file = registry_file
        self.dead_ttl = dead_ttl
        self._lock = threading.RLock()
        self._registry = {}      # name -> {name, endpoint, kind, expiresAt, addedAt, lastOkAt, lastProbeAt, deadUntil, error}
        self._last_good = None
        self._load_registry()

    # ---- 持久化 ----
    def _load_registry(self):
        try:
            with open(self.registry_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        now = time.time()
        with self._lock:
            for name, item in (raw.get("nodes") or {}).items():
                if not isinstance(item, dict) or not item.get("endpoint"):
                    continue
                expires = float(item.get("expiresAt") or 0)
                if expires and expires < now:
                    continue
                self._registry[name] = {
                    "name": name,
                    "endpoint": str(item["endpoint"]),
                    "kind": item.get("kind") if item.get("kind") in KINDS else "node",
                    "addedAt": float(item.get("addedAt") or now),
                    "expiresAt": expires,
                    "lastOkAt": float(item.get("lastOkAt") or 0),
                    "lastProbeAt": float(item.get("lastProbeAt") or 0),
                    "deadUntil": 0.0,
                    "error": "",
                }

    def _save_registry(self):
        with self._lock:
            data = {"updatedAt": time.time(), "nodes": {
                n: {k: v for k, v in item.items() if k in ("endpoint", "kind", "addedAt", "expiresAt", "lastOkAt", "lastProbeAt")}
                for n, item in self._registry.items() if item["kind"] != "proxy"
            }}
        try:
            os.makedirs(os.path.dirname(self.registry_file), exist_ok=True)
            tmp = self.registry_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.registry_file)
        except OSError:
            pass

    # ---- 文件节点 ----
    def _file_endpoints(self):
        try:
            lines = [l.strip() for l in open(self.proxy_file, encoding="utf-8") if l.strip() and not l.strip().startswith("#")]
        except OSError:
            return []
        return list(dict.fromkeys(lines))

    # ---- 对外 ----
    def _registered(self, now=None):
        """未过期的登记节点，按 endpoint 建索引（同一 endpoint 只保留一条，最新登记的胜出）。"""
        now = time.time() if now is None else now
        out = {}
        with self._lock:
            for item in self._registry.values():
                if item["expiresAt"] and item["expiresAt"] < now:
                    continue
                cur = out.get(item["endpoint"])
                if cur is None or item.get("addedAt", 0) >= cur.get("addedAt", 0):
                    out[item["endpoint"]] = item
        return out

    def nodes(self):
        now = time.time()
        out = []
        registered = self._registered(now)
        for ep in self._file_endpoints():
            # 同一物理出口（例如 custom_proxies.txt 里的 127.0.0.1:10808 与手机隧道
            # 自动登记的 auto:127.0.0.1:10808）只算一条，以登记节点为准。
            if ep in registered:
                continue
            out.append({"name": ep, "endpoint": ep, "kind": "proxy", "source": "file",
                        "alive": True, "dead": False})
        for item in registered.values():
            out.append({
                "name": item["name"], "endpoint": item["endpoint"], "kind": item["kind"],
                "source": "register", "alive": True,
                "dead": item["deadUntil"] > now,
                "expiresAt": int(item["expiresAt"] * 1000) if item["expiresAt"] else None,
                "lastOkAt": int(item["lastOkAt"] * 1000) if item["lastOkAt"] else None,
                "lastProbeAt": int(item["lastProbeAt"] * 1000) if item["lastProbeAt"] else None,
                "error": item.get("error") or "",
            })
        return out

    def endpoints(self):
        """给求解内核用的出口顺序：最近成功的排第一，其次随机，已标死的排最后。"""
        import random
        now = time.time()
        eps = self._file_endpoints()
        with self._lock:
            for item in self._registry.values():
                if item["expiresAt"] and item["expiresAt"] < now:
                    continue
                if item["deadUntil"] <= now:
                    eps.append(item["endpoint"])
        eps = list(dict.fromkeys(eps))
        with self._lock:
            good = self._last_good
        alive = [e for e in eps if e != good]
        random.shuffle(alive)
        return ([good] + alive) if good in eps else alive

    def mark(self, endpoint, ok=False, dead=False):
        with self._lock:
            if ok:
                self._last_good = endpoint
                for item in self._registry.values():
                    if item["endpoint"] == endpoint:
                        item["deadUntil"] = 0.0
                        item["lastOkAt"] = time.time()
                        item["error"] = ""
            elif dead:
                for item in self._registry.values():
                    if item["endpoint"] == endpoint:
                        item["deadUntil"] = time.time() + self.dead_ttl
                if self._last_good == endpoint:
                    self._last_good = None
        if dead:
            self._save_registry()

    def register(self, name, endpoint, kind="node", ttl_sec=DEFAULT_TTL):
        name = str(name or "").strip()[:64]
        endpoint = str(endpoint or "").strip()[:200]
        if not name or not endpoint:
            raise protocol.ApiError("E_BAD_REQUEST", "register 需要 name 与 endpoint")
        if kind not in KINDS:
            kind = "node"
        now = time.time()
        with self._lock:
            old = self._registry.get(name)
            # 同一个 endpoint 只留一条：手动登记的名字覆盖自动登记的 auto:xxx
            last_ok = old["lastOkAt"] if old else 0.0
            for other, item in list(self._registry.items()):
                if other != name and item["endpoint"] == endpoint:
                    last_ok = max(last_ok, item.get("lastOkAt", 0.0))
                    del self._registry[other]
            self._registry[name] = {
                "name": name, "endpoint": endpoint, "kind": kind,
                "addedAt": now,
                "expiresAt": now + ttl_sec if ttl_sec else 0.0,
                "lastOkAt": last_ok,
                "lastProbeAt": now,
                "deadUntil": 0.0,
                "error": "",
            }
        self._save_registry()
        return self._registry[name]

    def unregister(self, name):
        with self._lock:
            existed = self._registry.pop(name, None) is not None
        if existed:
            self._save_registry()
        return existed

    def autodetect(self, endpoints):
        """自动登记本机隧道口（手机出口 App 的 SSH 反向隧道 127.0.0.1:10808）。

        手机端不需要改代码、也不需要把 SOLVER_TOKEN 打进 APK：隧道一起来，
        求解端自己探到就登记；隧道断了就标死，等下一次探活恢复。
        """
        now = time.time()
        changed = False
        for ep in endpoints:
            ep = str(ep or "").strip()
            if not ep:
                continue
            name = "auto:" + ep
            ok, ms, err = probe_endpoint(ep, timeout=3)
            with self._lock:
                item = self._registry.get(name)
                if item is None:
                    # 用户手动登记过同一 endpoint（比如「红米K70E」），就复用那条，不再另建 auto:xxx
                    for other in self._registry.values():
                        if other["endpoint"] == ep:
                            item = other
                            break
                if ok:
                    if item is None:
                        self._registry[name] = {
                            "name": name, "endpoint": ep, "kind": "phone",
                            "addedAt": now, "expiresAt": 0.0, "lastOkAt": now,
                            "lastProbeAt": now, "deadUntil": 0.0, "error": "",
                        }
                        changed = True
                    else:
                        item["lastOkAt"] = now
                        item["lastProbeAt"] = now
                        item["deadUntil"] = 0.0
                        item["error"] = ""
                elif item is not None:
                    item["lastProbeAt"] = now
                    item["error"] = err
                    if item["deadUntil"] <= now:
                        item["deadUntil"] = now + 120
                        changed = True
        if changed:
            self._save_registry()
        return changed

    def probe(self, name=None):
        """探活：name 为空时探所有注册节点（文件节点只探前 8 条，避免刷爆）。"""
        now = time.time()
        targets = []
        seen_ep = set()
        with self._lock:
            for item in self._registry.values():
                if name and item["name"] != name:
                    continue
                if item["endpoint"] in seen_ep:
                    continue
                seen_ep.add(item["endpoint"])
                targets.append((item["name"], item["endpoint"], True))
        reg_eps = set(self._registered(now))
        if name:
            # 文件节点的 name 就是 endpoint；按名字探活时也要能匹配到，否则前端点「探活」会拿到空结果
            for ep in self._file_endpoints():
                if ep == name and ep not in reg_eps and ep not in seen_ep:
                    seen_ep.add(ep)
                    targets.append((ep, ep, False))
        else:
            for ep in self._file_endpoints()[:8]:
                if ep in reg_eps:
                    continue  # 与登记节点同一出口，不重复探
                targets.append((ep, ep, False))
        results = []
        for nm, ep, registered in targets:
            ok, ms, err = probe_endpoint(ep)
            results.append({"name": nm, "endpoint": ep, "ok": ok, "ms": ms, "error": err})
            if registered:
                with self._lock:
                    item = self._registry.get(nm)
                    if item is not None:
                        item["lastProbeAt"] = now
                        item["error"] = err
                        if ok:
                            item["lastOkAt"] = now
                            item["deadUntil"] = 0.0
                            if item["expiresAt"]:
                                item["expiresAt"] = max(item["expiresAt"], now + DEFAULT_TTL)
                        else:
                            item["deadUntil"] = now + min(self.dead_ttl, 120)
            if ok:
                self.mark(ep, ok=True)
        if any(r["ok"] for r in results if r["name"] != name):
            self._save_registry()
        return results

    def stats(self):
        nodes = self.nodes()
        return {
            "total": len(nodes),
            "phones": sum(1 for n in nodes if n["kind"] == "phone"),
            "dead": sum(1 for n in nodes if n.get("dead")),
            "lastGood": self._last_good,
        }
