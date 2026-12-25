from datetime import date

import pytest

from src.charges import load_rates, round_trip_charges


def test_worked_example_from_the_document():
    c = round_trip_charges(load_rates(), date(2026, 12, 21), 7500, 7500, 10)
    assert c == pytest.approx({"brokerage": 40, "transaction": 3.15, "sebi": 0.15, "ctt": 7.5, "stamp": 1.5, "gst": 7.794})
    assert sum(c.values()) == pytest.approx(60.094)


def test_brokerage_cap_and_sides():
    c = round_trip_charges(load_rates(), date(2026, 12, 21), 5000, 6000, 10)
    assert c["brokerage"] == pytest.approx(15 + 18)          # 0.03% below the Rs 20 cap
    assert c["ctt"] == pytest.approx(6.0) and c["stamp"] == pytest.approx(1.0)


def test_rates_are_dated():
    r = load_rates()
    assert round_trip_charges(r, date(2024, 9, 30), 7500, 7500, 10)["transaction"] == pytest.approx(3.9)
    with pytest.raises(ValueError):
        round_trip_charges(r, date(2020, 1, 1), 7500, 7500, 10)
