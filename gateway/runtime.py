"""求解运行时：令牌、出口池实例、内核调用、日志与自定义节点文件。

原本这些都挤在 host_app.py 里，和 HTTP 路由混在一起；拆出来之后
server.py 只负责协议，runtime.py 只负责「怎么解」。
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import traceback

import kernels

from . import protocol
from .egress import EgressPool

BASE = kernels.BASE
PORT = int(os.environ.get("PORT", "8880"))
NODE = os.environ.get("NODE_BIN", "node")
PYTHON_BIN = os.environ.get("PYTHON_BIN", sys.executable or "python3")
PROXY_FILE = kernels.PROXY_FILE
LOG_DIR = kernels.LOG_DIR
PROXY_LOG = os.environ.get("PROXY_LOG", os.path.join(LOG_DIR, "cn_proxies.log"))
XIAOMI_K = os.environ.get("XIAOMI_K", "3dc42a135a8d45118034d1ab68213073")
# 手机出口 App 的 SSH 反向隧道落在本机这些端口上，求解端自动探测并登记
PHONE_EGRESS = [x.strip() for x in os.environ.get("PHONE_EGRESS", "127.0.0.1:10808").split(",") if x.strip()]
PROXY_STALE_SEC = 1800
COOKIE_TTL = 86400
SERVICE_LOG = os.path.join(LOG_DIR, "service.log")
CUSTOM_FILE = kernels.CUSTOM_FILE
REGISTRY_FILE = os.path.join(kernels.CONFIG_DIR, "egress.json")
STARTED = time.time()

LOCK = threading.Lock()
REFRESHING = False
REFRESH_GUARD = threading.Lock()
# 出口标死后的冷却时间。手机隧道只有一条，标死 900s 等于整点任务 15 分钟全废，
# 改成 120s：真断线也能很快恢复，瞬时抖动由内核的 transient 判定兜住。
DEAD_TTL_SEC = 120

POOL = EgressPool(PROXY_FILE, REGISTRY_FILE, dead_ttl=DEAD_TTL_SEC)

# 每条出口一把锁：同一个手机隧道同时只跑一个求解内核。
# SOLVER_MAX_WORKERS=1 时用不到（作业本来就排队），但把并发调到 2+ 时这层能兜住
# 「两个作业抢同一个出口」——这是 2026-12-26 凌晨连续失败的直接原因。
EGRESS_LOCKS = {}
EGRESS_LOCKS_GUARD = threading.Lock()


def egress_lock(px):
    with EGRESS_LOCKS_GUARD:
        lock = EGRESS_LOCKS.get(px)
        if lock is None:
            lock = threading.Lock()
            EGRESS_LOCKS[px] = lock
        return lock


def read_token():
    tok = os.environ.get("SOLVER_TOKEN", "").strip()
    if tok:
        return tok
    try:
        for line in open(os.path.join(BASE, ".env"), encoding="utf-8"):
            if line.startswith("SOLVER_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


TOKEN = read_token()


def log(*args):
    line = " ".join(str(a) for a in args)
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), line, flush=True)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(SERVICE_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("[%Y-%m-%d %H:%M:%S]"), line))
    except OSError:
        pass


# ---- 出口 ----

def load_proxies():
    return POOL.endpoints()


def mark_proxy_result(px, ok=False, dead=False):
    POOL.mark(px, ok=ok, dead=dead)
    if dead:
        log("proxy marked dead for %ds: %s" % (DEAD_TTL_SEC, px))


def trigger_refresh():
    global REFRESHING
    with REFRESH_GUARD:
        if REFRESHING:
            return False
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
                with open(PROXY_LOG, "a", encoding="utf-8") as logf:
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
    return True


def proxy_watcher():
    last_trigger = 0.0
    last_probe = 0.0
    first = True
    while True:
        try:
            # 手机隧道口每次都探（3 秒超时，隧道不在时很快失败），保证 App 一开就能用
            if first or time.time() - last_probe > 60:
                first = False
                POOL.autodetect(PHONE_EGRESS)
            if time.time() - last_probe > 300:
                last_probe = time.time()
                POOL.probe()
            stale = True
            if os.path.exists(PROXY_FILE):
                stale = (time.time() - os.path.getmtime(PROXY_FILE)) > PROXY_STALE_SEC
            if (stale or not load_proxies()) and time.time() - last_trigger > PROXY_STALE_SEC:
                last_trigger = time.time()
                log("proxy list stale/empty; triggering refresh")
                trigger_refresh()
        except Exception as exc:  # noqa: BLE001
            log("watcher error", repr(exc))
        time.sleep(60)


# ---- 内核调用 ----

def solve(gt, challenge):
    kern = kernels.resolve()
    if not kern:
        raise protocol.ApiError("E_KERNEL", "没有可用的求解内核")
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


def xiaomi_checkin_token(k, locale, max_total_sec=130.0, cancel_event=None):
    """换签到 token：按出口池逐个试，成功即返回。抛 ApiError。"""
    started = time.time()
    kern = kernels.resolve()
    if not kern:
        raise protocol.ApiError("E_KERNEL", "没有可用的求解内核")
    proxies = load_proxies()
    if not proxies:
        trigger_refresh()
        raise protocol.ApiError("E_NO_EGRESS", "出口池为空：请添加代理节点，或让手机出口 App 上线后再试")
    node_script = kernels.script(kern["version"], "run_checkin.mjs")
    tried = []
    dead = set()          # 本轮作业里被标死的出口（降级到最后再试）
    non_cn = set()        # 非大陆出口：小米只给 t=4，本轮直接排除
    rounds = 0
    last_error = "all proxies failed"
    # 一轮完整求解（取 challenge + 浏览器 + 点选 + verify）在手机出口上约 35~45s，
    # 预算低于 25s 开一轮必然超时，只会白烧时间并误判出口，所以不够就不开新轮。
    MIN_ROUND_SEC = 25
    for round_no in range(1, 7):
        if cancel_event is not None and cancel_event.is_set():
            raise protocol.ApiError("E_CANCELLED", "作业已取消", {"tried": tried[-6:]})
        if time.time() - started > max_total_sec - MIN_ROUND_SEC:
            break
        candidates = [px for px in proxies[:8] if px not in non_cn]
        alive = [px for px in candidates if px not in dead]
        if not alive and candidates:
            # 出口全被标死（通常只有手机一条）：别直接放弃，降级再试一轮，
            # 手机上「慢/点选没过」很常见，真正断线的判定交给 DEAD_TTL_SEC=120s。
            log("all egress marked dead, retry degraded: %s" % ",".join(candidates))
            dead.clear()
            alive = candidates
        if not alive:
            break
        for px in alive:
            if cancel_event is not None and cancel_event.is_set():
                raise protocol.ApiError("E_CANCELLED", "作业已取消", {"tried": tried[-6:]})
            left = max_total_sec - (time.time() - started)
            if left < MIN_ROUND_SEC:
                break
            lock = egress_lock(px)
            if not lock.acquire(timeout=max(0.0, left - MIN_ROUND_SEC)):
                # 这条出口正被别的作业用着：跳过它，别把手机隧道挤爆
                tried.append({"egress": px, "error": "出口正被其它作业占用"})
                log("xiaomi-token skip egress=%s (busy)" % px)
                continue
            try:
                # 给子进程留 6 秒收尾，整体不越过 max_total_sec
                left = max_total_sec - (time.time() - started)
                timeout_sec = min(110, int(left) - 6)
                if timeout_sec < MIN_ROUND_SEC:
                    break
                rounds += 1
                log("xiaomi-token kernel=%s egress=%s round=%d budget=%ds" % (kern["version"], px, round_no, timeout_sec))
                try:
                    p = subprocess.run([NODE, node_script, px, k, locale, str(timeout_sec * 1000)],
                                       cwd=kern["dir"], env=kern["env"],
                                       capture_output=True, text=True, timeout=timeout_sec + 6)
                    lines = [l for l in (p.stdout or "").splitlines() if l.strip().startswith("{")]
                    res = json.loads(lines[-1]) if lines else {"success": False, "error": "node no output: " + (p.stderr or "")[-160:]}
                except subprocess.TimeoutExpired:
                    # 内核超时只说明手机网络慢，不代表出口死了
                    res = {"success": False, "error": "node timeout", "transient": True}
                except Exception as exc:  # noqa: BLE001
                    res = {"success": False, "error": repr(exc)[:200], "transient": True}
            finally:
                lock.release()
            tried.append({"egress": px, "error": str(res.get("error", ""))[:120], "ms": res.get("elapsedMs")})
            stages = res.get("stages") or {}
            log("xiaomi-token result egress=%s success=%s err=%s ms=%s stages=%s" % (
                px, res.get("success"), str(res.get("error", ""))[:120], res.get("elapsedMs"),
                json.dumps(stages, separators=(",", ":")) if stages else "-"))
            if res.get("success") and res.get("token"):
                mark_proxy_result(px, ok=True)
                out = {"token": res["token"], "egress": px,
                       "elapsedMs": int((time.time() - started) * 1000), "kernel": kern["version"]}
                kernels.record_run({"api": "checkin-token", "version": kern["version"], "success": True,
                                    "proxy": px, "ms": out["elapsedMs"], "attempts": rounds})
                return out
            last_error = str(res.get("error") or "all proxies failed")
            if res.get("nonCn"):
                non_cn.add(px)
                dead.add(px)
                mark_proxy_result(px, dead=True)
                last_error = "出口非大陆 IP，小米只给 reCAPTCHA（t=4），换出口"
            elif res.get("proxyDead"):
                dead.add(px)
                mark_proxy_result(px, dead=True)
                last_error = "%s（出口 %s 已标死 %ds）" % (last_error, px, DEAD_TTL_SEC)
    trigger_refresh()
    kernels.record_run({"api": "checkin-token", "version": kern["version"], "success": False,
                        "ms": int((time.time() - started) * 1000), "attempts": rounds,
                        "error": "all proxies failed", "tried": tried[-6:]})
    raise protocol.ApiError("E_EGRESS_FAIL", "所有出口都失败了：%s" % last_error, {"tried": tried[-6:]})


# ---- 日志 ----
LOG_TYPES = ("runs", "service", "proxy")


def log_path(log_type):
    if log_type == "proxy":
        return PROXY_LOG
    if log_type == "runs":
        return kernels.RUNS_FILE
    return SERVICE_LOG


def read_log_lines(log_type, limit=300, query=""):
    path = log_path(log_type)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = [l.rstrip("\n") for l in f]
    except OSError:
        lines = []
    total = len(lines)
    if query:
        lines = [l for l in lines if query in l]
    try:
        n = max(1, min(int(limit), 2000))
    except (TypeError, ValueError):
        n = 300
    return lines[-n:], total


# ---- 自定义节点文件 ----

def parse_custom_text(text):
    items = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        items.append(s)
    return items


def read_custom_text():
    try:
        with open(CUSTOM_FILE, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def write_custom_text(text):
    lines = parse_custom_text(text)
    old_lines = parse_custom_text(read_custom_text())
    removed = [x for x in old_lines if x not in set(lines)]
    with open(CUSTOM_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    # 自定义节点直接进入 cn_proxies.txt 的第一段，下一次 load_proxies 立刻可见；
    # 从自定义列表里删掉的节点必须同时从 cn_proxies.txt 移除，否则出口池里永远删不掉。
    try:
        existing = []
        with open(PROXY_FILE, "r", encoding="utf-8") as f:
            existing = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        gone = set(removed)
        merged = list(dict.fromkeys(lines + [x for x in existing if x not in gone]))
        with open(PROXY_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(merged) + ("\n" if merged else ""))
    except OSError:
        pass
    return {"success": True, "count": len(lines), "items": lines, "removed": removed}


def remove_file_egress(ep):
    """从自定义 / 代理文件里删掉一条出口（file 来源节点没有 registry 记录，unregister 删不到）。"""
    ep = str(ep or "").strip()
    if not ep:
        return False
    changed = False
    for path in (CUSTOM_FILE, PROXY_FILE):
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        keep = [l for l in lines if l.strip() != ep]
        if len(keep) != len(lines):
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(keep) + ("\n" if keep else ""))
                changed = True
            except OSError:
                pass
    if changed:
        log("egress removed from file:", ep)
    return changed


def proxy_pool_state():
    nodes = POOL.nodes()
    return {
        "success": True,
        "nodes": nodes,
        "total": len(nodes),
        "phones": sum(1 for n in nodes if n["kind"] == "phone"),
        "lastGood": POOL._last_good,
        "refreshing": REFRESHING,
    }


# ---- 面板 Cookie ----

def sign_cookie():
    msg = "solver-session-v1".encode()
    return hmac.new(TOKEN.encode(), msg, hashlib.sha256).hexdigest()[:32]


def cookie_ok(raw):
    if not TOKEN or not raw:
        return False
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "solver_session" and hmac.compare_digest(value, sign_cookie()):
            return True
    return False


def uptime_sec():
    return int(time.time() - STARTED)


def traceback_str():
    return traceback.format_exc()[-1500:]
