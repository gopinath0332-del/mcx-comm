import pandas as pd
import pytest

from scripts.backtest_crude_options import black76, delta_from_price, option_charges, trade_options


def test_delta_is_recovered_from_the_price():
    for call in (True, False):
        for strike in (7000, 7500, 8000):
            price, delta = black76(call, 7500, strike, 0.05, 0.38)
            assert delta_from_price(call, 7500, strike, 0.05, price) == pytest.approx(delta, abs=1e-6)
    assert delta_from_price(True, 7500, 7000, 0.05, 400) is None        # below its value if exercised now


def test_option_charges():
    # 250 -> 260, 10 barrels: (40 + 2.55 + 0.0051) * 1.18 + 1.30 CTT + 0.075 stamp
    assert option_charges(250, 260, 10) == pytest.approx(51.59, abs=0.01)


def candles(rows):
    df = pd.DataFrame(rows, columns=["date", "open", "close"])
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize("Asia/Kolkata")
    return df


@pytest.mark.parametrize("second_minute, filled", [("2026-12-21 18:11", True), ("2026-12-21 18:20", False)])
def test_buys_after_the_signal_minute_and_sells_after_the_stop_minute(second_minute, filled):
    future = candles([("2026-12-21 18:10", 7500, 7510), ("2026-12-21 18:11", 7512, 7512), ("2026-12-21 19:01", 7560, 7560)])
    option = candles([("2026-12-21 18:10", 300, 310), (second_minute, 312, 312), ("2026-12-21 19:00", 340, 340), ("2026-12-21 19:01", 335, 335)])
    at = pd.Timestamp("2026-12-21 18:10", tz="Asia/Kolkata")
    trades = pd.DataFrame([{"direction": "LONG", "entry_time": at, "exit_time": at.replace(hour=19, minute=0), "exit_reason": "TRAILING_STOP",
                            "date": at.date(), "front_month": True, "net_pnl": 0.0}])
    row = trade_options(trades, {True: {7500: option}, False: {}}, future, 10).iloc[0]
    assert (row["pick"], row["strike"], row["filled"]) == ("ATM", 7500, filled)
    if filled:
        assert (row["buy"], row["sell"]) == (312, 335)
