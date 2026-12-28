"""Times are stored in the database as UTC without a time zone."""
from datetime import datetime


def utc_iso(value: datetime | None) -> str | None:
    """An ISO time marked as UTC ("...Z"). Without the Z, browsers read it as local time (5.5 hours off in India)."""
    return value.isoformat() + "Z" if value else None
