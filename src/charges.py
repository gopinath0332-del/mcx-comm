"""
src/charges.py
==============
Zerodha + statutory charges for one MCX futures round trip, using dated rates
from config/mcx_charges.yml.
"""

from __future__ import annotations

import os
from datetime import date

import yaml

CHARGES_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "mcx_charges.yml")


def load_rates(path: str = CHARGES_PATH) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return sorted(yaml.safe_load(fh), key=lambda r: r["from"])


def round_trip_charges(rates: list[dict], day: date, buy: float, sell: float, units: int) -> dict[str, float]:
    """Charge components in rupees for buying and selling `units` barrels, one order each side."""
    valid = [r for r in rates if r["from"] <= day]
    if not valid:
        raise ValueError(f"No MCX charge rates for {day}; add them to config/mcx_charges.yml")
    r = valid[-1]
    buy_value, sell_value = buy * units, sell * units
    turnover = buy_value + sell_value
    out = {
        "brokerage": sum(min(r["brokerage_cap"], r["brokerage_pct"] * v) for v in (buy_value, sell_value)),
        "transaction": r["transaction"] * turnover,
        "sebi": r["sebi"] * turnover,
        "ctt": r["ctt"] * sell_value,
        "stamp": r["stamp"] * buy_value,
    }
    out["gst"] = r["gst"] * (out["brokerage"] + out["transaction"] + out["sebi"])
    return out


def option_charges(buy: float, sell: float, units: int) -> float:
    """Rupees for buying and selling an MCX option once, Rs 20 brokerage per order.
    zerodha.com/charges, December 2026. Transaction 0.05% is the higher of two published figures."""
    b, s = buy * units, sell * units
    fees = 40 + 0.0005 * (b + s) + 0.000001 * (b + s)
    return fees * 1.18 + 0.0005 * s + 0.00003 * b
