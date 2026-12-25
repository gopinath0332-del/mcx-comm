"""
scripts/fetch_crude_data.py
===========================
Save 1-minute Crude Oil Mini candles from Kite (read-only) to the shared data folder.

Kite drops minute data once a contract expires, so run this regularly. Only sessions that
have no candles on disk are requested, and stored rows are never changed.

Usage:
  python scripts/fetch_crude_data.py               # nearest 3 contracts
  python scripts/fetch_crude_data.py --contracts 5
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.mcx_calendar import IST, MCXCalendar

logger = logging.getLogger("fetch_crude_data")
COLUMNS = ["date", "open", "high", "low", "close", "volume"]
CHUNK = timedelta(days=55)          # Kite allows 60 days of minute candles per request
LISTED_FOR = timedelta(days=215)    # contracts are listed about six months before expiry


def read_candles(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert(IST)
    return df


def merge_new(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """Add candles whose timestamp is not stored yet. Stored rows always win."""
    both = new if old is None else pd.concat([old, new])
    return both.drop_duplicates("date", keep="first").sort_values("date").reset_index(drop=True)


def missing_ranges(old: pd.DataFrame | None, sessions: list) -> list[tuple[date, date]]:
    """Runs of consecutive sessions without candles, as (first, last), at most CHUNK long.

    Sessions before the first stored candle are from before the contract was listed.
    """
    have = set() if old is None else set(old["date"].dt.date)
    ranges, open_run = [], False
    for day in (s.trading_date for s in sessions):
        if day in have or (have and day < min(have)):
            open_run = False
        elif open_run and day - ranges[-1][0] <= CHUNK:
            ranges[-1] = (ranges[-1][0], day)
        else:
            ranges.append((day, day))
            open_run = True
    return ranges


def finished_sessions(cal: MCXCalendar, start: date, now: datetime) -> list:
    return [s for s in cal.sessions(start, now.date(), require_confirmed=False) if s.close < now]


def update_contracts_csv(path: str, rows: list[dict]) -> None:
    new = pd.DataFrame(rows)
    if os.path.exists(path):
        old = pd.read_csv(path)
        new = pd.concat([old, new[~new["symbol"].isin(old["symbol"])]])
    new.sort_values("expiry").to_csv(path, index=False)


def fetch_contract(kite, inst: dict, path: str, sessions: list) -> int:
    """Returns the number of candles added."""
    old = read_candles(path) if os.path.exists(path) else None
    records = []
    for start, stop in missing_ranges(old, sessions):
        records += kite.historical_data(
            inst["instrument_token"], datetime.combine(start, datetime.min.time()),
            datetime.combine(stop, datetime.max.time()).replace(microsecond=0), "minute")
    if not records:
        return 0
    new = pd.DataFrame(records)[COLUMNS]
    new = new[new["date"].dt.date.isin({s.trading_date for s in sessions})]   # drops an unfinished session
    merged = merge_new(old, new)
    tmp = path + ".tmp"
    merged.to_csv(tmp, index=False)
    os.replace(tmp, path)
    return len(merged) - (0 if old is None else len(old))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--contracts", type=int, default=3, help="How many of the nearest expiries to save")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("src").setLevel(logging.WARNING)

    from config.settings import get_crude_orb_settings, get_settings
    from src.kite_auth import build_authenticated_kite
    from src.orb_session import crude_futures

    cfg, secrets = get_crude_orb_settings(), get_settings()
    folder = os.path.join(ROOT, cfg.data_dir)
    os.makedirs(os.path.join(folder, "1min"), exist_ok=True)

    kite = build_authenticated_kite(secrets.kite_api_key, secrets.kite_access_token)
    listed = crude_futures(kite, cfg)
    update_contracts_csv(os.path.join(folder, "contracts.csv"), [
        {"symbol": i["tradingsymbol"], "expiry": i["expiry"].isoformat(), "barrels": cfg.barrels_per_lot,
         "tick": i["tick_size"], "source": "Kite instruments"} for i in listed])

    cal, now = MCXCalendar(), datetime.now(tz=IST)
    for i in listed[: args.contracts]:
        sessions = finished_sessions(cal, i["expiry"] - LISTED_FOR, now)
        path = os.path.join(folder, "1min", i["tradingsymbol"] + ".csv")
        added = fetch_contract(kite, i, path, sessions)
        total = read_candles(path) if os.path.exists(path) else None
        span = f"{total['date'].iloc[0].date()} to {total['date'].iloc[-1].date()}" if total is not None else "no data"
        logger.info("%s: %d candles added, now %s", i["tradingsymbol"], added, span)


if __name__ == "__main__":
    main()
