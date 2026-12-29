"""Live orders against a fake exchange. Nothing here can reach Kite."""
import json
import queue
import random
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from kiteconnect.exceptions import TokenException

import scripts.trade_crude_orb as script
from config.settings import get_settings
from src.mcx_calendar import MCXCalendar
from src.orb_live import LiveTrader, load_events, unsettled
from src.orb_day import FEED_DEAD, FEED_UP, FeedLost, TradingDay, run_evening, save_record
from tests.test_orb_day import CFG, CONTRACT, DAY, HOLD, FakeFeed, FakeKite, at, tick

SYMBOL = CONTRACT["tradingsymbol"]
SESSION = MCXCalendar().session(DAY)


class Exchange(FakeKite):
    """Matches orders at the last price. `faults` maps a method to a list: None works, 'before' fails, 'after' works but reports an error."""

    def __init__(self, **faults):
        super().__init__()
        self.last, self.book, self.net, self.faults, self.calls = 4985, [], 0, faults, []
        self.reject, self.no_fill, self.drop_modify = set(), set(), False
        self.peak = 0

    def _call(self, name, act):
        self.calls.append(name)
        todo = self.faults.get(name) or [None]
        fault = todo.pop(0)
        if fault == "before":
            raise ConnectionError(name)
        result = act()
        if fault == "after":
            raise TimeoutError(name)
        return result

    def move(self, price):
        self.last = price
        for o in self.book:
            self._match(o)

    def _match(self, o):
        if o["status"] == "TRIGGER PENDING":
            up = o["transaction_type"] == "BUY"
            if self.last >= o["trigger_price"] if up else self.last <= o["trigger_price"]:
                o.update(status="OPEN", order_type="LIMIT")
        if o["status"] == "OPEN" and o["tag"][9] not in self.no_fill:
            sign = 1 if o["transaction_type"] == "BUY" else -1
            if (o["price"] - self.last) * sign >= 0:
                o.update(status="COMPLETE", filled_quantity=o["quantity"], average_price=self.last)
                self.net += sign * o["quantity"]
                self.peak = max(self.peak, abs(self.net))

    def place_order(self, **p):
        assert (p["variety"], p["exchange"], p["product"], p["quantity"]) == ("regular", "MCX", "MIS", CFG.lots) and len(p["tag"]) <= 20
        assert p["tag"] not in [o["tag"] for o in self.book]

        def act():
            o = {**p, "order_id": str(len(self.book) + 1), "filled_quantity": 0, "average_price": 0, "status_message": None}
            o["status"] = "REJECTED" if p["tag"][9] in self.reject else "TRIGGER PENDING" if p["order_type"] == "SL" else "OPEN"
            self.book.append(o)
            self._match(o)
            return o["order_id"]
        return self._call("place", act)

    def modify_order(self, variety, order_id, order_type, price):
        def act():
            o = self.book[int(order_id) - 1]
            if o["status"] not in ("OPEN", "TRIGGER PENDING"):
                raise ValueError("order is finished")
            if not self.drop_modify:
                o.update(order_type=order_type, price=price, status="OPEN")
                self._match(o)
        return self._call("modify", act)

    def cancel_order(self, variety, order_id):
        def act():
            o = self.book[int(order_id) - 1]
            if o["status"] not in ("OPEN", "TRIGGER PENDING"):
                raise ValueError("order is finished")
            o["status"] = "CANCELLED"
        return self._call("cancel", act)

    def orders(self):
        return self._call("orders", lambda: [dict(o) for o in self.book])

    def positions(self):
        return self._call("positions", lambda: {"net": [{"tradingsymbol": SYMBOL, "exchange": "MCX", "product": "MIS", "quantity": self.net}]})

    def quote(self, keys):
        return self._call("quote", lambda: {keys[0]: {"last_price": self.last, "lower_circuit_limit": 4700, "upper_circuit_limit": 5300,
                                                     "depth": {"buy": [{"price": self.last - 1}], "sell": [{"price": self.last + 1}]}}})

    def working(self):
        return [o for o in self.book if o["status"] in ("OPEN", "TRIGGER PENDING")]


