"""
src/candle_builder.py
=====================
Converts the rolling 1H OHLCV buffer into Heikin-Ashi candles for strategy
evaluation, and stitches back-adjusted (B-ADJ) continuous contract history.

OHLCV DataFrame → Heikin-Ashi DataFrame
  HeikinAshiConverter.convert(df)

Heikin-Ashi formulas (match PineScript):
  HA_Close = (O + H + L + C) / 4
  HA_Open  = (prev_HA_Open + prev_HA_Close) / 2
  HA_High  = max(H, HA_Open, HA_Close)
  HA_Low   = min(L, HA_Open, HA_Close)
"""

from __future__ import annotations

import logging
from datetime import datetime

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

try:
    import zoneinfo
    IST = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")


# ======================================================================
# Heikin-Ashi Converter
# ======================================================================

class HeikinAshiConverter:
    """
    Converts a standard OHLCV DataFrame into Heikin-Ashi candles.

    The DataFrame must have columns: open, high, low, close (and optionally volume).
    The result DataFrame has columns: ha_open, ha_high, ha_low, ha_close
    plus the original columns retained as-is.
    """

    @staticmethod
    def convert(df: pd.DataFrame) -> pd.DataFrame:
        """
        Compute Heikin-Ashi OHLC and append as ha_open/ha_high/ha_low/ha_close.

        Parameters
        ----------
        df : pd.DataFrame
            Must contain columns: open, high, low, close.

        Returns
        -------
        pd.DataFrame
            Original df with extra columns: ha_open, ha_high, ha_low, ha_close.
        """
        if df.empty:
            return df

        df = df.copy()
        n = len(df)

        ha_close = np.zeros(n)
        ha_open  = np.zeros(n)
        ha_high  = np.zeros(n)
        ha_low   = np.zeros(n)

        opens  = df["open"].to_numpy(dtype=float)
        highs  = df["high"].to_numpy(dtype=float)
        lows   = df["low"].to_numpy(dtype=float)
        closes = df["close"].to_numpy(dtype=float)

        # First bar: HA_Open = (Open + Close) / 2
        ha_close[0] = (opens[0] + highs[0] + lows[0] + closes[0]) / 4.0
        ha_open[0]  = (opens[0] + closes[0]) / 2.0
        ha_high[0]  = max(highs[0], ha_open[0], ha_close[0])
        ha_low[0]   = min(lows[0],  ha_open[0], ha_close[0])

        for i in range(1, n):
            ha_close[i] = (opens[i] + highs[i] + lows[i] + closes[i]) / 4.0
            ha_open[i]  = (ha_open[i - 1] + ha_close[i - 1]) / 2.0
            ha_high[i]  = max(highs[i], ha_open[i], ha_close[i])
            ha_low[i]   = min(lows[i],  ha_open[i], ha_close[i])

        df["ha_close"] = ha_close
        df["ha_open"]  = ha_open
        df["ha_high"]  = ha_high
        df["ha_low"]   = ha_low

        return df


# ======================================================================
# Continuous Back-Adjusted (B-ADJ) Contract Stitching
# ======================================================================

def _record_ts_ist(rec: dict) -> datetime:
    """Extract a timezone-aware IST datetime from a Kite candle record."""
    rec_dt = rec.get("date")
    if hasattr(rec_dt, "tzinfo") and rec_dt.tzinfo:
        return rec_dt.astimezone(IST)
    if hasattr(rec_dt, "replace"):
        return rec_dt.replace(tzinfo=IST)
    return datetime.now(tz=IST)


def stitch_back_adjusted_candles(
    back_records: list[dict],
    active_records: list[dict],
    rollover_dt: datetime,
) -> tuple[list[dict], float]:
    """
    Stitch a 2-contract back-adjusted (B-ADJ) continuous candle series.

    Candles strictly before `rollover_dt` are taken from `back_records` (e.g. NOV)
    and shifted by `active.close - back.close` at the latest overlapping bar
    at or before `rollover_dt`. Candles at or after `rollover_dt` are taken
    unmodified from `active_records` (e.g. DEC).

    Returns (stitched_records, back_offset).
    """
    if not back_records:
        return list(active_records), 0.0

    back_pre = [r for r in back_records if _record_ts_ist(r) < rollover_dt]
    active_post = [r for r in active_records if _record_ts_ist(r) >= rollover_dt]

    if not back_pre:
        return list(active_records), 0.0

    # Compute B-ADJ spread offset at the latest overlapping bar <= rollover_dt
    active_by_ts = {_record_ts_ist(r): r for r in active_records}
    offset: float | None = None
    for rec in reversed(back_pre):
        ts = _record_ts_ist(rec)
        if ts in active_by_ts:
            offset = float(active_by_ts[ts]["close"]) - float(rec["close"])
            break

    if offset is None:
        if active_post:
            offset = float(active_post[0]["open"]) - float(back_pre[-1]["close"])
        else:
            offset = 0.0

    adjusted_pre = []
    for rec in back_pre:
        shifted = dict(rec)
        shifted["open"] = float(rec["open"]) + offset
        shifted["high"] = float(rec["high"]) + offset
        shifted["low"] = float(rec["low"]) + offset
        shifted["close"] = float(rec["close"]) + offset
        adjusted_pre.append(shifted)

    return adjusted_pre + active_post, offset
