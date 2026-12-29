"""
src/orb_journal.py
==================
One evening's trades for the trade journal: the entries saved in journal/<date>.json
and the detailed Discord message. An entry has the fields that MyTradeJournal's trade form saves.
"""

from __future__ import annotations

import uuid

from config.settings import CrudeOrbSettings
from src.formatting import inr, rs
from src.orb_strategy import EOD, STOP, TARGET, TRAIL

STRATEGY = "Crude Oil Mini ORB"


def lots_text(lots: int, cfg: CrudeOrbSettings) -> str:
    return f"{lots} lot{'' if lots == 1 else 's'} ({lots * cfg.barrels_per_lot} barrels)"


def _reason(row: dict, cfg: CrudeOrbSettings) -> str:
    trail = "break-even stop" if cfg.profit_exit == "breakeven" else "trailing stop"
    return {STOP: "stop-loss", TARGET: "target", TRAIL: trail, EOD: "square-off"}[row["exit_reason"]]


def journal_entry(row: dict, cfg: CrudeOrbSettings, estimated: bool = False) -> dict:
    """`row` comes from trade_rows. P&L is after charges, as the journal calculates it."""
    capital = row["entry_price"] * row["lots"] * cfg.barrels_per_lot
    notes = (f"{'Live mode, estimated fills: check Kite' if estimated else 'Paper trade'}{', reversal' if row['reversal'] else ''}. Entry {row['entry_time']:%H:%M:%S}, exit {row['exit_time']:%H:%M:%S} by {_reason(row, cfg)}. "
             f"Range {inr(row['orb_low'])} to {inr(row['orb_high'])}, stop {inr(row['stop'])}."
             + (f" Flags: {row['flags']}." if row["flags"] else ""))
    return {
        "tradeId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"mcx-comm/{row['contract']}/{row['date']}/{row['trade_no']}")),    # the same after a restart
        "symbol": cfg.instrument, "contract": row["contract"], "type": "BUY" if row["direction"] == "LONG" else "SELL",
        "entryPrice": row["entry_price"], "exitPrice": row["exit_price"],
        "entryDate": f"{row['entry_time']:%Y-%m-%d}", "exitDate": f"{row['exit_time']:%Y-%m-%d}",
        "lots": row["lots"], "lotMultiplier": cfg.barrels_per_lot, "daysHeld": 0, "capitalUsed": capital,
        "fundingCharge": None, "tradingCharge": round(row["charges"], 2), "strategy": STRATEGY, "notes": notes, "remarks": "",
        "confidence": 3, "executionQuality": 3, "lessonsLearned": "", "partialExits": [],
        "failureModes": [], "failureNotes": "", "failureConfidence": 3,
        "pnlAmount": round(row["net_pnl"], 2), "pnlPercentage": round(row["net_pnl"] / capital * 100, 2), "status": "CLOSED",
        "mtfLeverage": None, "investedAmount": None, "borrowedAmount": None, "interestPaid": None,
    }


def exit_message(n: int, row: dict, cfg: CrudeOrbSettings) -> tuple[str, str]:
    """(title, text) for a closed trade. `row` comes from trade_rows; the result is after charges, as in the evening report."""
    net, minutes = row["net_pnl"], int((row["exit_time"] - row["entry_time"]).total_seconds() // 60)
    long = row["direction"] == "LONG"
    return (f"{'🟢' if net > 0 else '🔴'} Trade {n} exit: {row['direction']} closed, {rs(net, sign=True)} {'profit' if net > 0 else 'loss'}",
            f"Contract: {row['contract']}, {lots_text(row['lots'], cfg)}\n"
            f"Entry: {'bought' if long else 'sold'} at {inr(row['entry_price'])}, {row['entry_time']:%H:%M}\n"
            f"Exit: {'sold' if long else 'bought back'} at {inr(row['exit_price'])}, {row['exit_time']:%H:%M}\n"
            f"Reason: {_reason(row, cfg)}\n"
            f"Held: {minutes // 60} h {minutes % 60} min\n"
            f"Points: {inr(row['points'], sign=True)}\n"
            f"Before charges: {rs(row['gross_pnl'] - row['slippage'], sign=True)}\n"
            f"Charges: {rs(row['charges'])}\n"
            f"Net: {rs(net, sign=True)}")


def discord_fields(rows: list[dict], cfg: CrudeOrbSettings, summary: str, estimated: bool = False) -> list[tuple[str, str]]:
    """(heading, text) pairs: the evening, then details and journal entry of each trade, then the overall `summary`."""
    first, units = rows[0], rows[0]["lots"] * cfg.barrels_per_lot
    total = {k: sum(r[k] for r in rows) for k in ("points", "charges", "net_pnl")}
    fields = [("Evening", f"{first['contract']}, {lots_text(first['lots'], cfg)}\n"
                          f"Range: {inr(first['orb_low'])} to {inr(first['orb_high'])} ({inr(first['range'])} points)\n"
                          f"Trades: {len(rows)}, won {sum(r['net_pnl'] > 0 for r in rows)}\n"
                          f"Points: {inr(total['points'], sign=True)}\nCharges: {rs(total['charges'], 2)}\n**Net: {rs(total['net_pnl'], 2, sign=True)}**")]
    for r in rows:
        risk = abs(r["entry_price"] - r["stop"])
        minutes = int((r["exit_time"] - r["entry_time"]).total_seconds() // 60)
        fields.append((
            f"{'🟢' if r['net_pnl'] > 0 else '🔴'} Trade {r['trade_no']}: {r['direction']}{' (reversal)' if r['reversal'] else ''}, {rs(r['net_pnl'], 2, sign=True)}",
            f"Entry: {inr(r['entry_price'])} at {r['entry_time']:%H:%M:%S}\n"
            f"Exit: {inr(r['exit_price'])} at {r['exit_time']:%H:%M:%S}, {_reason(r, cfg)}\n"
            f"Held: {minutes // 60} h {minutes % 60} min\n"
            f"Stop: {inr(r['stop'])}, risk {inr(risk)} points ({rs(risk * units)})\n"
            f"Best {inr(r['mfe_points'], sign=True)}, worst {inr(r['mae_points'], sign=True)} points\n"
            f"Result: {inr(r['points'], sign=True)} points, {r['points'] / risk:+.2f}R\n"
            f"Before charges: {rs(r['points'] * units, sign=True)}\n"
            f"Charges: {rs(r['charges'], 2)} (brokerage {rs(r['brokerage'], 2)})"
            + (f"\nFlags: {r['flags']}" if r["flags"] else "")))
        e = journal_entry(r, cfg, estimated)
        fields.append((f"📒 Journal entry {r['trade_no']}", "```\n" + "\n".join(f"{name}: {value}" for name, value in (
            ("Symbol", e["symbol"]), ("Contract", e["contract"]), ("Type", e["type"]), ("Entry date", e["entryDate"]), ("Exit date", e["exitDate"]),
            ("Entry price", inr(e["entryPrice"])), ("Exit price", inr(e["exitPrice"])), ("Lots", e["lots"]), ("Lot multiplier", e["lotMultiplier"]),
            ("Capital used", rs(e["capitalUsed"])), ("Trading charge", rs(e["tradingCharge"], 2)),
            ("Net P&L", f"{rs(e['pnlAmount'], 2, sign=True)} ({e['pnlPercentage']:+.2f}%)"), ("Strategy", e["strategy"]), ("Notes", e["notes"]))) + "\n```"))
    return [*fields, ("📊 Overall journal", summary)]
