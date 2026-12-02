"""封段波形更正。

更正只作用于已封段（sealed）的读数：每个 (segment_id, tick) 做 upsert 式
UPDATE，并在 waveform_corrections 留痕。所有更正事务都先对
rowing_segments 行加 FOR UPDATE 锁，因此并发更正不同刻的请求会串行提交、
一个都不丢；每次更正把 waveform_revision 加一并把段置为 correcting，
同时入队一代重算任务（payload 携带 revision 栅栏）。

重算任务只按提交时最新的 sensor_ticks 解码；旧 revision 的任务在
domain.recompute 中直接判定 superseded，绝不用旧波形结论覆盖新结论，
也不会在重算完成前把卡放回可签收状态。
"""

from core.errors import DomainError
from core.jobs import enqueue

REDECODE_KIND = "redecode_synthetic_rowing"

# 这些状态都允许更正封段波形；open 段仍走 /ticks 采集追加。
CORRECTABLE_STATES = {
    "decoding", "diagnosed", "unsupported", "assigned", "accepted", "correcting",
}


def _ensure_correctable(segment):
    if segment["state"] == "open":
        raise DomainError(
            409, "The segment is still open; append ticks with POST /segments/{id}/ticks and seal first",
        )
    if segment["state"] not in CORRECTABLE_STATES:
        raise DomainError(409, f"Waveform correction is not allowed in state {segment['state']}")


def apply_batch(conn, segment, samples, actor):
    """在已持有 segment 行锁的事务中应用一批读数更正。"""
    _ensure_correctable(segment)
    segment_id = segment["id"]
    applied = []
    for row in samples:
        old = conn.execute(
            "SELECT load_value, slide_value FROM sensor_ticks "
            "WHERE segment_id=%s AND tick=%s",
            (segment_id, row.tick),
        ).fetchone()
        if old is None:
            raise DomainError(409, f"Tick {row.tick} is not recorded on the sealed segment")
        conn.execute(
            "UPDATE sensor_ticks SET load_value=%s, slide_value=%s "
            "WHERE segment_id=%s AND tick=%s",
            (row.load_value, row.slide_value, segment_id, row.tick),
        )
        applied.append({
            "tick": row.tick,
            "old_load_value": old["load_value"],
            "old_slide_value": old["slide_value"],
            "new_load_value": row.load_value,
            "new_slide_value": row.slide_value,
        })

    revision = conn.execute(
        "UPDATE rowing_segments SET waveform_revision = waveform_revision + 1,"
        " state='correcting', block_reason=NULL "
        "WHERE id=%s RETURNING waveform_revision",
        (segment_id,),
    ).fetchone()["waveform_revision"]

    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO waveform_corrections"
            "(segment_id,tick,old_load_value,old_slide_value,new_load_value,new_slide_value,"
            "revision,actor) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            [(segment_id, item["tick"], item["old_load_value"], item["old_slide_value"],
              item["new_load_value"], item["new_slide_value"], revision, actor)
             for item in applied],
        )

    job = enqueue(conn, REDECODE_KIND, {
        "segment_id": segment_id,
        "revision": revision,
        "reason": "correction",
        "actor": actor,
    })
    conn.execute(
        "UPDATE rowing_segments SET recompute_job_id=%s WHERE id=%s",
        (job["id"], segment_id),
    )
    return {
        "segment_id": segment_id,
        "state": "correcting",
        "revision": revision,
        "job_id": job["id"],
        "corrected": len(applied),
        "corrections": applied,
    }


def request_recompute(conn, segment, *, reason="retry", actor=None):
    """按最新波形重新入队一次重算（重算失败后的重试或手动重判）。"""
    _ensure_correctable(segment)
    segment_id = segment["id"]
    job = enqueue(conn, REDECODE_KIND, {
        "segment_id": segment_id,
        "revision": segment["waveform_revision"],
        "reason": reason,
        "actor": actor,
    })
    conn.execute(
        "UPDATE rowing_segments SET state='correcting', block_reason=NULL, recompute_job_id=%s "
        "WHERE id=%s",
        (job["id"], segment_id),
    )
    return {
        "segment_id": segment_id,
        "state": "correcting",
        "revision": segment["waveform_revision"],
        "job_id": job["id"],
        "reason": reason,
    }
