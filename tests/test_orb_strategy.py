"""ORB rules for one day. Range is H=5000, L=4970 unless stated; slippage 1 tick."""
from datetime import date, datetime, timedelta

import pytest

from src.orb_strategy import (AMBIGUOUS_ENTRY, AMBIGUOUS_EXIT, AMBIGUOUS_REVERSAL, DATA_GAP, EOD, LONG, SHORT,
                              STALE_EOD, STOP, TARGET, TRAIL, Bar, OrbParams, select_contract, simulate_day)
from src.mcx_calendar import IST

START = datetime(2026, 12, 21, 18, 0, tzinfo=IST)
CUTOFF = START + timedelta(minutes=30)
SQUARE_OFF = START + timedelta(minutes=40)


def run(*ohlc, start=START, high=5000, low=4970, square_off=SQUARE_OFF, times=None, **params):
    bars = [Bar(times[i] if times else start + timedelta(minutes=i), *b) for i, b in enumerate(ohlc)]
    return simulate_day(high, low, bars, CUTOFF, square_off, OrbParams(**params))


INSIDE = (4985, 4990, 4980, 4985)
LONG_ENTRY = (4985, 5003, 4984, 5002)
SHORT_ENTRY = (4985, 4986, 4967, 4968)


def test_long_and_short_levels_match_the_document_example():
    long, = run(LONG_ENTRY)
    assert (long.side, long.entry_ref, long.entry_fill, long.stop, long.target) == (LONG, 5001, 5002, 4970, 5066)
    short, = run(SHORT_ENTRY)
    assert (short.side, short.entry_ref, short.entry_fill, short.stop, short.target) == (SHORT, 4969, 4968, 5000, 4904)


def test_touching_a_level_is_not_a_cross():
    assert run((4985, 5000, 4970, 4985)) == []


def test_no_trade_without_cross_or_range():
    assert run(INSIDE, INSIDE) == []
    assert run(LONG_ENTRY, high=5000, low=5000) == []


def test_gap_entry_uses_the_open_and_recomputes_risk():
    t, = run((5010, 5012, 5008, 5011))
    assert (t.entry_ref, t.entry_fill, t.target) == (5010, 5011, 5011 + 2 * 41)


def test_gap_entry_beats_the_other_side_in_the_same_bar():
    first, second = run((5010, 5012, 4965, 4966))
    assert (first.side, first.exit_reason, second.side) == (LONG, STOP, SHORT)
    assert first.flags == [] and second.flags == [STALE_EOD]   # no AMBIGUOUS flag: the open proves the order


def test_target_exits_at_the_target_and_ends_the_day():
    trades = run(LONG_ENTRY, (5002, 5070, 5001, 5060), SHORT_ENTRY)
    t, = trades
    assert (t.exit_reason, t.exit_ref, t.exit_fill, t.points, t.gross_points) == (TARGET, 5066, 5065, 63, 65)


def test_touching_the_target_does_not_exit():
    t, = run(LONG_ENTRY, (5002, 5066, 5001, 5060))
    assert t.exit_reason == EOD


def test_gap_through_target_gets_no_credit():
    t, = run(LONG_ENTRY, (5080, 5085, 5079, 5080))
    assert (t.exit_reason, t.exit_ref) == (TARGET, 5066)


def test_entry_and_target_in_one_bar():
    t, = run((4985, 5067, 4984, 5060))
    assert (t.exit_reason, t.flags) == (TARGET, [])


@pytest.mark.parametrize("entry,stop_bar,first,second", [
    (LONG_ENTRY, (4990, 4991, 4968, 4968), LONG, SHORT),
    (SHORT_ENTRY, (4980, 5002, 4979, 5002), SHORT, LONG),
])
def test_stop_reverses_once(entry, stop_bar, first, second):
    a, b = run(entry, stop_bar)
    assert (a.side, a.exit_reason, b.side, b.reversal) == (first, STOP, second, True)
    assert b.entry_ref == a.exit_ref and b.entry_time == a.exit_time


def test_max_two_entries_even_if_the_reversal_stops_out():
    trades = run(LONG_ENTRY, (4990, 4991, 4968, 4968), (4980, 5003, 4979, 5002), (4990, 4991, 4960, 4965))
    assert [t.exit_reason for t in trades] == [STOP, STOP]


