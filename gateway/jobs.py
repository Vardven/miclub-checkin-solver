"""异步作业队列：把原来 100 秒的长 HTTP 请求换成「提交 -> 轮询」。

为什么要作业化（这是两个仓库联动的核心改动）：
  1. 小米签到 token 一次求解最长 90 秒。Cloudflare Worker / Node fetch / 反代
     任何一环超时都会把请求掐断，auto 侧只能靠重试，重试又会让求解端重复开浏览器。
  2. 作业有 id 之后，auto 侧断线重连只查状态，不会重复提交；同 Idempotency-Key
     的提交返回同一个作业。
  3. 求解端可以自由排队、取消、限流，不用把并发压力甩给上游出口池。

状态机：queued -> running -> done | failed | cancelled
"""
import os
import threading
import time
import uuid

from . import protocol

TERMINAL = ("done", "failed", "cancelled")

# 同时跑的求解内核数。默认 1：一个手机出口同时只能解一次极验，
# 并发开两个作业会互相把隧道挤爆（waitForSelector 45 秒超时、出口被标死），
# 表现就是「多点几次才成功」。多个作业进来时后面的排队，等前面的跑完再开，
# 排队期间不计入作业自己的 timeoutMs（预算从开始执行才算）。
DEFAULT_MAX_WORKERS = 1


def _max_workers_from_env():
    raw = str(os.environ.get("SOLVER_MAX_WORKERS", "") or "").strip()
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_MAX_WORKERS
    return max(1, min(8, n))


class Job:
    __slots__ = (
        "id", "type", "params", "state", "idem_key", "created_at", "started_at",
        "finished_at", "result", "error", "cancel_event", "progress",
    )

    def __init__(self, job_type, params, idem_key=""):
        self.id = "job_" + uuid.uuid4().hex[:20]
        self.type = job_type
        self.params = params or {}
        self.state = "queued"
        self.idem_key = idem_key or ""
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.result = None
        self.error = None
        self.cancel_event = threading.Event()
        self.progress = ""

    def public(self):
        data = {
            "id": self.id,
            "type": self.type,
            "state": self.state,
            "createdAt": int(self.created_at * 1000),
            "startedAt": int(self.started_at * 1000) if self.started_at else None,
            "finishedAt": int(self.finished_at * 1000) if self.finished_at else None,
            "progress": self.progress,
        }
        if self.result is not None:
            data["result"] = self.result
        if self.error is not None:
            data["error"] = self.error
        return data


class JobStore:
    def __init__(self, max_workers=None, max_pending=24, ttl_sec=1800):
        if max_workers is None:
            max_workers = _max_workers_from_env()
        max_workers = max(1, int(max_workers))
        self._lock = threading.RLock()
        self._jobs = {}
        self._idem = {}
        self._sem = threading.Semaphore(max_workers)
        self.max_workers = max_workers
        self.max_pending = max_pending
        self.ttl_sec = ttl_sec

    # ---- 提交 ----
    def create(self, job_type, params=None, idem_key="", ttl_sec=None):
        idem_key = (idem_key or "").strip()[:128]
        with self._lock:
            self._prune_locked()
            if idem_key:
                old_id = self._idem.get(idem_key)
                old = self._jobs.get(old_id) if old_id else None
                if old is not None and (old.state not in TERMINAL or
                                        time.time() - (old.finished_at or 0) < (ttl_sec or self.ttl_sec)):
                    return old, True
            pending = sum(1 for j in self._jobs.values() if j.state == "queued")
            if pending >= self.max_pending:
                raise protocol.ApiError("E_BUSY", "作业队列已满（%d 个排队中），稍后重试" % pending)
            job = Job(job_type, params, idem_key)
            self._jobs[job.id] = job
            if idem_key:
                self._idem[idem_key] = job.id
            return job, False

    # ---- 执行 ----
    def run(self, job, fn):
        """fn(job) -> dict（result）或抛 ApiError / Exception。"""
        def worker():
            if job.cancel_event.is_set():
                self._finish(job, error={"code": "E_CANCELLED", "message": "作业已取消"})
                return
            with self._sem:
                if job.cancel_event.is_set():
                    self._finish(job, error={"code": "E_CANCELLED", "message": "作业已取消"})
                    return
                job.state = "running"
                job.started_at = time.time()
                try:
                    result = fn(job)
                    self._finish(job, result=result)
                except protocol.ApiError as exc:
                    self._finish(job, error=exc.payload()["error"])
                except Exception as exc:  # noqa: BLE001
                    self._finish(job, error={"code": "E_INTERNAL", "message": repr(exc)[:300]})

        threading.Thread(target=worker, name="job-" + job.id[-6:], daemon=True).start()
        return job

    def _finish(self, job, result=None, error=None):
        with self._lock:
            if job.cancel_event.is_set() and error is None and result is None:
                error = {"code": "E_CANCELLED", "message": "作业已取消"}
            if error is not None:
                job.state = "cancelled" if error.get("code") == "E_CANCELLED" else "failed"
                job.error = error
            else:
                job.state = "done"
                job.result = result
            job.finished_at = time.time()

    # ---- 查询 ----
    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise protocol.ApiError("E_NOT_FOUND", "作业不存在或已过期：%s" % job_id)
        return job

    def list(self, limit=20):
        with self._lock:
            self._prune_locked()
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
        return [j.public() for j in jobs[:max(1, min(int(limit), 100))]]

    def cancel(self, job_id):
        job = self.get(job_id)
        job.cancel_event.set()
        if job.state == "queued":
            self._finish(job, error={"code": "E_CANCELLED", "message": "作业已取消"})
        return job

    def stats(self):
        with self._lock:
            jobs = list(self._jobs.values())
        return {
            "total": len(jobs),
            "running": sum(1 for j in jobs if j.state == "running"),
            "queued": sum(1 for j in jobs if j.state == "queued"),
            "maxWorkers": self.max_workers,
        }

    def _prune_locked(self):
        now = time.time()
        for jid, job in list(self._jobs.items()):
            if job.state in TERMINAL and now - (job.finished_at or 0) > self.ttl_sec:
                self._jobs.pop(jid, None)
                if job.idem_key and self._idem.get(job.idem_key) == jid:
                    self._idem.pop(job.idem_key, None)


STORE = JobStore()
