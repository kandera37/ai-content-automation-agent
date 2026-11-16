from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

MOSCOW_TZ = ZoneInfo(__import__("config").APP_TIMEZONE)


def now_moscow() -> datetime:
    return datetime.now(MOSCOW_TZ)


def start_of_today_moscow() -> datetime:
    now = now_moscow()
    return datetime.combine(now.date(), time.min, tzinfo=MOSCOW_TZ)


def start_of_tomorrow_moscow() -> datetime:
    return start_of_today_moscow() + timedelta(days=1)


def iso_naive_for_sql(dt: datetime) -> str:
    return dt.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def parse_post_timestamp(value: str | None) -> datetime | None:
    """Return a record's publication time in the configured application timezone.

    Naive values are treated as configured local wall time. Offset-aware records
    retain their offset and are converted once. Function names are compatibility aliases.
    """
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=MOSCOW_TZ)
    return moment.astimezone(MOSCOW_TZ)


def post_is_older_than(
    value: str | None, hours: int, now: datetime | None = None
) -> bool:
    published_at = parse_post_timestamp(value)
    if not published_at:
        return False
    current = now or now_moscow()
    return (current - published_at).total_seconds() > hours * 3600
