"""
scripts/trade_crude_orb.py
==========================
Trade the Crude Oil Mini ORB rules for one evening on live Kite prices. The mode comes from .env:
CRUDE_LIVE_ORDER_PLACEMENT=false is paper mode, true is live mode with real orders (src/orb_live.py). systemd starts it at 16:50
on weekdays; it stops by itself after square-off (deploy/crude-orb.timer).

Usage:
  python scripts/trade_crude_orb.py            # run this evening
  python scripts/trade_crude_orb.py --report   # rebuild the report from recorded days, offline
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import queue
import sys
import time
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from config.settings import CrudeOrbSettings, get_crude_orb_settings
from src.formatting import inr, rs
from src.mcx_calendar import IST, MCXCalendar
from src.orb_journal import discord_fields
from src.orb_live import LiveTrader, unsettled
from src.orb_day import (DONE, FEED_DEAD, FEED_UP, RUNNING, FeedLost, TradingDay, load_record, results, run_evening,
                           save_candles, save_record)
from src.orb_options import OptionsPaper, option_report
from src.orb_report import metrics, render_html
from src.orb_session import crude_futures, day_times
from src.orb_strategy import select_contract

logger = logging.getLogger("trade_crude_orb")
EARLY = timedelta(minutes=15)


def clock() -> datetime:
    return datetime.now(tz=IST)


def write_report(folder: str, cfg: CrudeOrbSettings, calendar: MCXCalendar, now: datetime) -> str:
    """Writes report.html and trades.csv; returns the latest evening's result and the overall figures."""
    trades, days, tested = results(folder, cfg, calendar, now)
    if days.empty:
        return "No finished evenings yet."
    used = int(days["status"].isin(["traded", "no breakout"]).sum())
    if trades.empty:
        return f"{len(days)} evenings so far, {used} usable, no trades yet."
    out = os.path.join(ROOT, cfg.daily_report_dir)
    os.makedirs(out, exist_ok=True)
    trades.to_csv(os.path.join(out, "trades.csv"), index=False)
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(render_html(trades, days, cfg, [], tested))
    m, last = metrics(trades, cfg.initial_capital), days.iloc[-1]
    month = trades[[(d.year, d.month) == (last["date"].year, last["date"].month) for d in trades["date"]]]

    def part(name: str, t) -> str:
        return f"{name}: {len(t)} trades, won {(t['net_pnl'] > 0).sum()}, net {rs(t['net_pnl'].sum(), sign=True)}"
    today = trades[trades["date"] == last["date"]]
    return (f"{last['date']:%d %b}: {last['status']}, {len(today)} trades, net {rs(today['net_pnl'].sum(), sign=True)}.\n"
            f"\n**Since {days['date'].iloc[0]:%d %b %Y}**\n"
            f"Evenings: {used} usable of {len(days)}\n"
            f"Trades: {m['trades']}, won {m['wins']}, lost {m['losses']} (win rate {m['win_rate']:.0f}%)\n"
            f"Points: {inr(m['points'], sign=True)}\n"
            f"Before charges: {rs(m['net'] + m['charges'], sign=True)}\nCharges: {rs(m['charges'])}\n"
            f"**Net: {rs(m['net'], sign=True)}** ({m['net'] / cfg.initial_capital * 100:+.2f}% of {rs(cfg.initial_capital)})\n"
            f"Profit factor: {'-' if m['profit_factor'] is None else format(m['profit_factor'], '.2f')}, per trade {rs(m['expectancy'], sign=True)}\n"
            f"Average win {rs(m['avg_win'], sign=True)}, average loss {rs(m['avg_loss'], sign=True)}\n"
            f"Best {rs(m['best'], sign=True)}, worst {rs(m['worst'], sign=True)}\n"
            f"Longest run: {m['win_run']} wins, {m['loss_run']} losses\n"
            f"Max drawdown: {rs(m['max_dd'])}\n\n"
            + "\n".join([part(f"{last['date']:%B}", month), *(part(name.capitalize(), t) for name, t in trades.groupby("direction"))]))


def paper_capital(folder: str, cfg: CrudeOrbSettings, calendar: MCXCalendar, now: datetime) -> float:
    trades, _, _ = results(folder, cfg, calendar, now)
    return cfg.initial_capital + (0.0 if trades.empty else float(trades.loc[trades["date"] < now.date(), "net_pnl"].sum()))


