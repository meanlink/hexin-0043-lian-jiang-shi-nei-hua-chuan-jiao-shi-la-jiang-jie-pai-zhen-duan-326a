from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb

from core.access import allow
from core.db import transaction
from core.errors import DomainError

router = APIRouter(tags=["Worker"])
JOB_FIELDS = "id, kind, status, result, error, created_at, completed_at"

RECOMPUTE_KINDS = {"decode_synthetic_rowing", "redecode_synthetic_rowing"}


def enqueue(conn, kind: str, payload: dict) -> dict:
    return conn.execute(
        "INSERT INTO jobs (kind,payload) VALUES (%s,%s) RETURNING id, kind, status",
        (kind, Jsonb(payload)),
    ).fetchone()


@router.get("/jobs/{job_id}")
def detail(job_id: int, _user=Depends(allow())):
    with transaction() as conn:
        row = conn.execute(
            f"SELECT {JOB_FIELDS} FROM jobs WHERE id=%s", (job_id,)
        ).fetchone()
    if row is None:
        raise DomainError(404, "Job not found")
    return row


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry(job_id: int, user=Depends(allow("operator"))):
    """重跑失败任务。

    解码/重算类任务始终按段上最新波形重新入队一代（带当前 revision 栅栏），
    因此重算失败后的重试不会复用旧波形结论。
    """
    from domain import corrections, store

    with transaction() as conn:
        job = conn.execute(
            "SELECT id, kind, payload, status FROM jobs WHERE id=%s FOR UPDATE",
            (job_id,),
        ).fetchone()
        if job is None:
            raise DomainError(404, "Job not found")
        if job["kind"] in RECOMPUTE_KINDS:
            payload = job["payload"] or {}
            segment_id = payload.get("segment_id")
            if segment_id is None:
                raise DomainError(400, "Job payload lacks segment_id")
            segment = store.segment(conn, segment_id, lock=True)
            result = corrections.request_recompute(
                conn, segment, reason="job_retry", actor=user["id"],
            )
            result["previous_job_id"] = job_id
            result["previous_job_status"] = job["status"]
            return result
        new_job = enqueue(conn, job["kind"], job["payload"] or {})
        return {"job_id": new_job["id"], "previous_job_id": job_id, "status": "queued"}
