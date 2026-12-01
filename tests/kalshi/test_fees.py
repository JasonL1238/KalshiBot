from fractions import Fraction
from math import ceil, floor

import numpy as np
import pytest

from kalshibot.kalshi.fee_history import FeeTerms
from kalshibot.kalshi.fees import DIRECT_MEMBER, FCM_MEMBER, fee

TAKER = {"terms": FeeTerms.from_series("quadratic", 1, "balance")}
MAKER_SERIES = {"terms": FeeTerms.from_series("quadratic_with_maker_fees", 1, "balance")}


def reference(price, count, *, buy, precision, rate=Fraction(7, 100), mult=1):
    """Kalshi's fee_rounding algorithm written out independently, in exact fractions."""
    p, c = Fraction(price, 10_000), Fraction(count, 100)
    trade = ceil(Fraction(rate) * Fraction(mult) * c * p * (1 - p) * 10**6)  # micro-dollars
    revenue = (-1 if buy else 1) * price * count  # micro-dollars
    return revenue - floor(Fraction(revenue - trade, precision)) * precision


def test_kalshi_worked_example_1():
    # fee_rounding doc: buy 1 contract at $0.055, model fee $0.00363825, $0.01 precision.
    # Balance changes by -$0.06, so trade fee + rounding fee = $0.005.
    assert fee(550, 100, buy=True, **TAKER, precision=FCM_MEMBER) == 5_000


def test_table_values_and_member_precision():
    # 100 contracts at 50¢ → $1.75; 1 contract at 50¢ → $0.0175, which FCM rounding makes 2¢.
    assert fee(5000, 10_000, buy=True, **TAKER, precision=FCM_MEMBER) == 1_750_000
    assert fee(5000, 100, buy=True, **TAKER, precision=FCM_MEMBER) == 20_000
    assert fee(5000, 100, buy=True, **TAKER, precision=DIRECT_MEMBER) == 17_500
    assert fee(5000, 100, buy=False, **TAKER, precision=FCM_MEMBER) == 20_000


@pytest.mark.parametrize("price, count, precision, expected", [
    (5500, 170, FCM_MEMBER, 35_000),  # fractional size: $0.035, not ceil(model fee) = $0.03
    (95, 100, FCM_MEMBER, 10_500),  # sub-penny price: principal misalignment is charged
    (5555, 1, DIRECT_MEMBER, 245),  # 0.01 contract, direct member
])
def test_rounding_includes_principal_misalignment(price, count, precision, expected):
    assert fee(price, count, buy=True, **TAKER, precision=precision) == expected


def test_maker_fees_depend_on_series_fee_type():
    assert fee(5000, 10_000, buy=True, **TAKER, maker=True, precision=FCM_MEMBER) == 0
    assert fee(5000, 10_000, buy=True, **MAKER_SERIES, maker=True,
               precision=FCM_MEMBER) == 440_000  # $0.4375 → $0.44
    combo = FeeTerms.from_series("quadratic_with_combo_maker_fees", 1, "balance")
    assert fee(5000, 10_000, buy=True, terms=combo, maker=True, precision=FCM_MEMBER) == 880_000
    # Exact $20.56000000000275 must round up; floats would give $20.56.
    assert fee(1369, 994_307, buy=False, **MAKER_SERIES, maker=True,
               precision=FCM_MEMBER) == reference(1369, 994_307, buy=False,
                                                  precision=FCM_MEMBER, rate=Fraction(7, 400))


def test_vectorized_matches_reference():
    rng = np.random.default_rng(0)
    prices, counts = rng.integers(0, 10_001, 2_000), rng.integers(0, 10**7, 2_000)
    buys = rng.integers(0, 2, 2_000).astype(bool)
    terms = FeeTerms.from_series("quadratic", "1.5", "balance")
    for precision in (DIRECT_MEMBER, FCM_MEMBER):
        out = fee(prices, counts, buy=buys, terms=terms, precision=precision)
        for p, c, b, f in zip(prices, counts, buys, out, strict=True):
            assert f == reference(int(p), int(c), buy=bool(b), precision=precision, mult="1.5")


def test_huge_counts_stay_exact():
    count = 10**14
    assert fee(5000, count, buy=True, **TAKER, precision=FCM_MEMBER) == reference(
        5000, count, buy=True, precision=FCM_MEMBER)


@pytest.mark.parametrize("price, count", [(5600.5, 100), (10_001, 100), (-1, 100), (5000, -100)])
def test_bad_inputs_rejected(price, count):
    with pytest.raises((ValueError, TypeError)):
        fee(price, count, buy=True, **TAKER, precision=FCM_MEMBER)


def test_bad_series_parameters_rejected():
    with pytest.raises(ValueError):
        FeeTerms.from_series("flat", 1, "balance")
    with pytest.raises(ValueError):
        FeeTerms.from_series("quadratic", -1, "balance")


def test_waived_series_still_pay_balance_rounding():
    zero = {"terms": FeeTerms.from_series("quadratic", "0", "balance")}
    assert fee(5000, 100, buy=True, **zero, precision=FCM_MEMBER) == 0  # $0.50 is on the grid
    assert fee(550, 100, buy=True, **zero, precision=FCM_MEMBER) == 5_000  # $0.055 → $0.06
    with pytest.raises(TypeError):
        fee(5000, 100, buy=True)  # terms and precision are required
    for bad in (0, -100, 0.01):
        with pytest.raises(ValueError):
            fee(550, 100, buy=True, **TAKER, precision=bad)


def test_cent_rounding_regime_matches_the_old_schedules():
    old = FeeTerms(Fraction(14, 100), Fraction(0), Fraction(0), "cent")
    assert fee(5500, 100, buy=True, terms=old, precision=FCM_MEMBER) == 40_000  # PDF: $0.04
    assert fee(5000, 10_000, buy=True, terms=old, precision=FCM_MEMBER) == 3_500_000  # $3.50
    flat = FeeTerms(Fraction(7, 100), Fraction(0), Fraction(25, 10_000), "cent")
    assert fee(5000, 500, buy=True, terms=flat, maker=True, precision=FCM_MEMBER) == 20_000
    # Cent rounding ignores principal alignment: $0.055 x 1 pays ceil($0.00364) = 1 cent.
    cent = FeeTerms(Fraction(7, 100), Fraction(0), Fraction(0), "cent")
    assert fee(550, 100, buy=True, terms=cent, precision=FCM_MEMBER) == 10_000
