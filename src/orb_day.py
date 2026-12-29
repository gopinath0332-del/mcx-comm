"""
src/orb_day.py
================
One evening of the Crude Oil Mini ORB rules on live prices. It only reads prices and estimates the fills.
In live mode the decisions also go to src/orb_live.py, the only file with order code.

Every accepted tick is appended to ticks/<date>.csv. Trades are never stored: they are
always recomputed by replaying that file, which is also how a restart recovers. The journal file
is a copy for the trade journal: nothing here reads it.

  ticks/<date>.csv    time,price,bid,ask,event     event: "", GAP (feed was down), CLOSE
  days/<date>.json    contract, opening range, status
  journal/<date>.json the evening's trades as MyTradeJournal entries, written after square-off
  options/<date>.json option quotes of the paper test beside it (src/orb_options.py), cannot be recomputed
  candles/<date>.csv  Kite's 1-minute candles, to run the backtest on the same day
"""

from __future__ import annotations

import json
import logging
import os
import queue
from datetime import date, datetime, timedelta
from typing import Callable

import pandas as pd

from config.settings import CrudeOrbSettings
from src.charges import load_rates
from src.formatting import inr, rs
from src.logger import get_trade_logger
from src.mcx_calendar import IST, MCXCalendar, Session
from src.orb_journal import exit_message, journal_entry, lots_text
from src.orb_session import day_times, hourly_atr, opening_range, order_params, risk_lots, run_day, trade_rows, traded_candles
from src.orb_strategy import LONG, Bar, OrbDay, Trade

logger = logging.getLogger(__name__)
RUNNING, DONE = "running", "done"           # any other status is the reason the day was not traded
FEED_UP, FEED_DEAD = "FEED_UP", "FEED_DEAD"
RANGE_DELAY = timedelta(seconds=15)         # Kite needs a moment to finish the 17:59 candle
RETRY = timedelta(seconds=15)
ATR_HISTORY = timedelta(days=20)
STALE = timedelta(minutes=2)
NO_MARKET = timedelta(minutes=10)


class FeedLost(RuntimeError):
    """The process must restart: the ticker cannot reconnect in place."""


# -- files --------------------------------------------------------------------------

def _path(folder: str, kind: str, day: date) -> str:
    return os.path.join(folder, kind, f"{day}.{'json' if kind in ('days', 'journal', 'options') else 'csv'}")


def load_record(folder: str, day: date, kind: str = "days") -> dict | None:
    path = _path(folder, kind, day)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_record(folder: str, day: date, record: dict | list, kind: str = "days") -> None:
    path = _path(folder, kind, day)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def load_ticks(folder: str, day: date) -> tuple[list[Bar], Bar | None]:
    """(ticks, closing quote). Lines damaged by a power cut are ignored."""
    path, ticks, close = _path(folder, "ticks", day), [], None
    if not os.path.exists(path):
        return ticks, close
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                if not line.endswith("\n"):
                    raise ValueError("unfinished line")
                when, price, bid, ask, event = line.rstrip("\n").split(",")
                p = float(price)
                bar = Bar(datetime.fromisoformat(when), p, p, p, p, float(bid), float(ask), event == "GAP")
            except ValueError:
                logger.warning("Ignoring damaged tick line in %s", path)
                continue
            if event == "CLOSE":
                close = bar
            else:
                ticks.append(bar)
    return ticks, close


# -- one live day -------------------------------------------------------------------

