"""
scripts/backtest_crude_orb.py
=============================
Backtest the Crude Oil Mini ORB rules (doc/CRUDE_OIL_MINI_ORB_STRATEGY.md) on stored
1-minute candles. Offline: reads ../backtest-data only.

Usage:
  python scripts/fetch_crude_data.py        # refresh data first (read-only Kite calls)
  python scripts/backtest_crude_orb.py      # writes reports/crude_orb/{report.html,trades.csv}
  python scripts/backtest_crude_orb.py --exit supertrend    # trail instead of a target, writes reports/crude_orb_supertrend/
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from config.settings import CrudeOrbSettings, get_crude_orb_settings
from src.charges import load_rates
from src.formatting import rs
from src.mcx_calendar import IST, MCXCalendar
from src.orb_report import exit_name, metrics, render_html
from src.orb_session import run_day, trade_rows
from src.orb_strategy import select_contract

logger = logging.getLogger("backtest_crude_orb")
SLIPPAGE_TESTS = (0, 1, 2, 3, 5)
TRAIL_TESTS = (60, 15, 5, 1)          # Supertrend candle minutes


def load_contracts(folder: str) -> list[dict]:
    """Contracts with expiry and, where stored, candles split by day (traded minutes only)."""
    contracts = []
    for row in pd.read_csv(os.path.join(folder, "contracts.csv")).to_dict("records"):
        path = os.path.join(folder, "1min", row["symbol"] + ".csv")
        days = {}
        if os.path.exists(path):
            df = pd.read_csv(path)
            df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert(IST)
            df = df[df["volume"] > 0]       # Kite fills untraded minutes with flat candles
            days = {d: g.reset_index(drop=True) for d, g in df.groupby(df["date"].dt.date)}
        contracts.append({**row, "expiry": date.fromisoformat(row["expiry"]), "days": days})
    return contracts


def pick_contract(contracts: list[dict], day: date, cfg: CrudeOrbSettings) -> tuple[dict | None, bool]:
    """(contract, is_front_month). Falls back to a later contract with data only if configured."""
    front = select_contract(contracts, day, cfg.rollover_days)
    if front is None or day in front["days"] or not cfg.allow_far_month:
        return front, True
    return select_contract([c for c in contracts if day in c["days"]], day, cfg.rollover_days), False


def run_backtest(cfg: CrudeOrbSettings, contracts: list[dict], calendar: MCXCalendar,
                 slippage: float | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (trades, days). Every session in the data span appears once in `days`."""
    slippage = cfg.slippage_ticks if slippage is None else slippage
    rates = load_rates()
    all_days = sorted({d for c in contracts for d in c["days"]})
    trades, days = [], []
    for session in calendar.sessions(all_days[0], all_days[-1]):
        day = session.trading_date
        contract, front = pick_contract(contracts, day, cfg)
        if contract is None:
            days.append({"date": day, "contract": "", "front_month": False, "status": "no eligible contract"})
            continue
        found, info = run_day(session, contract["days"].get(day), cfg, slippage)
        base = {"date": day, "contract": contract["symbol"], "front_month": front, "session": session.kind}
        if isinstance(info, str):
            days.append({**base, "status": info})
            continue
        days.append({**base, "status": "traded" if found else "no breakout", "range": info[0] - info[1], "entries": len(found)})
        trades += trade_rows(found, base, info, session, cfg, rates)
    return pd.DataFrame(trades), pd.DataFrame(days)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    base, calendar = get_crude_orb_settings(), MCXCalendar()
    parser = argparse.ArgumentParser()
    parser.add_argument("--exit", choices=("target", "supertrend"), default=base.profit_exit)
    cfg = base.model_copy(update={"profit_exit": parser.parse_args().exit})
    folder = os.path.join(ROOT, cfg.data_dir)
    if not os.path.exists(os.path.join(folder, "contracts.csv")):
        raise SystemExit(f"No data in {folder}. Run scripts/fetch_crude_data.py first.")
    contracts = load_contracts(folder)
    trades, days = run_backtest(cfg, contracts, calendar)
    if trades.empty:
        raise SystemExit("No trades: " + str(days["status"].value_counts().to_dict()))

    slippage = []
    for ticks in SLIPPAGE_TESTS:
        t, _ = run_backtest(cfg, contracts, calendar, ticks)
        slippage.append((ticks, metrics(t, cfg.initial_capital), metrics(t[t["front_month"]], cfg.initial_capital)))

    variants = [cfg.model_copy(update={"profit_exit": "target"})]
    variants += [cfg.model_copy(update={"profit_exit": "supertrend", "supertrend_minutes": m}) for m in TRAIL_TESTS]
    exits = [(exit_name(v), run_backtest(v, contracts, calendar)[0]) for v in variants]

    report_dir = cfg.report_dir + ("" if cfg.profit_exit == "target" else "_supertrend")
    out = os.path.join(ROOT, report_dir)
    os.makedirs(out, exist_ok=True)
    trades.to_csv(os.path.join(out, "trades.csv"), index=False)
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(render_html(trades, days, cfg, slippage, exit_tests=exits))

    lines = [(f"{exit_name(cfg)}: {name}", part) for name, part in (("all days", trades), ("front month only", trades[trades["front_month"]]))]
    lines += [(f"Exit test, all days: {name}", t) for name, t in exits]
    for name, part in lines:
        m = metrics(part, cfg.initial_capital)
        logger.info("%-55s trades %d | win rate %.1f%% | net %s | charges %s | profit factor %s | max drawdown %s", name,
                    m["trades"], m["win_rate"], rs(m["net"], sign=True), rs(m["charges"]),
                    "-" if m["profit_factor"] is None else f"{m['profit_factor']:.2f}", rs(m["max_dd"]))
    logger.info("Saved %s/report.html and trades.csv", report_dir)


if __name__ == "__main__":
    main()
