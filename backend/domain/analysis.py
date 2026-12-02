from domain import reference, reconcile, store, strokes, training, viterbi

CALIBRATION_REASON = "labelled_waveforms_missing"
CONTEXT_REASON = "window_lacks_complete_start_or_end_context"


def decode_waveform(conn, segment):
    """按当前 sensor_ticks 拟合/解码，返回待持久化的诊断结果或 block_reason。"""
    group = store.group(conn, segment["crew_code"])
    observations = store.samples(conn, segment["id"])
    states, cycles = reference.calibration(conn)
    if len(cycles) < 16 or len(states) != 5:
        return {"block_reason": CALIBRATION_REASON}
    initial, transitions, emissions, digest = training.learn(cycles, states)
    path, score = viterbi.decode(observations, states, initial, transitions, emissions)
    windows = strokes.inspect(path, group["recovery_ticks"])
    if path[0] != "approach" or path[-1] != "recovery" or len(windows) < 2:
        return {"block_reason": CONTEXT_REASON, "path": path, "observations": observations}
    return {
        "observations": observations,
        "path": path,
        "windows": windows,
        "digest": digest,
        "score": score,
        "reference_cycles": len(cycles),
    }


def clear_decoded(conn, segment_id):
    """整体替换前清掉上一代诊断窗口与路径（外键顺序：先窗口后路径）。"""
    conn.execute("DELETE FROM stroke_windows WHERE segment_id=%s", (segment_id,))
    conn.execute("DELETE FROM decoded_ticks WHERE segment_id=%s", (segment_id,))


def replace_decoded(conn, segment_id, decoded):
    clear_decoded(conn, segment_id)
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO decoded_ticks(segment_id,tick,phase) VALUES (%s,%s,%s)",
            [(segment_id, sample["tick"], phase)
             for sample, phase in zip(decoded["observations"], decoded["path"], strict=True)],
        )
        cursor.executemany(
            "INSERT INTO stroke_windows(segment_id,start_tick,end_tick,recovery_ticks,verdict) "
            "VALUES (%s,%s,%s,%s,%s)",
            [(segment_id, *window) for window in decoded["windows"]],
        )


def mark_diagnosed(conn, segment_id, decoded):
    conn.execute(
        "UPDATE rowing_segments SET state='diagnosed',model_digest=%s,model_score=%s,"
        "block_reason=NULL WHERE id=%s",
        (decoded["digest"], decoded["score"], segment_id),
    )


def mark_blocked(conn, segment_id, reason):
    conn.execute(
        "UPDATE rowing_segments SET state='unsupported',block_reason=%s WHERE id=%s",
        (reason, segment_id),
    )


def block(conn, segment_id, reason):
    mark_blocked(conn, segment_id, reason)
    return {"segment_id": segment_id, "state": "unsupported", "reason": reason}


def diagnosis_summary(segment_id, decoded):
    return {
        "segment_id": segment_id,
        "method": "Discrete HMM + Viterbi",
        "reference_cycles": decoded["reference_cycles"],
        "model_digest": decoded["digest"],
        "log_likelihood": decoded["score"],
        "phase_path": decoded["path"],
        "verdicts": [row[-1] for row in decoded["windows"]],
        "windows": [
            {"start_tick": start, "end_tick": end, "recovery_ticks": recovery, "verdict": verdict}
            for start, end, recovery, verdict in decoded["windows"]
        ],
    }


def run(conn, segment_id):
    current = store.segment(conn, segment_id, lock=True)
    if current["state"] != "decoding":
        # 更正流程可能已把段切到 correcting 并由重算任务接管；旧首次解码不得落结论。
        return {"segment_id": segment_id, "state": current["state"], "processed": False}
    decoded = decode_waveform(conn, current)
    if "block_reason" in decoded:
        return block(conn, segment_id, decoded["block_reason"])
    replace_decoded(conn, segment_id, decoded)
    mark_diagnosed(conn, segment_id, decoded)
    reconciliation = reconcile.reconcile_after_diagnosis(conn, segment_id, outcome="diagnosed")
    final = store.segment(conn, segment_id)
    result = diagnosis_summary(segment_id, decoded)
    result.update({"state": final["state"], "reconciliation": reconciliation})
    return result
