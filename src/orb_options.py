"""
src/orb_options.py
==================
Paper test beside the futures rules: buy the at-the-money option on every signal, a call for a long and a put for a
short, and sell it when the futures trade ends. It only reads quotes: bought at the real asks, sold at the real bids, through as many price levels as its lots need.

Quotes cannot be recomputed from the futures ticks, so options/<date>.json is their only record. It is written as soon
as a quote arrives, and a restart continues from it. No error here may reach the futures run.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Callable

import pandas as pd

from config.settings import CrudeOrbSettings
from src.charges import option_charges
from src.formatting import inr, rs
from src.orb_day import load_record, recorded_days, save_record
from src.orb_session import risk_lots
from src.orb_strategy import LONG, OrbDay, Trade, select_contract

logger = logging.getLogger(__name__)
MAX_AGE = timedelta(seconds=60)         # an older entry signal is missed, not bought late
PAUSE = timedelta(seconds=1.5)          # Kite allows one quote request a second
STRIKES = 500                           # quote the strikes this close to the signal price, then take the nearest
ATM_DELTA = 0.5                         # an at-the-money option moves about half as much as its future
FINISH_TRIES = 20                       # at square-off, 3 seconds apart


class OptionsPaper:
    def __init__(self, kite, day: date, cfg: CrudeOrbSettings, folder: str, clock: Callable[[], datetime], record: dict) -> None:
        """`record`: the day record of the futures run, which gets the evening's ATR at 18:00."""
        self.record, self.capital = record, option_capital(folder, cfg, day)
        self.kite, self.day, self.cfg, self.folder, self.clock = kite, day, cfg, folder, clock
        self.rows: dict[str, dict] = load_record(folder, day, "options") or {}      # by trade number
        self._chain: list[dict] = []
        self._next, self._turn = clock(), 0
        self._load_next = clock()

    def sync(self, engine: OrbDay) -> None:
        """Called after every price. At most one request, so the futures run is hardly held up; its ticks wait in the queue."""
        try:
            todo = self._todo(engine)
            now = self.clock()
            if now < self._next or (not todo and (self._chain or now < self._load_next)):
                return
            try:
                if todo:
                    self._turn += 1
                    n, trade, action = todo[self._turn % len(todo)]     # one that keeps failing must not block the other
                    action(n, trade)
                else:
                    self._load_next = now + timedelta(minutes=1)
                    self._load_chain()      # before the first signal, so that the quote comes at once
            finally:
                self._next = self.clock() + PAUSE
        except Exception as exc:
            logger.warning("Option quote not recorded, will retry: %s: %s", type(exc).__name__, exc)

    def finish(self, engine: OrbDay) -> None:
        """After square-off: sell what is still held."""
        for _ in range(FINISH_TRIES):
            self._next = self.clock()
            self.sync(engine)
            try:
                if not self._todo(engine):
                    return
            except Exception:
                logger.warning("Option record not saved", exc_info=True)
            time.sleep(3)
        logger.error("No option exit price after square-off")

    def add_futures(self, futures: list[dict]) -> None:
        """Keep the futures result of the same trades next to the options, for the comparison."""
        try:
            for r in futures:
                if str(r["trade_no"]) in self.rows:
                    self.rows[str(r["trade_no"])].update(future_net=round(r["net_pnl"], 2), future_lots=r["lots"])
            if self.rows:
                self._save()
        except Exception:
            logger.warning("Futures results not added to the option record", exc_info=True)

    def _todo(self, engine: OrbDay) -> list[tuple]:
        todo = []
        for n, t in enumerate(engine.trades, 1):
            row = self.rows.get(str(n))
            if row is None:
                if t.exit_time or self.clock() - t.entry_time > MAX_AGE:
                    self.rows[str(n)] = {"missed": "no option price within a minute of the signal"}
                    self._save()
                else:
                    todo.append((n, t, self._buy))
            elif "buy" in row and "sell" not in row and t.exit_time:
                todo.append((n, t, self._sell))
        return todo

    def _load_chain(self) -> None:
        self._chain = [i for i in self.kite.instruments("MCX") if i["name"] == self.cfg.instrument and i["instrument_type"] in ("CE", "PE")]
        if not self._chain:
            raise RuntimeError("no options in Kite's instrument list")

    def _buy(self, n: int, t: Trade) -> None:
        kind = "CE" if t.side == LONG else "PE"
        if not self._chain:
            self._load_chain()
        # By option expiry, which is days before the future's, so near expiry this can be the next month's option.
        first = select_contract(self._chain, self.day, self.cfg.rollover_days)
        if first is None:
            raise RuntimeError("no listed option far enough from its expiry")
        near = {i["tradingsymbol"]: i["strike"] for i in self._chain
                if i["expiry"] == first["expiry"] and i["instrument_type"] == kind and abs(i["strike"] - t.entry_ref) <= STRIKES}
        future = first["tradingsymbol"][: len(self.cfg.instrument) + 5] + "FUT"     # the option's own month, e.g. CRUDEOILM27JANFUT
        quotes = self.kite.quote([f"MCX:{s}" for s in (future, *near)])
        price = quotes[f"MCX:{future}"]["last_price"]
        symbol = min(near, key=lambda s: abs(near[s] - price))
        bid, ask = _top(quotes[f"MCX:{symbol}"])
        if not ask:
            raise RuntimeError(f"nobody sells {symbol}")
        atr, lots = self.record.get("atr"), self.cfg.lots
        if atr:
            lots = risk_lots(self.capital, atr * ATM_DELTA, ask * self.cfg.barrels_per_lot, self.cfg.option_max_premium_pct, self.cfg)
        if not lots:
            self.rows[str(n)] = {"missed": f"0 lots at {self.cfg.risk_pct:g}% risk"}
            self._save()
            return
        paid = _fill(quotes[f"MCX:{symbol}"], "sell", lots)
        self.rows[str(n)] = {"contract": symbol, "expiry": str(first["expiry"]), "strike": near[symbol], "future": future, "future_signal": t.entry_ref,
                             "signal": t.entry_time.isoformat(), "bought": self.clock().isoformat(), "future_buy": price, "lots": lots, "atr": atr, "capital": round(self.capital, 2), "buy_bid": bid, "buy_ask": ask, "buy": paid}
        self._save()
        logger.info("Option paper trade %d: bought %d lots of %s at %s (bid %s, ask %s), future %s", n, lots, symbol, paid, bid, ask, price)

    def _sell(self, n: int, t: Trade) -> None:
        row = self.rows[str(n)]
        quotes = self.kite.quote([f"MCX:{row['contract']}", f"MCX:{row['future']}"])
        bid, ask = _top(quotes[f"MCX:{row['contract']}"])
        got = _fill(quotes[f"MCX:{row['contract']}"], "buy", row["lots"])
        row.update(exit_signal=t.exit_time.isoformat(), sold=self.clock().isoformat(), reason=t.exit_reason,
                   future_sell=quotes[f"MCX:{row['future']}"]["last_price"], sell_bid=bid, sell_ask=ask, sell=got)
        self._save()
        logger.info("Option paper trade %d: sold %d lots of %s at %s (bid %s, ask %s)", n, row["lots"], row["contract"], got, bid, ask)

    def _save(self) -> None:
        save_record(self.folder, self.day, self.rows, "options")


