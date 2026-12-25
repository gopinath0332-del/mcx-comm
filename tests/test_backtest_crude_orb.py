from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from config.settings import get_crude_orb_settings
from scripts.backtest_crude_orb import pick_contract, run_backtest
from src.mcx_calendar import IST, MCXCalendar
from src.orb_report import metrics, render_html
from src.orb_session import supertrend

DAY = date(2026, 12, 21)


def day_frame(day, after, minutes=60):
    """Range 4970-5000, then `after` bars from 18:00."""
    start = datetime(day.year, day.month, day.day, 17, 0, tzinfo=IST)
    rows = [(start + timedelta(minutes=i), 4985, 5000, 4970, 4985) for i in range(minutes)]
    rows += [(start + timedelta(minutes=60 + i), *b) for i, b in enumerate(after)]
    return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close"])


def contract(symbol, expiry, days):
    return {"symbol": symbol, "expiry": expiry, "barrels": 10, "days": days}


JAN = date(2027, 1, 19)
WINNER = [(4985, 5003, 4984, 5002), (5002, 5070, 5001, 5060)]


@pytest.fixture
def cfg():
    return get_crude_orb_settings().model_copy(update={"profit_exit": "target"})


def test_pnl_parts_add_up(cfg):
    trades, days = run_backtest(cfg, [contract("JAN", JAN, {DAY: day_frame(DAY, WINNER)})], MCXCalendar())
    t = trades.iloc[0]
    assert (t.gross_pnl, t.slippage, t.points) == (650, 20, 63)
    assert t.net_pnl == pytest.approx(630 - t.charges) and 40 < t.charges < 60
    assert t.front_month and list(days["status"]) == ["traded"]


def test_supertrend_values_and_no_look_ahead():
    t0 = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    hours = [(100, 110, 100, 108), (108, 122, 108, 120), (120, 126, 116, 124), (124, 125, 100, 102)]
    df = pd.DataFrame([(t0 + timedelta(hours=i), *h) for i, h in enumerate(hours)], columns=["date", "open", "high", "low", "close"])
    st = supertrend(df, 60, 1, 1)
    # Upper bands 115, 115 (not 129), 131, 131 (not 137.5); lower 95, 101, 111, 111. Closes at 120 and 102 turn it.
    assert list(st["side"]) == [-1, 1, 1, -1] and list(st["line"]) == [115, 101, 111, 131]
    assert st["known"].iloc[0] == t0 + timedelta(hours=1)
    pd.testing.assert_frame_equal(supertrend(df[:3], 60, 1, 1), st[:3])


def test_supertrend_run_trails_and_reports_without_a_target(cfg):
    trail = cfg.model_copy(update={"profit_exit": "supertrend", "supertrend_minutes": 1, "trail_start_r": 0})
    trades, days = run_backtest(trail, [contract("JAN", JAN, {DAY: day_frame(DAY, WINNER + [(5060, 5062, 5058, 5061), (5061, 5061, 5050, 5052)])})], MCXCalendar())
    t = trades.iloc[0]          # third minute 5058-5062: line 5060 - 4 = 5056, first tick beyond it 5055
    assert (t.exit_reason, t.exit_level, len(trades)) == ("TRAILING_STOP", 5055, 1)
    m = metrics(trades, cfg.initial_capital)
    assert "Supertrend (1,1) trail, 1 min" in render_html(trades, days, trail, [(1, m, m)], exit_tests=[("x", trades)])


def test_thin_days_are_skipped_with_a_reason(cfg):
    good, thin = date(2026, 12, 22), DAY
    _, days = run_backtest(cfg, [contract("JAN", JAN, {thin: day_frame(thin, WINNER, 44), good: day_frame(good, WINNER)})], MCXCalendar())
    assert days["status"].iloc[0].startswith("thin") and days["status"].iloc[1] == "traded"


def test_far_month_is_tagged_and_can_be_switched_off(cfg):
    day = date(2026, 12, 14)       # December contract still has 4 days
    contracts = [contract("DEC", date(2026, 12, 18), {}), contract("JAN", JAN, {day: None, date(2026, 12, 15): None})]
    assert pick_contract(contracts, day, cfg)[1] is False
    strict = cfg.model_copy(update={"allow_far_month": False})
    assert pick_contract(contracts, day, strict)[0]["symbol"] == "DEC"
    chosen, front = pick_contract(contracts, date(2026, 12, 15), cfg)
    assert chosen["symbol"] == "JAN" and front


def test_candles_after_close_reveal_a_calendar_error(cfg):
    df = day_frame(DAY, WINNER)
    df.loc[len(df)] = [datetime(2026, 12, 21, 23, 56, tzinfo=IST), 5000, 5000, 5000, 5000]
    _, days = run_backtest(cfg, [contract("JAN", JAN, {DAY: df})], MCXCalendar())
    assert "calendar" in days["status"].iloc[0]


def test_metrics_drawdown_and_runs():
    t = pd.DataFrame({"net_pnl": [100.0, -50.0, -100.0, 200.0], "date": [date(2026, 12, d) for d in (1, 2, 3, 4)]})
    for c in ("gross_pnl", "charges", "slippage", "points"):
        t[c] = 0.0
    m = metrics(t, 1000)
    assert (m["max_dd"], m["loss_run"], m["profit_factor"]) == (150, 2, 2.0)
    assert (m["dd_from"], m["dd_to"], m["dd_recovered"]) == (date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 4))


def test_report_is_self_contained(cfg):
    trades, days = run_backtest(cfg, [contract("JAN", JAN, {DAY: day_frame(DAY, WINNER)})], MCXCalendar())
    m = metrics(trades, cfg.initial_capital)
    html = render_html(trades, days, cfg, [(1, m, m)], exit_tests=[("Target at 1:2", trades)])
    assert "<script src" not in html and "<link" not in html and "₹1,00,000" in html
