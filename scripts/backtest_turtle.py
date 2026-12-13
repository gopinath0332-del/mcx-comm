"""
scripts/backtest_turtle.py
==========================
Backtest the classic Turtle rules (doc/DONCHIAN_TURTLE_RULES.md) on MCX GOLD and
compare them with the production 1H Heikin-Ashi strategy, replayed through the
real SignalEngine / LotSizer.

Data (cached in data/backtest/, fetched read-only from Kite on first run or --refresh):
  gold_day.csv : Kite daily *continuous* GOLD futures (5+ years), for Turtle;
                 back-adjusted at rollovers on load (back_adjust_rolls).
  gold_1h.csv  : 1H GOLD signal contract + back month, B-ADJ stitched like production.

Prices are divided by 10 (GOLD quotes ₹/10 g) so P&L is in GOLDPETAL lots
(1 g, ₹1 per point), the contract production trades.

Usage:
  python scripts/backtest_turtle.py            # uses cache, fetches if missing
  python scripts/backtest_turtle.py --refresh  # needs a fresh Kite access token
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.formatting import rs

IST = ZoneInfo("Asia/Kolkata")
CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "backtest")
CAPITAL = 200_000.0
GRAMS_PER_QUOTE = 10.0  # GOLD is quoted per 10 g; GOLDPETAL per 1 g
TICK = 1.0              # GOLDPETAL tick, used as slippage per fill


# ----------------------------------------------------------------------
# Costs and account
# ----------------------------------------------------------------------

def fill_cost(price: float, grams: int, side: str) -> float:
    """Approximate Zerodha MCX non-agri charges for one fill, plus 1-tick slippage.

    shortcut: rates hard-coded from Zerodha's 2026 schedule, re-check before relying on small edges.
    """
    notional = price * grams
    brokerage = min(20.0, 0.0003 * notional)
    exchange = 0.000021 * notional
    sebi = notional * 10 / 1e7
    ctt = 0.0001 * notional if side == "SELL" else 0.0
    stamp = 0.00002 * notional if side == "BUY" else 0.0
    gst = 0.18 * (brokerage + exchange + sebi)
    return brokerage + exchange + sebi + ctt + stamp + gst + TICK * grams


class Account:
    """Cash + signed grams; equity marks the position to a price."""

    def __init__(self, capital: float) -> None:
        self.cash = capital
        self.pos = 0
        self.trades: list[dict] = []
        self.fills: list[tuple] = []          # (time, grams, price)
        self._open: dict | None = None

    def equity(self, price: float) -> float:
        return self.cash + self.pos * price

    def trade(self, grams: int, price: float, when) -> None:
        """grams > 0 buys, < 0 sells. Opening/closing a flat book starts/ends a round trip."""
        if grams == 0:
            return
        if self.pos == 0:
            self._open = {"entry_time": when, "start_equity": self.equity(price), "dir": 1 if grams > 0 else -1}
        self.fills.append((when, grams, price))
        self.cash -= grams * price + fill_cost(price, abs(grams), "BUY" if grams > 0 else "SELL")
        self.pos += grams
        if self.pos == 0 and self._open:
            self._open.update(exit_time=when, pnl=self.equity(price) - self._open["start_equity"])
            self.trades.append(self._open)
            self._open = None


# ----------------------------------------------------------------------
# Turtle (daily bars)
# ----------------------------------------------------------------------

def wilder_n(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Wilder ATR seeded with the simple mean of the first `period` TRs (doc section 2)."""
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    n = np.full(len(df), np.nan)
    if len(df) >= period:
        n[period - 1] = tr.iloc[:period].mean()
        for i in range(period, len(df)):
            n[i] = ((period - 1) * n[i - 1] + tr.iloc[i]) / period
    return pd.Series(n, index=df.index)


