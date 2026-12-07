"""后台异步任务管理器：统一管理长时间扫描/结算/统计/打包任务进度。"""

from __future__ import annotations

import threading
import time
import traceback
import uuid


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self.active_count = 0

    def start(self, kind: str, fn) -> str:
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "kind": kind,
            "status": "running",
            "progress": "正在准备…",
            "result": None,
            "error": None,
            "created": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self.active_count += 1
            if len(self._jobs) > 60:
                oldest = sorted(self._jobs.items(), key=lambda kv: kv[1]["created"])[:20]
                for old_id, old_job in oldest:
                    if old_job["status"] != "running":
                        self._jobs.pop(old_id, None)

        def progress(msg: str) -> None:
            with self._lock:
                if job_id in self._jobs:
                    self._jobs[job_id]["progress"] = str(msg)

        def runner() -> None:
            try:
                res = fn(progress)
                with self._lock:
                    job["status"] = "done"
                    job["progress"] = "完成"
                    job["result"] = res
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    job["status"] = "error"
                    job["error"] = str(exc) or traceback.format_exc(limit=3)
                    job["progress"] = f"失败：{exc}"
            finally:
                with self._lock:
                    self.active_count = max(0, self.active_count - 1)

        threading.Thread(target=runner, daemon=True).start()
        return job_id

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None
