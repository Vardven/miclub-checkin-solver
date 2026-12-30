#!/usr/bin/env python3
"""v1 协议冒烟测试：不需要真内核、不需要真出口。

    python3 test_gateway_v1.py

覆盖：
  * 鉴权（无令牌 401 / 错误码 E_AUTH）
  * /v1/health 形状
  * 出口注册 + 列表 + 注销
  * 作业提交 -> 轮询 -> 失败态（无内核时必须是 E_KERNEL，不能是 500）
  * Idempotency-Key 复用同一个作业
  * 旧接口 /health 与 /xiaomi/checkin-token 仍然可用
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

TOKEN = "test-token-123"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def call(port, method, path, body=None, token=TOKEN, headers=None):
    url = "http://127.0.0.1:%d%s" % (port, path)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Auth-Token", token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


def main():
    os.environ["SOLVER_TOKEN"] = TOKEN
    os.environ["PORT"] = str(free_port())
    port = int(os.environ["PORT"])

    from gateway import server as gw_server

    httpd = gw_server.Server(("127.0.0.1", port), gw_server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.3)

    failures = []

    def check(name, cond, extra=""):
        print(("  PASS  " if cond else "  FAIL  ") + name + (("  -> " + str(extra)) if not cond else ""))
        if not cond:
            failures.append(name)

    try:
        # 1) 鉴权
        code, body = call(port, "GET", "/v1/health", token=None)
        check("无令牌 401", code == 401 and body["error"]["code"] == "E_AUTH", (code, body))

        code, body = call(port, "GET", "/v1/health", token="wrong")
        check("错误令牌 401", code == 401, (code, body))

        # 2) health 形状
        code, body = call(port, "GET", "/v1/health")
        check("health ok", code == 200 and body.get("ok") is True, (code, body))
        data = body.get("data", {})
        for key in ("service", "version", "uptimeSec", "kernel", "egress", "jobs"):
            check("health 字段 " + key, key in data, data.keys())

        # 3) 出口注册
        code, body = call(port, "POST", "/v1/egress/register", {
            "name": "phone-test", "endpoint": "127.0.0.1:10808", "kind": "phone", "ttlSec": 60,
        })
        check("注册手机出口", code == 200 and body["data"]["node"]["kind"] == "phone", (code, body))

        code, body = call(port, "GET", "/v1/egress")
        nodes = body.get("data", {}).get("nodes", [])
        check("出口列表含 phone-test", any(n["name"] == "phone-test" for n in nodes), nodes)

        # 4) 作业：无内核时失败态应为 E_KERNEL / E_NO_EGRESS / E_EGRESS_FAIL，绝不能是 E_INTERNAL
        code, body = call(port, "POST", "/v1/jobs", {
            "type": "xiaomi.checkin-token", "params": {"locale": "zh_CN", "timeoutMs": 20000},
        }, headers={"Idempotency-Key": "smoke-1"})
        check("提交作业 200", code == 200 and body["data"]["job"]["state"] in ("queued", "running", "done", "failed"), (code, body))
        job_id = body["data"]["job"]["id"]

        final = None
        for _ in range(60):
            time.sleep(0.2)
            _, jb = call(port, "GET", "/v1/jobs/" + job_id)
            final = jb.get("data", {}).get("job", {})
            if final.get("state") in ("done", "failed", "cancelled"):
                break
        check("作业进入终态", final.get("state") in ("done", "failed", "cancelled"), final)
        err_code = (final.get("error") or {}).get("code")
        check("失败码不是 E_INTERNAL", err_code in ("E_KERNEL", "E_NO_EGRESS", "E_EGRESS_FAIL"), (err_code, final))

        # 4b) 长轮询：终态作业立刻返回；未终态时最多挂 wait 秒
        t0 = time.time()
        code, body = call(port, "GET", "/v1/jobs/%s?wait=5" % job_id)
        elapsed = time.time() - t0
        check("终态作业长轮询立即返回", code == 200 and elapsed < 2.0, (code, elapsed))

        from gateway import jobs as gw_jobs
        check("默认单作业串行（单出口）", gw_jobs.STORE.max_workers == 1, gw_jobs.STORE.max_workers)
        fake, _ = gw_jobs.STORE.create("egress.probe", {}, "")
        fake.state = "running"
        threading.Timer(0.8, lambda: gw_jobs.STORE._finish(fake, result={"results": []})).start()
        t0 = time.time()
        code, body = call(port, "GET", "/v1/jobs/%s?wait=5" % fake.id)
        elapsed = time.time() - t0
        check("长轮询等到作业完成", code == 200 and body["data"]["job"]["state"] == "done" and 0.5 <= elapsed < 4.0,
              (code, round(elapsed, 2), body))
        check("长轮询返回 waitedMs", isinstance(body["data"].get("waitedMs"), int) and body["data"]["waitedMs"] >= 500,
              body["data"].get("waitedMs"))

        # 5) 幂等
        code, body = call(port, "POST", "/v1/jobs", {
            "type": "xiaomi.checkin-token", "params": {"locale": "zh_CN", "timeoutMs": 20000},
        }, headers={"Idempotency-Key": "smoke-1"})
        check("幂等复用同一作业", body["data"]["job"]["id"] == job_id and body["data"]["reused"] is True, body)

        # 6) 未知作业类型
        code, body = call(port, "POST", "/v1/jobs", {"type": "nope"})
        check("未知作业类型 400", code == 400 and body["error"]["code"] == "E_BAD_REQUEST", (code, body))

        # 7) 旧接口
        code, body = call(port, "GET", "/health", token=None)
        check("旧 /health 仍可用", code == 200 and body.get("ok") is True, (code, body))

        code, body = call(port, "POST", "/xiaomi/checkin-token", {"locale": "zh_CN", "timeoutMs": 20000})
        check("旧 /xiaomi/checkin-token 仍返回旧形状", code == 200 and "success" in body, (code, body))

        # 8) 注销出口
        code, body = call(port, "DELETE", "/v1/egress/phone-test")
        check("注销出口", code == 200 and body["data"]["removed"] is True, (code, body))

        # 8b) 出口去重：文件节点与登记节点指向同一 endpoint 时只算一条
        import shutil
        from gateway.egress import EgressPool
        td = os.path.join(BASE_DIR, ".tmp_egress_%d" % os.getpid())
        os.makedirs(td, exist_ok=True)
        try:
            pf = os.path.join(td, "proxies.txt")
            rf = os.path.join(td, "egress.json")
            with open(pf, "w", encoding="utf-8") as fh:
                fh.write("127.0.0.1:10808\n")
            pool = EgressPool(pf, rf)
            pool.register("auto:127.0.0.1:10808", "127.0.0.1:10808", kind="phone", ttl_sec=0)
            ns = pool.nodes()
            check("同 endpoint 只算一条", len(ns) == 1 and ns[0]["kind"] == "phone", ns)
            check("stats.total == 1", pool.stats()["total"] == 1, pool.stats())

            # 手动登记一个自定义名字，覆盖自动登记那条
            pool.register("红米K70E", "127.0.0.1:10808", kind="phone", ttl_sec=0)
            ns = pool.nodes()
            check("手动登记覆盖自动名", len(ns) == 1 and ns[0]["name"] == "红米K70E", ns)

            # 隧道探活（端口未开，必然失败）不应再另建 auto:xxx
            pool.autodetect(["127.0.0.1:10808"])
            names = [n["name"] for n in pool.nodes()]
            check("autodetect 不新建重复节点", names == ["红米K70E"], names)

            # 按名字探活也要能匹配到文件节点（name 即 endpoint），不能返回空结果
            pool2 = EgressPool(pf, os.path.join(td, "egress2.json"))
            pr = pool2.probe("127.0.0.1:10808")
            check("文件节点按名字探活有结果",
                  len(pr) == 1 and pr[0]["name"] == "127.0.0.1:10808" and pr[0]["endpoint"] == "127.0.0.1:10808", pr)
        finally:
            shutil.rmtree(td, ignore_errors=True)

        # 9) 404
        code, body = call(port, "GET", "/v1/nope")
        check("未知路径 404", code == 404 and body["error"]["code"] == "E_NOT_FOUND", (code, body))
    finally:
        httpd.shutdown()
        httpd.server_close()

    print()
    if failures:
        print("FAILED: %d 项 -> %s" % (len(failures), failures))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