class Feed(FakeFeed):
    def __init__(self, events, start, ex, hooks):
        super().__init__(events, start)
        self.ex, self.hooks = ex, dict(hooks or {})

    def get(self, timeout):
        self.now -= timedelta(seconds=16)       # 4 seconds per read instead of 20
        for when in [w for w in self.hooks if at(w) <= self.now + timedelta(seconds=20)]:     # the time after this read
            self.hooks.pop(when)(self.ex)
        item = super().get(timeout)
        if isinstance(item, dict):
            self.ex.move(item["last_price"])
        return item

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


def live_evening(tmp, prices, ex=None, start="16:50:00", hooks=None, entries=True, finish=True, cfg=CFG):
    ex, said = ex or Exchange(), []
    feed = Feed([(start, FEED_UP), *((w, tick(w, p) if isinstance(p, int) else p) for w, p in prices)], start, ex, hooks)
    say = lambda text, urgent=False: said.append(("! " if urgent else "") + text)
    live = LiveTrader(ex, SYMBOL, DAY, cfg, str(tmp / "live"), say, feed.clock, entries, feed.sleep)
    day = TradingDay(SESSION, CONTRACT, cfg, str(tmp / "paper"), lambda *s: None, feed.now)
    run_evening(day, ex, feed, feed.clock, live)
    done = live.finish(at("23:40:00"), at("23:55:00")) if finish else None
    return ex, said, done


def tags(ex):
    return [(o["tag"][9:], o["transaction_type"], o["status"]) for o in ex.book]


BASE = [("17:30:00", 4985), ("18:05:00", 5001)]
WIN = [*BASE, ("18:30:00", 5040), ("19:00:00", 5070), ("19:30:00", 4900)]


def test_target_turns_the_resting_stop_into_the_exit(tmp_path):
    ex, said, done = live_evening(tmp_path, WIN)
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("S1", "SELL", "COMPLETE")]
    entry, stop = ex.book
    assert (entry["order_type"], entry["price"], stop["trigger_price"], stop["average_price"]) == ("LIMIT", 5053, 4969, 5070)
    assert done and ex.net == 0 and not unsettled(str(tmp_path / "live"), DAY)
    assert any("1 live trades, about +₹6" in s for s in said) and not any(s.startswith("!") for s in said)


def test_break_even_turns_the_resting_stop_into_the_exit(tmp_path):
    ex, _, done = live_evening(tmp_path, [*BASE, ("18:30:00", 5040), ("19:00:00", 5200), ("19:30:00", 5010), ("20:00:00", 4900)], cfg=HOLD)
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("S1", "SELL", "COMPLETE")]
    assert ex.book[1]["average_price"] == 5010 and done and ex.net == 0


def test_stop_then_reversal_then_square_off(tmp_path):
    ex, _, done = live_evening(tmp_path, [*BASE, ("19:00:00", 4969), ("19:30:00", 4950)])
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("S1", "SELL", "COMPLETE"), ("E2", "SELL", "COMPLETE"), ("S2", "BUY", "COMPLETE")]
    assert ex.book[3]["trigger_price"] == 5001 and done and ex.net == 0 and ex.peak == 1


@pytest.mark.parametrize("fault, sent", [("after", True), ("before", False)])
def test_entry_error_is_settled_by_the_order_book_and_never_resent(tmp_path, fault, sent):
    ex, said, done = live_evening(tmp_path, WIN, Exchange(place=[fault]))
    assert ex.calls.count("place") == (2 if sent else 1) and done and ex.net == 0
    assert any("No more live entries" in s for s in said) != sent


def test_rejected_entry_is_reported_and_not_retried(tmp_path):
    ex = Exchange()
    ex.reject = {"E"}
    ex, said, done = live_evening(tmp_path, WIN, ex)
    assert len(ex.book) == 1 and done and any("not filled: rejected" in s for s in said)