def turtle_backtest(df: pd.DataFrame, system: int = 1, max_units: int = 4,
                    capital: float = CAPITAL, start=None) -> tuple[Account, pd.Series]:
    """
    Classic Turtle on daily bars: signal on the T close, fill on the T+1 open.

    df needs columns date, open, high, low, close (per-gram prices). Trading starts at
    `start` (indicators still warm up on earlier bars). Returns the account and daily equity.
    """
    d = df.reset_index(drop=True)
    N = wilder_n(d).to_numpy()
    ch = {n: (d["high"].rolling(n).max().shift(1).to_numpy(), d["low"].rolling(n).min().shift(1).to_numpy())
          for n in (10, 20, 55)}                     # previous-n-bar channels, no lookahead
    (hi_e, lo_e), (hi_x, lo_x) = (ch[20], ch[10]) if system == 1 else (ch[55], ch[20])
    (hi20, lo20), (hi10, lo10), (hi55, lo55) = ch[20], ch[10], ch[55]

    acct = Account(capital)
    direction, units, stop, last_fill, last_n = 0, 0, None, None, None
    pending: tuple | None = None          # ("enter"|"add"|"exit", dir, grams)
    shadow: dict | None = None            # hypothetical S1 trade for the skip rule
    last_shadow_win = False
    equity = {}

    for i in range(len(d)):
        o, c, ts = d.at[i, "open"], d.at[i, "close"], d.at[i, "date"]
        active = start is None or ts >= start

        # 1. Fill yesterday's decision at today's open.
        if pending:
            kind, sgn, grams = pending
            if kind == "exit":
                acct.trade(-acct.pos, o, ts)
                direction, units, stop = 0, 0, None
            else:
                acct.trade(sgn * grams, o, ts)
                direction, units, last_fill, last_n = sgn, units + 1, o, N[i - 1]
                new_stop = o - sgn * 2 * last_n     # all units move to 2N from the latest fill
                stop = new_stop if stop is None else (max(stop, new_stop) if sgn > 0 else min(stop, new_stop))
            pending = None
        if shadow and shadow.get("entry") is None:
            shadow["entry"] = o
            shadow["stop"] = o - shadow["dir"] * 2 * shadow["n"]
        if shadow and shadow.get("closing"):
            last_shadow_win = (o - shadow["entry"]) * shadow["dir"] > 0
            shadow = None

        equity[ts] = acct.equity(c)
        if np.isnan(N[i]) or np.isnan(hi_e[i]) or np.isnan(lo_x[i]):
            continue

        # 2. Shadow S1 trade (taken or not) decides whether the next S1 breakout is skipped.
        s1_long, s1_short = c > hi20[i], c < lo20[i]
        if shadow and shadow.get("entry") is not None and not shadow.get("closing"):
            if shadow["dir"] > 0 and (c < shadow["stop"] or c < lo10[i]) or \
               shadow["dir"] < 0 and (c > shadow["stop"] or c > hi10[i]):
                shadow["closing"] = True
        skip_s1 = last_shadow_win
        if shadow is None and (s1_long or s1_short):
            shadow = {"dir": 1 if s1_long else -1, "n": N[i], "entry": None}

        if not active:
            continue

        # 3. Decide tomorrow's order from today's close.
        if direction:
            hit_stop = c < stop if direction > 0 else c > stop
            hit_exit = c < lo_x[i] if direction > 0 else c > hi_x[i]
            if hit_stop or hit_exit:
                pending = ("exit", 0, 0)
            elif units < max_units and (c - last_fill) * direction >= 0.5 * last_n:
                grams = math.floor(0.01 * acct.equity(c) / N[i])
                if grams >= 1:
                    pending = ("add", direction, grams)
        else:
            long_sig, short_sig = c > hi_e[i], c < lo_e[i]
            if system == 1 and skip_s1:       # failsafe: still take the 55-day breakout
                long_sig, short_sig = c > hi55[i], c < lo55[i]
            sgn = 1 if long_sig else -1 if short_sig else 0
            grams = math.floor(0.01 * acct.equity(c) / N[i])
            if sgn and grams >= 1:
                pending = ("enter", sgn, grams)

    return acct, pd.Series(equity)


# ----------------------------------------------------------------------
# Production replay (1H Heikin-Ashi, real SignalEngine + LotSizer)
# ----------------------------------------------------------------------

