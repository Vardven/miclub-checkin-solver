#!/usr/bin/env python3
"""miclub-checkin-solver 入口（v2）。

真正的实现都在 gateway/ 包里：
    gateway/server.py    HTTP 路由（/v1/* 新协议 + /api/* 面板接口 + 旧接口兼容）
    gateway/jobs.py      作业队列（提交 -> 轮询，替代 100 秒长连接）
    gateway/egress.py    出口池（代理文件 + 手机出口注册）
    gateway/runtime.py   内核调用、日志、令牌

启动：python3 host_app.py          （端口取 PORT，默认 8880）
"""
from gateway.server import main

if __name__ == "__main__":
    main()