def _top(quote: dict) -> tuple[float, float]:
    """Best (bid, ask), 0 where there is none."""
    depth = quote.get("depth") or {}
    return tuple(float(depth[s][0]["price"]) if depth.get(s) else 0.0 for s in ("buy", "sell"))


def _fill(quote: dict, side: str, lots: int) -> float:
    """Average price of `lots` taken from the book: "sell" to buy, "buy" to sell. Kite counts MCX quantities in lots and shows 5 levels."""
    left, cost = lots, 0.0
    for level in (quote.get("depth") or {}).get(side) or []:
        take = min(left, level["quantity"]) if level["price"] else 0
        left, cost = left - take, cost + take * level["price"]
    if left:
        raise RuntimeError(f"only {lots - left} of {lots} lots in the order book")
    return round(cost / lots, 4)


def option_results(folder: str, cfg: CrudeOrbSettings) -> pd.DataFrame:
    """Every option paper trade with its result after charges; `net` is empty for a missed or unfinished one.
    The `_per_lot` columns compare options and future at any number of lots."""
    rows = []
    for day in recorded_days(folder, "options"):
        for n, r in sorted(load_record(folder, day, "options").items()):
            units = r.get("lots", 0) * cfg.barrels_per_lot
            net = (r["sell"] - r["buy"]) * units - option_charges(r["buy"], r["sell"], units) if "sell" in r else None
            rows.append({"date": day, "trade_no": int(n), **r, "net": net, "net_per_lot": net and net / r["lots"],
                         "future_per_lot": r["future_net"] / r["future_lots"] if "future_net" in r else None})
    return pd.DataFrame(rows)


def option_capital(folder: str, cfg: CrudeOrbSettings, day: date) -> float:
    """Starting capital plus the results of the option trades before `day`."""
    df = option_results(folder, cfg)
    return cfg.initial_capital + (0.0 if df.empty else float(df.loc[df["date"] < day, "net"].astype(float).sum()))


def option_report(folder: str, out: str, cfg: CrudeOrbSettings, day: date | None = None) -> str:
    """Writes option_trades.csv to `out` and returns the text for the evening message: the trades of `day`, then all evenings."""
    df = option_results(folder, cfg)
    if df.empty:
        return ""
    os.makedirs(out, exist_ok=True)
    df.to_csv(os.path.join(out, "option_trades.csv"), index=False)
    lines = []
    for r in df[df["date"] == day].to_dict("records"):
        if pd.notna(r["net"]):
            future = "" if pd.isna(r["future_per_lot"]) else f", future {rs(r['future_per_lot'], sign=True)}"
            lines.append(f"Trade {r['trade_no']}: {r['contract']}, {r['lots']:.0f} lot{'' if r['lots'] == 1 else 's'}, bought {inr(r['buy'], 2)}, sold {inr(r['sell'], 2)}\n"
                         f"Buy-sell gap {inr(r['buy_ask'] - r['buy_bid'], 2) if r['buy_bid'] else 'unknown'} at entry, {inr(r['sell_ask'] - r['sell_bid'], 2) if r['sell_ask'] else 'unknown'} at exit\n"
                         f"**Net {rs(r['net'], sign=True)}**\nPer lot: option {rs(r['net_per_lot'], sign=True)}{future}")
        else:
            lines.append(f"Trade {r['trade_no']}: {r['missed'] if isinstance(r.get('missed'), str) else r['contract'] + ' has no exit price'}, not counted")
    done = df[df["net"].notna()]
    total = f"\nSince {df['date'].min():%d %b %Y}: {len(done)} counted, {len(df) - len(done)} not counted"
    if len(done):
        total += f"\nWon {(done['net'] > 0).sum()}, **net {rs(done['net'].sum(), sign=True)}**"
        both = done[done["future_per_lot"].notna()]
        if len(both):
            total += f"\nSame {len(both)} trades, per lot: options {rs(both['net_per_lot'].sum(), sign=True)}, future {rs(both['future_per_lot'].sum(), sign=True)}"
    return "\n".join([*lines, total]).strip()
