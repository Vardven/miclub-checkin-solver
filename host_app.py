#!/usr/bin/env python3
"""Panel + API gateway for miclub-checkin-solver (control plane).

This process is stable: it owns auth, the web panel, the kernel registry, logs and
proxy-pool state. All solving is delegated to the active kernel directory
(kernels/<version>/) via subprocesses, so activating another kernel takes effect on
the next request without restarting this service or touching systemd.

POST /solve                {gt, challenge, pageUrl, userAgent} -> GeeTest validate
POST /xiaomi/checkin-token {k?, locale?, timeoutMs?}         -> Xiaomi check-in token
GET  /health                                                (shape preserved)
GET  /                                                        -> management panel

POST endpoints still require X-Auth-Token (SOLVER_TOKEN), so existing callers
(Cloudflare Worker etc.) need no changes. The web panel uses a signed HttpOnly cookie.
"""
import hashlib
import hmac
import json
import mimetypes
import os
import random
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import kernels
import subscriptions

BASE = kernels.BASE
PORT = int(os.environ.get("PORT", "8880"))
NODE = os.environ.get("NODE_BIN", "node")
PYTHON_BIN = os.environ.get("PYTHON_BIN", sys.executable or "python3")
PROXY_FILE = kernels.PROXY_FILE
LOG_DIR = kernels.LOG_DIR
STATIC_DIR = os.path.join(BASE, "static")
PROXY_LOG = os.environ.get("PROXY_LOG", os.path.join(LOG_DIR, "cn_proxies.log"))
XIAOMI_K = os.environ.get("XIAOMI_K", "3dc42a135a8d45118034d1ab68213073")
PROXY_STALE_SEC = 1800
COOKIE_TTL = 86400
STARTED = time.time()

LOCK = threading.Lock()
REFRESHING = False
REFRESH_GUARD = threading.Lock()

STATE_LOCK = threading.Lock()
LAST_GOOD = None
DEAD_UNTIL = {}
DEAD_TTL_SEC = 900
SSE_LOCK = threading.Lock()
SSE_COUNT = 0
MAX_SSE = 4
SERVICE_LOG = os.path.join(LOG_DIR, "service.log")
CUSTOM_FILE = kernels.CUSTOM_FILE


def read_token():
    tok = os.environ.get("SOLVER_TOKEN", "").strip()
    if tok:
        return tok
    try:
        for line in open(os.path.join(BASE, ".env")):
            if line.startswith("SOLVER_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


TOKEN = read_token()


def log(*args):
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), *args, flush=True)


def load_proxies():
    try:
        all_lines = [l.strip() for l in open(PROXY_FILE) if l.strip() and not l.startswith("#")]
    except OSError:
        all_lines = []
    now = time.time()
    with STATE_LOCK:
        alive = [p for p in all_lines if DEAD_UNTIL.get(p, 0) <= now]
        if not alive:
            DEAD_UNTIL.clear()
            alive = list(all_lines)
        alive = list(dict.fromkeys(alive))
        if LAST_GOOD in alive:
            alive.remove(LAST_GOOD)
            random.shuffle(alive)
            return [LAST_GOOD] + alive
        random.shuffle(alive)
        return alive


def mark_proxy_result(px, ok=False, dead=False):
    global LAST_GOOD
    with STATE_LOCK:
        if ok:
            LAST_GOOD = px
            DEAD_UNTIL.pop(px, None)
        elif dead:
            DEAD_UNTIL[px] = time.time() + DEAD_TTL_SEC
            if LAST_GOOD == px:
                LAST_GOOD = None
            log("proxy marked dead for %ds: %s" % (DEAD_TTL_SEC, px))


