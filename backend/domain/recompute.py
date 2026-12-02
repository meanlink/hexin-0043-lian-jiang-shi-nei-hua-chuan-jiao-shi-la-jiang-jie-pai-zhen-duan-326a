"""波形更正后的重新诊断任务（job kind: redecode_synthetic_rowing）。

与首次解码共用 analysis 的 HMM/Viterbi 管线，但：
1. 携带入队时的 waveform_revision；若段上已有更新的更正代，则本任务是旧波形
   一代，直接返回 superseded，不写窗口、不动卡片——旧诊断结论不能覆盖新结论，
   也不能把卡放行到签收。
2. 成功/失败诊断都整体替换上一代 decoded_ticks/stroke_windows，避免旧窗口残留。
3. 落库后交给 reconcile 按最新结论决定原待签卡恢复（assigned）或撤卡
   （withdrawn + diagnosed/unsupported）；已签收卡只保留快照、状态不变。

任务抛异常时由 queue_worker 把 jobs 置 failed，段停在 correcting，
可经 POST /segments/{id}/recompute 或 POST /jobs/{id}/retry 重试，
重试仍读取并判定最新波形。
"""

from domain import analysis, reconcile, store


def run(conn, payload):
    segment_id = payload["segment_id"]
    actor = payload.get("actor")
    segment = store.segment(conn, segment_id, lock=True)

    payload_revision = payload.get("revision")
    if payload_revision is not None and int(segment["waveform_revision"]) > int(payload_revision):
        return {
            "segment_id": segment_id,
            "superseded": True,
            "state": segment["state"],
            "revision": segment["waveform_revision"],
            "job_revision": payload_revision,
        }

    decoded = analysis.decode_waveform(conn, segment)

    if "block_reason" in decoded:
        analysis.clear_decoded(conn, segment_id)
        analysis.mark_blocked(conn, segment_id, decoded["block_reason"])
        reconciliation = reconcile.reconcile_after_diagnosis(
            conn, segment_id, outcome="unsupported", actor=actor,
        )
        final = store.segment(conn, segment_id)
        return {
            "segment_id": segment_id,
            "state": final["state"],
            "reason": decoded["block_reason"],
            "revision": segment["waveform_revision"],
            "reconciliation": reconciliation,
        }

    analysis.replace_decoded(conn, segment_id, decoded)
    analysis.mark_diagnosed(conn, segment_id, decoded)
    reconciliation = reconcile.reconcile_after_diagnosis(
        conn, segment_id, outcome="diagnosed", actor=actor,
    )
    final = store.segment(conn, segment_id)
    result = analysis.diagnosis_summary(segment_id, decoded)
    result.update({
        "state": final["state"],
        "revision": segment["waveform_revision"],
        "reconciliation": reconciliation,
    })
    return result
