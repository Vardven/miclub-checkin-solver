"""HTTP 网关：/v1/* 新协议 + /api/* 面板管理接口（由 auto 面板代理）+ 旧接口兼容。

设计原则：
  * /v1/* 只做「提交作业 + 查询作业 + 出口管理」，全部走 {ok,data,error} 信封。
  * /solve、/xiaomi/checkin-token、/health 保留旧形状，老调用方不用改。
  * 不再提供独立前端页面：面板统一在 xiaomi-community-auto。
"""
import hmac
import json
import mimetypes
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import kernels
import subscriptions

from . import jobs, protocol, runtime
from .protocol import ApiError

TOKEN = runtime.TOKEN
LOG_TYPES = runtime.LOG_TYPES
JOB_TYPES = ("xiaomi.checkin-token", "egress.probe", "egress.refresh")
TIMEOUT_MIN_MS = 20000
TIMEOUT_MAX_MS = 240000
TIMEOUT_DEFAULT_MS = 130000
# GET /v1/jobs/{id}?wait=N 的上限：一次请求最多挂 25 秒等作业终态。
# 挂太久会被 Cloudflare / 反代 30 秒超时掐断，25 秒留足余量。
MAX_JOB_WAIT_SEC = 25.0


def _job_runner(job):
    """把一个 job 翻译成 runtime 调用，返回值进 job.result。"""
    params = job.params or {}
    if job.type == "xiaomi.checkin-token":
        k = str(params.get("k") or runtime.XIAOMI_K)
        locale = str(params.get("locale") or "zh_CN")
        try:
            timeout_ms = int(params.get("timeoutMs") or TIMEOUT_DEFAULT_MS)
        except (TypeError, ValueError):
            timeout_ms = TIMEOUT_DEFAULT_MS
        timeout_ms = max(TIMEOUT_MIN_MS, min(TIMEOUT_MAX_MS, timeout_ms))
        return runtime.xiaomi_checkin_token(k, locale, timeout_ms / 1000.0, job.cancel_event)
    if job.type == "egress.probe":
        return {"results": runtime.POOL.probe(params.get("name"))}
    if job.type == "egress.refresh":
        return {"started": runtime.trigger_refresh()}
    raise ApiError("E_BAD_REQUEST", "未知作业类型：%s" % job.type)


def submit_job(job_type, params=None, idem_key=""):
    if job_type not in JOB_TYPES:
        raise ApiError("E_BAD_REQUEST", "未知作业类型：%s" % job_type)
    job, reused = jobs.STORE.create(job_type, params or {}, idem_key)
    if not reused:
        jobs.STORE.run(job, _job_runner)
    return job, reused


def wait_job(job, timeout_ms):
    deadline = time.time() + max(0.0, timeout_ms / 1000.0)
    while job.state not in jobs.TERMINAL and time.time() < deadline:
        time.sleep(0.15)
    return job


