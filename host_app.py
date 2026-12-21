#!/usr/bin/env python3
"""Self-hosted captcha + Xiaomi miverify relay service (runs on the host, port 8880).

POST /solve                {gt, challenge, pageUrl, userAgent}  -> GeeTest validate (API solver)
POST /xiaomi/checkin-token {k?, locale?, timeoutMs?}            -> Xiaomi check-in verify token
                            (fresh challenge via a mainland-China proxy -> headless Chromium
                             through the same proxy -> model click -> Xiaomi verify POST -> token)
GET  /health

All POST endpoints require X-Auth-Token (SOLVER_TOKEN environment variable or .env file).
"""
import hmac
import json
import os
import random
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import bili_ticket_gt_python as bt

BASE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8880"))
NODE = os.environ.get("NODE_BIN", "node")
PYTHON_BIN = os.environ.get("PYTHON_BIN", sys.executable or "python3")
NODE_SCRIPT = os.path.join(BASE, "run_checkin.mjs")
PROXY_FILE = os.path.join(BASE, "cn_proxies.txt")
REFRESH_SCRIPT = os.path.join(BASE, "refresh_proxies.py")
LOG_DIR = os.path.join(BASE, "logs")
PROXY_LOG = os.environ.get("PROXY_LOG", os.path.join(LOG_DIR, "cn_proxies.log"))
# 小米验证公共 k 值（H5 前端可见，不是密钥）
XIAOMI_K = os.environ.get("XIAOMI_K", "3dc42a135a8d45118034d1ab68213073")
PROXY_STALE_SEC = 1800

LOCK = threading.Lock()
SLIDE = None
CLICK = None
REFRESHING = False
REFRESH_GUARD = threading.Lock()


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


def get_slide():
    global SLIDE
    if SLIDE is None:
        SLIDE = bt.SlidePy()
    return SLIDE


def get_click():
    global CLICK
    if CLICK is None:
        CLICK = bt.ClickPy()
    return CLICK


def solve_click(gt, challenge):
    click = get_click()
    validate = str(click.simple_match_retry(gt, challenge) or "").strip()
    if not validate:
        raise RuntimeError("click solver returned empty validate")
    return {"type": "click", "challenge": challenge, "validate": validate, "seccode": validate + "|jordan"}


def solve_slide(gt, challenge):
    slide = get_slide()
    last_err = ""
    for attempt in range(1, 4):
        try:
            slide.get_c_s(gt, challenge, None)
            slide.get_type(gt, challenge, None)
            c, s, args = slide.get_new_c_s_args(gt, challenge)
            new_challenge = str(args[0])
            key = slide.calculate_key(args)
            w = slide.generate_w(key, gt, new_challenge, c, s)
            msg, validate = slide.verify(gt, new_challenge, w)
            validate = str(validate or "").strip()
            if validate:
                return {"type": "slide", "challenge": new_challenge, "validate": validate, "seccode": validate + "|jordan"}
            last_err = "verify msg=%s" % msg
        except Exception as exc:  # noqa: BLE001
            last_err = repr(exc)
        time.sleep(1)
    raise RuntimeError("slide solve failed: " + last_err)


def solve(gt, challenge):
    with LOCK:
        log("solve gt=%s challenge=%s" % (gt[:12], challenge[:12]))
        try:
            return solve_click(gt, challenge)
        except Exception as exc:  # noqa: BLE001
            log("click path failed, trying slide: %r" % (exc,))
        return solve_slide(gt, challenge)


STATE_LOCK = threading.Lock()
LAST_GOOD = None
DEAD_UNTIL = {}
DEAD_TTL_SEC = 900


def load_proxies():
    try:
        all_lines = [l.strip() for l in open(PROXY_FILE) if l.strip() and not l.startswith("#")]
    except OSError:
        all_lines = []
    now = time.time()
    with STATE_LOCK:
        alive = [p for p in all_lines if DEAD_UNTIL.get(p, 0) <= now]
        if not alive:
            # 全部被暂时标记时给一次机会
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
            os.makedirs(os.path.dirname(PROXY_LOG), exist_ok=True)
            with open(PROXY_LOG, "a") as logf:
                proc = subprocess.Popen([PYTHON_BIN, REFRESH_SCRIPT],
                                        stdout=logf,
                                        stderr=subprocess.STDOUT, cwd=BASE)
            # 等子进程结束再复位，否则 REFRESHING 会一直为 True，watcher 与失败重试永远不再刷新。
            # 代理抓取有超时上限，这里给 15 分钟兜底（放宽筛查超时后整轮约 5~8 分钟），防止脚本卡死时永久占用刷新锁。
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


def xiaomi_checkin_token(k, locale, max_total_sec=80.0):
    started = time.time()
    proxies = load_proxies()
    if not proxies:
        trigger_refresh()
        return {"success": False, "error": "no CN proxies configured yet (refreshing)"}, 200
    tried = []
    dead = set()
    # 极验点选依赖模型，偶发选错（result: fail）是正常的；同一代理重新申请挑战重试即可，
    # 所以在总预算内多轮轮询所有存活代理，而不是每个代理只试一次。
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
            log("xiaomi-token try proxy=%s round=%d budget=%ds" % (px, round_no, timeout_sec))
            try:
                p = subprocess.run([NODE, NODE_SCRIPT, px, k, locale, str(timeout_sec * 1000)],
                                   cwd=BASE, capture_output=True, text=True, timeout=timeout_sec + 8)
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
                return {"success": True, "token": res["token"], "proxy": px, "elapsedMs": int((time.time() - started) * 1000)}, 200
            if res.get("proxyDead") or res.get("nonCn"):
                dead.add(px)
                mark_proxy_result(px, dead=True)
    trigger_refresh()
    return {"success": False, "error": "all proxies failed", "tried": tried}, 200


class Handler(BaseHTTPRequestHandler):
    server_version = "gt-solver/2.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        provided = self.headers.get("X-Auth-Token", "")
        if not TOKEN or not hmac.compare_digest(provided, TOKEN):
            log("unauthorized from %s %s" % (self.client_address[0], self.headers.get("User-Agent", "")[:40]))
            self._send(401, {"success": False, "error": "unauthorized"})
            return False
        return True

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/health", "/"):
            try:
                n = sum(1 for l in open(PROXY_FILE) if l.strip())
            except OSError:
                n = 0
            return self._send(200, {"ok": True, "warm": CLICK is not None, "proxies": n})
        return self._send(404, {"success": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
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
                result["success"] = True
                result["elapsed_ms"] = int((time.time() - started) * 1000)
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
        return self._send(404, {"success": False, "error": "not found"})

    def log_message(self, fmt, *args):
        return


class Server(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True


if __name__ == "__main__":
    threading.Thread(target=proxy_watcher, daemon=True).start()
    log("listening on 0.0.0.0:%d (token %s)" % (PORT, "set" if TOKEN else "MISSING"))
    Server(("0.0.0.0", PORT), Handler).serve_forever()
