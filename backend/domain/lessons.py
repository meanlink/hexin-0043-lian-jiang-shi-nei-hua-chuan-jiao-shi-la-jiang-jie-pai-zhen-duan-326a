from core.errors import DomainError
from domain import store
from domain.contracts import CardIn
from domain.drill_rules import FAULTS
from domain.reconcile import log_card_event


def assign(conn, segment, body: CardIn, actor):
    if segment["state"] != "diagnosed":
        raise DomainError(409, "A fully captured and diagnosed segment is required")
    window = conn.execute(
        "SELECT end_tick, verdict FROM stroke_windows "
        "WHERE segment_id=%s AND start_tick=%s",
        (segment["id"], body.start_tick),
    ).fetchone()
    kind = FAULTS.get(window["verdict"]) if window else None
    if kind is None:
        raise DomainError(409, "A complete stroke does not warrant a corrective drill")
    conn.execute(
        "INSERT INTO drill_cards"
        "(segment_id,start_tick,drill,coach_ref,assigned_by,status,end_tick,verdict) "
        "VALUES (%s,%s,%s,%s,%s,'pending',%s,%s)",
        (segment["id"], body.start_tick, kind, body.coach_ref, actor,
         window["end_tick"], window["verdict"]),
    )
    conn.execute("UPDATE rowing_segments SET state='assigned' WHERE id=%s", (segment["id"],))
    log_card_event(
        conn, segment["id"], "assigned",
        start_tick=body.start_tick, drill=kind,
        end_tick=window["end_tick"], verdict=window["verdict"], actor=actor,
    )
    return store.detail(conn, segment["id"])


def accept(conn, segment, note, actor):
    if segment["state"] == "correcting":
        raise DomainError(409, "Waveform recomputation is in progress; sign-off is paused")
    if segment["state"] != "assigned":
        raise DomainError(409, "Only an assigned lesson card can be acknowledged")
    card = conn.execute(
        "SELECT * FROM drill_cards WHERE segment_id=%s AND status='pending' "
        "ORDER BY id DESC LIMIT 1",
        (segment["id"],),
    ).fetchone()
    if card is None:
        raise DomainError(409, "No pending drill card for this segment")
    if card["assigned_by"] == actor:
        raise DomainError(409, "A different coaching account must acknowledge the card")
    # 签收时刻把当时的划程起止与故障固化到卡上，之后波形再更正也不影响该凭据。
    window = conn.execute(
        "SELECT end_tick, verdict FROM stroke_windows "
        "WHERE segment_id=%s AND start_tick=%s",
        (segment["id"], card["start_tick"]),
    ).fetchone()
    end_tick = window["end_tick"] if window else card["end_tick"]
    verdict = window["verdict"] if window else card["verdict"]
    conn.execute(
        "UPDATE drill_cards SET accepted_by=%s,accepted_at=now(),note=%s,status='accepted',"
        "end_tick=%s,verdict=%s,withdrawn_at=NULL,withdraw_reason=NULL WHERE id=%s",
        (actor, note, end_tick, verdict, card["id"]),
    )
    conn.execute("UPDATE rowing_segments SET state='accepted' WHERE id=%s", (segment["id"],))
    log_card_event(
        conn, segment["id"], "accepted",
        start_tick=card["start_tick"], drill=card["drill"],
        end_tick=end_tick, verdict=verdict, detail={"note": note}, actor=actor,
    )
    return store.detail(conn, segment["id"])
