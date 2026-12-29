"""One fake evening. Range is 4970-5000 on 28 December 2026; no network, no real clock."""
import json
import queue
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import scripts.trade_crude_orb as script
from config.settings import get_crude_orb_settings
from src.mcx_calendar import IST, MCXCalendar
from src.orb_day import (DONE, FEED_DEAD, FEED_UP, FeedLost, TradingDay, load_record, load_ticks, results, run_evening,
                           save_candles, save_record)

DAY = date(2026, 12, 28)
CONTRACT = {"tradingsymbol": "CRUDEOILM27JANFUT", "instrument_token": 1, "expiry": date(2027, 1, 19)}
CFG = get_crude_orb_settings().model_copy(update={"profit_exit": "target"})
HOLD = CFG.model_copy(update={"profit_exit": "breakeven", "breakeven_points": 9})


def at(hhmmss):
    return datetime.fromisoformat(f"{DAY}T{hhmmss}").replace(tzinfo=IST)


def tick(when, price, bid=None, ask=None):
    depth = {"buy": [{"price": price - 1 if bid is None else bid}], "sell": [{"price": price + 1 if ask is None else ask}]}
    # KiteTicker gives naive datetimes in the machine's own time zone
    return {"last_price": price, "last_trade_time": at(when).astimezone().replace(tzinfo=None), "volume_traded": hash((when, price)), "depth": depth}


class FakeKite:
    """Only price reads exist, so any order call fails with AttributeError."""
    spike = False       # a new high in the 17:59 candle

    def __init__(self, after=(), minutes=60, fail=0, lag=0):
        self.after, self.minutes, self.fail, self.lag = after or [("18:00:00", 4985, 4990, 4980, 4985)], minutes, fail, lag

    def historical_data(self, token, start, stop, interval):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("down")
        if self.lag:                        # Kite has not published the last minute yet
            self.lag -= 1
            return FakeKite(minutes=59).historical_data(token, start, start + timedelta(minutes=58), interval)
        rows = [(at("17:00:00") + timedelta(minutes=i), 4985, 5000, 4970, 4985, 9) for i in range(self.minutes)]
        rows = rows[:-1] + [(rows[-1][0], 4985, 5003, 4970, 4985, 9)] if self.minutes == 60 and self.spike else rows
        rows += [(at(t), *ohlc, 9) for t, *ohlc in self.after]
        keys = ("date", "open", "high", "low", "close", "volume")
        return [dict(zip(keys, r)) for r in rows if r[0].replace(tzinfo=None) <= stop]


class FakeFeed:
    """Delivers each event at its time and moves the clock."""

    def __init__(self, events, start="16:50:00", heartbeat=True):
        self.events, self.now, self.heartbeat, self.last = list(events), at(start), heartbeat, None

    def clock(self):
        return self.now

    def get(self, timeout):
        self.now += timedelta(seconds=20)
        if self.events and at(self.events[0][0]) <= self.now:
            self.last = self.events.pop(0)[1]
            return self.last
        if self.heartbeat and isinstance(self.last, dict):
            return self.last                # an order book update without a new trade
        raise queue.Empty


def evening(folder, events, kite=None, start="16:50:00", heartbeat=True, contract=CONTRACT, cfg=CFG):
    said = []
    feed = FakeFeed([(start, FEED_UP), *((w, tick(w, *p) if p[0] else p[1]) for w, *p in events)], start, heartbeat)
    day = TradingDay(MCXCalendar().session(DAY), contract, cfg, str(folder), lambda text, title="": said.append(f"{title}\n{text}".strip()), feed.now)
    run_evening(day, kite or FakeKite(), feed, feed.clock)
    return day, said


WIN = [("17:30:00", 4985), ("18:05:00", 5001), ("18:30:00", 5040), ("19:00:00", 5070), ("19:30:00", 4900)]


def test_winner_fills_at_the_quotes_and_ends_the_day(tmp_path):
    day, said = evening(tmp_path, WIN)
    t, = day.engine.trades
    assert (t.entry_fill, t.stop, t.target) == (5002, 4970, 5066)
    assert (t.exit_reason, t.exit_fill, t.flags) == ("TAKE_PROFIT", 5069, [])
    assert day.record["status"] == DONE and any("LONG (bought) at 5,002" in s and "Exit at the target 5,066." in s for s in said)


def test_stop_reverses_then_square_off_runs_on_the_clock(tmp_path):
    day, _ = evening(tmp_path, [("17:30:00", 4985), ("18:05:00", 5001), ("19:00:00", 4969), ("19:30:00", 4950)])
    first, second = day.engine.trades
    assert (first.exit_fill, second.side, second.reversal) == (4968, -1, True)
    assert (second.exit_reason, second.exit_time, second.exit_fill) == ("EOD_SQUARE_OFF", at("23:40:00"), 4951)


