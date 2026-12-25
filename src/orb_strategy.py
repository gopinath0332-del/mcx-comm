"""
src/orb_strategy.py
===================
Opening Range Breakout rules for one trading day (doc/CRUDE_OIL_MINI_ORB_STRATEGY.md,
sections 2, 6, 8 and 9). Pure logic: no data access, no orders.

A bar is any object with t, o, h, l, c where t is the bar START. Only bars in which
something traded should be passed in. A one-price bar with bid and ask is a live tick: it
fills at the quote instead of at the level plus fixed slippage. `simulate_day` runs a
finished day; live code feeds `OrbDay.step` and calls `finish` at the square-off time.

A level is crossed when price trades strictly beyond it. Prices come in pairs:
`*_ref` is the level or gap price, `*_fill` adds slippage against us.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

LONG, SHORT = 1, -1

STOP, TARGET, TRAIL, EOD = "STOP_LOSS", "TAKE_PROFIT", "TRAILING_STOP", "EOD_SQUARE_OFF"
AMBIGUOUS_ENTRY, AMBIGUOUS_EXIT, AMBIGUOUS_REVERSAL = "AMBIGUOUS_ENTRY", "AMBIGUOUS_EXIT", "AMBIGUOUS_REVERSAL"
DATA_GAP, STALE_EOD, NO_QUOTE = "DATA_GAP", "STALE_EOD_PRICE", "NO_QUOTE"
MAX_GAP = timedelta(minutes=5)


@dataclass(frozen=True)
class Bar:
    t: datetime
    o: float
    h: float
    l: float
    c: float
    bid: float = 0.0        # live ticks only
    ask: float = 0.0
    gap: bool = False       # first tick after the feed was down
    trail: float = 0.0      # Supertrend line known at the bar's open
    trail_side: int = 0     # LONG when the line is below price, SHORT above, 0 without a line


@dataclass(frozen=True)
class OrbParams:
    tick: float = 1.0
    risk_reward: float = 2.0
    slippage_ticks: float = 1.0
    max_entries: int = 2
    bar_length: timedelta = timedelta(minutes=1)    # zero for live ticks
    profit_exit: str = "target"     # or "supertrend" (the bars' trail line), "r_trail", "breakeven"
    trail_start_r: float = 0.0      # these three start after this multiple of the risk; 0 is from entry
    trail_distance_r: float = 1.0
    breakeven_points: float = 0.0


@dataclass
class Trade:
    side: int
    entry_time: datetime
    entry_ref: float
    entry_fill: float
    stop: float
    target: float
    reversal: bool = False
    exit_time: datetime | None = None
    exit_ref: float = 0.0
    exit_fill: float = 0.0
    exit_reason: str = ""
    flags: list[str] = field(default_factory=list)
    best: float = 0.0      # furthest prices seen while open; bar-level, so approximate
    worst: float = 0.0

    @property
    def points(self) -> float:
        return self.side * (self.exit_fill - self.entry_fill)

    @property
    def gross_points(self) -> float:
        return self.side * (self.exit_ref - self.entry_ref)


def simulate_day(high: float, low: float, bars: list[Bar], entry_cutoff: datetime,
                 square_off: datetime, p: OrbParams) -> list[Trade]:
    """All trades of one day. `bars` start at the end of the opening range, in time order."""
    if high <= low:
        return []
    day = [b for b in bars if b.t < square_off]
    runs = []
    for first in (LONG, SHORT):
        run = OrbDay(high, low, entry_cutoff, square_off, p, first)
        for bar in day:
            run.step(bar)
        runs.append(run.finish())
    # Both runs are identical unless a bar crossed both sides while flat; then book the worse one.
    return min(runs, key=lambda trades: sum(t.points for t in trades))


class OrbDay:
    """One pass over the day. `first` is used only when the first crossed side is unknowable."""

    def __init__(self, high, low, entry_cutoff, square_off, p: OrbParams, first: int = LONG) -> None:
        self.H, self.L, self.cutoff, self.square_off, self.p, self.first = high, low, entry_cutoff, square_off, p, first
        self.trades: list[Trade] = []
        self.pos: Trade | None = None
        self.bar: Bar | None = None         # the bar being processed, then the last one

    def step(self, bar: Bar) -> None:
        prev, self.bar = self.bar, bar
        known = len(self.trades)
        if self.pos:
            # Live ticks mark a lost feed themselves; a quiet market is not a gap there.
            if bar.gap or (self.p.bar_length and bar.t - prev.t - self.p.bar_length > MAX_GAP):
                self._flag(self.pos, DATA_GAP)
            self._manage(bar)
        elif not self.trades and bar.t < self.cutoff:   # flat after a trade: the day is done
            self._first_entry(bar)
        if bar.gap:
            for trade in self.trades[known:]:           # the real cross may have been missed
                self._flag(trade, DATA_GAP)

    def finish(self, quote: Bar | None = None) -> list[Trade]:
        """Square off at the last price, or at `quote` if live code has a current one."""
        if self.pos:
            if quote:
                self.bar = quote
            elif self.square_off - self.bar.t - self.p.bar_length > MAX_GAP:
                self._flag(self.pos, STALE_EOD)
            self._exit(self.square_off, self.bar.c, EOD)
        return self.trades

    # -- crossing helpers: `side` LONG means upwards --------------------------------

    @staticmethod
    def _beyond(price: float, level: float, side: int) -> bool:
        return (price - level) * side > 0

    def _crossed(self, bar: Bar, level: float, side: int) -> bool:
        return self._beyond(bar.h if side == LONG else bar.l, level, side)

    def _boundary(self, side: int) -> float:
        return self.H if side == LONG else self.L

    # -- events ---------------------------------------------------------------------

    def _first_entry(self, bar: Bar) -> None:
        for side in (LONG, SHORT):
            if self._beyond(bar.o, self._boundary(side), side):     # gap: this cross came first
                self._enter(side, bar, bar.o)
                self._manage(bar)
                return
        up, down = self._crossed(bar, self.H, LONG), self._crossed(bar, self.L, SHORT)
        if up and down:                     # order unknown: long-stop-short or short-stop-long
            trade = self._enter(self.first, bar, self._trigger(self.first))
            self._flag(trade, AMBIGUOUS_ENTRY)
            self._stop_and_reverse(bar, self._trigger(-self.first))
            if self.pos:
                self._flag(self.pos, AMBIGUOUS_ENTRY)
        elif up or down:
            side = LONG if up else SHORT
            self._enter(side, bar, self._trigger(side))
            self._check_target(bar)         # price must pass the entry to get there

    def _manage(self, bar: Bar) -> None:
        """A position is open at (or from) the bar's open."""
        pos = self.pos
        level = self._trail_level(bar)      # before this bar's own high and low are seen
        self._track(pos, bar)
        opposite = -pos.side
        if self._beyond(bar.o, pos.stop, opposite):         # gap through the stop
            self._stop_and_reverse(bar, bar.o)
            if self.pos:                                    # reversal is live from the open
                self._manage(bar)
            return
        if self._trailed(bar, level):
            return
        if self._beyond(bar.o, pos.target, pos.side):       # gap through the target
            self._exit(bar.t, pos.target, TARGET)
            return
        stopped = self._crossed(bar, pos.stop, opposite)
        reached = self._crossed(bar, pos.target, pos.side)
        if not stopped:
            if reached:
                self._exit(bar.t, pos.target, TARGET)
            return

        if reached:
            self._flag(pos, AMBIGUOUS_EXIT)
        self._stop_and_reverse(bar, self._trigger(opposite))
        if not self.pos:
            return
        # Did the bar cross back over the whole range and stop the reversal as well?
        own_side = pos.side
        inside_open = not self._beyond(bar.o, self._boundary(own_side), own_side)
        crossed_back = self._crossed(bar, self._boundary(own_side), own_side)
        closed_back = self._beyond(bar.c, self._boundary(own_side), own_side)
        if reached or closed_back or (inside_open and crossed_back):
            if not closed_back:             # a close beyond the stop is certain, the rest assumed
                self._flag(self.pos, AMBIGUOUS_EXIT if reached else AMBIGUOUS_REVERSAL)
            self._exit(bar.t, self._trigger(own_side), STOP)
        else:
            self._check_target(bar)

    def _trail_level(self, bar: Bar) -> float | None:
        """Where the profit is protected during `bar`, from what was known at its open. None before trailing starts."""
        pos, p = self.pos, self.p
        if p.profit_exit == "target" or bar.t <= pos.entry_time:
            return None
        risk = abs(pos.entry_fill - pos.stop)
        if p.trail_start_r and not self._beyond(pos.best, pos.entry_fill + pos.side * p.trail_start_r * risk, pos.side):
            return None
        if p.profit_exit == "r_trail":
            return pos.best - pos.side * p.trail_distance_r * risk
        if p.profit_exit == "breakeven":
            return pos.entry_fill + pos.side * p.breakeven_points
        # Supertrend counts only on the trade's side and while tighter than the stop
        return bar.trail if bar.trail_side == pos.side and self._beyond(bar.trail, pos.stop, pos.side) else None

    def _trailed(self, bar: Bar, level: float | None) -> bool:
        pos, opposite = self.pos, -self.pos.side
        if level is None or not self._crossed(bar, level, opposite):
            return False
        if self._beyond(bar.o, level, opposite):
            ref = bar.o
        else:                               # first tick strictly beyond the level, which can lie between ticks
            steps = level / self.p.tick
            ref = (math.ceil(steps) - 1 if pos.side == LONG else math.floor(steps) + 1) * self.p.tick
        self._exit(bar.t, ref, TRAIL)
        return True

    def _check_target(self, bar: Bar) -> None:
        if self.pos and self._crossed(bar, self.pos.target, self.pos.side):
            self._exit(bar.t, self.pos.target, TARGET)

    def _stop_and_reverse(self, bar: Bar, ref: float) -> None:
        side = -self.pos.side
        self._exit(bar.t, ref, STOP)
        if len(self.trades) < min(self.p.max_entries, 2) and bar.t < self.cutoff:
            self._enter(side, bar, ref, reversal=True)

    # -- fills ----------------------------------------------------------------------

    def _trigger(self, side: int) -> float:
        return self._boundary(side) + side * self.p.tick

    def _quote(self, side: int) -> float:
        return self.bar.ask if side == LONG else self.bar.bid

    def _fill(self, side: int, ref: float) -> float:
        """Buy at the ask, sell at the bid; without a quote, `ref` plus fixed slippage."""
        return self._quote(side) or ref + side * self.p.slippage_ticks * self.p.tick

    def _flag_no_quote(self, trade: Trade, side: int) -> None:
        if not self.p.bar_length and not self._quote(side):
            self._flag(trade, NO_QUOTE)

    def _enter(self, side: int, bar: Bar, ref: float, reversal: bool = False) -> Trade:
        fill = self._fill(side, ref)
        stop = self._boundary(-side)
        if self.p.profit_exit != "target":
            target = side * math.inf
        else:
            raw = fill + side * abs(fill - stop) * self.p.risk_reward
            steps = raw / self.p.tick                       # round to the tick further away
            target = (math.ceil(steps - 1e-9) if side == LONG else math.floor(steps + 1e-9)) * self.p.tick
        self.pos = Trade(side, bar.t, ref, fill, stop, target, reversal, best=ref, worst=ref)
        self.trades.append(self.pos)
        self._flag_no_quote(self.pos, side)
        self._track_close(self.pos, bar)
        return self.pos

    def _exit(self, when: datetime, ref: float, reason: str) -> None:
        pos = self.pos
        pos.exit_time, pos.exit_ref, pos.exit_reason = when, ref, reason
        pos.exit_fill = self._fill(-pos.side, ref)
        self._flag_no_quote(pos, -pos.side)
        # The exit price bounds the move: a stop is the worst price, a target the best.
        if reason == STOP:
            pos.worst = ref
        elif reason == TARGET:
            pos.best = ref
        self.pos = None

    @staticmethod
    def _track(pos: Trade, bar: Bar) -> None:
        if bar.t > pos.entry_time:
            hi, lo = (bar.h, bar.l) if pos.side == LONG else (bar.l, bar.h)
            pos.best = max(pos.best * pos.side, hi * pos.side) * pos.side
            pos.worst = min(pos.worst * pos.side, lo * pos.side) * pos.side

    @staticmethod
    def _track_close(pos: Trade, bar: Bar) -> None:
        """In the entry bar only the close is known to come after the entry."""
        pos.best = max(pos.best * pos.side, bar.c * pos.side) * pos.side
        pos.worst = min(pos.worst * pos.side, bar.c * pos.side) * pos.side

    @staticmethod
    def _flag(trade: Trade, flag: str) -> None:
        if flag not in trade.flags:
            trade.flags.append(flag)


def select_contract(contracts: list[dict], day, rollover_days: int) -> dict | None:
    """Nearest expiry with more than `rollover_days` calendar days left, else None (no trade)."""
    eligible = [c for c in contracts if (c["expiry"] - day).days > rollover_days]
    return min(eligible, key=lambda c: c["expiry"], default=None)
