from core.errors import DomainError
from domain.analysis import run as analyze
from domain.recompute import run as recompute


def run(conn, kind, payload):
    if kind == "decode_synthetic_rowing":
        return analyze(conn, payload["segment_id"])
    if kind == "redecode_synthetic_rowing":
        return recompute(conn, payload)
    raise DomainError(400, "Unknown worker calculation")