def trigger_refresh():
    global REFRESHING
    with REFRESH_GUARD:
        if REFRESHING:
            return
        REFRESHING = True

    def run():
        global REFRESHING
        proc = None
        try:
            kern = kernels.resolve()
            if not kern:
                log("no active kernel; skip proxy refresh")
            else:
                os.makedirs(os.path.dirname(PROXY_LOG), exist_ok=True)
                with open(PROXY_LOG, "a") as logf:
                    proc = subprocess.Popen(
                        [PYTHON_BIN, kernels.script(kern["version"], "refresh_proxies.py")],
                        stdout=logf, stderr=subprocess.STDOUT,
                        cwd=kern["dir"], env=kern["env"])
                try:
                    proc.wait(timeout=900)
                except subprocess.TimeoutExpired:
                    log("refresh script timed out; killing")
                    proc.kill()
                    proc.wait()
        except Exception as exc:  # noqa: BLE001
            log("refresh spawn failed", repr(exc))
        finally:
            with REFRESH_GUARD:
                REFRESHING = False

    threading.Thread(target=run, daemon=True).start()


def proxy_watcher():
    last_trigger = 0.0
    while True:
        time.sleep(120)
        try:
            stale = True
            if os.path.exists(PROXY_FILE):
                stale = (time.time() - os.path.getmtime(PROXY_FILE)) > PROXY_STALE_SEC
            if (stale or not load_proxies()) and time.time() - last_trigger > PROXY_STALE_SEC:
                last_trigger = time.time()
                log("proxy list stale/empty; triggering refresh")
                trigger_refresh()
        except Exception as exc:  # noqa: BLE001
            log("watcher error", repr(exc))


def solve(gt, challenge):
    kern = kernels.resolve()
    if not kern:
        return {"success": False, "error": "no active kernel"}
    try:
        p = subprocess.run(
            [PYTHON_BIN, kernels.script(kern["version"], "kernel_solve.py"), gt, challenge],
            cwd=kern["dir"], env=kern["env"], capture_output=True, text=True, timeout=120)
        lines = [l for l in (p.stdout or "").splitlines() if l.strip().startswith("{")]
        res = json.loads(lines[-1]) if lines else {"success": False, "error": "kernel no output: " + (p.stderr or "")[-300:]}
    except subprocess.TimeoutExpired:
        res = {"success": False, "error": "kernel solve timeout"}
    except Exception as exc:  # noqa: BLE001
        res = {"success": False, "error": repr(exc)[:300]}
    res["version"] = kern["version"]
    return res


def xiaomi_checkin_token(k, locale, max_total_sec=80.0):
    started = time.time()
    kern = kernels.resolve()
    if not kern:
        return {"success": False, "error": "no active kernel"}, 200
    proxies = load_proxies()
    if not proxies:
        trigger_refresh()
        return {"success": False, "error": "no CN proxies configured yet (refreshing)"}, 200
    node_script = kernels.script(kern["version"], "run_checkin.mjs")
    tried = []
    dead = set()
    rounds = 0
    for round_no in range(1, 7):
        if time.time() - started > max_total_sec - 14:
            break
        alive = [px for px in proxies[:8] if px not in dead]
        if not alive:
            break
        for px in alive:
            left = max_total_sec - (time.time() - started)
            if left < 14:
                break
            timeout_sec = min(45, int(left))
            rounds += 1
            log("xiaomi-token kernel=%s proxy=%s round=%d budget=%ds" % (kern["version"], px, round_no, timeout_sec))
            try:
                p = subprocess.run([NODE, node_script, px, k, locale, str(timeout_sec * 1000)],
                                   cwd=kern["dir"], env=kern["env"],
                                   capture_output=True, text=True, timeout=timeout_sec + 8)
                lines = [l for l in (p.stdout or "").splitlines() if l.strip().startswith("{")]
                res = json.loads(lines[-1]) if lines else {"success": False, "error": "node no output: " + (p.stderr or "")[-160:]}
            except subprocess.TimeoutExpired:
                res = {"success": False, "error": "node timeout", "proxyDead": True}
            except Exception as exc:  # noqa: BLE001
                res = {"success": False, "error": repr(exc)[:200], "proxyDead": True}
            tried.append({"proxy": px, "error": res.get("error", "")[:120], "ms": res.get("elapsedMs")})
            log("xiaomi-token result proxy=%s success=%s err=%s ms=%s" % (px, res.get("success"), str(res.get("error", ""))[:120], res.get("elapsedMs")))
            if res.get("success") and res.get("token"):
                mark_proxy_result(px, ok=True)
                out = {"success": True, "token": res["token"], "proxy": px,
                       "elapsedMs": int((time.time() - started) * 1000), "version": kern["version"]}
                kernels.record_run({"api": "checkin-token", "version": kern["version"], "success": True,
                                    "proxy": px, "ms": out["elapsedMs"], "attempts": rounds})
                return out, 200
            if res.get("proxyDead") or res.get("nonCn"):
                dead.add(px)
                mark_proxy_result(px, dead=True)
    trigger_refresh()
    kernels.record_run({"api": "checkin-token", "version": kern["version"], "success": False,
                        "ms": int((time.time() - started) * 1000), "attempts": rounds,
                        "error": "all proxies failed", "tried": tried[-6:]})
    return {"success": False, "error": "all proxies failed", "tried": tried}, 200