class TradingDay:
    """Feeds live ticks to the rules, stores them and announces entries and exits."""

    def __init__(self, session: Session, contract: dict, cfg: CrudeOrbSettings, folder: str,
                 notify: Callable[..., None], now: datetime, capital: float | None = None) -> None:
        """`capital`: size the paper trades by ATR from this amount. None: cfg.lots, as in live mode."""
        self.capital = capital
        self.session, self.cfg, self.folder, self.notify = session, cfg, folder, notify
        self.day, self.times = session.trading_date, day_times(session, cfg)
        self.ticks, self.closing = load_ticks(folder, self.day)
        self.record = load_record(folder, self.day)
        self.restarted = self.record is not None
        if not self.record:
            self.record = {"contract": contract["tradingsymbol"], "token": contract["instrument_token"],
                           "expiry": str(contract["expiry"]), "watching_since": now.isoformat(), "status": RUNNING}
            save_record(folder, self.day, self.record)
        elif capital is None and "lots" in self.record:       # switched to live after 18:00
            self.record["lots"] = cfg.lots
            save_record(folder, self.day, self.record)
        self.engine: OrbDay | None = None
        self.quote: Bar | None = None
        self.gap = True                     # the first tick after every (re)connection
        self._last_seen: tuple | None = None
        self._fed = 0
        self._told: set[tuple] = set()
        path = _path(folder, "ticks", self.day)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        damaged = False
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                damaged = fh.read(1) != b"\n"
        self._file = open(path, "a", encoding="utf-8")
        if damaged:
            self._file.write("\n")          # keep the next tick off the damaged line
        if "high" in self.record:
            self._start_engine()
            self._feed(silent=True)
            pos = self.engine.pos
            self.notify("Restarted. " + (f"Still {_side(pos)} from {inr(pos.entry_fill)}, stop-loss {inr(pos.stop)}. {_plan(pos, self.cfg)}"
                                         if pos and self._lots else f"No open trade, {len(self.engine.trades)} so far today."))

    def on_tick(self, tick: dict, now: datetime) -> None:
        price, traded = float(tick["last_price"]), tick.get("last_trade_time")
        depth = tick.get("depth") or {}
        bid, ask = (float(depth[s][0]["price"]) if depth.get(s) else 0.0 for s in ("buy", "sell"))
        if price <= 0 or traded is None:
            return
        traded = traded.astimezone(IST)     # KiteTicker gives naive times in the machine's zone
        if traded < self.session.open:      # last trade of an earlier session
            return
        self.quote = Bar(now, price, price, price, price, bid, ask)
        seen = (traded, tick.get("volume_traded"), price)
        if seen == self._last_seen:         # only the order book moved, or nothing was missed
            self.gap = False
            return
        self._last_seen = seen
        when = max(traded, self.ticks[-1].t) if self.ticks else traded
        bar = Bar(when, price, price, price, price, bid, ask, self.gap)
        self.gap = False
        self.ticks.append(bar)
        self._write(bar, "GAP" if bar.gap else "")
        self._feed()

    def load_range(self, kite, now: datetime) -> bool:
        """Get the opening range from Kite's candles. False while they are not available yet."""
        t = self.times
        records = kite.historical_data(self.record["token"], t.start.replace(tzinfo=None), now.replace(tzinfo=None), "minute")
        df = traded_candles(records)
        df = df[df["date"] >= t.start]
        if df.empty:
            if not self.ticks and now > t.end + NO_MARKET:
                self.give_up("no prices: market closed?")
            return False
        if records[-1]["date"] < t.end:     # only the 18:00 candle proves that 17:59 is final
            return False
        rng = opening_range(df, t, self.cfg)
        if isinstance(rng, str):
            self.give_up(rng)
            return False
        high, low = rng
        since = datetime.fromisoformat(self.record["watching_since"])
        before = df[(df["date"] >= t.end) & (df["date"] < since)]
        if (before["high"] > high).any() or (before["low"] < low).any():
            self.give_up("missed: the breakout happened before the runner started")
            return False
        size = self._size(kite, high)
        self.record.update(high=high, low=low, **size)
        save_record(self.folder, self.day, self.record)
        self._start_engine()
        self.notify(f"{self.record['contract']}: range high {inr(high)}, low {inr(low)} ({inr(high - low)} points). Watching for a breakout until {t.cutoff:%H:%M}.{self._size_text()}")
        self._feed()
        return True

    def _size(self, kite, price: float) -> dict:
        """The evening's lots, stored with the range so that a restart or a later change of settings keeps them."""
        if self.capital is None:
            return {"lots": self.cfg.lots}
        records = kite.historical_data(self.record["token"], (self.times.end - ATR_HISTORY).replace(tzinfo=None), self.times.end.replace(tzinfo=None), "60minute")
        atr = hourly_atr(traded_candles(records), self.times.end, self.cfg.atr_period)
        if not atr:
            return {"lots": self.cfg.lots}
        margin = price * self.cfg.barrels_per_lot * self.cfg.futures_margin_pct / 100
        return {"lots": risk_lots(self.capital, atr, margin, 100, self.cfg), "atr": round(atr, 2), "capital": round(self.capital, 2)}

    def _size_text(self) -> str:
        if self.capital is None:
            return ""
        if "atr" not in self.record:
            return f" No ATR available, so paper trades use {lots_text(self.record['lots'], self.cfg)}."
        size = f"ATR {inr(self.record['atr'])} points, {self.cfg.risk_pct:g}% risk of {rs(self.record['capital'])}"
        return f" {size}: {lots_text(self.record['lots'], self.cfg)}." if self.record["lots"] else f" {size}: 0 lots, so no futures paper trade tonight."

    def give_up(self, reason: str) -> None:
        self.record["status"] = reason
        save_record(self.folder, self.day, self.record)
        self.notify(f"No trading today. {reason[0].upper()}{reason[1:]}.")

    def close(self, now: datetime) -> list[Trade]:
        """Square off by the clock, at the current quote if there is a fresh one."""
        if self.engine is None:
            self.give_up("no opening range: Kite candles never arrived")
            return []
        if self.closing is None and self.quote and now - self.quote.t <= STALE:
            self.closing = self.quote
            self._write(self.closing, "CLOSE")
        trades = self.engine.finish(self.closing)
        self._announce()
        self.record["status"] = DONE
        save_record(self.folder, self.day, self.record)
        self._file.close()
        return trades

    def save_journal(self, estimated: bool = False) -> list[dict]:
        """After `close`: write the evening's journal entries and return the trades as table rows.
        `estimated`: live mode, where the real fills are Zerodha's."""
        rows = self._rows(self.engine.trades)
        save_record(self.folder, self.day, [journal_entry(r, self.cfg, estimated) for r in rows], "journal")
        return rows

    @property
    def _lots(self) -> int:
        return self.record.get("lots", self.cfg.lots)      # evenings before 30 December 2026 have none stored

    def _rows(self, trades: list[Trade]) -> list[dict]:
        base = {"date": self.day, "contract": self.record["contract"], "front_month": True, "session": self.session.kind, "lots": self._lots}
        return [] if not self._lots else trade_rows(trades, base, (self.record["high"], self.record["low"]), self.session, self.cfg, load_rates())

    def _write(self, bar: Bar, event: str) -> None:
        self._file.write(f"{bar.t.isoformat()},{bar.c:g},{bar.bid:g},{bar.ask:g},{event}\n")
        self._file.flush()

    def _start_engine(self) -> None:
        self.engine = _engine(self.record, self.times, self.cfg)

    def _feed(self, silent: bool = False) -> None:
        if not self.engine:
            return
        for bar in self.ticks[self._fed:]:
            if self.times.end <= bar.t < self.times.square_off:
                self.engine.step(bar)
                self._announce(silent)
        self._fed = len(self.ticks)

    def _announce(self, silent: bool = False) -> None:
        for n, t in enumerate(self.engine.trades, 1):
            for kind in ("entry", "exit"):
                if (n, kind) in self._told or (kind == "exit" and not t.exit_time):
                    continue
                self._told.add((n, kind))
                if not silent and self._lots:
                    title, text = self._entry_message(n, t) if kind == "entry" else exit_message(n, self._rows([t])[0], self.cfg)
                    get_trade_logger().info("%s %s | %s", self.record["contract"], title, text.replace("\n", " | "))
                    self.notify(text, title)

    def _entry_message(self, n: int, t: Trade) -> tuple[str, str]:
        """(title, text) for a new trade."""
        long, units, risk = t.side == LONG, self._lots * self.cfg.barrels_per_lot, abs(t.entry_fill - t.stop)
        why = (f"Price broke {'above the range high' if long else 'below the range low'} {inr(self.record['high' if long else 'low'])}"
               + (", the opposite side, after trade 1 was stopped out" if t.reversal else ""))
        return (f"{'📈' if long else '📉'} Trade {n} entry: {_side(t)} ({'bought' if long else 'sold'}) at {inr(t.entry_fill)}",
                f"Contract: {self.record['contract']}, {lots_text(self._lots, self.cfg)}\n"
                f"Time: {t.entry_time:%H:%M}\n"
                f"Why: {why}\n"
                f"Stop-loss: {inr(t.stop)}, risk {inr(risk)} points ({rs(risk * units)})\n"
                f"Profit plan: {_plan(t, self.cfg)}\n"
                f"Latest exit: {self.times.square_off:%H:%M} square-off")