def test_break_even_exit_moves_the_stop_holds_and_ends_the_day(tmp_path):
    # Entry 5002, risk 32: past 5034 the stop is 5011. Touching 5034 is not enough.
    touch, _ = evening(tmp_path / "touch", [*WIN[:2], ("18:30:00", 5034), ("19:00:00", 5005)], cfg=HOLD)
    assert touch.engine.trades[0].exit_reason == "EOD_SQUARE_OFF"
    day, said = evening(tmp_path / "back", [*WIN[:2], ("18:30:00", 5035), ("19:00:00", 5200), ("19:30:00", 5010), ("20:00:00", 4900)], cfg=HOLD)
    t, = day.engine.trades
    assert (t.exit_reason, t.exit_time, t.exit_fill) == ("TRAILING_STOP", at("19:30:00"), 5009)
    assert any("Stop-loss: 4,970, risk 32 points (₹320)" in s and "Once price goes above 5,034, the stop moves to 5,011 " in s for s in said)
    short, said = evening(tmp_path / "short", [WIN[0], ("18:05:00", 4969), ("18:30:00", 4935), ("19:00:00", 4960)], cfg=HOLD)
    assert (short.engine.trades[0].entry_fill, short.engine.trades[0].exit_reason) == (4968, "TRAILING_STOP")
    assert any("Once price goes below 4,936, the stop moves to 4,959 " in s for s in said)


def test_exit_messages_show_the_reason_and_the_result_after_charges(tmp_path):
    _, said = evening(tmp_path, [("17:30:00", 4985), ("18:05:00", 5001), ("19:00:00", 4969), ("19:30:00", 4950)], cfg=HOLD)
    loss, entry, win = said[-3:]
    assert loss.startswith("🔴 Trade 1 exit: LONG closed, -₹") and "Reason: stop-loss" in loss and "Before charges: -₹340" in loss
    assert entry.startswith("📉 Trade 2 entry: SHORT (sold) at 4,968") and "after trade 1 was stopped out" in entry
    assert win.startswith("🟢 Trade 2 exit: SHORT closed, +₹") and "Reason: square-off" in win and "bought back at 4,951, 23:40" in win
    # +4 points is ₹40 before charges, but a loss after them
    _, said = evening(tmp_path / "small", [*WIN[:2], ("19:00:00", 5007)], cfg=HOLD)
    assert "Before charges: +₹40" in said[-1] and said[-1].startswith("🔴") and "loss" in said[-1].splitlines()[0]


def test_break_even_stop_survives_a_restart(tmp_path):
    with pytest.raises(FeedLost):
        evening(tmp_path, [*WIN[:2], ("18:20:00", 5040), ("18:22:00", None, FEED_DEAD)], cfg=HOLD)
    day, _ = evening(tmp_path, [("18:25:10", 5030), ("19:00:00", 5010)], start="18:25:00", cfg=HOLD)
    t, = day.engine.trades
    assert (t.exit_reason, t.exit_time) == ("TRAILING_STOP", at("19:00:00"))