# ---- Panel support helpers --------------------------------------------------
LOG_TYPES = ("runs", "service", "proxy")


def log_path(log_type):
    if log_type == "proxy":
        return PROXY_LOG
    if log_type == "runs":
        return kernels.RUNS_FILE
    return SERVICE_LOG


def read_log_lines(log_type, limit=300, query=""):
    try:
        with open(log_path(log_type), encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return [], 0
    lines = [l.rstrip("\r\n") for l in lines]
    total = len(lines)
    q = (query or "").lower()
    if q:
        lines = [l for l in lines if q in l.lower()]
    return lines[-max(1, int(limit)):], total


def parse_custom_text(text):
    """Return normalized active nodes from custom_proxies.txt-like text."""
    import re
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^socks5h?://", "", s, flags=re.I).split("#", 1)[0].strip()
        m = re.fullmatch(r"([A-Za-z0-9._-]+):(\d{1,5})", s)
        if m and 0 < int(m.group(2)) < 65536:
            px = "%s:%d" % (m.group(1), int(m.group(2)))
            if px not in out:
                out.append(px)
    return out


def read_custom_text():
    try:
        with open(CUSTOM_FILE, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def write_custom_text(text):
    text = str(text or "")[:20000]
    os.makedirs(BASE, exist_ok=True)
    tmp = CUSTOM_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text.rstrip() + "\n")
    os.replace(tmp, CUSTOM_FILE)
    return {"success": True, "items": parse_custom_text(text), "text": text}


def proxy_pool_state():
    try:
        with open(PROXY_FILE, encoding="utf-8") as f:
            pool = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except OSError:
        pool = []
    custom = set(parse_custom_text(read_custom_text()))
    subs = set(subscriptions.data()["nodes"])
    now = time.time()
    with STATE_LOCK:
        dead = dict(DEAD_UNTIL)
        last_good = LAST_GOOD
    items = []
    for px in pool:
        items.append({
            "proxy": px,
            "source": "custom" if px in custom else ("subscription" if px in subs else "free"),
            "deadUntil": int(dead.get(px, 0)) if dead.get(px, 0) > now else 0,
            "lastGood": px == last_good,
        })
    return {"success": True, "items": items, "count": len(items),
            "custom": sorted(custom), "subscriptionNodes": len(subs),
            "lastGood": last_good, "refreshing": REFRESHING}


def sign_cookie():
    exp = int(time.time()) + COOKIE_TTL
    sig = hmac.new(TOKEN.encode(), str(exp).encode(), hashlib.sha256).hexdigest()
    return "%d.%s" % (exp, sig)


def cookie_ok(raw):
    if not raw or not TOKEN:
        return False
    for part in raw.split(";"):
        part = part.strip()
        if not part.startswith("solver_session="):
            continue
        val = part.split("=", 1)[1]
        try:
            exp_s, sig = val.split(".", 1)
            exp = int(exp_s)
        except (ValueError, AttributeError):
            return False
        want = hmac.new(TOKEN.encode(), exp_s.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, want) and exp > time.time():
            return True
    return False


class Handler(BaseHTTPRequestHandler):
    server_version = "gt-solver/3.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_raw(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        provided = self.headers.get("X-Auth-Token", "")
        if provided and TOKEN and hmac.compare_digest(provided, TOKEN):
            return True
        if cookie_ok(self.headers.get("Cookie", "")):
            return True
        log("unauthorized from %s %s" % (self.client_address[0], self.headers.get("User-Agent", "")[:40]))
        self._send(401, {"success": False, "error": "unauthorized"})
        return False

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _serve_static(self, path):
        rel = "index.html" if path in ("/", "/index.html") else path[len("/static/"):]
        rel = rel.split("?")[0]
        target = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not target.startswith(STATIC_DIR + os.sep) or not os.path.isfile(target):
            return self._send_raw(404, b"not found", "text/plain; charset=utf-8")
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        with open(target, "rb") as f:
            body = f.read()
        self._send_raw(200, body, ctype + ("; charset=utf-8" if ctype.startswith("text/") or "javascript" in ctype else ""),
                       {"Cache-Control": "no-cache"})

    def _api_get(self, path, q):
        def one(key, default=None):
            return q.get(key, [default])[0]

        if path == "/api/status":
            s = kernels.status()
            s["uptimeSec"] = int(time.time() - STARTED)
            s["refreshing"] = REFRESHING
            s["lastGood"] = LAST_GOOD
            s["securityMode"] = kernels.read_settings()["securityMode"]
            return self._send(200, s)
        if path == "/api/metrics":
            return self._send(200, kernels.metrics())
        if path == "/api/kernels":
            return self._send(200, {"success": True, "active": kernels.active_version(),
                                    "roles": kernels.roles(), "items": kernels.list_kernels()})
        if path == "/api/settings":
            v = kernels.active_version()
            return self._send(200, {"success": True, "settings": kernels.read_settings(),
                                    "securityModes": list(kernels.SECURITY_MODES),
                                    "activeVersion": v,
                                    "params": kernels.read_params(v) if v else {},
                                    "defaults": kernels.DEFAULT_PARAMS,
                                    "subscriptionIntervalMin": subscriptions.data()["intervalMin"]})
        if path == "/api/proxies":
            return self._send(200, proxy_pool_state())
        if path == "/api/proxies/custom":
            text = read_custom_text()
            return self._send(200, {"success": True, "text": text, "items": parse_custom_text(text)})
        if path == "/api/subscriptions":
            return self._send(200, dict({"success": True}, **subscriptions.data()))
        if path == "/api/logs/download":
            t = one("type", "service")
            if t not in LOG_TYPES:
                return self._send(400, {"success": False, "error": "invalid log type"})
            try:
                with open(log_path(t), "rb") as f:
                    body = f.read()
            except OSError:
                body = b""
            name = {"runs": "runs.jsonl", "service": "service.log", "proxy": "cn_proxies.log"}[t]
            return self._send_raw(200, body, "text/plain; charset=utf-8",
                                  {"Content-Disposition": 'attachment; filename="%s"' % name})
        if path == "/api/logs/stream":
            return self._sse(one("type", "service"))
        if path == "/api/logs/runs":
            return self._send(200, {"success": True, "items": kernels.read_runs(
                limit=one("limit", "200"), query=one("q", ""),
                result=one("result"), version=one("version"))})
        if path == "/api/logs":
            t = one("type", "service")
            if t not in LOG_TYPES:
                return self._send(400, {"success": False, "error": "invalid log type"})
            if t == "runs":
                items = kernels.read_runs(limit=one("limit", "200"), query=one("q", ""),
                                          result=one("result"), version=one("version"))
                return self._send(200, {"success": True, "type": t, "items": items, "total": len(items)})
            lines, total = read_log_lines(t, one("limit", "300"), one("q", ""))
            return self._send(200, {"success": True, "type": t, "items": lines, "total": total})
        if path.startswith("/api/kernels/") and path.endswith("/params"):
            v = path[len("/api/kernels/"):-len("/params")]
            if not kernels.valid_name(v) or not kernels.kernel_dir(v):
                return self._send(404, {"success": False, "error": "kernel not found"})
            return self._send(200, {"success": True, "version": v, "params": kernels.read_params(v),
                                    "defaults": kernels.DEFAULT_PARAMS})
        return self._send(404, {"success": False, "error": "not found"})

    def _api_post(self, path, data):
        if path == "/api/kernels/activate":
            return self._send(200, kernels.activate(str(data.get("version") or "")))
        if path == "/api/kernels/install":
            return self._send(200, kernels.fetch_kernel(str(data.get("branch") or "main")))
        if path.startswith("/api/kernels/") and path.endswith("/params"):
            v = path[len("/api/kernels/"):-len("/params")]
            return self._send(200, kernels.write_params(v, data))
        if path == "/api/proxies/refresh":
            trigger_refresh()
            return self._send(200, {"success": True, "refreshing": REFRESHING})
        if path == "/api/proxies/custom":
            return self._send(200, write_custom_text(data.get("text")))
        if path == "/api/settings":
            return self._send(200, kernels.write_settings(data))
        if path == "/api/subscriptions":
            return self._send(200, subscriptions.add(data.get("url")))
        if path == "/api/subscriptions/interval":
            return self._send(200, subscriptions.set_interval(data.get("minutes")))
        if path == "/api/subscriptions/pull":
            return self._send(200, subscriptions.pull_one())
        if path.startswith("/api/subscriptions/") and path.endswith("/refresh"):
            sid = path[len("/api/subscriptions/"):-len("/refresh")].strip("/")
            return self._send(200, subscriptions.pull_one(sid))
        if path.startswith("/api/subscriptions/") and path.endswith("/toggle"):
            sid = path[len("/api/subscriptions/"):-len("/toggle")].strip("/")
            return self._send(200, subscriptions.set_enabled(sid, data.get("enabled")))
        return self._send(404, {"success": False, "error": "not found"})

    def _panel_guard(self, path):
        """Security settings only guard the panel / management API, never the solver endpoints."""
        if path == "/health" or path in ("/solve", "/xiaomi/checkin-token"):
            return True
        if path.startswith("/api/") or path in ("/", "/index.html") or path.startswith("/static/"):
            if not kernels.panel_allowed(self.client_address[0]):
                self._send(403, {"success": False, "error": "panel access denied by security settings"})
                return False
        return True

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path, q = parsed.path, parse_qs(parsed.query)
        if not self._panel_guard(path):
            return
        if path == "/health":
            return self._send(200, {"ok": True, "warm": True, "proxies": kernels.status()["proxies"],
                                    "activeVersion": kernels.active_version()})
        if path in ("/", "/index.html") or path.startswith("/static/"):
            return self._serve_static(path)
        if path.startswith("/api/"):
            if not self._authed():
                return
            return self._api_get(path, q)
        return self._send(404, {"success": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if not self._panel_guard(path):
            return
        if path == "/api/login":
            data = self._read_json()
            tok = str(data.get("token") or "")
            if not TOKEN or not hmac.compare_digest(tok, TOKEN):
                return self._send(401, {"success": False, "error": "invalid token"})
            cookie = "solver_session=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d" % (sign_cookie(), COOKIE_TTL)
            self._send_json_with_headers(200, {"success": True}, {"Set-Cookie": cookie})
            return
        if path == "/api/logout":
            return self._send_json_with_headers(200, {"success": True},
                                                {"Set-Cookie": "solver_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
        if path == "/solve":
            if not self._authed():
                return
            try:
                data = self._read_json()
                gt = str(data.get("gt") or "").strip()
                challenge = str(data.get("challenge") or "").strip()
                if not gt or not challenge:
                    return self._send(400, {"success": False, "error": "missing gt or challenge"})
                started = time.time()
                result = solve(gt, challenge)
                result.setdefault("elapsed_ms", int((time.time() - started) * 1000))
                kernels.record_run({"api": "solve", "version": result.get("version"),
                                    "success": bool(result.get("success")),
                                    "ms": result.get("elapsed_ms"), "error": result.get("error", "")})
                return self._send(200, result)
            except Exception as exc:  # noqa: BLE001
                log("solve error:", repr(exc))
                traceback.print_exc()
                return self._send(200, {"success": False, "error": str(exc)[:500]})
        if path == "/xiaomi/checkin-token":
            if not self._authed():
                return
            try:
                data = self._read_json()
                k = str(data.get("k") or XIAOMI_K)
                locale = str(data.get("locale") or "zh_CN")
                try:
                    limit = float(data.get("timeoutMs") or 85000) / 1000.0
                except Exception:  # noqa: BLE001
                    limit = 85.0
                limit = max(20.0, min(100.0, limit))
                res, code = xiaomi_checkin_token(k, locale, limit)
                return self._send(code, res)
            except Exception as exc:  # noqa: BLE001
                log("xiaomi-token error:", repr(exc))
                traceback.print_exc()
                return self._send(200, {"success": False, "error": str(exc)[:300]})
        if path.startswith("/api/"):
            if not self._authed():
                return
            return self._api_post(path, self._read_json())
        return self._send(404, {"success": False, "error": "not found"})

    def do_DELETE(self):  # noqa: N802
        path = self.path.split("?")[0]
        if not self._panel_guard(path):
            return
        if not self._authed():
            return
        if path.startswith("/api/kernels/"):
            return self._send(200, kernels.remove(path[len("/api/kernels/"):]))
        if path.startswith("/api/subscriptions/"):
            sid = path[len("/api/subscriptions/"):].strip("/")
            return self._send(200, subscriptions.remove(sid))
        if path == "/api/logs":
            t = parse_qs(urlparse(self.path).query).get("type", ["service"])[0]
            if t not in LOG_TYPES:
                return self._send(400, {"success": False, "error": "invalid log type"})
            try:
                with open(log_path(t), "w", encoding="utf-8"):
                    pass
            except OSError as exc:
                return self._send(200, {"success": False, "error": str(exc)[:200]})
            return self._send(200, {"success": True, "type": t})
        return self._send(404, {"success": False, "error": "not found"})

    def _sse(self, log_type):
        """Server-Sent Events tail of a log file. Limited connections; auto-expires."""
        global SSE_COUNT
        if log_type not in LOG_TYPES:
            return self._send(400, {"success": False, "error": "invalid log type"})
        with SSE_LOCK:
            if SSE_COUNT >= MAX_SSE:
                return self._send(429, {"success": False, "error": "too many live streams"})
            SSE_COUNT += 1
        path = log_path(log_type)
        try:
            pos = os.path.getsize(path) if os.path.exists(path) else 0
        except OSError:
            pos = 0
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            deadline = time.time() + 300
            beat = 0
            while time.time() < deadline:
                time.sleep(2)
                try:
                    size = os.path.getsize(path) if os.path.exists(path) else 0
                    if size < pos:
                        pos = 0  # file was truncated / cleared
                    if size > pos:
                        with open(path, "rb") as f:
                            f.seek(pos)
                            chunk = f.read(size - pos)
                        pos = size
                        lines = chunk.decode("utf-8", "replace").splitlines()
                        payload = json.dumps({"type": log_type, "lines": lines[-100:]}, ensure_ascii=False)
                        self.wfile.write(("data: " + payload + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    beat += 1
                    if beat % 8 == 0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with SSE_LOCK:
                SSE_COUNT -= 1

    def _send_json_with_headers(self, code, payload, headers):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class Server(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True


if __name__ == "__main__":
    threading.Thread(target=proxy_watcher, daemon=True).start()
    threading.Thread(target=subscriptions.watcher, daemon=True).start()
    log("listening on 0.0.0.0:%d (token %s, active kernel %s)" %
        (PORT, "set" if TOKEN else "MISSING", kernels.active_version() or "NONE"))
    Server(("0.0.0.0", PORT), Handler).serve_forever()