def test_one_entry_limit_disables_the_reversal():
    assert len(run(LONG_ENTRY, (4990, 4991, 4968, 4968), max_entries=1)) == 1


def test_gap_through_stop_fills_at_the_open_and_reverses_there():
    a, b = run(LONG_ENTRY, (4950, 4952, 4948, 4950))
    assert (a.exit_ref, a.exit_fill, b.entry_ref) == (4950, 4949, 4950)


def test_ambiguous_entry_books_the_worse_path_with_second_trade_still_open():
    # Bar 1 crosses both sides from inside; price then falls to the short's target.
    trades = run((4985, 5002, 4968, 4985), (4985, 4986, 4890, 4895))
    assert [t.side for t in trades] == [SHORT, LONG]          # the worse of the two orders
    assert all(AMBIGUOUS_ENTRY in t.flags for t in trades)
    assert trades[0].exit_reason == STOP and trades[1].exit_time > trades[1].entry_time


def test_stop_and_target_in_one_bar_assumes_stop_then_stops_the_reversal():
    a, b = run(LONG_ENTRY, (5002, 5070, 4968, 4990))
    assert (a.exit_reason, b.exit_reason) == (STOP, STOP)
    assert AMBIGUOUS_EXIT in a.flags and AMBIGUOUS_EXIT in b.flags


def test_ambiguous_reversal_only_when_the_bar_opened_inside_the_range():
    a, b = run(LONG_ENTRY, (4990, 5003, 4968, 4985))
    assert b.exit_reason == STOP and b.flags == [AMBIGUOUS_REVERSAL]
    a, b = run(LONG_ENTRY, (5002, 5003, 4968, 4985))          # high is explained by the open
    assert b.exit_reason == EOD and b.flags == [STALE_EOD]


def test_entry_cutoff_blocks_entries_and_reversals():
    late = CUTOFF
    assert run(LONG_ENTRY, start=late) == []
    trades = run(LONG_ENTRY, (4990, 4991, 4968, 4968), times=[START, late])
    assert [t.exit_reason for t in trades] == [STOP]


def test_eod_square_off_ignores_bars_from_the_deadline():
    times = [START + timedelta(minutes=m) for m in (29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40)]
    flat = (5002, 5003, 5001, 5002)
    t, = run(LONG_ENTRY, *[flat] * 9, (5002, 5010, 5001, 5009), (6000, 6000, 6000, 6000), times=times)
    assert (t.exit_reason, t.exit_ref, t.exit_time, t.flags) == (EOD, 5009, SQUARE_OFF, [])


def test_missing_bars_are_flagged_and_position_still_closed():
    t, = run(LONG_ENTRY, (5002, 5003, 5001, 5002), times=[START, START + timedelta(minutes=20)])
    assert t.exit_reason == EOD and set(t.flags) == {DATA_GAP, STALE_EOD}


def trail_run(*bars):
    """bars: (ohlc, line, side)"""
    return simulate_day(5000, 4970, [Bar(START + timedelta(minutes=i), *b, trail=line, trail_side=side) for i, (b, line, side) in enumerate(bars)],
                        CUTOFF, SQUARE_OFF, OrbParams(profit_exit="supertrend"))


@pytest.mark.parametrize("bar,line,exit_ref", [
    ((5090, 5095, 5079, 5085), 5080, 5079),     # one tick beyond the line
    ((5090, 5095, 5079, 5085), 5080.5, 5080),   # line between ticks
    ((5075, 5095, 5070, 5085), 5080, 5075),     # opens beyond the line
    ((5075, 5095, 4960, 4965), 5060, 5059),     # the line is hit before the range stop, so no reversal
])
def test_trail_exit_replaces_the_target_and_ends_the_day(bar, line, exit_ref):
    t, = trail_run((LONG_ENTRY, 4990, LONG), ((5002, 5090, 5001, 5090), 4990, LONG), (bar, line, LONG), (SHORT_ENTRY, 0, 0))
    assert (t.exit_reason, t.exit_ref) == (TRAIL, exit_ref)


