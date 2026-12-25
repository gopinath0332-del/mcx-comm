from datetime import date, datetime

import pandas as pd

from scripts.fetch_crude_data import fetch_contract, finished_sessions, merge_new, missing_ranges, read_candles, update_contracts_csv
from src.mcx_calendar import IST, MCXCalendar


def candle(day, close):
    return {"date": datetime(2026, 12, day, 17, 0, tzinfo=IST), "open": 1, "high": 1, "low": 1, "close": close, "volume": 5}


class FakeKite:
    def __init__(self, records): self.records, self.calls = records, []
    def historical_data(self, token, frm, to, interval):
        self.calls.append((frm.date(), to.date()))
        return [r for r in self.records if frm.date() <= r["date"].date() <= to.date()]


def test_only_missing_days_are_fetched_and_stored_rows_are_kept(tmp_path):
    path = str(tmp_path / "X.csv")
    sessions = MCXCalendar().sessions(date(2026, 12, 21), date(2026, 12, 23))
    kite = FakeKite([candle(21, 100), candle(22, 101)])
    assert fetch_contract(kite, {"instrument_token": 1}, path, sessions) == 2
    kite = FakeKite([candle(21, 999), candle(22, 999), candle(23, 102), candle(24, 103)])
    assert fetch_contract(kite, {"instrument_token": 1}, path, sessions) == 1
    assert kite.calls == [(date(2026, 12, 23), date(2026, 12, 23))]
    assert list(read_candles(path)["close"]) == [100, 101, 102]
    assert fetch_contract(kite, {"instrument_token": 1}, path, sessions) == 0 and len(kite.calls) == 1


def test_merge_keeps_old_values():
    old, new = pd.DataFrame([candle(21, 1)]), pd.DataFrame([candle(21, 2), candle(22, 3)])
    assert list(merge_new(old, new)["close"]) == [1, 3]


def test_ranges_skip_days_before_listing_and_stored_days():
    old = pd.DataFrame([candle(21, 1), candle(23, 1)])
    sessions = MCXCalendar().sessions(date(2026, 6, 1), date(2026, 12, 24))
    assert missing_ranges(old, sessions) == [(date(2026, 12, 22),) * 2, (date(2026, 12, 24),) * 2]
    assert all((b - a).days <= 55 for a, b in missing_ranges(None, sessions))


def test_download_works_in_a_year_whose_calendar_is_not_confirmed():
    s = finished_sessions(MCXCalendar(), date(2026, 12, 24), datetime(2027, 1, 6, 9, 0, tzinfo=IST))
    assert s[0].trading_date == date(2026, 12, 24) and s[-1].trading_date == date(2027, 1, 5)


def test_session_in_progress_is_not_stored():
    s = finished_sessions(MCXCalendar(), date(2026, 12, 23), datetime(2026, 12, 24, 20, 0, tzinfo=IST))
    assert [x.trading_date for x in s] == [date(2026, 12, 23)]


def test_expired_contracts_stay_in_the_list(tmp_path):
    p = str(tmp_path / "c.csv")
    update_contracts_csv(p, [{"symbol": "DEC", "expiry": "2026-12-18"}])
    update_contracts_csv(p, [{"symbol": "JAN", "expiry": "2027-01-19"}])
    assert list(pd.read_csv(p)["symbol"]) == ["DEC", "JAN"]
