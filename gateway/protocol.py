"""统一响应信封与错误码。

auto 仓库 `src/solver.js` 里的 SolverError.code 与本文件一一对应，两边改动必须同步。
所有 /v1/* 接口返回：
    成功  {"ok": true,  "data": {...}}
    失败  {"ok": false, "error": {"code": "E_XXX", "message": "...", "detail": ...}}
"""
import json

VERSION = "2.0.0"

# code -> (http status, 默认中文说明)
ERRORS = {
    "E_AUTH": (401, "令牌无效或缺失"),
    "E_BAD_REQUEST": (400, "请求参数不合法"),
    "E_NOT_FOUND": (404, "资源不存在"),
    "E_BUSY": (429, "求解队列已满，稍后重试"),
    "E_NO_EGRESS": (503, "出口池为空：没有可用的大陆出口"),
    "E_EGRESS_FAIL": (502, "所有出口都失败了"),
    "E_CAPTCHA_TYPE": (422, "目标返回的验证类型不是极验点选"),
    "E_TIMEOUT": (504, "求解超时"),
    "E_KERNEL": (503, "没有可用的求解内核"),
    "E_INTERNAL": (500, "求解服务内部错误"),
}


class ApiError(Exception):
    def __init__(self, code, message=None, detail=None, status=None):
        super().__init__(message or code)
        self.code = code if code in ERRORS else "E_INTERNAL"
        default_status, default_msg = ERRORS[self.code]
        self.status = status or default_status
        self.message = message or default_msg
        self.detail = detail

    def payload(self):
        err = {"code": self.code, "message": self.message}
        if self.detail is not None:
            err["detail"] = self.detail
        return {"ok": False, "error": err}


def ok(data=None):
    return {"ok": True, "data": {} if data is None else data}


def error(code, message=None, detail=None, status=None):
    return ApiError(code, message, detail, status).payload()


def dumps(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