def options_text(folder: str, cfg: CrudeOrbSettings, day=None) -> str:
    try:
        return option_report(folder, os.path.join(ROOT, cfg.daily_report_dir), cfg, day)
    except Exception:           # the futures evening is already saved and reported
        logger.warning("Options report failed", exc_info=True)
        return ""


def authenticate(secrets, deadline: datetime, notify):
    """Kite client with a token that works, or None if there is none by the deadline."""
    from src.kite_auth import build_authenticated_kite

    warned = False
    while True:
        try:
            kite = build_authenticated_kite(secrets.kite_api_key, secrets.reload_credentials())
            kite.profile()
            return kite
        except Exception as exc:
            logger.warning("Kite login check failed: %s", exc)
        if not warned:
            notify("Kite token is not valid. On NSE holidays the morning login does not run: run auto_login.py --force in nifty-strike-engine.")
            warned = True
        if clock() >= deadline:
            return None
        time.sleep(30)


def open_feed(secrets, token: int):
    """Start the live feed in its own thread. The returned queue gets ticks and connection events."""
    from kiteconnect import KiteTicker

    feed: queue.Queue = queue.Queue()
    ticker = KiteTicker(secrets.kite_api_key, secrets.kite_access_token)

    def on_connect(ws, _response) -> None:
        ws.subscribe([token])
        ws.set_mode(ws.MODE_FULL, [token])
        feed.put(FEED_UP)

    ticker.on_connect = on_connect
    ticker.on_ticks = lambda _ws, ticks: [feed.put(t) for t in ticks if t["instrument_token"] == token]
    ticker.on_error = lambda _ws, code, reason: logger.warning("Feed error %s: %s", code, reason)
    ticker.on_close = lambda _ws, code, reason: logger.warning("Feed closed %s: %s", code, reason)
    ticker.on_noreconnect = lambda _ws: feed.put(FEED_DEAD)
    ticker.connect(threaded=True)
    return ticker, feed


