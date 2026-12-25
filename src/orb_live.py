"""
src/orb_live.py
===============
Real orders for the Crude Oil Mini ORB rules. This is the only file with order code, and it is
used only when CRUDE_LIVE_ORDER_PLACEMENT=true in .env.

The strategy engine decides; `LiveTrader.sync` makes Zerodha follow it. Kite's order book is the
truth: every order carries a tag (date, kind, trade number), and each step reads the book again.
  - An intent is written to live/<date>.jsonl before its order is sent, and a tag is never sent twice.
  - A trade has one exit order at a time: the resting stop, which is modified to exit early.
  - Orders are limits with a price allowance, so none needs Kite's market-order rules for MCX.

shortcut: the target or break-even level comes from the estimated fill, not the real one, so a restart always repeats the
same decisions; use the real fill once real and estimated prices differ by more than a few points.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from datetime import date, datetime, timedelta
from typing import Callable

from kiteconnect.exceptions import TokenException

from config.settings import CrudeOrbSettings
from src.charges import load_rates, round_trip_charges
from src.formatting import inr, rs
from src.logger import get_trade_logger
from src.orb_strategy import DATA_GAP, LONG, SHORT, OrbDay, Trade

logger = logging.getLogger(__name__)
FINISHED = ("COMPLETE", "REJECTED", "CANCELLED")
POLL = timedelta(seconds=5)             # how often the order book is read while nothing happens
BURST = timedelta(seconds=15)           # longest time one sync may keep the price feed waiting
PAUSE = 0.5                             # seconds between two steps
VISIBLE = timedelta(seconds=5)          # a sent order must be in Kite's order book by then
ENTRY_WAIT = timedelta(seconds=5)       # then the unfilled part of an entry is cancelled
RETRY = timedelta(seconds=3)            # between two attempts to close a trade
LATE = timedelta(minutes=3)             # after square-off, an open position becomes urgent
MAX_MODIFIES = 10                       # Kite allows 25 per order


def _log_path(folder: str, day: date) -> str:
    return os.path.join(folder, f"{day}.jsonl")


def load_events(folder: str, day: date) -> list[dict]:
    path, events = _log_path(folder, day), []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    events.append(json.loads(line))
                except ValueError:          # cut off by a power failure; that order was not sent yet
                    logger.warning("Ignoring damaged line in %s", path)
    return events


def unsettled(folder: str, day: date) -> bool:
    """True if orders were sent on `day` and the run did not confirm that everything is closed."""
    kinds = [e["event"] for e in load_events(folder, day)]
    return "send" in kinds and "settled" not in kinds


def _open(order: dict) -> bool:
    return order["status"] not in FINISHED


def _filled(order: dict) -> int:
    return int(order.get("filled_quantity") or 0)


class LiveTrader:
    def __init__(self, kite, symbol: str, day: date, cfg: CrudeOrbSettings, folder: str, say: Callable[..., None],
                 clock: Callable[[], datetime], allow_entries: bool = True, sleep: Callable[[float], None] = time.sleep) -> None:
        self.kite, self.symbol, self.day, self.cfg, self.folder = kite, symbol, day, cfg, folder
        self.say, self.clock, self.sleep, self.allow_entries = say, clock, sleep, allow_entries
        self.prefix, self.rates = f"ORB{day:%y%m%d}", load_rates()
        self.sent: dict[str, dict] = {}         # tag -> intent
        self.told: set[str] = set()
        self.elsewhere: set[int] = set()        # trades closed outside this program
        self.halted = ""
        for e in load_events(folder, day):
            self._apply(e)
        self.at_stake = bool(self.sent)
        self._want = 0
        self._next = datetime.min.replace(tzinfo=clock().tzinfo)
        self._last_try: dict[int, datetime] = {}
        self._modifies: dict[str, int] = {}
        self._refused: set[str] = set()         # orders whose modification failed
        self._flat: dict[int, int] = {}
        self._alerted: dict[str, datetime] = {}

    # -- called by the runner -------------------------------------------------------

    def sync(self, engine: OrbDay | None, force: bool = False) -> None:
        """Bring Zerodha in line with the engine. Only a dead login raises, so that the restart
        fetches the new token. After other errors the resting stop protects until the next try."""
        want = len(engine.trades) if engine and engine.pos else 0
        now = self.clock()
        if not force and want == self._want and (not self.sent or now < self._next):
            return
        self._want = want
        try:
            while self._step(want, engine.trades[want - 1] if want else None):
                if self.clock() >= now + BURST:
                    break
                self.sleep(PAUSE)
            if self.halted and not self.at_stake:
                self._odd_position()
        except TokenException:
            self._urgent("token", "Kite no longer accepts the login. Restarting with the current token. Check your orders in Kite.")
            raise
        except Exception as exc:
            logger.error("Live step failed", exc_info=True)
            self.at_stake = self.at_stake or bool(self.sent)
            self._want = -1 if want and self._tag("E", want) not in self.sent else want     # a signal not acted on yet
            self._urgent("step", f"Kite did not answer properly ({type(exc).__name__}: {exc}). Retrying. Check your orders in Kite.")
        self._next = self.clock() + POLL

    def finish(self, square_off: datetime, until: datetime) -> bool:
        """After square-off: keep closing until nothing is left. False if still open at `until`."""
        if not self.sent:
            return True
        while True:
            self.at_stake = True
            self.sync(None, force=True)
            if not self.at_stake and not self._odd_position():
                break
            now = self.clock()
            if now >= square_off + LATE:
                self._urgent("late", f"{self.symbol} is STILL OPEN after square-off. Close it in Kite now.")
            if now >= until:
                return False
            self.sleep(2)
        orders = list(self._book().values())
        self._log("settled", orders=orders)
        self.say(self._summary(orders))
        return True

    def _odd_position(self) -> bool:
        """After trouble, a remaining position is reported but not touched: it may be the user's own."""
        try:
            odd = bool(self.halted) and self._position() != 0
        except Exception as exc:
            logger.warning("Position not readable: %s", exc)
            return True
        if odd:
            self._urgent("odd", f"Zerodha still shows an MIS position in {self.symbol} that this program will not touch. Check Kite now.")
        return odd

    def check_start(self) -> None:
        """Tell the user at once if the contract already has a position that is not ours."""
        if not self.sent and self._position():
            self.say(f"{self.symbol} already has an MIS position. No live entry while it is open.", urgent=True)

    # -- one step -------------------------------------------------------------------

    def _step(self, want: int, trade: Trade | None) -> bool:
        """Read the book and do what is due. True if something is still in progress."""
        book, busy = self._book(), False
        self.at_stake = False
        for n in (1, 2):
            if self._tag("E", n) in self.sent:
                busy = self._manage(n, n == want, book) or busy
        if busy or not want or self._tag("E", want) in self.sent or f"skip{want}" in self.told:
            return busy
        return self._enter(want, trade)

    def _manage(self, n: int, keep: bool, book: dict[str, dict]) -> bool:
        tag, stop_tag = self._tag("E", n), self._tag("S", n)
        entry, exits = book.get(tag), {t: o for t, o in book.items() if t[9] in "SX" and t[10] == str(n)}
        working = [o for o in exits.values() if _open(o)]
        if entry is None:
            if self._age(tag) < VISIBLE:
                self.at_stake = True
                return True
            self._halt(f"entry {n} never appeared in Kite's order book")
            return False
        if _open(entry):
            self.at_stake = True
            if not keep or self._age(tag) >= ENTRY_WAIT:
                self._try(n, self._cancel, entry)
            return True

        side = LONG if entry["transaction_type"] == "BUY" else SHORT
        name = "LONG" if side == LONG else "SHORT"
        if not _filled(entry):
            self._once(f"nofill{n}", f"{name} entry not filled: {entry['status'].lower()}. {entry.get('status_message') or ''}".strip(), urgent=True)
            return False
        self._once(f"filled{n}", f"{name} {_filled(entry)} lot at {inr(entry['average_price'])}.")
        left = _filled(entry) - sum(_filled(o) for o in exits.values())
        if left <= 0 or n in self.elsewhere:
            if left < 0:
                self._halt(f"trade {n} was closed twice; Zerodha may show an opposite position")
            for o in working:                   # nothing left to protect: a resting order would open a new trade
                self._try(n, self._cancel, o)
            if not working and left == 0 and f"closed{n}" not in self.told:
                self._once(f"closed{n}", self._closed_text(name, side, entry, exits.values()))
            self.at_stake = self.at_stake or bool(working)
            return bool(working)

        self.at_stake = True
        if any(t not in book and self._age(t) < VISIBLE for t in self.sent if t[9] in "SX" and t[10] == str(n)):
            return True
        if keep:
            if stop_tag not in self.sent:
                self._place_stop(n, side, left)
                return True
            if stop_tag in book and _open(book[stop_tag]):
                if self._gone(n, side):         # closed by hand or by Zerodha
                    self._elsewhere(n)
                    return True
                return False
            self._halt(f"the stop order of trade {n} failed, closing the trade")
        self._flatten(n, side, left, working)
        return True

    def _enter(self, n: int, trade: Trade) -> bool:
        age = self.clock() - trade.entry_time
        too_old = age > timedelta(seconds=self.cfg.live_max_signal_age_seconds)
        reason = ("live orders are switched off" if not self.allow_entries else self.halted
                  or (DATA_GAP in trade.flags and "the price feed had just been interrupted")
                  or (too_old and f"the signal is {age.total_seconds():.0f} seconds old"))
        if not reason and self._position():     # Kite may need a moment after our own exit, so wait until the signal is too old
            self._urgent("foreign", f"{self.symbol} already has an MIS position. Waiting before the entry.")
            return True
        if reason:
            self._once(f"skip{n}", f"No live entry for trade {n}: {reason}.", urgent=True)
            return False
        self._send("E", n, trade.side, self.cfg.lots, "LIMIT", self._price(trade.side), stop=trade.stop)
        self.at_stake = True
        return True

    def _place_stop(self, n: int, side: int, quantity: int) -> None:
        trigger = self.sent[self._tag("E", n)]["stop"] - side * self.cfg.tick_size
        self._send("S", n, -side, quantity, "SL", self._allow(trigger, -side), trigger=trigger)

    def _flatten(self, n: int, side: int, left: int, working: list[dict]) -> None:
        if self.clock() - self._last_try.get(n, self._long_ago()) < RETRY:
            return
        held = self._position() * side
        if held <= 0:                           # never sell what Zerodha does not show as held
            self._last_try[n] = self.clock()
            if self._gone(n, side):
                self._elsewhere(n)
            return
        if working:
            order = working[0]
            oid = order["order_id"]
            ignored = self._modifies.get(oid) and order["order_type"] == "SL"       # accepted, then dropped by the exchange
            give_up = oid in self._refused or ignored or self._modifies.get(oid, 0) >= MAX_MODIFIES
            self._try(n, self._cancel if give_up else self._chase, order)
            return
        self._last_try[n] = self.clock()
        k = sum(t[9] == "X" and t[10] == str(n) for t in self.sent)
        self._send("X", n, -side, min(left, held), "LIMIT", self._price(-side), suffix=str(k))

    # -- Kite -----------------------------------------------------------------------

    def _book(self) -> dict[str, dict]:
        return {o["tag"]: o for o in self.kite.orders() if (o.get("tag") or "").startswith(self.prefix)}

    def _position(self) -> int:
        """Signed MIS quantity of the contract, whoever opened it."""
        return sum(int(p["quantity"]) for p in self.kite.positions()["net"]
                   if p["tradingsymbol"] == self.symbol and p["exchange"] == "MCX" and p["product"] == "MIS")

    def _gone(self, n: int, side: int) -> bool:
        """Zerodha showed no position three times in a row. Once can be a delay."""
        self._flat[n] = 0 if self._position() * side > 0 else self._flat.get(n, 0) + 1
        return self._flat[n] >= 3

    def _price(self, side: int) -> float:
        """Limit that fills at once: best price plus the allowance, inside the circuit limits."""
        key = f"MCX:{self.symbol}"
        q = self.kite.quote([key])[key]
        best = ((q.get("depth") or {}).get("sell" if side == LONG else "buy") or [{}])[0].get("price")
        price = self._allow(best or q["last_price"], side)
        low, high = q.get("lower_circuit_limit"), q.get("upper_circuit_limit")
        return max(min(price, high or price), low or price)

    def _allow(self, price: float, side: int) -> float:
        tick, raw = self.cfg.tick_size, price * (1 + side * self.cfg.live_price_protection_pct / 100)
        return (math.ceil(raw / tick) if side == LONG else math.floor(raw / tick)) * tick

    def _send(self, kind: str, n: int, side: int, quantity: int, order_type: str, price: float,
              trigger: float | None = None, suffix: str = "", **extra) -> None:
        tag = self._tag(kind, n) + suffix
        if tag in self.sent:
            raise RuntimeError(f"{tag} was already sent")
        self._log("send", tag=tag, side=side, quantity=quantity, type=order_type, price=price, trigger=trigger, **extra)
        try:
            self.kite.place_order(variety="regular", exchange="MCX", tradingsymbol=self.symbol, transaction_type="BUY" if side == LONG else "SELL",
                                  quantity=quantity, product="MIS", order_type=order_type, price=price, trigger_price=trigger, validity="DAY", tag=tag)
        except Exception as exc:                # it may still have gone through: only the order book decides
            logger.error("Placing %s failed", tag, exc_info=True)
            self.say(f"Order {tag} reported an error ({type(exc).__name__}: {exc}). Checking Kite's order book.", urgent=True)

    def _chase(self, order: dict) -> None:
        """Turn the exit order into one that fills at the current price."""
        price, oid = self._price(LONG if order["transaction_type"] == "BUY" else SHORT), order["order_id"]
        self._modifies[oid] = self._modifies.get(oid, 0) + 1
        self._log("modify", tag=order["tag"], price=price)
        try:
            self.kite.modify_order(variety="regular", order_id=oid, order_type="LIMIT", price=price)
        except Exception:
            self._refused.add(oid)
            raise

    def _cancel(self, order: dict) -> None:
        self._log("cancel", tag=order["tag"])
        self.kite.cancel_order(variety="regular", order_id=order["order_id"])

    def _try(self, n: int, action: Callable[[dict], None], order: dict) -> None:
        """At most one attempt per RETRY. A refusal is normal when the order has just been filled."""
        if self.clock() - self._last_try.get(n, self._long_ago()) < RETRY:
            return
        self._last_try[n] = self.clock()
        try:
            action(order)
        except Exception as exc:
            logger.warning("%s refused: %s", order["tag"], exc)

    # -- records and messages -------------------------------------------------------

    def _tag(self, kind: str, n: int) -> str:
        return f"{self.prefix}{kind}{n}"

    def _age(self, tag: str) -> timedelta:
        return self.clock() - datetime.fromisoformat(self.sent[tag]["time"])

    def _long_ago(self) -> datetime:
        return self.clock() - timedelta(days=1)

    def _apply(self, e: dict) -> None:
        if e["event"] == "send":
            self.sent[e["tag"]] = e
        elif e["event"] == "told":
            self.told.add(e["key"])
        elif e["event"] == "halt":
            self.halted = e["reason"]
        elif e["event"] == "elsewhere":
            self.elsewhere.add(e["trade"])

    def _log(self, event: str, **data) -> None:
        """On disk before anything acts on it."""
        e = {"time": self.clock().isoformat(), "event": event, **data}
        os.makedirs(self.folder, exist_ok=True)
        path = _log_path(self.folder, self.day)
        damaged = False
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                damaged = fh.read(1) != b"\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(("\n" if damaged else "") + json.dumps(e, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._apply(e)
        get_trade_logger().info("LIVE %s %s", self.symbol, {k: v for k, v in e.items() if k not in ("time", "orders")})

    def _once(self, key: str, text: str, urgent: bool = False) -> None:
        if key not in self.told:
            self._log("told", key=key)
            self.say(text, urgent=urgent)

    def _urgent(self, key: str, text: str) -> None:
        """Repeats every minute while the problem lasts."""
        if self.clock() - self._alerted.get(key, self._long_ago()) >= timedelta(minutes=1):
            self._alerted[key] = self.clock()
            self.say(text, urgent=True)

    def _halt(self, reason: str) -> None:
        if not self.halted:
            self._log("halt", reason=reason)
            self.say(f"No more live entries today: {reason}. Check Kite.", urgent=True)

    def _elsewhere(self, n: int) -> None:
        self._log("elsewhere", trade=n)
        self._halt(f"trade {n} was closed outside this program")

    def _result(self, side: int, entry: dict, exits) -> tuple[float, float]:
        """(average exit price, net rupees after charges)"""
        done = [o for o in exits if _filled(o)]
        quantity = sum(_filled(o) for o in done)
        out = sum(_filled(o) * o["average_price"] for o in done) / quantity
        buy, sell = (entry["average_price"], out) if side == LONG else (out, entry["average_price"])
        units = quantity * self.cfg.barrels_per_lot
        return out, (sell - buy) * units - sum(round_trip_charges(self.rates, self.day, buy, sell, units).values())

    def _closed_text(self, name: str, side: int, entry: dict, exits) -> str:
        out, net = self._result(side, entry, exits)
        return f"{name} closed at {inr(out, 2)}, about {rs(net, sign=True)} after charges."

    def _summary(self, orders: list[dict]) -> str:
        total = count = 0
        for n in (1, 2):
            entry = next((o for o in orders if o["tag"] == self._tag("E", n)), None)
            exits = [o for o in orders if o["tag"][9] in "SX" and o["tag"][10] == str(n) and _filled(o)]
            if entry and _filled(entry) and exits:
                total += self._result(LONG if entry["transaction_type"] == "BUY" else SHORT, entry, exits)[1]
                count += 1
        unknown = " Trades closed outside this program are not included." if self.elsewhere else ""
        return f"Evening finished. Nothing is open. {count} live trades, about {rs(total, sign=True)} after charges.{unknown}"
