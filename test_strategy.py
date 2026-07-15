#!/usr/bin/env python3
"""בדיקות יחידה למתמטיקת הגידור — טהורות, ללא רשת."""
from __future__ import annotations

from strategy import compute_hedge_plan


def approx(a: float, b: float, tol: float = 0.5) -> bool:
    return abs(a - b) <= tol


def test_classic_hedge():
    # $100 ב-0.25 → 400 מניות; גידור ב-Yes=0.75, No=0.25, ratio=0.4
    orders, bd = compute_hedge_plan(
        shares_held=400.0, principal=100.0, yes_price=0.75,
        no_price=0.25, hedge_ratio=0.40, tick_size=0.01,
    )
    assert approx(bd["shares_to_recover"], 133.33), bd
    assert approx(bd["free_shares"], 266.67), bd
    assert approx(bd["total_yes_to_sell"], 240.0), bd
    assert approx(bd["no_shares"], 320.0), bd
    assert approx(bd["remaining_free_yes"], 160.0), bd
    assert approx(bd["cash_recovered"], 100.0), bd
    # רווח חיובי בשני התרחישים
    assert bd["profit_if_yes_wins"] > 0 and bd["profit_if_yes_crashes"] > 0, bd
    # שתי פקודות: מכירת Yes + קניית No
    assert len(orders) == 2, orders
    assert orders[0].token_key == "yes" and orders[0].side == "SELL"
    assert orders[1].token_key == "no" and orders[1].side == "BUY"
    print("✅ test_classic_hedge")


def test_recover_only_when_price_barely_above():
    # מחיר בדיוק מספיק להחזיר קרן, כמעט בלי מניות חינמיות
    orders, bd = compute_hedge_plan(
        shares_held=105.0, principal=100.0, yes_price=0.98,
        no_price=0.02, hedge_ratio=0.40, tick_size=0.01,
    )
    assert bd["shares_to_recover"] <= 105.0, bd
    assert bd["free_shares"] >= 0, bd
    print("✅ test_recover_only_when_price_barely_above")


def test_no_price_zero_skips_no_buy():
    # אם No חסר מחיר — לא קונים No, רק מחזירים קרן ומוכרים חלק
    orders, bd = compute_hedge_plan(
        shares_held=400.0, principal=100.0, yes_price=0.80,
        no_price=0.0, hedge_ratio=0.40, tick_size=0.01,
    )
    assert bd["no_shares"] == 0.0, bd
    assert all(o.token_key != "no" for o in orders), orders
    print("✅ test_no_price_zero_skips_no_buy")


def test_never_sells_more_than_held():
    orders, bd = compute_hedge_plan(
        shares_held=50.0, principal=100.0, yes_price=0.60,
        no_price=0.40, hedge_ratio=0.40, tick_size=0.01,
    )
    assert bd["total_yes_to_sell"] <= 50.0, bd
    print("✅ test_never_sells_more_than_held")


if __name__ == "__main__":
    test_classic_hedge()
    test_recover_only_when_price_barely_above()
    test_no_price_zero_skips_no_buy()
    test_never_sells_more_than_held()
    print("\nכל הבדיקות עברו ✅")