def run(cfg: CrudeOrbSettings, folder: str, secrets, notify, say=None, live_folder: str = "", report=None) -> None:
    """`say(text, urgent=False)` reports live orders. Without it, only paper mode is possible.
    `report(title, fields)` sends the detailed message after an evening with trades."""
    calendar, now = MCXCalendar(), clock()
    session = calendar.session(now.date())
    times = day_times(session, cfg) if session else None
    if times is None:
        logger.info("No evening session today.")
        return
    if now < times.start - EARLY:
        logger.info("Too early. The timer starts this at 16:50.")
        return
    record = load_record(folder, now.date())
    # An open live trade is managed to its end, whatever the flag or the day record says.
    pending = bool(say) and unsettled(live_folder, now.date())
    finished = bool(record) and record["status"] != RUNNING
    if not pending and (finished or (now >= times.square_off and not record)):
        logger.info("Nothing to do: today is finished.")
        return

    kite = authenticate(secrets, session.close if pending else times.square_off if record else times.end,
                        (lambda text: say(text, urgent=True)) if pending else notify)
    if kite is None:
        if pending:
            say("A live trade may be open and there is no valid Kite token. Close it in Kite now.", urgent=True)
            raise RuntimeError("no valid Kite token with a live trade open")
        if not record:
            save_record(folder, now.date(), {"status": "no valid Kite token"})
        notify("No trading today: no valid Kite token.")
        return
    if record:
        contract = {"tradingsymbol": record["contract"], "instrument_token": record["token"], "expiry": record["expiry"]}
    else:
        contract = select_contract(crude_futures(kite, cfg), now.date(), cfg.rollover_days)
    live = None
    if say and (secrets.crude_live_order_placement or pending):
        live = LiveTrader(kite, contract["tradingsymbol"], now.date(), cfg, live_folder, say, clock, secrets.crude_live_order_placement)
        if finished:
            live.finish(times.square_off, session.close)
            return
        say(f"Real orders are ON: {contract['tradingsymbol']}, {cfg.lots} lot, MIS." if secrets.crude_live_order_placement
            else "Real orders are switched off. Only the trade that is still open will be managed.")
        live.check_start()
    # Live mode stays at cfg.lots; only paper trades are sized by ATR, from the starting capital plus earlier results.
    day = TradingDay(session, contract, cfg, folder, notify, clock(), None if live else paper_capital(folder, cfg, calendar, now))
    if not day.restarted:
        notify(f"Watching {contract['tradingsymbol']} tonight. Square-off at {times.square_off:%H:%M}.")
    # Not in live mode: Kite's limit on quote requests is shared, and real orders need them first.
    options = None
    if not live:
        try:
            options = OptionsPaper(kite, day.day, cfg, folder, clock, day.record)
        except Exception:       # a damaged record: leave the file alone and trade the futures rules without it
            logger.error("No options paper test tonight", exc_info=True)
    ticker, feed = open_feed(secrets, contract["instrument_token"])
    try:
        run_evening(day, kite, feed, clock, live, options)
    finally:
        ticker.close()
    if live:
        live.finish(times.square_off, session.close)

    time.sleep(20)      # let Kite finish the last candle
    try:
        save_candles(kite, folder, cfg, calendar, clock())
    except Exception as exc:
        logger.warning("Candles not saved, will retry tomorrow: %s", exc)
    if day.record["status"] == DONE:
        rows = day.save_journal(estimated=live is not None)
        summary = write_report(folder, cfg, calendar, clock())
        if options:
            options.add_futures(rows)
        if rows and report:
            report(f"📒 Trades, {day.day:%d %b %Y}{' (estimated fills)' if live else ''}", discord_fields(rows, cfg, summary, live is not None))
        else:
            notify(summary)
        if options and options.rows and report:             # also when the future had 0 lots
            text = options_text(folder, cfg, day.day)
            if text:            # its own message: Discord limits the size of one
                report(f"🧪 Same trades with options, {day.day:%d %b %Y} (paper)", [("At-the-money option, bought at the asks, sold at the bids", text)])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", action="store_true", help="Only rebuild the report from recorded days")
    args = parser.parse_args()
    cfg = get_crude_orb_settings()
    if cfg.profit_exit not in ("target", "breakeven"):      # live ticks carry no Supertrend line: trades would have no profit exit
        raise SystemExit("Live prices support only profit_exit: target or breakeven")
    folder = os.path.join(ROOT, cfg.record_dir)
    if args.report:
        print(write_report(folder, cfg, MCXCalendar(), clock()))
        text = options_text(folder, cfg)
        if text:
            print("\nOptions paper test\n" + text)
        return

    from config.settings import get_settings
    from src.discord_notifier import DiscordNotifier
    from src.logger import setup_logging

    os.makedirs(folder, exist_ok=True)
    lock = open(os.path.join(folder, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Another run is active.")
    # Own folder: logs/trades.log is the trade record of the former gold engine.
    setup_logging(log_dir=os.path.join(ROOT, "logs", "crude_orb"))
    secrets = get_settings()
    live_folder = os.path.join(ROOT, cfg.live_dir)
    on = secrets.crude_live_order_placement or unsettled(live_folder, clock().date())
    notifier = DiscordNotifier(secrets.discord_webhook_url, name="Crude ORB", live=on)

    def notify(text: str, title: str = "") -> None:
        # In live mode these are the strategy's own prices, not Zerodha's fills; `say` reports the real orders.
        if title:
            title = f"{title} (strategy estimate)" if on else title
            logger.info("%s\n%s", title, text)
            notifier.report(title, [("Details", text)])
            return
        text = f"Strategy (estimated prices): {text}" if on else text
        logger.info(text)
        notifier.info(text)

    def say(text: str, urgent: bool = False) -> None:
        logger.log(logging.ERROR if urgent else logging.INFO, "LIVE: %s", text)
        (notifier.error if urgent else notifier.info)(f"LIVE: {text}")

    def report(title: str, fields: list[tuple[str, str]]) -> None:
        logger.info("%s\n%s", title, "\n".join(f"{name}\n{value}" for name, value in fields))
        notifier.report(title, fields)

    logger.info("Mode: %s.", "LIVE, real orders" if secrets.crude_live_order_placement else "PAPER, no new orders")

    try:
        run(cfg, folder, secrets, notify, say, live_folder, report)
    except FeedLost as exc:
        logger.error("Restarting: %s", exc)
        notifier.warning(f"Crude ORB: {exc}. Restarting.")
        sys.exit(1)
    except Exception as exc:
        logger.critical("Run failed", exc_info=True)
        notifier.error(f"Crude ORB run failed: {type(exc).__name__}: {exc}")
        sys.exit(1)
    finally:
        notifier.stop(wait=15)


if __name__ == "__main__":
    main()