def _side(t: Trade) -> str:
    return "LONG" if t.side == LONG else "SHORT"


def _plan(t: Trade, cfg: CrudeOrbSettings) -> str:
    if cfg.profit_exit == "target":
        return f"Exit at the target {inr(t.target)}."
    start = t.entry_fill + t.side * cfg.trail_start_r * abs(t.entry_fill - t.stop)
    return (f"No fixed target. Once price goes {'above' if t.side == LONG else 'below'} {inr(start)}, the stop moves to "
            f"{inr(t.entry_fill + t.side * cfg.breakeven_points)} (break-even after costs).")


def _engine(record: dict, times, cfg: CrudeOrbSettings) -> OrbDay:
    return OrbDay(record["high"], record["low"], times.cutoff, times.square_off, order_params(cfg, cfg.slippage_ticks, bar_length=timedelta(0)))


def run_evening(day: TradingDay, kite, feed, clock: Callable[[], datetime], live=None, options=None) -> bool:
    """Watch prices until square-off. False if the day was given up. Raises FeedLost if prices stop."""
    heard = clock()
    next_try = day.times.end + RANGE_DELAY
    while clock() < day.times.square_off:
        try:
            item = feed.get(timeout=1)
        except queue.Empty:
            item = None
        now = clock()
        if item == FEED_DEAD:
            raise FeedLost("price feed could not reconnect")
        if item == FEED_UP:
            day.gap = True
        elif item is not None:
            day.on_tick(item, now)
            heard = now
        if (day.ticks or day.engine) and now - heard > STALE:
            raise FeedLost("no prices for 2 minutes")
        if day.engine is None and now >= next_try:
            try:
                day.load_range(kite, now)
            except Exception as exc:        # network or Kite error: ticks are buffered, so just retry
                logger.warning("Opening range not available yet: %s", exc)
            next_try = clock() + RETRY
        if day.record["status"] != RUNNING:
            return False
        if live and day.engine:
            live.sync(day.engine)
        if options and day.engine:
            options.sync(day.engine)
    day.close(clock())
    if options and day.engine:
        options.finish(day.engine)
    return True


