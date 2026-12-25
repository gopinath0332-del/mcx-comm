"""
src/mcx_calendar.py
===================
MCX non-agri session times per trading date. Dates in config/mcx_calendar.yml win
over the US daylight-saving rule for the closing time.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import yaml

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")
CALENDAR_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "mcx_calendar.yml")


@dataclass(frozen=True)
class Session:
    trading_date: date
    open: datetime
    close: datetime
    kind: str = "normal"   # normal | evening_only | morning_only | special


class MCXCalendar:
    def __init__(self, path: str = CALENDAR_PATH) -> None:
        with open(path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        self._confirmed = set(doc.get("confirmed_years") or [])
        self._closed = set(doc.get("closed") or [])
        self._evening = set(doc.get("evening_only") or [])
        self._morning = set(doc.get("morning_only") or [])
        self._special = doc.get("special") or {}

    def session(self, day: date, require_confirmed: bool = True) -> Session | None:
        """Session that opens on `day`, or None on a holiday or weekend.

        Only a data download may pass require_confirmed=False: an unknown holiday then just has no candles.
        """
        if require_confirmed and day.year not in self._confirmed:
            raise ValueError(
                f"MCX calendar for {day.year} is not confirmed. Check the holiday and half-day "
                "list, then add the year to confirmed_years in config/mcx_calendar.yml."
            )
        if day in self._special:
            times = self._special[day]
            start, end = (_at(day, time.fromisoformat(times[k])) for k in ("open", "close"))
            if end <= start:            # session crossing midnight keeps its opening date
                end += timedelta(days=1)
            return Session(day, start, end, "special")
        if day.weekday() >= 5 or day in self._closed:
            return None
        if day in self._morning:
            return Session(day, _at(day, time(9)), _at(day, time(17)), "morning_only")
        summer = bool(_at(day, time(18)).astimezone(NEW_YORK).dst())
        close = _at(day, time(23, 30) if summer else time(23, 55))
        if day in self._evening:
            return Session(day, _at(day, time(17)), close, "evening_only")
        return Session(day, _at(day, time(9)), close)

    def sessions(self, start: date, end: date, require_confirmed: bool = True) -> list[Session]:
        days = (start + timedelta(days=i) for i in range((end - start).days + 1))
        return [s for s in (self.session(d, require_confirmed) for d in days) if s]


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=IST)
