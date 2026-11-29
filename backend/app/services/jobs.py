"""内存任务注册表：分析/对比/插入均为异步任务，前端轮询进度。任务结果本身不持久化
（可达性分析结果持久化在 analyses 表，route_cache 复用使重跑成本极低）。"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Job:
    id: str
    type: str
    owner_id: int = 0  # 发起任务的登录用户，查询时校验归属
    status: str = "running"  # running | done | error
    progress: float = 0.0
    result: dict | None = None
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


JOBS: dict[str, Job] = {}
MAX_KEEP = 200


def create_job(job_type: str, owner_id: int = 0) -> Job:
    job = Job(id=uuid.uuid4().hex[:16], type=job_type, owner_id=owner_id)
    JOBS[job.id] = job
    # 控制内存：仅保留最近 MAX_KEEP 个
    if len(JOBS) > MAX_KEEP:
        for old in sorted(JOBS.values(), key=lambda j: j.created_at)[: len(JOBS) - MAX_KEEP]:
            JOBS.pop(old.id, None)
    return job


async def _run(job: Job, coro) -> None:
    try:
        job.result = await coro
        job.progress = 1.0
        job.status = "done"
    except Exception as exc:  # noqa: BLE001 错误转给前端
        job.status = "error"
        job.error = str(exc)


def start(job: Job, coro) -> Job:
    asyncio.get_running_loop().create_task(_run(job, coro))
    return job


def get(job_id: str) -> Job | None:
    return JOBS.get(job_id)


def job_view(job: Job) -> dict:
    return {
        "id": job.id,
        "type": job.type,
        "status": job.status,
        "progress": round(job.progress, 3),
        "result": job.result,
        "error": job.error,
    }