def production_backtest(df: pd.DataFrame, settings, capital: float = CAPITAL) -> tuple[Account, pd.Series]:
    """Signals from SignalEngine on each closed 1H bar; market fill at the next bar's open."""
    from src.candle_builder import HeikinAshiConverter
    from src.indicators import apply_all
    from src.lot_sizer import LotSizer
    from src.signal_engine import SignalEngine

    d = apply_all(HeikinAshiConverter.convert(df.rename(columns={"date": "timestamp"})), settings).reset_index(drop=True)
    engine = SignalEngine(settings)
    sizer = LotSizer(capital=settings.capital, base_risk_pct=settings.base_risk_pct,
                     lot_multiplier=settings.lot_multiplier, max_lots=settings.max_lots)
    acct, pending, equity = Account(capital), None, {}
    warm = settings.ema_length  # don't trade until EMA(200) has 200 bars

    for i, row in d.iterrows():
        ts = row["timestamp"]
        if pending is not None:
            acct.trade(pending or -acct.pos, row["open"], ts)   # pending 0 = exit
            pending = None
        equity[ts] = acct.equity(row["close"])
        if i < warm or row[["upper", "lower", "ema_trend", "atr"]].isna().any():
            continue
        res = engine.evaluate(row, ts)
        if res.action in ("BUY", "SELL"):
            pending = sizer.calculate(res.atr) * (1 if res.action == "BUY" else -1)
        elif res.action.startswith("EXIT"):
            pending = 0
    return acct, pd.Series(equity)


# ----------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------

