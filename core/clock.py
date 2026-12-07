"""Time helpers. Storage stays in UTC; anything shown to you is in IST."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def ist_stamp(dt: datetime | None = None) -> str:
    """Readable IST timestamp, for example 2026-10-22 15:04 IST."""
    dt = dt or now_utc()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def ist_date(dt: datetime | None = None) -> str:
    dt = dt or now_utc()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%Y-%m-%d")


def parse_when(raw: str) -> datetime | None:
    """Accept ISO timestamps, bare dates and the 7-digit fractional seconds
    Jooble returns. Returns an aware UTC datetime or None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    text = raw.replace("Z", "+00:00")
    # Jooble: 2026-10-20T23:49:10.2800000 has seven fractional digits.
    if "." in text:
        head, _, tail = text.partition(".")
        digits = "".join(ch for ch in tail if ch.isdigit())
        rest = tail[len(digits):]
        text = f"{head}.{digits[:6]}{rest}" if digits else head + rest
    for parse in (
        datetime.fromisoformat,
        lambda s: datetime.strptime(s[:10], "%Y-%m-%d"),
    ):
        try:
            when = parse(text)
        except (ValueError, TypeError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc)
    return None


def age_days(raw: str) -> int | None:
    when = parse_when(raw)
    if when is None:
        return None
    return max(0, (now_utc() - when).days)
