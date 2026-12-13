import pytest

from src.formatting import inr, rs


@pytest.mark.parametrize(
    "args, expected",
    [
        ((999,), "₹999"),
        ((12345,), "₹12,345"),
        ((100000,), "₹1,00,000"),
        ((2398494,), "₹23,98,494"),
        ((12345678.9, 2), "₹1,23,45,678.90"),
        ((-52302,), "-₹52,302"),
        ((1250, 0, True), "+₹1,250"),
        ((-0.001, 2), "₹0.00"),
    ],
)
def test_rs(args, expected):
    assert rs(*args) == expected


def test_inr_no_symbol():
    assert inr(1000000) == "10,00,000"