def test_unfilled_entry_is_cancelled(tmp_path):
    ex = Exchange()
    ex.no_fill = {"E"}
    ex, _, done = live_evening(tmp_path, WIN, ex)
    assert tags(ex) == [("E1", "BUY", "CANCELLED")] and done


def test_rejected_stop_closes_the_trade_and_ends_the_day(tmp_path):
    ex = Exchange()
    ex.reject = {"S"}
    ex, said, done = live_evening(tmp_path, [*BASE, ("19:00:00", 4969)], ex)
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("S1", "SELL", "REJECTED"), ("X10", "SELL", "COMPLETE")]
    assert done and ex.net == 0 and any("stop order" in s for s in said)


@pytest.mark.parametrize("change", [{"faults": {"modify": ["before"] * 9}}, {"drop_modify": True}])
def test_exit_falls_back_to_cancel_and_a_new_order(tmp_path, change):
    ex = Exchange()
    vars(ex).update(change)
    ex, _, done = live_evening(tmp_path, WIN, ex)
    assert tags(ex)[1:] == [("S1", "SELL", "CANCELLED"), ("X10", "SELL", "COMPLETE")] and done and ex.net == 0


def test_stop_filled_by_a_spike_the_feed_did_not_show(tmp_path):
    def spike(ex):
        ex.move(4969)
        ex.last = 5010
    ex, _, done = live_evening(tmp_path, WIN, hooks={"18:20:00": spike})
    assert len(ex.book) == 2 and ex.net == 0 and done        # the paper trade goes on, nothing is bought again


def test_position_closed_by_hand_removes_the_stop(tmp_path):
    ex, said, done = live_evening(tmp_path, [*BASE, ("19:00:00", 4960)], hooks={"18:20:00": lambda ex: setattr(ex, "net", 0)})
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("S1", "SELL", "CANCELLED")]
    assert ex.net == 0 and done and any("outside this program" in s for s in said)


def test_closed_by_hand_just_before_the_target_does_not_open_a_short(tmp_path):
    ex, _, done = live_evening(tmp_path, WIN, hooks={"18:59:58": lambda ex: setattr(ex, "net", 0)})
    assert ex.net == 0 and done and not ex.working()


def test_no_entry_over_a_foreign_position_or_after_a_feed_gap(tmp_path):
    ex = Exchange()
    ex.net = 2
    ex, said, _ = live_evening(tmp_path / "a", WIN, ex)
    assert ex.book == [] and ex.net == 2 and any("already has" in s for s in said)
    ex, said, _ = live_evening(tmp_path / "b", [BASE[0], ("18:04:50", FEED_UP), *WIN[1:]])
    assert ex.book == [] and any("interrupted" in s for s in said)


@pytest.mark.parametrize("back", ["18:06:00", "23:41:00"])
@pytest.mark.parametrize("entries", [True, False])
def test_restart_adopts_the_open_trade_even_with_the_flag_off(tmp_path, back, entries):
    with pytest.raises(FeedLost):
        live_evening(tmp_path, [*BASE, ("18:05:30", FEED_DEAD)])
    folder = str(tmp_path / "live")
    assert unsettled(folder, DAY)
    ex = Exchange()
    ex.move(5001)
    ex.place_order(variety="regular", exchange="MCX", tradingsymbol=SYMBOL, transaction_type="BUY", quantity=1, product="MIS", order_type="LIMIT",
                   price=5053, trigger_price=None, validity="DAY", tag="ORB261228E1")
    ex.place_order(variety="regular", exchange="MCX", tradingsymbol=SYMBOL, transaction_type="SELL", quantity=1, product="MIS", order_type="SL",
                   price=4900, trigger_price=4969, validity="DAY", tag="ORB261228S1")
    ex, said, done = live_evening(tmp_path, [(back, 5003), ("23:41:01", 5003)], ex, start=back, entries=entries)
    assert len(ex.book) == 2 and ex.net == 0 and done and not unsettled(folder, DAY)


