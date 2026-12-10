"""Networks cap how many days one report can cover (31 for all of ours).
Longer ranges are fetched as consecutive chunks and joined."""

from datetime import date, timedelta

MAX_DAYS_PER_REPORT = 31


def chunks(start: date, end: date, max_days: int = MAX_DAYS_PER_REPORT):
    """[(start, end), ...] covering start..end inclusive, oldest first."""
    out, lo = [], start
    while lo <= end:
        hi = min(end, lo + timedelta(days=max_days - 1))
        out.append((lo, hi))
        lo = hi + timedelta(days=1)
    return out


def join_csv(parts: list[bytes]) -> bytes:
    """Join CSV exports that share a header row, keeping the header once."""
    if not parts:
        return b""
    out = [parts[0].rstrip(b"\r\n")]
    for part in parts[1:]:
        body = part.split(b"\n", 1)[1] if b"\n" in part else b""
        if body.strip():
            out.append(body.rstrip(b"\r\n"))
    return b"\n".join(out) + b"\n"