def test_short_trail_exit():
    t, = trail_run((SHORT_ENTRY, 4990, SHORT), ((4900, 4911, 4899, 4905), 4910.5, SHORT))
    assert (t.exit_reason, t.exit_ref, t.exit_fill) == (TRAIL, 4911, 4912)


def test_trail_is_ignored_when_touched_or_against_the_trade_or_looser_than_the_stop():
    assert trail_run((LONG_ENTRY, 4990, LONG), ((5002, 5003, 4990, 4995), 4990, LONG))[0].exit_reason == EOD
    assert trail_run((LONG_ENTRY, 4990, LONG), ((5002, 5003, 4990, 4995), 4998, SHORT))[0].exit_reason == EOD
    a, b = trail_run((LONG_ENTRY, 4960, LONG), ((5002, 5003, 4955, 4958), 4960, LONG))
    assert (a.exit_reason, a.exit_ref, b.side) == (STOP, 4969, SHORT)


UP = (5002, 5040, 5001, 5038)       # long from 5002 with risk 32: +1R is 5034


@pytest.mark.parametrize("params,bars,expected", [
    ({"profit_exit": "r_trail"}, [UP, (5038, 5039, 5007, 5010)], (TRAIL, 5007)),               # best 5040, level 5008
    ({"profit_exit": "r_trail"}, [UP, (5038, 5080, 5030, 5075), (5075, 5076, 5040, 5041)], (TRAIL, 5047)),  # never moves back
    ({"profit_exit": "r_trail"}, [UP, (5038, 5080, 5030, 5031)], (EOD, 5031)),                 # a bar's own high is not used on it
    ({"profit_exit": "r_trail"}, [(5002, 5034, 5001, 5030), (5030, 5031, 4990, 4995)], (EOD, 4995)),    # +1R touched, not crossed
    ({"profit_exit": "r_trail", "trail_start_r": 2.0}, [UP, (5038, 5039, 5007, 5010)], (EOD, 5010)),
    ({"profit_exit": "r_trail", "trail_start_r": 2.0}, [(5002, 5067, 5001, 5060), (5060, 5061, 5030, 5031)], (TRAIL, 5034)),
    ({"profit_exit": "breakeven", "breakeven_points": 8}, [UP, (5038, 5200, 5030, 5190), (5190, 5191, 5005, 5006)], (TRAIL, 5009)),
])
def test_exits_that_start_in_profit(params, bars, expected):
    t, = run(LONG_ENTRY, *bars, **{"trail_start_r": 1.0, **params})
    assert (t.exit_reason, t.exit_ref) == expected


def test_short_r_trail():
    t, = run(SHORT_ENTRY, (4968, 4969, 4930, 4932), (4932, 4963, 4931, 4960), profit_exit="r_trail", trail_start_r=1.0)
    assert (t.exit_reason, t.exit_ref) == (TRAIL, 4963)     # best 4930 + 32 = 4962


def test_no_position_survives_any_random_day():
    import random
    rnd = random.Random(7)
    for _ in range(500):
        price, bars = 4985, []
        for i in range(60):
            o, c = price + rnd.randint(-6, 6), price + rnd.randint(-15, 15)
            bars.append(Bar(START + timedelta(minutes=i), o, max(o, c) + rnd.randint(0, 25), min(o, c) - rnd.randint(0, 25), c))
            price = c
        trades = simulate_day(5000, 4970, bars, CUTOFF, SQUARE_OFF, OrbParams())
        assert len(trades) <= 2
        for t in trades:
            assert t.exit_reason in (STOP, TARGET, EOD) and START <= t.entry_time <= t.exit_time <= SQUARE_OFF
            assert t.entry_time < CUTOFF
        if len(trades) == 2:
            assert trades[0].exit_reason == STOP and trades[1].side == -trades[0].side


def test_rollover_needs_more_than_three_days():
    jan, feb = {"symbol": "JAN", "expiry": date(2027, 1, 19)}, {"symbol": "FEB", "expiry": date(2027, 2, 19)}
    assert select_contract([feb, jan], date(2027, 1, 15), 3) is jan      # 4 days left
    assert select_contract([feb, jan], date(2027, 1, 16), 3) is feb      # 3 days left
    assert select_contract([jan], date(2027, 1, 18), 3) is None          # never near expiry