def test_crash_between_fill_and_stop_places_the_stop_after_restart(tmp_path):
    class Crash(BaseException):
        pass

    ex, real = Exchange(), Exchange.place_order

    def place(**p):
        if p["tag"][9] == "S" and not hasattr(ex, "crashed"):
            ex.crashed = True
            raise Crash
        return real(ex, **p)
    ex.place_order = place
    with pytest.raises(Crash):
        live_evening(tmp_path, BASE, ex)
    ex, _, done = live_evening(tmp_path, [("18:05:40", 5003), *WIN[2:]], ex, start="18:05:35")
    # The stop was announced on disk but never reached Kite: it is not sent again, the trade is closed instead.
    assert tags(ex) == [("E1", "BUY", "COMPLETE"), ("X10", "SELL", "COMPLETE")] and ex.net == 0 and done


def test_a_signal_from_before_the_start_is_not_traded(tmp_path):
    with pytest.raises(FeedLost):           # a paper evening that already entered, then the flag is switched on
        live_evening(tmp_path, [*BASE, ("18:05:30", FEED_DEAD)], entries=False)
    (tmp_path / "live" / f"{DAY}.jsonl").unlink()
    ex, said, _ = live_evening(tmp_path, [("18:30:00", 5003)], start="18:29:00")
    assert ex.book == [] and any("seconds old" in s for s in said)


@pytest.mark.parametrize("cfg", [CFG, HOLD], ids=["target", "breakeven"])
def test_random_faults_never_leave_a_position_or_a_working_order(tmp_path, cfg):
    rnd = random.Random(3)
    for i in range(150):
        faults = {m: [rnd.choice([None, None, None, "before", "after"]) for _ in range(rnd.randint(0, 25))]
                  for m in ("place", "modify", "cancel", "orders", "positions", "quote")}
        ex, price = Exchange(**faults), 4985
        ex.drop_modify = rnd.random() < 0.2
        ex.reject = {"S"} if rnd.random() < 0.1 else set()
        t, prices = at("18:00:30"), [("17:30:00", 4985)]
        while t < at("23:30:00"):
            price = max(4850, min(5150, price + rnd.randint(-14, 14)))
            prices.append((f"{t:%H:%M:%S}", price))
            t += timedelta(seconds=rnd.randint(30, 400))
        ex, said, done = live_evening(tmp_path / str(i), prices, ex, cfg=cfg)
        assert (ex.net, ex.working(), done) == (0, [], True), (i, tags(ex), said)
        assert ex.peak <= 1 and sum(o["tag"][9] == "E" for o in ex.book) <= 2


@pytest.mark.parametrize("dies, back", [("18:20:00", "18:21:00"), ("23:39:59", "23:41:00")])
def test_dead_login_restarts_and_the_trade_is_still_closed(tmp_path, dies, back):
    ex = Exchange()

    def refuse(name, act):
        raise TokenException("token is invalid")
    with pytest.raises(TokenException):
        live_evening(tmp_path, [*BASE, ("23:39:50", 5003)], ex, hooks={dies: lambda ex: setattr(ex, "_call", refuse)})
    assert ex.net == 1 and len(ex.working()) == 1 and unsettled(str(tmp_path / "live"), DAY)    # the stop still rests
    del ex._call
    ex, _, done = live_evening(tmp_path, [(back, 5003)], ex, start=back)
    assert done and ex.net == 0 and not ex.working()


def test_leftover_position_after_trouble_is_reported_all_evening(tmp_path):
    def close_twice(ex):
        ex.net = 0
    ex, said, _ = live_evening(tmp_path, [*BASE, ("19:00:00", 5010)], hooks={"18:20:00": close_twice, "19:00:00": lambda ex: setattr(ex, "net", 1)}, finish=False)
    assert sum("will not touch" in s for s in said) > 100 and ex.net == 1


def test_failure_to_close_is_urgent_and_stays_unsettled(tmp_path):
    ex = Exchange()
    ex.no_fill = {"S", "X"}
    ex, said, done = live_evening(tmp_path, WIN, ex)
    assert done is False and sum("STILL OPEN" in s for s in said) > 5 and unsettled(str(tmp_path / "live"), DAY)


