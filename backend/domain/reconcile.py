"""重新诊断后的补练卡核对。

规则（对应业务约定）：
- 重算只按最新波形出结论；旧一代任务由 revision 栅栏跳过，不能覆盖新结论。
- 待签卡所绑定的划程起止（start_tick/end_tick）与故障（verdict/drill）
  与最新诊断一致时，原卡恢复为待签（state='assigned'），签收重新放行。
- 任一发生变化（或新诊断不再具备完整上下文）时撤卡：卡片置 withdrawn，
  段回到 diagnosed/unsupported，待签接口因此拒绝签收。
- 已签收卡的签收快照（end_tick/verdict 等）永久保留，重算只替换实时窗口，
  绝不改动 accepted 卡。

卡片采用软生命周期：并发更正可能让中间一代重算先判定一次，最终一代会把
同一原卡重新激活或保持撤卡，保证并发 burst 收敛到最新波形的结论。
"""

from psycopg.types.json import Jsonb

from domain.drill_rules import FAULTS


def log_card_event(conn, segment_id, event, *, start_tick=None, drill=None,
                   end_tick=None, verdict=None, reason=None, detail=None, actor=None):
    conn.execute(
        "INSERT INTO drill_card_events"
        "(segment_id,event,start_tick,drill,end_tick,verdict,reason,detail,actor) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (segment_id, event, start_tick, drill, end_tick, verdict, reason,
         Jsonb(detail) if detail is not None else None, actor),
    )


def latest_card(conn, segment_id):
    """该段最近一张卡（含已撤卡历史行）。"""
    return conn.execute(
        "SELECT * FROM drill_cards WHERE segment_id=%s ORDER BY id DESC LIMIT 1",
        (segment_id,),
    ).fetchone()


def _basis(card):
    return {
        "start_tick": card["start_tick"],
        "end_tick": card["end_tick"],
        "verdict": card["verdict"],
        "drill": card["drill"],
    }


def _window_basis(window):
    return {
        "start_tick": window["start_tick"],
        "end_tick": window["end_tick"],
        "verdict": window["verdict"],
        "drill": FAULTS.get(window["verdict"]),
    }


def withdraw_card(conn, card, *, reason, new_window, actor=None):
    old_basis = _basis(card)
    new_basis = None if new_window is None else _window_basis(new_window)
    conn.execute(
        "UPDATE drill_cards SET status='withdrawn', withdrawn_at=now(), withdraw_reason=%s "
        "WHERE id=%s",
        (reason, card["id"]),
    )
    log_card_event(
        conn, card["segment_id"], "withdrawn",
        start_tick=card["start_tick"], drill=card["drill"],
        end_tick=card["end_tick"], verdict=card["verdict"],
        reason=reason, detail={"old_basis": old_basis, "new_basis": new_basis}, actor=actor,
    )
    return {"action": "withdrawn", "reason": reason, "old_basis": old_basis, "new_basis": new_basis}


def reconcile_after_diagnosis(conn, segment_id, *, outcome, actor=None):
    """在新窗口已落库后核对卡片并设置段状态。

    outcome: 'diagnosed'（成功解码）或 'unsupported'（无法形成诊断）。
    """
    card = latest_card(conn, segment_id)
    if card is None:
        return {"action": "none"}

    # 已签收卡：签收时的划程/故障是历史凭据，重算不得改动或放行任何新签收。
    if card["status"] == "accepted" or card["accepted_at"] is not None:
        if outcome == "diagnosed":
            conn.execute("UPDATE rowing_segments SET state='accepted' WHERE id=%s", (segment_id,))
        # outcome='unsupported' 时段状态保持 unsupported（表约束要求 block_reason 非空），
        # 签收早已完成，卡上快照照常可查。
        return {
            "action": "keep_accepted_receipt",
            "card_id": card["id"],
            "receipt": _basis(card),
        }

    if outcome == "unsupported":
        result = withdraw_card(conn, card, reason="diagnosis_unavailable", new_window=None, actor=actor)
        conn.execute("UPDATE rowing_segments SET state='unsupported' WHERE id=%s", (segment_id,))
        return result

    windows = conn.execute(
        "SELECT start_tick,end_tick,verdict FROM stroke_windows "
        "WHERE segment_id=%s ORDER BY start_tick",
        (segment_id,),
    ).fetchall()
    target = next((window for window in windows if window["start_tick"] == card["start_tick"]), None)

    unchanged = (
        target is not None
        and target["end_tick"] == card["end_tick"]
        and target["verdict"] == card["verdict"]
        and FAULTS.get(target["verdict"]) == card["drill"]
    )

    if unchanged:
        reactivated = card["status"] == "withdrawn"
        conn.execute(
            "UPDATE drill_cards SET status='pending', withdrawn_at=NULL, withdraw_reason=NULL "
            "WHERE id=%s",
            (card["id"],),
        )
        conn.execute("UPDATE rowing_segments SET state='assigned' WHERE id=%s", (segment_id,))
        if reactivated:
            log_card_event(
                conn, segment_id, "resumed",
                start_tick=card["start_tick"], drill=card["drill"],
                end_tick=card["end_tick"], verdict=card["verdict"],
                reason="latest_waveform_matches_card_basis", actor=actor,
            )
        return {
            "action": "resume",
            "reactivated": reactivated,
            "basis": _window_basis(target),
        }

    reason = "stroke_range_changed" if target is not None else "bound_stroke_missing"
    result = withdraw_card(conn, card, reason=reason, new_window=target, actor=actor)
    conn.execute("UPDATE rowing_segments SET state='diagnosed' WHERE id=%s", (segment_id,))
    return result
