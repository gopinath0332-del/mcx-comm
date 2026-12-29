"""
src/orb_session.py
==================
What the Crude Oil Mini ORB backtest and the evening run share for one trading day:
clock times, opening range, contract list and the trade table.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import NamedTuple

import pandas as pd

from config.settings import CrudeOrbSettings
from src.charges import round_trip_charges
from src.mcx_calendar import IST, Session
from src.orb_strategy import LONG, SHORT, STOP, TARGET, Bar, OrbParams, Trade, simulate_day


class DayTimes(NamedTuple):
    start: datetime         # opening range
    end: datetime
    cutoff: datetime        # no entries from here on
    square_off: datetime


def day_times(session: Session, cfg: CrudeOrbSettings) -> DayTimes | None:
    """None if the session does not cover the opening range (holiday mornings)."""
    start, end = (datetime.combine(session.trading_date, time.fromisoformat(t), tzinfo=IST) for t in (cfg.range_start, cfg.range_end))
    square_off = session.close - timedelta(minutes=cfg.square_off_minutes_before_close)
    cutoff = square_off - timedelta(minutes=cfg.entry_cutoff_minutes_before_square_off)
    return None if session.open > start or cutoff <= end else DayTimes(start, end, cutoff, square_off)


def opening_range(df: pd.DataFrame, times: DayTimes, cfg: CrudeOrbSettings) -> tuple[float, float] | str:
    """(high, low) from traded minutes, or the reason the day cannot be used."""
    rng = df[(df["date"] >= times.start) & (df["date"] < times.end)]
    if len(rng) < cfg.min_traded_range_minutes:
        return f"thin: only {len(rng)} of 60 range minutes traded"
    return float(rng["high"].max()), float(rng["low"].min())


def hourly_atr(df: pd.DataFrame, until: datetime, period: int) -> float | None:
    """ATR of the traded 1-hour candles finished by `until`, None if there are too few."""
    c = df[df["date"] + timedelta(hours=1) <= until]
    if len(c) < period:
        return None
    before = c["close"].shift()
    true_range = pd.concat([c["high"] - c["low"], (c["high"] - before).abs(), (c["low"] - before).abs()], axis=1).max(axis=1)
    return float(true_range.ewm(alpha=1 / period, adjust=False).mean().iloc[-1])


def risk_lots(capital: float, points: float, cost_per_lot: float, max_cost_pct: float, cfg: CrudeOrbSettings) -> int:
    """Lots that lose risk_pct of the capital on a move of `points`, within max_cost_pct of it as margin or premium. Can be 0."""
    by_risk = capital * cfg.risk_pct / 100 / (points * cfg.barrels_per_lot)
    return max(int(min(by_risk, capital * max_cost_pct / 100 / cost_per_lot)), 0)


def order_params(cfg: CrudeOrbSettings, slippage: float, **changes) -> OrbParams:
    return OrbParams(cfg.tick_size, cfg.risk_reward, slippage, cfg.max_entries_per_day, profit_exit=cfg.profit_exit, trail_start_r=cfg.trail_start_r,
                     trail_distance_r=cfg.trail_distance_r, breakeven_points=cfg.breakeven_points, **changes)


def supertrend(df: pd.DataFrame, minutes: int, period: int, multiplier: float) -> pd.DataFrame:
    """Supertrend of one day's candles, one row per larger candle: `known` (its end), `line`, `side`.
    shortcut: starts afresh each day, so early lines differ from a multi-day chart; pass earlier days if that matters."""
    c = df.groupby(df["date"].dt.floor(f"{minutes}min")).agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    before = c["close"].shift()
    true_range = pd.concat([c["high"] - c["low"], (c["high"] - before).abs(), (c["low"] - before).abs()], axis=1).max(axis=1)
    band = multiplier * true_range.ewm(alpha=1 / period, adjust=False).mean()
    mid = (c["high"] + c["low"]) / 2
    rows, side, upper, lower, last = [], SHORT, float("inf"), float("-inf"), 0.0
    for start, up, down, close in zip(c.index, mid + band, mid - band, c["close"]):
        upper = up if up < upper or last > upper else upper
        lower = down if down > lower or last < lower else lower
        if close > upper:
            side = LONG
        elif close < lower:
            side = SHORT
        rows.append((start + timedelta(minutes=minutes), lower if side == LONG else upper, side))
        last = close
    return pd.DataFrame(rows, columns=["known", "line", "side"])


def run_day(session: Session, df: pd.DataFrame | None, cfg: CrudeOrbSettings, slippage: float) -> tuple[list[Trade], tuple | str]:
    """Rules on one day of traded candles: (trades, range) or ([], reason the day was skipped)."""
    times = day_times(session, cfg)
    if times is None:
        return [], "session does not cover the opening range"
    if df is None:
        return [], "no candles"
    if ((df["high"] < df[["open", "close", "low"]].max(axis=1)) | (df["low"] > df[["open", "close"]].min(axis=1)) | (df["low"] <= 0)).any():
        return [], "impossible candle"
    if (df["date"] >= session.close).any():
        return [], "candles after the expected close: check the calendar"
    rng = opening_range(df, times, cfg)
    if isinstance(rng, str):
        return [], rng
    after = df[df["date"] >= times.end][["date", "open", "high", "low", "close"]]
    if cfg.profit_exit == "supertrend":        # each minute sees the line of the last finished candle only
        lines = supertrend(df, cfg.supertrend_minutes, cfg.supertrend_period, cfg.supertrend_multiplier)
        after = pd.merge_asof(after, lines, left_on="date", right_on="known")
        bars = [Bar(*r[:5], trail=r.line, trail_side=r.side) for r in after.itertuples(index=False)]
    else:
        bars = [Bar(*r) for r in after.itertuples(index=False, name=None)]
    return simulate_day(*rng, bars, times.cutoff, times.square_off, order_params(cfg, slippage)), rng


def trade_rows(found: list[Trade], base: dict, rng: tuple[float, float], session: Session, cfg: CrudeOrbSettings, rates: list[dict]) -> list[dict]:
    """Table rows for one day. `base` holds date, contract, front_month, session and, unless it is cfg.lots, lots."""
    high, low = rng
    base = {"lots": cfg.lots, **base}
    units = base["lots"] * cfg.barrels_per_lot
    rows = []
    for n, t in enumerate(found, 1):
        buy, sell = (t.entry_fill, t.exit_fill) if t.side > 0 else (t.exit_fill, t.entry_fill)
        charges = round_trip_charges(rates, session.trading_date, buy, sell, units)
        gross, slip = t.gross_points * units, (t.gross_points - t.points) * units
        trigger = high + cfg.tick_size if t.side > 0 else low - cfg.tick_size
        planned_exit = {STOP: t.stop - t.side * cfg.tick_size, TARGET: t.target}.get(t.exit_reason, t.exit_ref)
        rows.append({
            **base, "trade_no": n, "direction": "LONG" if t.side > 0 else "SHORT",
            "first_direction": "LONG" if found[0].side > 0 else "SHORT", "reversal": t.reversal,
            "close_time": session.close.strftime("%H:%M"), "orb_high": high, "orb_low": low,
            "range": high - low, "entry_time": t.entry_time, "entry_level": t.entry_ref,
            "entry_price": t.entry_fill, "stop": t.stop, "target": t.target, "exit_time": t.exit_time,
            "exit_level": t.exit_ref, "exit_price": t.exit_fill, "exit_reason": t.exit_reason, "points": t.points,
            "mfe_points": t.side * (t.best - t.entry_fill), "mae_points": t.side * (t.worst - t.entry_fill),
            # Points lost against the planned price, including price jumps past the level
            "entry_slip": t.side * (t.entry_fill - trigger), "exit_slip": t.side * (planned_exit - t.exit_fill),
            "gross_pnl": gross, "slippage": slip, **charges, "charges": sum(charges.values()),
            "net_pnl": gross - slip - sum(charges.values()), "flags": " ".join(t.flags)})
    return rows


def crude_futures(kite, cfg: CrudeOrbSettings) -> list[dict]:
    """Listed contracts from Kite, nearest expiry first. Refuses a changed lot or tick size."""
    listed = sorted((i for i in kite.instruments("MCX") if i["instrument_type"] == "FUT" and i["name"] == cfg.instrument),
                    key=lambda i: i["expiry"])
    if not listed:
        raise RuntimeError(f"No {cfg.instrument} futures in Kite's MCX instrument list")
    for i in listed:
        if i["lot_size"] not in (1, cfg.barrels_per_lot) or i["tick_size"] != cfg.tick_size:
            raise RuntimeError(f"{i['tradingsymbol']}: Kite lot {i['lot_size']} / tick {i['tick_size']} contradicts settings.yml")
    return listed


def traded_candles(records: list[dict]) -> pd.DataFrame:
    """Kite candle records without the flat zero-volume candles it adds for untraded minutes."""
    df = pd.DataFrame(records, columns=["date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert(IST)
    return df[df["volume"] > 0].reset_index(drop=True)
