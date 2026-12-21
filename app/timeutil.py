"""UTC storage and unambiguous site-local display."""
from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Sarajevo")
DAY = 86_400_000
MINUTE = 60_000


def utc_ms() -> int:
    return time.time_ns() // 1_000_000


def local(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, ZONE)


def stamp(ms: int | None, fmt: str = "%d %b %Y  %H:%M:%S %Z") -> str:
    return local(ms).strftime(fmt) if ms is not None else "—"


def midnight(ms: int, delta: int = 0) -> int:
    day = local(ms).date() + dt.timedelta(days=delta)
    return int(dt.datetime.combine(day, dt.time(), ZONE).timestamp() * 1000)


def duration(ms: int | float | None) -> str:
    if ms is None:
        return "—"
    if 0 < ms < 1000:
        return f"{ms:.0f} ms"
    seconds = max(0, int(ms // 1000))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"
