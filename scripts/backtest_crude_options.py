"""
scripts/backtest_crude_options.py
=================================
Buy a Crude Oil Mini option on every signal of the futures ORB backtest: a call for a long, a put for a short.
Offline. Fetch data first with scripts/fetch_crude_data.py and scripts/fetch_crude_options.py.

Rules, fixed before the first run:
  - Signals and exits come from the futures rules in settings.yml, unchanged.
  - The strike is chosen from prices known at the end of the signal minute: nearest to the future (ATM), or nearest to a delta.
  - Entry is the option's first traded price in the ENTRY_WAIT minutes after the signal minute, else the trade is unfilled.
  - Exit is its first traded price after the exit minute. `late_exit` marks a wait of more than 5 minutes.
  - HALF_GAP points are lost on each fill, for the buy-sell gap that Kite's history does not hold.

Usage:
  python scripts/backtest_crude_options.py      # prints the tables, writes reports/crude_options/trades.csv
"""

from __future__ import annotations

import glob
import math
import os
import re
import sys
from datetime import date, datetime, time, timedelta

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from config.settings import get_crude_orb_settings
from scripts.backtest_crude_orb import load_contracts, run_backtest
from scripts.fetch_crude_data import read_candles
from scripts.fetch_crude_options import FOLDER
from src.charges import load_rates, option_charges, round_trip_charges
from src.formatting import rs
from src.mcx_calendar import IST, MCXCalendar

EXPIRY = date(2027, 1, 15)          # shortcut: one option expiry; read it from Kite's list once a second one is stored
FUTURE = "CRUDEOILM27JANFUT"
DELTAS = (0.30, 0.40, 0.50, 0.60, 0.70)
MAX_DELTA_MISS = 0.07               # no option this close to the wanted delta: unfilled
STALE = timedelta(minutes=10)       # an older price does not count when choosing the strike
ENTRY_WAIT = timedelta(minutes=2)
HALF_GAP = 0.5
GAP_TESTS = (0, 0.5, 1, 2, 5)
MINUTE = timedelta(minutes=1)


def cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def black76(call: bool, f: float, k: float, years: float, vol: float) -> tuple[float, float]:
    """(price, size of delta) without interest, which hardly matters over a few weeks."""
    sd = vol * math.sqrt(years)
    d1 = math.log(f / k) / sd + sd / 2
    if call:
        return f * cdf(d1) - k * cdf(d1 - sd), cdf(d1)
    return k * cdf(sd - d1) - f * cdf(-d1), cdf(-d1)


def delta_from_price(call: bool, f: float, k: float, years: float, price: float) -> float | None:
    """None if no volatility between 1% and 300% explains the price."""
    lo, hi = 0.01, 3.0
    if not black76(call, f, k, years, lo)[0] < price < black76(call, f, k, years, hi)[0]:
        return None
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if black76(call, f, k, years, mid)[0] < price else (lo, mid)
    return black76(call, f, k, years, lo)[1]


def first_after(df: pd.DataFrame, when) -> pd.Series | None:
    i = df["date"].searchsorted(when)
    return df.iloc[i] if i < len(df) else None


def last_until(df: pd.DataFrame, minute) -> float | None:
    i = df["date"].searchsorted(minute, side="right") - 1
    return df["close"].iloc[i] if i >= 0 and minute - df["date"].iloc[i] <= STALE else None


def load_options() -> dict[bool, dict[int, pd.DataFrame]]:
    chain = {True: {}, False: {}}
    for path in glob.glob(os.path.join(ROOT, FOLDER, FUTURE[:-3] + "*.csv")):
        strike, kind = re.search(r"JAN(\d+)(CE|PE)\.csv$", path).groups()
        df = read_candles(path)
        chain[kind == "CE"][int(strike)] = df[df["volume"] > 0].reset_index(drop=True)
    return chain


def trade_options(trades: pd.DataFrame, chain: dict, future: pd.DataFrame, units: int) -> pd.DataFrame:
    rows = []
    for n, t in enumerate(trades.itertuples(), 1):
        call = t.direction == "LONG"
        side = 1 if call else -1
        signal, leave = t.entry_time.floor("min"), t.exit_time.floor("min")
        if t.exit_reason != "EOD_SQUARE_OFF":       # a stop is known only at the end of its minute
            leave += MINUTE
        f = last_until(future, signal)
        years = (datetime.combine(EXPIRY, time(23, 30), IST) - signal).total_seconds() / (365 * 86400)
        priced = {}
        for k, df in chain[call].items():
            p = last_until(df, signal)
            d = p and delta_from_price(call, f, k, years, p)
            if d:
                priced[k] = d
        fut_in, fut_out = first_after(future, signal + MINUTE)["open"], first_after(future, leave)["open"]
        base = {"n": n, "date": t.date, "front_month": t.front_month, "type": "CE" if call else "PE", "signal": signal, "exit": leave,
                "reason": t.exit_reason, "future": f, "future_net": t.net_pnl, "future_late_move": side * (fut_out - fut_in)}
        atm = round(f / 50) * 50
        picks = {"ATM": atm if atm in chain[call] else None}
        for want in DELTAS:
            k = min(priced, key=lambda s: abs(priced[s] - want), default=None)
            picks[f"{want:.2f}"] = k if k and abs(priced[k] - want) <= MAX_DELTA_MISS else None
        for pick, k in picks.items():
            row = {**base, "pick": pick, "strike": k, "delta": priced.get(k), "filled": False}
            buy = first_after(chain[call][k], signal + MINUTE) if k else None
            if buy is not None and buy["date"] <= signal + ENTRY_WAIT:
                sell = first_after(chain[call][k], max(leave, buy["date"]))
                if sell is None or sell["date"].date() != t.date:
                    row["note"] = "no exit price that evening"
                else:
                    row |= {"filled": True, "buy": buy["open"], "sell": sell["open"], "late_exit": sell["date"] - leave > timedelta(minutes=5)}
            rows.append(row)
    return pd.DataFrame(rows)


