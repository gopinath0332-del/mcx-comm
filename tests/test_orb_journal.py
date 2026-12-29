"""The saved journal entries and the end-of-day message of one fake evening."""
import json

import scripts.trade_crude_orb as script
from src.orb_journal import discord_fields
from tests.test_orb_live import Exchange
from tests.test_orb_day import DAY, HOLD, at, evening, tick

# MyTradeJournal, src/components/trade/TradeForm.vue: resetForm() and handleSubmit()
FORM = {"tradeId", "symbol", "contract", "type", "entryPrice", "exitPrice", "entryDate", "exitDate", "lots", "lotMultiplier", "daysHeld", "capitalUsed",
        "fundingCharge", "tradingCharge", "strategy", "notes", "remarks", "confidence", "executionQuality", "lessonsLearned", "partialExits",
        "failureModes", "failureNotes", "failureConfidence", "pnlAmount", "pnlPercentage", "status", "mtfLeverage", "investedAmount", "borrowedAmount", "interestPaid"}
REVERSED = [("17:30:00", 4985), ("18:05:00", 5001), ("19:00:00", 4969), ("19:30:00", 4930), ("20:00:00", 4965)]


def test_saved_entries_match_the_journal_form_and_its_pnl_rule(tmp_path):
    day, _ = evening(tmp_path, REVERSED, cfg=HOLD)
    rows = day.save_journal()
    path = tmp_path / "journal" / f"{DAY}.json"
    saved = json.loads(path.read_text())
    assert [(e["type"], e["entryPrice"], e["exitPrice"], e["status"]) for e in saved] == [("BUY", 5002, 4968, "CLOSED"), ("SELL", 4968, 4966, "CLOSED")]
    for e in saved:
        assert set(e) == FORM and e["entryDate"] == e["exitDate"] == str(DAY) and e["capitalUsed"] == e["entryPrice"] * 10
        side = 1 if e["type"] == "BUY" else -1
        assert abs((e["exitPrice"] - e["entryPrice"]) * side * e["lots"] * e["lotMultiplier"] - e["tradingCharge"] - e["pnlAmount"]) < 0.011
    assert "by break-even stop" in saved[1]["notes"] and "reversal" in saved[1]["notes"]
    day.save_journal(estimated=True)
    assert "Live mode, estimated fills" in path.read_text() and "Paper trade" not in path.read_text()
    day.save_journal()                      # a second save changes nothing, ids included
    assert json.loads(path.read_text()) == saved and len(rows) == 2


def test_message_has_the_details_and_fits_discord(tmp_path):
    day, _ = evening(tmp_path, REVERSED, cfg=HOLD)
    rows = day.save_journal()
    fields = discord_fields(rows, HOLD, "since the start")
    text = "\n".join(f"{a}\n{b}" for a, b in fields)
    for part in ("Trades: 2, won 0", "Entry: 5,002 at 18:05:00", "stop-loss", "SHORT (reversal)", "Stop: 4,970, risk 32 points (₹320)", "Capital used: ₹50,020", "since the start"):
        assert part in text
    assert "Paper trade" in text and "Paper trade" not in str(discord_fields(rows, HOLD, "", estimated=True))
    big = [{**r, "net_pnl": -12345678.9, "charges": 1234567.8, "flags": "DATA_GAP NO_QUOTE STALE_EOD_PRICE"} for r in rows]
    fields = discord_fields(big, HOLD, "x" * 1024)
    assert "-₹1,23,45,678.90" in fields[1][0]
    assert all(len(a) <= 256 and len(b) <= 1024 for a, b in fields) and sum(len(a) + len(b) for a, b in fields) < 5500


def run_script(tmp_path, monkeypatch, prices):
    """The real runner on a fake feed. Returns (notifications, reports)."""
    now, said, reports = [at("16:50:00")], [], []

    class Feed:
        events = [script.FEED_UP, *prices]

        def get(self, timeout):
            if not self.events:
                now[0] = at("23:40:00")
                raise script.queue.Empty
            item = self.events.pop(0)
            if isinstance(item, tuple):
                now[0] = at(item[0])
                return tick(*item)
            return item

    class Ticker:
        def close(self):
            pass

    class Secrets:
        crude_live_order_placement = False
    monkeypatch.setattr(script, "ROOT", str(tmp_path))
    monkeypatch.setattr(script, "clock", lambda: now[0])
    monkeypatch.setattr(script, "authenticate", lambda *a: Exchange())
    monkeypatch.setattr(script, "crude_futures", lambda *a: [{"tradingsymbol": "CRUDEOILM27JANFUT", "instrument_token": 1, "expiry": DAY.replace(year=2027, month=1, day=19)}])
    monkeypatch.setattr(script, "open_feed", lambda *a: (Ticker(), Feed()))
    monkeypatch.setattr(script.time, "sleep", lambda s: None)
    script.run(HOLD, str(tmp_path / "p"), Secrets(), lambda *text: said.append(text[0]), report=lambda *a: reports.append(a))
    return said, reports


# The feed must not be silent for 2 minutes, so a price arrives every minute.
def minutes(until, price_at):
    out = []
    for m in range(17 * 60 + 30, until):
        out.append((f"{m // 60}:{m % 60:02d}:00", price_at(m)))
    return out


def test_runner_saves_and_sends_the_detailed_message(tmp_path, monkeypatch):
    said, reports = run_script(tmp_path, monkeypatch, minutes(23 * 60 + 40, lambda m: 4985 if m < 1085 else 5001 if m < 1100 else 5040 if m < 1200 else 5010))
    (title, fields), (options, text) = reports          # this fake Kite has no options
    assert options.startswith("🧪") and "not counted" in text[0][1]
    assert title == "📒 Trades, 28 Dec 2026" and "Trades: 1, won 1, lost 0 (win rate 100%)" in fields[-1][1]
    assert (tmp_path / "p" / "journal" / f"{DAY}.json").exists() and not any("**Since" in s for s in said)


def test_evening_without_trades_sends_the_short_summary(tmp_path, monkeypatch):
    said, reports = run_script(tmp_path, monkeypatch, minutes(23 * 60 + 40, lambda m: 4985))
    assert reports == [] and "no trades yet" in said[-1]
    assert json.loads((tmp_path / "p" / "journal" / f"{DAY}.json").read_text()) == []