def test_shipped_settings_are_accepted_by_the_runner(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(script, "ROOT", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["trade_crude_orb.py", "--report"])
    script.main()
    assert "No finished evenings yet" in capsys.readouterr().out


def test_restart_mid_trade_gives_the_same_trade_and_no_repeated_alerts(tmp_path):
    with pytest.raises(FeedLost):
        evening(tmp_path, [*WIN[:2], ("18:20:00", None, FEED_DEAD)])
    path = tmp_path / "ticks" / f"{DAY}.csv"
    path.write_text(path.read_text() + "2026-12-28T18:2")          # power cut in the middle of a line
    day, said = evening(tmp_path, [("18:25:10", 5010), *WIN[2:]], start="18:25:00")   # Kite sends a price on connect
    t, = day.engine.trades
    assert (t.entry_fill, t.exit_fill, t.flags) == (5002, 5069, ["DATA_GAP"])
    assert said[0].startswith("Restarted. Still LONG") and not any("Trade 1 entry" in s for s in said)
    ticks, _ = load_ticks(str(tmp_path), DAY)
    assert [b.c for b in ticks] == [4985, 5001, 5010, 5040, 5070, 4900]


def test_results_replay_matches_the_live_run_and_the_candles(tmp_path):
    kite = FakeKite([("18:05:00", 4985, 5003, 4984, 5002), ("19:00:00", 5040, 5070, 5039, 5060)])
    day, _ = evening(tmp_path, WIN, kite)
    cal, now = MCXCalendar(), at("23:41:00")
    save_candles(kite, str(tmp_path), CFG, cal, now)
    trades, days, tested = results(str(tmp_path), CFG, cal, now)
    row = trades.iloc[0]
    assert row.points == day.engine.trades[0].points == 67
    assert (row.entry_slip, row.exit_slip) == (1, -3)
    assert days.iloc[0].status == "traded" and tested.iloc[0].points == 63


def test_silent_feed_restarts_and_dead_book_is_flagged(tmp_path):
    with pytest.raises(FeedLost, match="2 minutes"):
        evening(tmp_path / "a", WIN[:1], heartbeat=False)
    day, _ = evening(tmp_path / "b", [("17:30:00", 4985), ("18:05:00", 5001, 0, 0)])
    assert day.engine.trades[0].entry_fill == 5002 and "NO_QUOTE" in day.engine.trades[0].flags


def test_range_waits_for_the_last_candle(tmp_path):
    kite = FakeKite(lag=3)
    kite.spike = True
    day, _ = evening(tmp_path, WIN, kite)
    assert day.record["high"] == 5003


def test_feed_that_never_sends_a_price_is_not_a_quiet_evening(tmp_path):
    with pytest.raises(FeedLost):
        evening(tmp_path, [])


def test_run_that_dies_before_square_off_is_not_a_usable_day(tmp_path):
    with pytest.raises(FeedLost):
        evening(tmp_path, [WIN[0], ("18:20:00", None, FEED_DEAD)])
    _, days, _ = results(str(tmp_path), CFG, MCXCalendar(), at("23:50:00"))
    assert days.iloc[0].status == "interrupted before square-off"


def test_late_start_does_not_enter_after_a_missed_breakout(tmp_path):
    kite = FakeKite([("18:05:00", 4985, 5003, 4984, 5002)])
    day, _ = evening(tmp_path, [("19:00:00", 5040)], kite, start="18:50:00")
    assert day.record["status"].startswith("missed") and day.engine is None
    ok, _ = evening(tmp_path / "quiet", [("18:50:10", 4985), ("19:00:00", 5001)], start="18:50:00")
    assert len(ok.engine.trades) == 1


def test_range_problems(tmp_path):
    late, _ = evening(tmp_path / "late", WIN, FakeKite(fail=5))    # buffered ticks keep their own quotes
    assert late.engine.trades[0].entry_fill == 5002
    thin, _ = evening(tmp_path / "thin", WIN, FakeKite(minutes=30))
    assert thin.record["status"].startswith("thin")
    empty, _ = evening(tmp_path / "empty", [], FakeKite(after=[("23:59:00", 1, 1, 1, 1)], minutes=0))
    assert "market closed" in empty.record["status"]


def test_old_trade_from_the_previous_session_is_ignored(tmp_path):
    day = TradingDay(MCXCalendar().session(DAY), CONTRACT, CFG, str(tmp_path), print, at("16:50:00"))
    old = tick("09:30:00", 5200)
    old["last_trade_time"] -= timedelta(days=3)
    day.on_tick(old, at("16:51:00"))
    assert day.ticks == []


def test_report_handles_nothing_no_trades_and_missed_evenings(tmp_path, monkeypatch):
    monkeypatch.setattr(script, "ROOT", str(tmp_path))
    cal, now, folder = MCXCalendar(), datetime(2026, 12, 30, 23, 50, tzinfo=IST), str(tmp_path / "p")
    assert "No finished" in script.write_report(folder, CFG, cal, now)
    save_record(folder, date(2026, 12, 30), {"status": "no valid Kite token"})
    assert "no trades yet" in script.write_report(folder, CFG, cal, now)
    evening(folder, WIN)
    summary = script.write_report(folder, CFG, cal, now)
    assert "Evenings: 1 usable of 3" in summary and "Trades: 1, won" in summary and len(summary) < 700
    html = (tmp_path / CFG.daily_report_dir / "report.html").read_text()
    assert "runner did not run" in html and "no valid Kite token" in html and "Fill quality" in html


@pytest.mark.parametrize("now, status", [
    (datetime(2027, 1, 1, 16, 50, tzinfo=IST), None),               # morning-only day
    (datetime(2027, 1, 26, 16, 50, tzinfo=IST), None),              # holiday
    (datetime(2026, 12, 28, 9, 0, tzinfo=IST), None),               # started by a reboot in the morning
    (datetime(2027, 3, 10, 18, 0, tzinfo=IST), "no valid Kite token"),   # NSE holiday, MCX evening open
])
def test_run_stops_cleanly_without_a_session_or_token(tmp_path, monkeypatch, now, status):
    monkeypatch.setattr(script, "clock", lambda: now)

    class Secrets:
        kite_api_key = "x"

        def reload_credentials(self):
            raise ValueError("no token")

    script.run(CFG, str(tmp_path), Secrets(), lambda s: None)
    record = load_record(str(tmp_path), now.date())
    assert (record and record["status"]) == status


def test_no_order_code():
    root = Path(script.ROOT)
    for name in ("src/orb_day.py", "src/orb_session.py", "src/orb_options.py", "scripts/trade_crude_orb.py"):
        text = (root / name).read_text().lower()
        assert not any(w in text for w in ("place_order", "modify_order", "place_gtt", "order_manager", "ordermanager"))