def net(df: pd.DataFrame, half_gap: float, units: int) -> pd.Series:
    b, s = df["buy"] + half_gap, (df["sell"] - half_gap).clip(lower=0)
    return pd.Series([(y - x) * units - option_charges(x, y, units) for x, y in zip(b, s)], index=df.index, dtype=float)


def stats(pnl: pd.Series, premium: pd.Series | None = None) -> dict:
    total = pnl.cumsum()
    out = {"trades": len(pnl), "win%": f"{(pnl > 0).mean() * 100:.0f}", "average": rs(pnl.mean(), sign=True), "net": rs(pnl.sum(), sign=True),
           "w/o best 2": rs(pnl.sum() - pnl.nlargest(2).sum(), sign=True), "worst trade": rs(pnl.min()),
           "worst fall": rs((total.cummax().clip(lower=0) - total).max()), "t": f"{pnl.mean() / pnl.std() * math.sqrt(len(pnl)):.2f}"}
    if premium is not None:
        out |= {"premium": rs(premium.mean()), "net/premium%": f"{pnl.sum() / premium.sum() * 100:.1f}"}
    return out


def main() -> None:
    pd.set_option("display.width", 250, "display.max_columns", 30)
    cfg = get_crude_orb_settings()
    units = cfg.lots * cfg.barrels_per_lot
    trades, _ = run_backtest(cfg, load_contracts(os.path.join(ROOT, cfg.data_dir)), MCXCalendar())
    if set(trades["contract"]) != {FUTURE}:
        raise SystemExit(f"This test covers {FUTURE} only")
    future = read_candles(os.path.join(ROOT, cfg.data_dir, "1min", FUTURE + ".csv"))
    future = future[future["volume"] > 0].reset_index(drop=True)
    r = trade_options(trades, load_options(), future, units)
    done = r[r["filled"]].copy()
    done["premium"], done["net"] = done["buy"] * units, net(done, HALF_GAP, units)
    out = os.path.join(ROOT, "reports", "crude_options")
    os.makedirs(out, exist_ok=True)
    r.join(done[["premium", "net"]]).to_csv(os.path.join(out, "trades.csv"), index=False)

    # Future entered and left a minute late, like the options: 2 ticks slippage and the usual futures charges
    rates = load_rates()
    late = trades.assign(n=range(1, len(trades) + 1)).set_index("n")
    move = r.drop_duplicates("n").set_index("n")["future_late_move"]
    late_net = pd.Series({n: (move[n] - 2 * cfg.slippage_ticks) * units - sum(round_trip_charges(rates, late.date[n], late.entry_price[n], late.exit_price[n], units).values())
                          for n in late.index})

    picks = list(dict.fromkeys(r["pick"]))
    common = set.intersection(*(set(done[done["pick"] == p]["n"]) for p in picks))
    front = set(late.index[late["front_month"]])
    liquid = set.intersection(*(set(done[done["pick"] == p]["n"]) for p in picks if p != "0.70"))     # 0.70 seldom trades (seen in the first run)
    dates = done[done["n"].isin(common)].drop_duplicates("n").sort_values("n")
    ordered = list(dates["n"])
    first, second = set(ordered[: len(ordered) // 2]), set(ordered[len(ordered) // 2:])
    print(f"Signals {len(trades)}, {trades['date'].min()} to {trades['date'].max()}; filled in every pick: {len(common)}, {dates['date'].min()} to {dates['date'].max()}")
    print("\nFilled per pick:", {p: int((done["pick"] == p).sum()) for p in picks}, "| late exits:", int(done["late_exit"].sum()))
    for title, keep in (("ALL FILLED (different trades per row)", None), ("SAME TRADES", common), ("SAME TRADES but 0.70 (its row has fewer), front month", liquid & front),
                        ("SAME TRADES, first half", first), ("SAME TRADES, second half", second)):
        table = {}
        for p in picks:
            d = done[(done["pick"] == p) & (True if keep is None else done["n"].isin(keep))]
            table[p] = {"delta": f"{d['delta'].mean():.2f}", **stats(d["net"], d["premium"])}
        chosen = late.index if keep is None else sorted(keep)
        table["future"] = stats(late["net_pnl"].loc[chosen])
        table["future 1 min late"] = stats(late_net.loc[chosen])
        print(f"\n{title}\n{pd.DataFrame(table).T.fillna('').to_string()}")
    same = done[done["n"].isin(common)]
    print("\nCalls and puts, same trades\n", same.assign(k=same["type"]).groupby(["pick", "k"])["net"].agg(["size", "sum", "mean"]).round(0).to_string())
    print("\nNet by points lost per fill, same trades")
    print(pd.DataFrame({g: {p: rs(net(same[same["pick"] == p], g, units).sum(), sign=True) for p in picks} for g in GAP_TESTS}).to_string())


if __name__ == "__main__":
    main()
