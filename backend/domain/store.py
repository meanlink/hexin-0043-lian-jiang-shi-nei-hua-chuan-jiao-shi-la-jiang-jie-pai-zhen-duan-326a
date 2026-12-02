from core.errors import DomainError


def group(conn, code):
    row = conn.execute("SELECT * FROM crews WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Anonymous rowing group not found")
    return row


def segment(conn, segment_id, *, lock=False):
    sql = "SELECT * FROM rowing_segments WHERE id=%s"
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(sql, (segment_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Synthetic segment not found")
    return row


def samples(conn, segment_id):
    return conn.execute(
        "SELECT tick,load_value,slide_value FROM sensor_ticks WHERE segment_id=%s ORDER BY tick", (segment_id,),
    ).fetchall()


def card_events(conn, segment_id):
    return conn.execute(
        "SELECT id,segment_id,event,start_tick,drill,end_tick,verdict,reason,detail,actor,"
        "created_at FROM drill_card_events WHERE segment_id=%s ORDER BY id",
        (segment_id,),
    ).fetchall()


def corrections(conn, segment_id):
    return conn.execute(
        "SELECT id,segment_id,tick,old_load_value,old_slide_value,new_load_value,new_slide_value,"
        "revision,actor,created_at FROM waveform_corrections "
        "WHERE segment_id=%s ORDER BY id",
        (segment_id,),
    ).fetchall()


def detail(conn, segment_id):
    row = conn.execute(
        """SELECT s.*,
                  (SELECT count(*) FROM sensor_ticks t WHERE t.segment_id=s.id) AS received_ticks,
                  COALESCE((SELECT jsonb_agg(d.phase ORDER BY d.tick)
                            FROM decoded_ticks d WHERE d.segment_id=s.id),'[]'::jsonb) AS phase_path,
                  COALESCE((SELECT jsonb_agg(to_jsonb(w)-'segment_id' ORDER BY w.start_tick)
                            FROM stroke_windows w WHERE w.segment_id=s.id),'[]'::jsonb) AS strokes,
                  (SELECT to_jsonb(c)-'segment_id' FROM drill_cards c
                    WHERE c.segment_id=s.id AND c.status IN ('pending','accepted')
                    ORDER BY c.id DESC LIMIT 1) AS drill_card,
                  COALESCE((SELECT jsonb_agg(to_jsonb(c)-'segment_id' ORDER BY c.id)
                            FROM drill_cards c WHERE c.segment_id=s.id),'[]'::jsonb) AS card_history,
                  COALESCE((SELECT jsonb_agg(to_jsonb(e)-'segment_id' ORDER BY e.id)
                            FROM drill_card_events e WHERE e.segment_id=s.id),'[]'::jsonb) AS card_events,
                  COALESCE((SELECT jsonb_agg(to_jsonb(wc)-'segment_id' ORDER BY wc.id)
                            FROM waveform_corrections wc WHERE wc.segment_id=s.id),'[]'::jsonb) AS corrections,
                  (SELECT to_jsonb(j) FROM jobs j WHERE j.id=s.recompute_job_id) AS recompute_job
           FROM rowing_segments s WHERE s.id=%s""", (segment_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Synthetic segment not found")
    card = row["drill_card"]
    if card is not None and card.get("accepted_at") is not None:
        # 签收时刻固化的划程起止与故障，便于调用方直接读取签收凭据。
        card["receipt"] = {
            "start_tick": card.get("start_tick"),
            "end_tick": card.get("end_tick"),
            "verdict": card.get("verdict"),
            "drill": card.get("drill"),
            "accepted_at": card.get("accepted_at"),
            "note": card.get("note"),
        }
    return row