def _records_to_df(records: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(records)[["date", "open", "high", "low", "close"]]
    df["date"] = pd.to_datetime(df["date"])
    if df["date"].dt.tz is None:
        df["date"] = df["date"].dt.tz_localize(IST)
    return df.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def fetch_data(settings) -> None:
    """Read-only Kite fetch of daily continuous and 1H B-ADJ GOLD candles into the cache."""
    from src.candle_builder import stitch_back_adjusted_candles
    from src.contract_selector import ContractSelector
    from src.kite_auth import build_authenticated_kite

    kite = build_authenticated_kite(settings.kite_api_key, settings.kite_access_token)
    sel = ContractSelector(instrument_prefix=settings.effective_signal_prefix, exchange="MCX")
    sym, tok = sel.get_active_contract(kite, tender_cutoff_days=settings.tender_cutoff_days)
    now = datetime.now(tz=IST)
    os.makedirs(CACHE, exist_ok=True)

    day: list[dict] = []
    for start, end in [(now - timedelta(days=3990), now - timedelta(days=1995)), (now - timedelta(days=1994), now)]:
        day += kite.historical_data(tok, start.date(), end, "day", continuous=True)
    _records_to_df(day).to_csv(os.path.join(CACHE, "gold_day.csv"), index=False)

    frm = (now - timedelta(days=399)).date()
    active = kite.historical_data(tok, frm, now, "60minute")
    records = active
    back = sel.get_back_month_contract(kite, sym)
    if back:
        back_sym, back_tok, back_exp = back
        rollover = datetime.combine(back_exp - timedelta(days=settings.tender_period_days), time(0, 0), tzinfo=IST)
        records, offset = stitch_back_adjusted_candles(kite.historical_data(back_tok, frm, now, "60minute"), active, rollover)
        print(f"1H feed: {back_sym} -> {sym}, B-ADJ offset {offset:+.2f}, rollover {rollover.date()}")
    _records_to_df(records).to_csv(os.path.join(CACHE, "gold_1h.csv"), index=False)
    print(f"Cached {len(day)} daily and {len(records)} 1H candles in {CACHE}")


def back_adjust_rolls(df: pd.DataFrame) -> pd.DataFrame:
    """Remove GOLD rollover gaps from Kite's raw continuous daily series.

    GOLD expires on the 5th of even months; the continuous series switches to the next
    contract at the first session after the 5th. Every bar before a switch is shifted by
    (switch open - previous close), the same B-ADJ idea as stitch_back_adjusted_candles.
    shortcut: treats the whole overnight gap on a switch day as roll and misses expiries moved
    by holidays; use real expiry dates from the instruments dump if exactness matters.
    """
    d = df.reset_index(drop=True).copy()
    after_5th = d[(d["date"].dt.month % 2 == 0) & (d["date"].dt.day > 5)]
    rolls = after_5th.groupby([after_5th["date"].dt.year, after_5th["date"].dt.month]).head(1).index
    cols = ["open", "high", "low", "close"]
    for i in rolls:
        if i > 0:
            d.loc[: i - 1, cols] += d.at[i, "open"] - d.at[i - 1, "close"]
    return d


def load(name: str) -> pd.DataFrame:
    df = pd.read_csv(os.path.join(CACHE, name))
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert(IST)
    df[["open", "high", "low", "close"]] /= GRAMS_PER_QUOTE
    return df


# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------

def summarize(name: str, acct: Account, equity: pd.Series, start) -> dict:
    eq = equity[equity.index >= start]
    eq = eq / eq.iloc[0] * CAPITAL if len(eq) else eq   # rebase: every row starts at ₹2,00,000
    pnls = [t["pnl"] for t in acct.trades if t["entry_time"] >= start]
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
    return {
        "System": name,
        "End equity": rs(eq.iloc[-1]),
        "Return": f"{eq.iloc[-1] / CAPITAL - 1:+.1%}",
        "CAGR": f"{(eq.iloc[-1] / CAPITAL) ** (1 / years) - 1:+.1%}" if years >= 1 else "-",
        "Max DD": f"{(eq / eq.cummax() - 1).min():.1%}",
        "Trades": len(pnls),
        "Win %": f"{len(wins) / len(pnls):.0%}" if pnls else "-",
        "Profit factor": f"{sum(wins) / -sum(losses):.2f}" if losses and sum(losses) else "-",
        "Open at end": "yes" if acct.pos else "no",
    }


def buy_and_hold(df: pd.DataFrame) -> pd.Series:
    """1x gold, no leverage, no costs: equity tracks the price."""
    return pd.Series(CAPITAL * df["close"].to_numpy() / df["close"].iloc[0], index=df["date"])


def print_table(title: str, rows: list[dict]) -> None:
    print(f"\n{title}")
    print(pd.DataFrame(rows).to_string(index=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--refresh", action="store_true", help="Re-fetch candles from Kite (needs a fresh token)")
    args = parser.parse_args()

    import logging
    from config.settings import get_settings
    logging.disable(logging.INFO)   # SignalEngine/LotSizer log every bar
    settings = get_settings()
    if args.refresh or not all(os.path.exists(os.path.join(CACHE, f)) for f in ("gold_day.csv", "gold_1h.csv")):
        fetch_data(settings)

    day, hour = back_adjust_rolls(load("gold_day.csv")), load("gold_1h.csv")
    end = day["date"].iloc[-1]
    five_y = end - pd.DateOffset(years=5)
    hour_start = hour["date"].iloc[settings.ema_length]   # first bar production can trade
    print(f"Daily {day['date'].iloc[0].date()} -> {end.date()} ({len(day)} bars); "
          f"1H {hour['date'].iloc[0].date()} -> {hour['date'].iloc[-1].date()} ({len(hour)} bars)")
    print(f"Capital {rs(CAPITAL)}, costs and 1-tick slippage on, pre-tax, P&L in GOLDPETAL grams. "
          "Daily series back-adjusted at GOLD rollovers.")

    bh = buy_and_hold(day)
    variants = [("Turtle S1 (20/10)", 1, 4), ("Turtle S2 (55/20)", 2, 4), ("Turtle S1, 1 unit", 1, 1)]

    rows = []
    for name, system, units in variants:
        acct, eq = turtle_backtest(day, system, units, start=five_y)
        rows.append(summarize(name, acct, eq, five_y))
    rows.append(summarize("Gold buy & hold (1x)", Account(CAPITAL), bh, five_y))
    print_table(f"Last 5 years ({five_y.date()} -> {end.date()}), daily bars", rows)

    rows = []
    prod_acct, prod_eq = production_backtest(hour, settings)
    rows.append(summarize("Production (1H HA)", prod_acct, prod_eq, hour_start))
    for name, system, units in variants[:2]:
        acct, eq = turtle_backtest(day, system, units, start=hour_start.normalize())
        rows.append(summarize(name, acct, eq, hour_start.normalize()))
    rows.append(summarize("Gold buy & hold (1x)", Account(CAPITAL), bh, hour_start.normalize()))
    print_table(f"Window production can be tested on ({hour_start.date()} -> {end.date()})", rows)


if __name__ == "__main__":
    main()
