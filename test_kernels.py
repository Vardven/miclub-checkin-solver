#!/usr/bin/env python3
"""Offline tests for the kernel registry / hot-swap control plane."""
import os
import shutil
import sys
import tempfile

import kernels

FAILED = 0


def check(name, got, expected):
    global FAILED
    ok = got == expected
    FAILED += 0 if ok else 1
    print(("PASS" if ok else "FAIL"), name, "->", repr(got), "(expected", repr(expected), ")")


def redirect(tmp):
    kernels.BASE = tmp
    kernels.KERNELS_DIR = os.path.join(tmp, "kernels")
    kernels.CONFIG_DIR = os.path.join(tmp, "config")
    kernels.ACTIVE_FILE = os.path.join(kernels.CONFIG_DIR, "active_kernel.json")
    kernels.PARAMS_DIR = os.path.join(kernels.CONFIG_DIR, "kernels")
    kernels.LOG_DIR = os.path.join(tmp, "logs")
    kernels.RUNS_FILE = os.path.join(kernels.LOG_DIR, "runs.jsonl")
    kernels.PROXY_FILE = os.path.join(tmp, "cn_proxies.txt")
    kernels.CUSTOM_FILE = os.path.join(tmp, "custom_proxies.txt")
    kernels.SUBS_FILE = os.path.join(kernels.CONFIG_DIR, "subscriptions.json")
    os.makedirs(kernels.KERNELS_DIR, exist_ok=True)
    os.makedirs(kernels.LOG_DIR, exist_ok=True)


def make_src(tmp):
    src = os.path.join(tmp, "src")
    os.makedirs(src, exist_ok=True)
    for f in kernels.KERNEL_FILES:
        if f != "kernel.json":
            with open(os.path.join(src, f), "w") as fh:
                fh.write("# " + f + "\n")
    return src


tmp = tempfile.mkdtemp(prefix="solver-kernels-test-")
try:
    redirect(tmp)
    src = make_src(tmp)

    check("valid name", kernels.valid_name("test-abc12345"), True)
    check("reject traversal", kernels.valid_name("../etc"), False)
    check("reject slash", kernels.valid_name("a/b"), False)
    check("reject dot prefix", kernels.valid_name(".hidden"), False)
    check("reject empty", kernels.valid_name(""), False)

    r = kernels.register(src, "v1", {"branch": "test", "commit": "aaaaaaa"})
    check("register v1", r["success"], True)
    r2 = kernels.register(src, "v2", {"branch": "main", "commit": "bbbbbbb"})
    check("register v2", r2["success"], True)
    check("list kernels", [m["version"] for m in kernels.list_kernels()], ["v1", "v2"])
    check("kernel files present", all(os.path.isfile(os.path.join(kernels.kernel_dir("v1"), f)) for f in kernels.KERNEL_FILES), True)
    check("meta healthy", kernels._meta("v1")["healthy"], True)

    check("no pointer fallback", kernels.active_version(), "v1")
    check("activate v2", kernels.activate("v2"), {"success": True, "version": "v2"})
    check("active after switch", kernels.active_version(), "v2")
    check("activate missing", kernels.activate("nope")["success"], False)
    check("active stays", kernels.active_version(), "v2")

    check("params default", kernels.read_params("v1")["configTimeoutSec"], 15)
    check("params isolation before", kernels.read_params("v2")["configTimeoutSec"], 15)
    w = kernels.write_params("v1", {"configTimeoutSec": 30, "cnCheckWorkers": 4, "customProxies": "1.2.3.4:1080"})
    check("write params", w["success"], True)
    check("params v1", kernels.read_params("v1")["configTimeoutSec"], 30)
    check("params v2 untouched", kernels.read_params("v2")["configTimeoutSec"], 15)
    check("param clamp high", kernels.read_params("v1")["cnCheckWorkers"], 4)
    kernels.write_params("v1", {"configTimeoutSec": 9999})
    check("param clamp bound", kernels.read_params("v1")["configTimeoutSec"], 60)
    check("param reject bad type", kernels.write_params("v1", {"configTimeoutSec": "abc"})["success"], False)
    kernels.write_params("v1", {"UNKNOWN_KEY": "x"})
    check("param ignore unknown", "UNKNOWN_KEY" in kernels.read_params("v1"), False)

    env = kernels.spawn_env("v1")
    check("env CONFIG_TIMEOUT_SEC", env["CONFIG_TIMEOUT_SEC"], "60")
    check("env CUSTOM_PROXIES", env["CUSTOM_PROXIES"], "1.2.3.4:1080")
    check("env SOLVER_HOME", env["SOLVER_HOME"], tmp)
    check("env kernel version", env["SOLVER_KERNEL_VERSION"], "v1")
    check("env CUSTOM_PROXIES_FILE", env["CUSTOM_PROXIES_FILE"], kernels.CUSTOM_FILE)
    check("env isolation v2", kernels.spawn_env("v2").get("CUSTOM_PROXIES"), None)
    check("script path v1", os.path.dirname(kernels.script("v1", "run_checkin.mjs")), kernels.kernel_dir("v1"))

    res = kernels.resolve()
    check("resolve active", (res["version"], res["dir"]), ("v2", kernels.kernel_dir("v2")))
    check("resolve explicit", kernels.resolve("v1")["version"], "v1")

    kernels.record_run({"api": "solve", "version": "v2", "success": True, "ms": 1200})
    kernels.record_run({"api": "checkin-token", "version": "v2", "success": False, "error": "all proxies failed"})
    check("runs count", len(kernels.read_runs()), 2)
    check("runs newest first", kernels.read_runs()[0]["api"], "checkin-token")
    check("runs filter fail", len(kernels.read_runs(result="fail")), 1)
    check("runs filter version", len(kernels.read_runs(version="v1")), 0)
    check("runs filter q", len(kernels.read_runs(query="all proxies failed")), 1)
    check("metrics today", kernels.metrics()["today"], 2)
    check("metrics success", kernels.metrics()["todaySuccess"], 1)
    check("metrics version", kernels.metrics()["activeVersion"], "v2")

    with open(kernels.PROXY_FILE, "w") as f:
        f.write("1.1.1.1:1080\n2.2.2.2:1080\n# comment\n")
    with open(kernels.CUSTOM_FILE, "w") as f:
        f.write("# template\n3.3.3.3:1080\n")
    s = kernels.status()
    check("status proxies", s["proxies"], 2)
    check("status custom", s["customProxies"], 1)
    check("status kernels", s["kernels"], 2)
    check("status active", s["activeVersion"], "v2")

    check("fetch reject bad branch", kernels.fetch_kernel("../evil")["success"], False)
    check("fetch reject empty branch", kernels.fetch_kernel("")["success"], False)

    check("remove active refused", kernels.remove("v2")["success"], False)
    check("remove v1", kernels.remove("v1")["success"], True)
    check("list after remove", [m["version"] for m in kernels.list_kernels()], ["v2"])
    check("params removed", os.path.exists(kernels.params_path("v1")), False)
    check("active intact after remove", kernels.active_version(), "v2")

    print("TOTAL 52 FAILED", FAILED)
    sys.exit(1 if FAILED else 0)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
