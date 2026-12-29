"""The options paper test beside the futures rules, on the fake evenings of the other tests."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

import scripts.trade_crude_orb as script
from src.charges import option_charges
from src.mcx_calendar import MCXCalendar
from src.orb_day import FEED_DEAD, FEED_UP, FeedLost, TradingDay, results, run_evening
from src.orb_options import OptionsPaper, option_capital, option_report, option_results
from src.orb_session import risk_lots
from tests import test_orb_journal
from tests.test_orb_day import CONTRACT, DAY, HOLD, FakeFeed, FakeKite, at, tick
from tests.test_orb_live import Exchange

REVERSED = [("17:30:00", 4985), ("18:05:00", 5001), ("19:00:00", 4969), ("19:30:00", 4930)]


class OptionKite(FakeKite):
    """Quotes only. The option costs 200 at first and 10 more with every quote request; the gap is 1.
    Each side has 2 lots at the best price and `second` lots 1 point further away: 5 lots fill 0.6 beyond the best."""
    second = 9
    atr = 40                    # 1% of ₹1,00,000: 2 futures lots, 5 option lots

    def historical_data(self, token, start, stop, interval):
        if interval != "60minute":
            return super().historical_data(token, start, stop, interval)
        return [{"date": at("17:00:00") - timedelta(hours=h), "open": 4985, "high": 4985 + self.atr / 2, "low": 4985 - self.atr / 2, "close": 4985, "volume": 9}
                for h in range(30, -2, -1)]      # the last one starts at 18:00 and is not finished

    def __init__(self, future=5001, fail=0, no_bid=False, expiries=(("27JAN", date(2027, 1, 15)), ("27FEB", date(2027, 2, 17)))):
        super().__init__()
        self.future, self.broken, self.no_bid, self.expiries, self.asked = future, fail, no_bid, expiries, []

    def instruments(self, exchange):
        return [{"tradingsymbol": f"CRUDEOILM{m}{k}{t}", "name": "CRUDEOILM", "instrument_type": t, "strike": float(k), "expiry": e}
                for m, e in self.expiries for k in range(4000, 6001, 50) for t in ("CE", "PE")]

    def quote(self, keys):
        self.asked.append(keys)
        if self.broken:
            self.broken -= 1
            raise ConnectionError("down")
        price = 190 + 10 * len(self.asked)
        book = {"buy": [{"price": 0, "quantity": 0}] if self.no_bid else [{"price": price, "quantity": 2}, {"price": price - 1, "quantity": self.second}],
                "sell": [{"price": price + 1, "quantity": 2}, {"price": price + 2, "quantity": self.second}]}
        return {k: {"last_price": self.future, "depth": book} for k in keys}


def evening(folder, events, kite, start="16:50:00", options=True, capital=100000, said=None):
    feed = FakeFeed([(start, FEED_UP), *((w, tick(w, *p) if p[0] else p[1]) for w, *p in events)], start)
    day = TradingDay(MCXCalendar().session(DAY), CONTRACT, HOLD, str(folder), lambda *a: (said if said is not None else []).append(a), feed.now, capital)
    paper = OptionsPaper(kite, DAY, HOLD, str(folder), feed.clock, day.record) if options else None
    run_evening(day, kite, feed, feed.clock, options=paper)
    return day, paper


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("src.orb_options.time.sleep", lambda s: None)


def test_buys_at_the_ask_and_sells_at_the_bid_for_both_trades(tmp_path):
    day, paper = evening(tmp_path, REVERSED, OptionKite(future=5030))
    paper.add_futures(day.save_journal())
    call, put = json.loads((tmp_path / "options" / f"{DAY}.json").read_text()).values()
    assert (call["contract"], call["lots"], call["buy_bid"], call["buy_ask"], call["buy"], call["future"]) == ("CRUDEOILM27JAN5050CE", 5, 200, 201, 201.6, "CRUDEOILM27JANFUT")
    assert (put["contract"], put["reason"]) == ("CRUDEOILM27JAN5050PE", "EOD_SQUARE_OFF")
    assert call["sell_ask"] - call["sell_bid"] == 1 and call["sell_bid"] - call["sell"] == pytest.approx(0.6) and put["sell"] > put["buy"]
    df = option_results(str(tmp_path), HOLD)
    assert df.net[0] == pytest.approx((call["sell"] - 201.6) * 50 - option_charges(201.6, call["sell"], 50))
    assert df.net_per_lot[0] == df.net[0] / 5 and df.future_per_lot[0] == call["future_net"] / 2
    text = option_report(str(tmp_path), str(tmp_path / "out"), HOLD, DAY)
    assert "Trade 2: CRUDEOILM27JAN5050PE" in text and "2 counted, 0 not counted" in text and "Same 2 trades, per lot: options" in text and len(text) < 1024
    assert (tmp_path / "out" / "option_trades.csv").exists()


def test_futures_result_is_the_same_with_failing_options(tmp_path):
    plain, _ = evening(tmp_path / "a", REVERSED, OptionKite(), options=False)
    failing, paper = evening(tmp_path / "b", REVERSED, OptionKite(fail=10**6))
    assert failing.engine.trades == plain.engine.trades and failing.record == plain.record
    assert all("missed" in r for r in paper.rows.values()) and len(paper.rows) == 2


def test_failed_quote_is_retried(tmp_path):
    _, paper = evening(tmp_path, REVERSED[:2], OptionKite(fail=1))
    assert paper.rows["1"]["buy"] == pytest.approx(211.6) and "sell" in paper.rows["1"]


def test_option_without_a_buyer_is_shown_and_not_counted(tmp_path):
    evening(tmp_path, REVERSED[:2], OptionKite(no_bid=True))
    text = option_report(str(tmp_path), str(tmp_path), HOLD, DAY)
    assert "CRUDEOILM27JAN5000CE has no exit price, not counted" in text and "0 counted, 1 not counted" in text


def test_restart_keeps_the_option_and_an_old_signal_is_not_bought_late(tmp_path):
    crash = [*REVERSED[:2], ("18:20:00", None, FEED_DEAD)]
    for folder, kite in ((tmp_path / "held", OptionKite()), (tmp_path / "late", OptionKite(fail=10**6))):
        with pytest.raises(FeedLost):
            evening(folder, crash, kite)
    _, held = evening(tmp_path / "held", [("18:25:10", 5010)], OptionKite(), start="18:25:00")
    assert held.rows["1"]["buy"] == 201.6 and held.rows["1"]["reason"] == "EOD_SQUARE_OFF"
    _, late = evening(tmp_path / "late", [("18:25:10", 5010)], OptionKite(), start="18:25:00")
    assert "missed" in late.rows["1"]


def test_option_close_to_its_expiry_is_replaced_by_the_next_month(tmp_path):
    kite = OptionKite(expiries=(("26DEC", date(2026, 12, 31)), ("27JAN", date(2027, 1, 15))))      # 3 days left is too few
    _, paper = evening(tmp_path, REVERSED[:2], kite)
    assert paper.rows["1"]["contract"] == "CRUDEOILM27JAN5000CE"


def test_runner_sends_the_options_message_after_the_futures_one(tmp_path, monkeypatch):
    monkeypatch.setattr(Exchange, "instruments", lambda self, e: OptionKite().instruments(e), raising=False)
    monkeypatch.setattr(Exchange, "quote", lambda self, keys: OptionKite().quote(keys))
    prices = test_orb_journal.minutes(23 * 60 + 40, lambda m: 4985 if m < 1085 else 5001)
    _, reports = test_orb_journal.run_script(tmp_path, monkeypatch, prices)
    assert [t[:1] for t, _ in reports] == ["📒", "🧪"] and "CRUDEOILM27JAN5000CE" in reports[1][1][0][1]


def test_damaged_record_is_left_alone_and_the_futures_run_continues(tmp_path, monkeypatch):
    path = tmp_path / "p" / "options" / f"{DAY}.json"
    path.parent.mkdir(parents=True)
    path.write_text("{broken")
    prices = test_orb_journal.minutes(23 * 60 + 40, lambda m: 4985 if m < 1085 else 5001)
    _, reports = test_orb_journal.run_script(tmp_path, monkeypatch, prices)
    assert len(reports) == 1 and path.read_text() == "{broken"


def test_option_list_is_not_requested_all_evening_when_kite_is_down(tmp_path):
    kite, calls = OptionKite(), []
    kite.instruments = lambda exchange: calls.append(1) or []
    evening(tmp_path, REVERSED[:1], kite)               # a 20-second clock from 18:00 to 23:40, no signal
    assert 0 < len(calls) <= 341


def test_trade_is_missed_when_the_book_is_too_thin_for_all_lots(tmp_path):
    kite = OptionKite()
    kite.second = 2                                     # 4 lots in all
    _, paper = evening(tmp_path, REVERSED[:2], kite)
    assert "missed" in paper.rows["1"]


def test_lots_come_from_the_atr_and_reach_messages_journal_and_results(tmp_path):
    said = []
    day, paper = evening(tmp_path, REVERSED[:2], OptionKite(), said=said)
    assert (day.record["lots"], day.record["atr"], paper.rows["1"]["lots"]) == (2, 40, 5)
    text = str(said)
    assert "ATR 40 points, 1% risk of ₹1,00,000: 2 lots (20 barrels)" in text and "risk 32 points (₹640)" in text
    row, = day.save_journal()
    assert json.loads((tmp_path / "journal" / f"{DAY}.json").read_text())[0]["lots"] == 2
    other = HOLD.model_copy(update={"risk_pct": 5.0, "lots": 9})            # later settings do not change a past evening
    trades, _, _ = results(str(tmp_path), other, MCXCalendar(), at("23:50:00"))
    assert trades.lots[0] == 2 and trades.gross_pnl[0] == row["gross_pnl"] == row["points"] * 20 + row["slippage"]


def test_risk_lots_limits():
    assert risk_lots(100000, 40, 18000, 100, HOLD) == 2                     # 2.5 by risk
    assert risk_lots(100000, 5, 30000, 100, HOLD) == 3                      # margin allows 3
    assert risk_lots(100000, 20, 5000, 20, HOLD) == 4                       # premium: 20% of the capital
    assert risk_lots(100000, 101, 18000, 100, HOLD) == 0 == risk_lots(-500, 40, 18000, 100, HOLD)


def test_high_atr_skips_the_future_but_not_the_option(tmp_path):
    kite, said = OptionKite(), []
    kite.atr = 150
    day, paper = evening(tmp_path, REVERSED[:2], kite, said=said)
    trades, days, _ = results(str(tmp_path), HOLD, MCXCalendar(), at("23:50:00"))
    assert day.save_journal() == [] and trades.empty and days.status[0] == "0 lots: ATR too high"
    assert "0 lots, so no futures paper trade tonight" in str(said) and "Trade 1 entry" not in str(said)
    assert paper.rows["1"]["lots"] == 1 and "sell" in paper.rows["1"]
    kite.atr = 250
    _, paper = evening(tmp_path / "wild", REVERSED[:2], kite)
    assert paper.rows["1"] == {"missed": "0 lots at 1% risk"}


def test_without_an_atr_paper_uses_the_fixed_lot(tmp_path, monkeypatch):
    monkeypatch.setattr("src.orb_day.hourly_atr", lambda *a: None)
    day, paper = evening(tmp_path, REVERSED[:2], OptionKite())
    assert day.record["lots"] == paper.rows["1"]["lots"] == HOLD.lots == 1


def test_live_mode_keeps_the_fixed_lot_even_when_switched_on_mid_evening(tmp_path):
    day, _ = evening(tmp_path / "a", REVERSED[:2], OptionKite(), options=False, capital=None)
    assert day.record["lots"] == 1 and "atr" not in day.record
    with pytest.raises(FeedLost):
        evening(tmp_path / "b", [*REVERSED[:2], ("18:20:00", None, FEED_DEAD)], OptionKite())
    day, _ = evening(tmp_path / "b", [("18:25:10", 5010)], OptionKite(), start="18:25:00", options=False, capital=None)
    assert day.save_journal()[0]["lots"] == 1
    live = Path(script.ROOT, "src", "orb_live.py").read_text()
    assert "self.cfg.lots" in live and not any(w in live for w in ("risk_lots", "risk_pct", "atr_period"))


def test_restart_keeps_the_lots_and_capital_follows_earlier_results_only(tmp_path):
    with pytest.raises(FeedLost):
        evening(tmp_path, [*REVERSED[:2], ("18:20:00", None, FEED_DEAD)], OptionKite())
    day, paper = evening(tmp_path, [("18:25:10", 5010)], OptionKite(), start="18:25:00", capital=10**6)
    assert day.record["lots"] == 2
    paper.add_futures(day.save_journal())
    cal, net = MCXCalendar(), option_results(str(tmp_path), HOLD).net[0]
    assert option_capital(str(tmp_path), HOLD, DAY) == 100000 and option_capital(str(tmp_path), HOLD, DAY + timedelta(days=1)) == 100000 + net
    trades, _, _ = results(str(tmp_path), HOLD, cal, at("23:50:00"))
    assert script.paper_capital(str(tmp_path), HOLD, cal, at("23:50:00")) == 100000
    assert script.paper_capital(str(tmp_path), HOLD, cal, at("23:50:00") + timedelta(days=1)) == pytest.approx(100000 + trades.net_pnl.sum())
