from datetime import date

import pytest
import yaml

from src.mcx_calendar import MCXCalendar


@pytest.fixture
def cal(tmp_path):
    f = tmp_path / "cal.yml"
    f.write_text(yaml.safe_dump({
        "confirmed_years": [2025, 2026, 2027], "closed": [date(2026, 12, 25)], "evening_only": [date(2026, 11, 24)],
        "morning_only": [date(2026, 1, 1)],
        "special": {date(2026, 11, 8): {"open": "18:00", "close": "19:15"},
                    date(2026, 11, 7): {"open": "22:00", "close": "01:00"}}}))
    return MCXCalendar(str(f))


@pytest.mark.parametrize("day,close", [
    (date(2025, 10, 31), "23:30"), (date(2025, 11, 3), "23:55"), (date(2026, 3, 6), "23:55"), (date(2026, 3, 9), "23:30"),
    (date(2026, 10, 30), "23:30"), (date(2026, 11, 2), "23:55"), (date(2027, 3, 12), "23:55"), (date(2027, 3, 15), "23:30"),
])
def test_close_follows_us_daylight_saving(cal, day, close):
    assert cal.session(day).close.strftime("%H:%M") == close


def test_holidays_half_days_and_specials(cal):
    assert cal.session(date(2026, 12, 25)) is None and cal.session(date(2026, 12, 26)) is None
    assert cal.session(date(2026, 11, 24)).open.hour == 17
    assert cal.session(date(2026, 1, 1)).close.hour == 17
    assert cal.session(date(2026, 11, 8)).close.strftime("%H:%M") == "19:15"


def test_session_crossing_midnight_keeps_its_opening_date(cal):
    s = cal.session(date(2026, 11, 7))
    assert s.trading_date == date(2026, 11, 7) and s.close.date() == date(2026, 11, 8)


def test_unconfirmed_year_is_refused():
    with pytest.raises(ValueError, match="2030"):
        MCXCalendar().session(date(2030, 1, 2))
