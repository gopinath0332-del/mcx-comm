"""
scripts/fetch_crude_options.py
==============================
Save 1-minute candles of Crude Oil Mini options from Kite (read-only) to the shared data folder.
Kite drops them once an option expires, so run this before each option expiry. Stored rows are never changed.

Usage:
  python scripts/fetch_crude_options.py                      # nearest option expiry
  python scripts/fetch_crude_options.py --expiry 2027-02-17
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts.fetch_crude_data import fetch_contract, finished_sessions, read_candles
from src.mcx_calendar import IST, MCXCalendar

logger = logging.getLogger("fetch_crude_options")
FOLDER = "../backtest-data/crudeoilm-options-mcx/1min"
FIRST_DAY = date(2026, 10, 20)      # first evening of the futures backtest
MARGIN = 800                        # points beyond the evening price range; covers deltas of 0.3 to 0.7
GAP = 0.4                           # seconds between requests; Kite allows 3 a second


class Paced:
    """Kite client whose history requests, from all threads together, keep to the limit."""

    def __init__(self, kite) -> None:
        self.kite, self.lock, self.next = kite, threading.Lock(), 0.0

    def historical_data(self, *args):
        with self.lock:
            now = time.monotonic()
            self.next = max(self.next, now) + GAP
            wait = self.next - GAP - now
        time.sleep(max(wait, 0))
        return self.kite.historical_data(*args)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expiry", type=date.fromisoformat, help="default: the nearest option expiry")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("src").setLevel(logging.WARNING)

    from config.settings import get_crude_orb_settings, get_settings
    from src.kite_auth import build_authenticated_kite

    cfg, secrets = get_crude_orb_settings(), get_settings()
    kite = build_authenticated_kite(secrets.kite_api_key, secrets.kite_access_token)
    options = [i for i in kite.instruments("MCX") if i["name"] == cfg.instrument and i["instrument_type"] in ("CE", "PE")]
    expiry = args.expiry or min(i["expiry"] for i in options)

    # The option's own future: same month in the symbol, e.g. CRUDEOILM27JAN
    symbol = next(i["tradingsymbol"] for i in options if i["expiry"] == expiry)[: len(cfg.instrument) + 5] + "FUT"
    future = read_candles(os.path.join(ROOT, cfg.data_dir, "1min", symbol + ".csv"))
    evening = future[(future["volume"] > 0) & (future["date"].dt.date >= FIRST_DAY) & (future["date"].dt.hour >= 17)]
    low, high = evening["low"].min() - MARGIN, evening["high"].max() + MARGIN
    wanted = [i for i in options if i["expiry"] == expiry and low <= i["strike"] <= high]

    folder = os.path.join(ROOT, FOLDER)
    os.makedirs(folder, exist_ok=True)
    sessions = finished_sessions(MCXCalendar(), FIRST_DAY, datetime.now(tz=IST))
    paced = Paced(kite)
    logger.info("%s: %d options, strikes %d to %d", symbol, len(wanted), low, high)
    with ThreadPoolExecutor(8) as pool:
        added = list(pool.map(lambda i: fetch_contract(paced, i, os.path.join(folder, i["tradingsymbol"] + ".csv"), sessions), wanted))
    logger.info("%d candles added, %d options without any", sum(added), sum(not os.path.exists(os.path.join(folder, i["tradingsymbol"] + ".csv")) for i in wanted))


if __name__ == "__main__":
    main()
