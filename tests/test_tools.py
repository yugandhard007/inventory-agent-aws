import tools


def test_unknown_sku_returns_error_not_exception():
    assert "error" in tools.recommend_reorder("SKU999")
    assert "error" in tools.get_demand_stats("nope")


def test_recommend_reorder_is_consistent():
    r = tools.recommend_reorder("SKU014")
    assert r["reorder_now"] == (r["inventory_position"] <= r["reorder_point"])
    assert r["order_value"] == round(r["order_qty"] * tools.get_sku("SKU014")["unit_cost"], 2)


def test_at_risk_sorted_by_urgency_and_all_need_reorder():
    items = tools.list_at_risk_skus(limit=50)["items"]
    assert items, "seed data should contain SKUs below their reorder point"
    gaps = [i["days_of_cover"] - i["lead_time_mean"] for i in items]
    assert gaps == sorted(gaps)
    assert all(i["order_qty"] > 0 for i in items)


def test_category_filter():
    out = tools.list_at_risk_skus(category="beverages", limit=50)
    assert all(tools.get_sku(i["sku_id"])["category"] == "beverages" for i in out["items"])


def test_manual_without_costs_has_no_eoq():
    out = tools.calculate_reorder_manual(30, 10, 7)
    assert out["eoq"] is None and out["reorder_now"] and out["order_qty"] > 0


def test_call_rejects_bad_arguments():
    assert "error" in tools.call("recommend_reorder", {"wrong": 1})
    assert "error" in tools.call("drop_tables", {})
