#!/usr/bin/env python3
"""验证 trigger_refresh 在子进程成功结束后能复位 REFRESHING（回归 bug 1）。
用 mock 的 subprocess.Popen，完全不需要写文件。"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

class _Dummy:
    pass

bt = types.ModuleType("bili_ticket_gt_python")
bt.ClickPy = _Dummy
bt.SlidePy = _Dummy
sys.modules["bili_ticket_gt_python"] = bt

import time
import builtins
from gateway import runtime as host_app  # noqa: E402  (重构后 trigger_refresh 搬到了 gateway.runtime)

# 避免 os.makedirs / log() 触碰被沙箱限制的文件系统
_real_os = os
host_app.os = types.SimpleNamespace(
    makedirs=lambda *a, **k: None,
    path=_real_os.path,
)
host_app.log = lambda *a, **k: None
# 新架构：刷新脚本位于激活内核目录内，测试注入一个虚拟内核以隔离文件系统。
host_app.kernels = types.SimpleNamespace(
    resolve=lambda: {"version": "v1", "dir": "/tmp/kernel-v1", "env": {}},
    script=lambda v, name: "/tmp/kernel-v1/" + name,
)

def wait_reset():
    deadline = time.time() + 5
    while time.time() < deadline and host_app.REFRESHING:
        time.sleep(0.02)
    return host_app.REFRESHING is False

class FakeProc:
    def __init__(self):
        self.killed = False
        self.waited = 0
    def wait(self, timeout=None):
        self.waited += 1
        return 0
    def kill(self):
        self.killed = True

procs = []
def fake_popen(*a, **k):
    p = FakeProc()
    procs.append(p)
    return p

host_app.subprocess = types.SimpleNamespace(
    Popen=fake_popen,
    TimeoutExpired=type("TimeoutExpired", (Exception,), {}),
    STDOUT=-2,
)

# 让日志写入指向内存：替换 builtins.open 仅用于 PROXY_LOG 追加
real_open = builtins.open
log_lines = []
class _LogCtx:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def write(self, s): log_lines.append(s)
def fake_open(path, mode="r", *a, **k):
    if path == host_app.PROXY_LOG and "a" in mode:
        return _LogCtx()
    return real_open(path, mode, *a, **k)
builtins.open = fake_open
try:
    host_app.trigger_refresh()
    assert wait_reset(), "第一次触发后 REFRESHING 未复位"
    assert len(procs) == 1, f"期望 1 个子进程，实际 {len(procs)}"
    print("PASS: 第一次触发后 REFRESHING 复位，子进程 wait 被调用", procs[0].waited, "次")

    host_app.trigger_refresh()
    assert wait_reset(), "第二次触发后 REFRESHING 未复位"
    assert len(procs) == 2, f"期望 2 个子进程，实际 {len(procs)}"
    print("PASS: 第二次触发正常复位，未被 REFRESHING 卡住")

    # 模拟异常路径：Popen 抛错也要复位
    def boom(*a, **k):
        raise RuntimeError("spawn failed")
    host_app.subprocess.Popen = boom
    host_app.trigger_refresh()
    assert wait_reset(), "异常路径 REFRESHING 未复位"
    print("PASS: spawn 异常时 REFRESHING 也复位")
finally:
    builtins.open = real_open

print("ALL OK")