class Handler(BaseHTTPRequestHandler):
    server_version = "miclub-solver/2.0"
    protocol_version = "HTTP/1.1"

    # ---------- 基础 ----------
    def log_message(self, fmt, *args):  # 静音默认 access log
        return

    def _send(self, code, payload):
        body = protocol.dumps(payload)
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # 长轮询期间客户端（Worker）超时断开是正常现象，不要往 stderr 刷栈
            pass

    def _send_with_headers(self, code, payload, extra):
        body = protocol.dumps(payload)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, code, body, ctype, extra=None):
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
        if runtime.cookie_ok(self.headers.get("Cookie", "")):
            return True
        runtime.log("unauthorized from %s %s" % (self.client_address[0], self.headers.get("User-Agent", "")[:40]))
        self._send(401, protocol.error("E_AUTH", "令牌无效或缺失"))
        return False

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _panel_guard(self, path):
        if path.startswith("/api/"):
            if not kernels.panel_allowed(self.client_address[0]):
                self._send(403, {"success": False, "error": "panel access denied by security settings"})
                return False
        return True

    # ---------- 路由 ----------
    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path, q = parsed.path, parse_qs(parsed.query)
        if not self._panel_guard(path):
            return
        if path == "/health":
            st = kernels.status()
            return self._send(200, {"ok": True, "warm": True, "proxies": st["proxies"],
                                    "activeVersion": kernels.active_version()})
        if path in ("/", "/index.html"):
            return self._send(200, protocol.ok({
                "service": "miclub-checkin-solver", "version": protocol.VERSION,
                "panel": "面板已统一到 xiaomi-community-auto 的「求解服务」页",
                "docs": "/v1/health",
            }))
        if path.startswith("/v1/"):
            if not self._authed():
                return
            return self._v1_get(path, q)
        if path.startswith("/api/"):
            if not self._authed():
                return
            return self._api_get(path, q)
        return self._send(404, protocol.error("E_NOT_FOUND", "接口不存在"))

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._panel_guard(path):
            return
        if path.startswith("/v1/"):
            if not self._authed():
                return
            return self._v1_post(path)
        if path == "/xiaomi/checkin-token":
            return self._legacy_checkin_token()
        if path == "/solve":
            return self._legacy_solve()
        if path.startswith("/api/"):
            if not self._authed():
                return
            return self._api_post(path, self._read_json())
        return self._send(404, protocol.error("E_NOT_FOUND", "接口不存在"))

    def do_DELETE(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._panel_guard(path):
            return
        if path.startswith("/v1/egress/"):
            if not self._authed():
                return
            name = unquote(path[len("/v1/egress/"):]).strip("/")
            removed = runtime.POOL.unregister(name)
            if not removed:
                # 文件来源的出口（自定义代理 / cn_proxies.txt）不在 registry 里，得从文件里删
                removed = runtime.remove_file_egress(name)
            if not removed:
                return self._send(404, protocol.error("E_NOT_FOUND", "出口不存在：%s" % name))
            runtime.log("egress unregistered:", name)
            return self._send(200, protocol.ok({"name": name, "removed": True}))
        return self._send(404, protocol.error("E_NOT_FOUND", "接口不存在"))

    # ---------- /v1 ----------
    def _v1_get(self, path, q):
        def one(key, default=None):
            return q.get(key, [default])[0]

        try:
            if path == "/v1/health":
                return self._send(200, protocol.ok({
                    "service": "miclub-checkin-solver",
                    "version": protocol.VERSION,
                    "uptimeSec": runtime.uptime_sec(),
                    "kernel": {"active": kernels.active_version(), "roles": kernels.roles()},
                    "egress": runtime.POOL.stats(),
                    "jobs": jobs.STORE.stats(),
                    "refreshing": runtime.REFRESHING,
                }))
            if path == "/v1/egress":
                return self._send(200, protocol.ok({
                    "nodes": runtime.POOL.nodes(),
                    "stats": runtime.POOL.stats(),
                    "refreshing": runtime.REFRESHING,
                }))
            if path == "/v1/jobs":
                return self._send(200, protocol.ok({"jobs": jobs.STORE.list(one("limit", "20"))}))
            if path.startswith("/v1/jobs/"):
                job = jobs.STORE.get(path[len("/v1/jobs/"):])
                # 长轮询：?wait=20 表示最多挂 20 秒等作业进终态，期间一有结果立刻返回。
                # Cloudflare Worker 单次调用只有 50 个 subrequest，1.5 秒轮询一次会在 60 秒里烧光额度；
                # 长轮询把 40+ 次请求压到 2~4 次（auto 侧 solverGetJob 带 wait 参数）。
                try:
                    wait_sec = float(one("wait", "0") or 0)
                except (TypeError, ValueError):
                    wait_sec = 0.0
                wait_sec = max(0.0, min(wait_sec, MAX_JOB_WAIT_SEC))
                waited = 0.0
                if wait_sec > 0 and job.state not in jobs.TERMINAL:
                    started = time.time()
                    wait_job(job, int(wait_sec * 1000))
                    waited = time.time() - started
                return self._send(200, protocol.ok({"job": job.public(), "waitedMs": int(waited * 1000)}))
            return self._send(404, protocol.error("E_NOT_FOUND", "路径不存在：%s" % path))
        except ApiError as exc:
            return self._send(exc.status, exc.payload())
        except Exception as exc:  # noqa: BLE001
            runtime.log("v1 get error", repr(exc), runtime.traceback_str())
            return self._send(500, protocol.error("E_INTERNAL", str(exc)[:200]))

    def _v1_post(self, path):
        data = self._read_json()
        try:
            if path == "/v1/jobs":
                job, reused = submit_job(str(data.get("type") or ""), data.get("params") or {},
                                         self.headers.get("Idempotency-Key", ""))
                return self._send(200, protocol.ok({"job": job.public(), "reused": reused}))
            if path == "/v1/egress/register":
                item = runtime.POOL.register(
                    data.get("name"), data.get("endpoint"),
                    kind=str(data.get("kind") or "node"),
                    ttl_sec=int(data.get("ttlSec") or 600),
                )
                runtime.log("egress registered:", item["name"], item["endpoint"], item["kind"])
                return self._send(200, protocol.ok({"node": {k: item[k] for k in ("name", "endpoint", "kind", "expiresAt")}}))
            if path == "/v1/egress/probe":
                results = runtime.POOL.probe(data.get("name"))
                return self._send(200, protocol.ok({"results": results}))
            if path == "/v1/solve":
                gt = str(data.get("gt") or "").strip()
                challenge = str(data.get("challenge") or "").strip()
                if not gt or not challenge:
                    raise ApiError("E_BAD_REQUEST", "缺少 gt 或 challenge")
                started = time.time()
                result = runtime.solve(gt, challenge)
                result.setdefault("elapsed_ms", int((time.time() - started) * 1000))
                kernels.record_run({"api": "solve", "version": result.get("version"),
                                    "success": bool(result.get("success")),
                                    "ms": result.get("elapsed_ms"), "error": result.get("error", "")})
                if not result.get("success"):
                    raise ApiError("E_CAPTCHA_TYPE", str(result.get("error") or "识别失败"), result)
                return self._send(200, protocol.ok(result))
            return self._send(404, protocol.error("E_NOT_FOUND", "路径不存在：%s" % path))
        except ApiError as exc:
            return self._send(exc.status, exc.payload())
        except Exception as exc:  # noqa: BLE001
            runtime.log("v1 post error", repr(exc), runtime.traceback_str())
            return self._send(500, protocol.error("E_INTERNAL", str(exc)[:200]))

    # ---------- 旧接口兼容 ----------
    def _legacy_solve(self):
        if not self._authed():
            return
        try:
            data = self._read_json()
            gt = str(data.get("gt") or "").strip()
            challenge = str(data.get("challenge") or "").strip()
            if not gt or not challenge:
                return self._send(400, {"success": False, "error": "missing gt or challenge"})
            started = time.time()
            result = runtime.solve(gt, challenge)
            result.setdefault("elapsed_ms", int((time.time() - started) * 1000))
            kernels.record_run({"api": "solve", "version": result.get("version"),
                                "success": bool(result.get("success")),
                                "ms": result.get("elapsed_ms"), "error": result.get("error", "")})
            return self._send(200, result)
        except Exception as exc:  # noqa: BLE001
            runtime.log("solve error:", repr(exc))
            traceback.print_exc()
            return self._send(200, {"success": False, "error": str(exc)[:500]})

    def _legacy_checkin_token(self):
        if not self._authed():
            return
        try:
            data = self._read_json()
            timeout_ms = int(data.get("timeoutMs") or 130000)
            timeout_ms = max(TIMEOUT_MIN_MS, min(TIMEOUT_MAX_MS, timeout_ms))
            job, _ = submit_job("xiaomi.checkin-token", {
                "k": data.get("k") or runtime.XIAOMI_K,
                "locale": data.get("locale") or "zh_CN",
                "timeoutMs": timeout_ms,
            })
            wait_job(job, timeout_ms + 5000)
            if job.state == "done":
                r = job.result
                return self._send(200, {"success": True, "token": r["token"], "proxy": r["egress"],
                                        "elapsedMs": r["elapsedMs"], "version": r["kernel"]})
            err = job.error or {"code": "E_TIMEOUT", "message": "求解超时"}
            detail = (err.get("detail") or {}) if isinstance(err.get("detail"), dict) else {}
            return self._send(200, {"success": False, "error": err.get("message", "failed"),
                                    "code": err.get("code"), "tried": detail.get("tried", [])})
        except Exception as exc:  # noqa: BLE001
            runtime.log("legacy checkin-token error", repr(exc), runtime.traceback_str())
            return self._send(200, {"success": False, "error": str(exc)[:300]})

    # ---------- 面板管理接口（被 auto 面板服务端代理） ----------
    def _api_get(self, path, q):
        def one(key, default=None):
            return q.get(key, [default])[0]

        if path == "/api/status":
            s = kernels.status()
            s["uptimeSec"] = runtime.uptime_sec()
            s["refreshing"] = runtime.REFRESHING
            s["lastGood"] = runtime.POOL._last_good
            s["securityMode"] = kernels.read_settings()["securityMode"]
            s["jobs"] = jobs.STORE.stats()
            s["egress"] = runtime.POOL.stats()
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
            return self._send(200, runtime.proxy_pool_state())
        if path == "/api/proxies/custom":
            text = runtime.read_custom_text()
            return self._send(200, {"success": True, "text": text, "items": runtime.parse_custom_text(text)})
        if path == "/api/subscriptions":
            return self._send(200, dict({"success": True}, **subscriptions.data()))
        if path == "/api/logs/download":
            t = one("type", "service")
            if t not in LOG_TYPES:
                return self._send(400, {"success": False, "error": "invalid log type"})
            try:
                with open(runtime.log_path(t), "rb") as f:
                    body = f.read()
            except OSError:
                body = b""
            name = {"runs": "runs.jsonl", "service": "service.log", "proxy": "cn_proxies.log"}[t]
            return self._send_text(200, body, "text/plain; charset=utf-8",
                                   {"Content-Disposition": 'attachment; filename="%s"' % name})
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
            lines, total = runtime.read_log_lines(t, one("limit", "300"), one("q", ""))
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
            runtime.trigger_refresh()
            return self._send(200, {"success": True, "refreshing": runtime.REFRESHING})
        if path == "/api/proxies/custom":
            return self._send(200, runtime.write_custom_text(data.get("text")))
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


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    runtime.log("solver gateway v%s listening on :%d (token=%s)" % (
        protocol.VERSION, runtime.PORT, "set" if runtime.TOKEN else "MISSING"))
    threading.Thread(target=runtime.proxy_watcher, daemon=True).start()
    threading.Thread(target=subscriptions.watcher, daemon=True).start()
    httpd = Server(("0.0.0.0", runtime.PORT), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