# -- after the close ----------------------------------------------------------------

def save_candles(kite, folder: str, cfg: CrudeOrbSettings, calendar: MCXCalendar, now: datetime) -> None:
    """Save the 1-minute candles of every finished day that lacks them. Kite drops them at expiry."""
    os.makedirs(os.path.join(folder, "candles"), exist_ok=True)
    for day in recorded_days(folder):
        record, path = load_record(folder, day), _path(folder, "candles", day)
        times = day_times(calendar.session(day), cfg)
        if os.path.exists(path) or "token" not in record or date.fromisoformat(record["expiry"]) < now.date() or now < times.square_off:
            continue
        df = traded_candles(kite.historical_data(record["token"], times.start.replace(tzinfo=None),
                                                 (times.square_off - timedelta(minutes=1)).replace(tzinfo=None), "minute"))
        if not df.empty:
            df.to_csv(path + ".tmp", index=False)
            os.replace(path + ".tmp", path)


def recorded_days(folder: str, kind: str = "days") -> list[date]:
    path = os.path.join(folder, kind)
    return sorted(date.fromisoformat(f[:-5]) for f in os.listdir(path) if f.endswith(".json")) if os.path.isdir(path) else []


def results(folder: str, cfg: CrudeOrbSettings, calendar: MCXCalendar, now: datetime) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(trades, days, backtest trades on the same days), all recomputed from the stored files."""
    recorded, rates = recorded_days(folder), load_rates()
    trades, days, tested = [], [], []
    for session in calendar.sessions(recorded[0], min(recorded[-1], now.date())) if recorded else []:
        day, times = session.trading_date, day_times(session, cfg)
        if times is None or now < times.square_off:
            continue
        record = load_record(folder, day)
        base = {"date": day, "contract": (record or {}).get("contract", ""), "front_month": True, "session": session.kind}
        if record is None or "high" not in record:
            status = "runner did not run" if record is None else record["status"]
            days.append({**base, "status": "interrupted before the range was known" if status == RUNNING else status})
        else:
            engine = _engine(record, times, cfg)
            ticks, closing = load_ticks(folder, day)
            for bar in ticks:
                if times.end <= bar.t < times.square_off:
                    engine.step(bar)
            found, rng = engine.finish(closing), (record["high"], record["low"])
            base["lots"] = record.get("lots", cfg.lots)
            unfinished = record["status"] == RUNNING and not found
            status = "0 lots: ATR too high" if found and not base["lots"] else "traded" if found else "interrupted before square-off" if unfinished else "no breakout"
            days.append({**base, "status": status, "range": rng[0] - rng[1], "entries": len(found),
                         "gaps": sum(b.gap for b in ticks if times.end <= b.t < times.square_off)})
            if base["lots"]:
                trades += trade_rows(found, base, rng, session, cfg, rates)
        path = _path(folder, "candles", day)
        if os.path.exists(path):
            found, rng = run_day(session, traded_candles(pd.read_csv(path).to_dict("records")), cfg, cfg.slippage_ticks)
            days[-1]["tested"] = not isinstance(rng, str)
            if found and base.get("lots", cfg.lots):
                tested += trade_rows(found, base, rng, session, cfg, rates)
    return pd.DataFrame(trades), pd.DataFrame(days), pd.DataFrame(tested)