def test_damaged_log_line_is_ignored_and_not_joined(tmp_path):
    (tmp_path / f"{DAY}.jsonl").write_text('{"event": "halt", "reason": "x"}\n{"event": "se')
    trader = LiveTrader(Exchange(), SYMBOL, DAY, CFG, str(tmp_path), print, lambda: at("18:00:00"))
    trader._log("told", key="k")
    assert trader.halted == "x" and [e["event"] for e in load_events(str(tmp_path), DAY)] == ["halt", "told"]


# -- the flag -----------------------------------------------------------------------

def test_only_the_new_flag_name_switches_live_orders_on(tmp_path, monkeypatch):
    for name in ("LIVE_ORDER_PLACEMENT", "CRUDE_LIVE_ORDER_PLACEMENT", "DISCORD_WEBHOOK_URL", "NSE_ENV_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    text = "KITE_API_KEY=a\nKITE_ACCESS_TOKEN=b\nDISCORD_WEBHOOK_URL=https://example.test/hook\nLIVE_ORDER_PLACEMENT=true\n"
    (tmp_path / ".env").write_text(text)        # the gold engine's old switch
    assert get_settings().crude_live_order_placement is False
    (tmp_path / ".env").write_text(text + "CRUDE_LIVE_ORDER_PLACEMENT=true\n")
    assert get_settings().crude_live_order_placement is True


@pytest.mark.parametrize("flag, pending, expected", [(False, False, None), (True, False, True), (False, True, False)])
def test_runner_builds_the_live_trader_only_when_asked(tmp_path, monkeypatch, flag, pending, expected):
    made, now = [], at("18:30:00")

    class Secrets:
        crude_live_order_placement = flag

    class Stop(Exception):
        pass

    def stop(*a, **k):
        raise Stop
    monkeypatch.setattr(script, "clock", lambda: now)
    monkeypatch.setattr(script, "authenticate", lambda *a: Exchange())
    monkeypatch.setattr(script, "LiveTrader", lambda *a: made.append(a[-1]) or LiveTrader(*a))
    monkeypatch.setattr(script, "TradingDay", stop)
    save_record(str(tmp_path / "paper"), DAY, {"contract": SYMBOL, "token": 1, "expiry": "2027-01-19", "status": "running"})
    if pending:
        (tmp_path / "live").mkdir()
        (tmp_path / "live" / f"{DAY}.jsonl").write_text(json.dumps({"time": now.isoformat(), "event": "send", "tag": "ORB261228E1"}) + "\n")
    with pytest.raises(Stop):
        script.run(CFG, str(tmp_path / "paper"), Secrets(), print, lambda *a, **k: None, str(tmp_path / "live"))
    assert made == ([] if expected is None else [expected])


def test_runner_closes_an_open_trade_even_if_the_paper_day_is_done(tmp_path, monkeypatch):
    with pytest.raises(FeedLost):
        live_evening(tmp_path, [*BASE, ("18:05:30", FEED_DEAD)], ex := Exchange())
    assert ex.net == 1

    class Secrets:
        crude_live_order_placement = False
    monkeypatch.setattr(script, "clock", lambda: at("23:41:00"))
    monkeypatch.setattr(script, "authenticate", lambda *a: ex)
    monkeypatch.setattr(script, "LiveTrader", lambda *a: LiveTrader(*a, sleep=lambda s: None))
    save_record(str(tmp_path / "paper"), DAY, {"contract": SYMBOL, "token": 1, "expiry": "2027-01-19", "status": "done"})
    script.run(CFG, str(tmp_path / "paper"), Secrets(), print, lambda *a, **k: None, str(tmp_path / "live"))
    assert ex.net == 0 and not ex.working() and not unsettled(str(tmp_path / "live"), DAY)


def test_order_code_lives_in_one_file():
    root = Path(script.ROOT)
    found = {p.name for d in ("src", "scripts") for p in (root / d).glob("*.py") if any(w in p.read_text() for w in ("place_order", "modify_order", "cancel_order"))}
    assert found == {"orb_live.py"}
