import math

import planning
import pytest


def test_safety_stock_demand_noise_only():
    # z(0.95)=1.645, sqrt(L)*sigma_d = sqrt(9)*10 = 30
    assert planning.safety_stock(20, 10, 9, 0, 0.95) == pytest.approx(1.6449 * 30, rel=1e-3)


def test_safety_stock_adds_lead_time_noise():
    base = planning.safety_stock(20, 10, 9, 0, 0.95)
    assert planning.safety_stock(20, 10, 9, 2, 0.95) > base


def test_eoq_textbook_value():
    # D=1200/yr, S=100, H=0.25*24=6 -> sqrt(2*1200*100/6)=200
    assert planning.eoq(1200, 100, 24, 0.25) == pytest.approx(200)


def test_eoq_zero_when_no_demand():
    assert planning.eoq(0, 100, 24, 0.25) == 0


def test_plan_reorders_below_reorder_point_and_respects_moq():
    p = planning.reorder_plan(on_hand=50, on_order=0, mean_d=10, std_d=3, lt_mean=7, lt_std=1,
                              unit_cost=5, order_cost=50, moq=24)
    assert p.reorder_now
    assert p.order_qty % 24 == 0
    assert p.order_qty + 50 > p.reorder_point


def test_plan_counts_stock_on_order():
    kwargs = dict(mean_d=10, std_d=3, lt_mean=7, lt_std=1, unit_cost=5, order_cost=50)
    assert planning.reorder_plan(on_hand=50, on_order=0, **kwargs).reorder_now
    assert not planning.reorder_plan(on_hand=50, on_order=500, **kwargs).reorder_now


def test_higher_service_level_raises_reorder_point():
    kw = dict(on_hand=0, on_order=0, mean_d=10, std_d=4, lt_mean=7, lt_std=1, unit_cost=5, order_cost=50)
    assert planning.reorder_plan(service_level=0.98, **kw).reorder_point > \
        planning.reorder_plan(service_level=0.90, **kw).reorder_point


@pytest.mark.parametrize("sl", [0.3, 1.0, 1.5])
def test_invalid_service_level(sl):
    with pytest.raises(ValueError):
        planning.z_for(sl)


def test_demand_stats():
    s = planning.demand_stats([0, 0, 10, 10])
    assert s.mean_daily == 5 and s.zero_days_pct == 50 and math.isclose(s.std_daily, 5)
    assert s.trend_pct == 0 or s.trend_pct > 0


def test_template_rule_matches_original_behaviour():
    assert planning.baseline_plan(on_hand=40, mean_d=8, lt_mean=5, safety_units=15) == (True, 55)
    assert planning.baseline_plan(on_hand=100, mean_d=8, lt_mean=5, safety_units=15) == (False, 0)
