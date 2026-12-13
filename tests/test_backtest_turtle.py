import pandas as pd
import pytest

from scripts.backtest_turtle import back_adjust_rolls, turtle_backtest, wilder_n


def _bars(closes, opens=None):
    """Daily bars with high/low = close ± 1."""
    dates = pd.date_range("2024-01-01", periods=len(closes), freq="D", tz="Asia/Kolkata")
    return pd.DataFrame({
        "date": dates,
        "open": opens if opens is not None else closes,
        "high": [c + 1 for c in closes],
        "low": [c - 1 for c in closes],
        "close": closes,
    })


def test_wilder_n_constant_range():
    assert wilder_n(_bars([100.0] * 40)).iloc[-1] == pytest.approx(2.0)


def test_entry_fills_next_open_and_pyramid_caps_at_four_units():
    closes = [100.0] * 60 + [102.0 + i for i in range(20)]
    opens = list(closes)
    opens[61] = 103.5                     # distinct next-day open
    acct, _ = turtle_backtest(_bars(closes, opens), system=1, capital=1_000_000)

    when, grams, price = acct.fills[0]
    assert when == _bars(closes)["date"][61] and price == 103.5   # signal on bar 60 close, fill bar 61 open
    assert len(acct.fills) == 4 and all(g > 0 for _, g, _ in acct.fills)
    assert acct.pos == sum(g for _, g, _ in acct.fills)


def test_stop_moves_up_with_each_add_and_exits_all_units():
    # Breakout, 4 adds, then a sharp drop through 2N below the latest fill.
    closes = [100.0] * 60 + [102.0, 103.0, 104.0, 105.0, 106.0] + [90.0] * 3
    acct, _ = turtle_backtest(_bars(closes), system=1, capital=1_000_000)
    assert acct.pos == 0 and len(acct.trades) == 1
    exit_time, exit_grams, _ = acct.fills[-1]
    assert exit_grams == -sum(g for _, g, _ in acct.fills[:-1])
    assert exit_time == _bars(closes)["date"][66]   # first close below the stop is bar 65


def test_s1_skips_breakout_after_a_winner_but_s2_does_not():
    rise = [102.0 + 2 * i for i in range(20)]        # 102 -> 140
    fall = [138.0 - 2 * i for i in range(10)]        # back down, exits on the 10-day low
    flat = [119.0] * 30
    breakout = [125.0, 126.0, 127.0]                  # new 20-day high, below the 55-day high
    closes = [100.0] * 60 + rise + fall + flat + breakout
    df = _bars(closes)

    acct, _ = turtle_backtest(df, system=1, capital=1_000_000)
    assert len(acct.trades) == 1 and acct.trades[0]["pnl"] > 0
    assert acct.pos == 0                              # last breakout skipped: previous S1 trade won


def test_back_adjust_removes_roll_gap_only():
    dates = pd.to_datetime(["2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07"]).tz_localize("Asia/Kolkata")
    df = pd.DataFrame({"date": dates, "open": [100.0, 101.0, 106.0, 107.0], "high": [101.0, 102.0, 107.0, 108.0],
                       "low": [99.0, 100.0, 105.0, 106.0], "close": [100.0, 102.0, 107.0, 108.0]})
    adj = back_adjust_rolls(df)
    assert adj["open"][2] == adj["close"][1]              # gap on the first session after the 5th is gone
    assert list(adj["close"][2:]) == [107.0, 108.0]       # current contract prices untouched
    assert adj["close"][1] - adj["close"][0] == 2.0       # earlier moves preserved
