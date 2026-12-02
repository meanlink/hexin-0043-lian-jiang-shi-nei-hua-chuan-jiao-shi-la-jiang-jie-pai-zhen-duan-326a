from fastapi import APIRouter, Depends, Path

from core.access import allow
from core.db import transaction
from domain import capture, corrections, lessons, store
from domain.contracts import (
    AcceptIn,
    CardIn,
    CorrectionsIn,
    SegmentIn,
    TickCorrectionIn,
    TicksIn,
    TickReadingIn,
)

router = APIRouter(prefix="/segments", tags=["Synthetic segment workflow"])


@router.post("", status_code=201)
def start(body: SegmentIn, user=Depends(allow("operator"))):
    with transaction() as conn:
        return capture.open_segment(conn, body, user["id"])


@router.get("/{segment_id}")
def detail(segment_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return store.detail(conn, segment_id)


@router.post("/{segment_id}/ticks", status_code=201)
def record(segment_id: int, body: TicksIn, user=Depends(allow("operator"))):
    with transaction() as conn:
        segment = store.segment(conn, segment_id, lock=True)
        if segment["state"] == "open":
            return capture.append(conn, segment, body)
        # 已封段的 /ticks 写入按“更正既有刻读数”处理：串行加锁、留痕、
        # 提升 revision 并按最新波形重新诊断（与 PATCH /ticks 同一服务）。
        return corrections.apply_batch(conn, segment, body.samples, user["id"])


@router.patch("/{segment_id}/ticks", status_code=202)
def correct_ticks_patch(segment_id: int, body: TicksIn, user=Depends(allow("operator"))):
    """更正封段波形中的若干刻读数（PATCH 语义：按刻覆盖），并入队重新诊断。"""
    with transaction() as conn:
        return corrections.apply_batch(
            conn, store.segment(conn, segment_id, lock=True), body.samples, user["id"],
        )


@router.put("/{segment_id}/ticks", status_code=202)
def correct_ticks_put(segment_id: int, body: TicksIn, user=Depends(allow("operator"))):
    """同 PATCH /segments/{id}/ticks，兼容 PUT 风格的更正调用。"""
    with transaction() as conn:
        return corrections.apply_batch(
            conn, store.segment(conn, segment_id, lock=True), body.samples, user["id"],
        )


def _correct_single_tick(conn, segment_id, tick, body: TickReadingIn, actor):
    correction = TickCorrectionIn(
        tick=tick, load_value=body.load_value, slide_value=body.slide_value,
    )
    return corrections.apply_batch(
        conn, store.segment(conn, segment_id, lock=True), [correction], actor,
    )


@router.put("/{segment_id}/ticks/{tick}", status_code=202)
def correct_one_tick(
    segment_id: int,
    body: TickReadingIn,
    tick: int = Path(ge=0, le=79),
    user=Depends(allow("operator")),
):
    """更正单个时刻的测力/滑座读数（PUT）。"""
    with transaction() as conn:
        return _correct_single_tick(conn, segment_id, tick, body, user["id"])


@router.patch("/{segment_id}/ticks/{tick}", status_code=202)
def correct_one_tick_patch(
    segment_id: int,
    body: TickReadingIn,
    tick: int = Path(ge=0, le=79),
    user=Depends(allow("operator")),
):
    """更正单个时刻的测力/滑座读数（PATCH）。"""
    with transaction() as conn:
        return _correct_single_tick(conn, segment_id, tick, body, user["id"])


@router.post("/{segment_id}/corrections", status_code=202)
def create_corrections(segment_id: int, body: CorrectionsIn, user=Depends(allow("operator"))):
    """提交一批波形更正（每个样本为一个刻的完整读数），全部纳入后重新诊断。"""
    with transaction() as conn:
        return corrections.apply_batch(
            conn, store.segment(conn, segment_id, lock=True), body.samples, user["id"],
        )


@router.post("/{segment_id}/correction", status_code=202)
def create_correction_singular(
    segment_id: int, body: TickCorrectionIn, user=Depends(allow("operator")),
):
    """提交单个刻的读数更正：{"tick":..,"load_value":..,"slide_value":..}。"""
    with transaction() as conn:
        return corrections.apply_batch(
            conn, store.segment(conn, segment_id, lock=True), [body], user["id"],
        )


@router.get("/{segment_id}/corrections")
def list_corrections(segment_id: int, _user=Depends(allow())):
    with transaction() as conn:
        store.segment(conn, segment_id)
        return {"segment_id": segment_id, "corrections": store.corrections(conn, segment_id)}


@router.post("/{segment_id}/correct", status_code=202)
def correct_alias(segment_id: int, body: CorrectionsIn, user=Depends(allow("operator"))):
    """POST /corrections 的短别名。"""
    with transaction() as conn:
        return corrections.apply_batch(
            conn, store.segment(conn, segment_id, lock=True), body.samples, user["id"],
        )


@router.post("/{segment_id}/recompute", status_code=202)
def recompute(segment_id: int, user=Depends(allow("operator"))):
    """按最新波形重新诊断；重算失败后用它重试。重算期间签收暂停。"""
    with transaction() as conn:
        return corrections.request_recompute(
            conn, store.segment(conn, segment_id, lock=True),
            reason="manual_recompute", actor=user["id"],
        )


@router.post("/{segment_id}/retry", status_code=202)
def retry_recompute_alias(segment_id: int, user=Depends(allow("operator"))):
    """POST /recompute 的别名（重算失败后重试）。"""
    with transaction() as conn:
        return corrections.request_recompute(
            conn, store.segment(conn, segment_id, lock=True),
            reason="retry", actor=user["id"],
        )


@router.post("/{segment_id}/redecode", status_code=202)
def redecode_alias(segment_id: int, user=Depends(allow("operator"))):
    """POST /recompute 的别名。"""
    with transaction() as conn:
        return corrections.request_recompute(
            conn, store.segment(conn, segment_id, lock=True),
            reason="manual_redecode", actor=user["id"],
        )


@router.get("/{segment_id}/card-events")
def card_events(segment_id: int, _user=Depends(allow())):
    with transaction() as conn:
        store.segment(conn, segment_id)
        return {"segment_id": segment_id, "events": store.card_events(conn, segment_id)}


@router.post("/{segment_id}/seal", status_code=202)
def seal(segment_id: int, _user=Depends(allow("operator"))):
    with transaction() as conn:
        return capture.seal(conn, store.segment(conn, segment_id, lock=True))


@router.post("/{segment_id}/lesson", status_code=201)
def assign(segment_id: int, body: CardIn, user=Depends(allow("operator"))):
    with transaction() as conn:
        return lessons.assign(conn, store.segment(conn, segment_id, lock=True), body, user["id"])


@router.post("/{segment_id}/acknowledge")
def accept(segment_id: int, body: AcceptIn, user=Depends(allow("admin"))):
    with transaction() as conn:
        return lessons.accept(conn, store.segment(conn, segment_id, lock=True), body.note, user["id"])
