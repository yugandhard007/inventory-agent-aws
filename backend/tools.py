"""Tools the agent can call. Each returns plain JSON-serialisable data; all numbers
come from the database and planning.py, never from the language model."""
from __future__ import annotations

from typing import Any, Callable

import db_client
import planning

DEFAULT_WINDOW = 90


def _not_found(sku_id: str) -> dict:
    return {"error": f"SKU '{sku_id}' not found"}


def get_sku(sku_id: str) -> dict:
    row = db_client.get_sku(sku_id)
    return row if row else _not_found(sku_id)


def get_demand_stats(sku_id: str, window_days: int = DEFAULT_WINDOW) -> dict:
    if not db_client.get_sku(sku_id):
        return _not_found(sku_id)
    window_days = max(7, min(int(window_days), 730))
    stats = planning.demand_stats(db_client.demand_series(sku_id, window_days))
    return {"sku_id": sku_id.upper(), **stats.to_dict()}


def recommend_reorder(sku_id: str, service_level: float = 0.95, window_days: int = DEFAULT_WINDOW) -> dict:
    sku = db_client.get_sku(sku_id)
    if not sku:
        return _not_found(sku_id)
    stats = planning.demand_stats(db_client.demand_series(sku_id, window_days))
    plan = planning.reorder_plan(
        on_hand=sku["on_hand"] or 0,
        on_order=sku["on_order"] or 0,
        mean_d=stats.mean_daily,
        std_d=stats.std_daily,
        lt_mean=sku["lead_time_mean"],
        lt_std=sku["lead_time_std"],
        unit_cost=sku["unit_cost"],
        order_cost=sku["order_cost"],
        holding_rate=sku["holding_rate"],
        moq=sku["moq"],
        service_level=service_level,
    )
    return {"sku_id": sku["sku_id"], "name": sku["name"], "moq": sku["moq"],
            "order_value": round(plan.order_qty * sku["unit_cost"], 2), **plan.to_dict()}


def calculate_reorder_manual(current_inventory: int, avg_daily_demand: float, lead_time_days: float,
                             demand_std: float = 0.0, lead_time_std: float = 0.0,
                             service_level: float = 0.95, unit_cost: float = 0.0,
                             order_cost: float = 0.0) -> dict:
    """For what-if questions where the user supplies the numbers instead of a SKU."""
    plan = planning.reorder_plan(
        on_hand=current_inventory, on_order=0, mean_d=avg_daily_demand, std_d=demand_std,
        lt_mean=lead_time_days, lt_std=lead_time_std, unit_cost=unit_cost or 1.0,
        order_cost=order_cost, service_level=service_level,
    )
    out = plan.to_dict()
    if not (unit_cost and order_cost):
        # without costs there is no EOQ: order up to two lead times of cover
        out["eoq"] = None
        if plan.reorder_now:
            out["order_qty"] = planning.round_up(plan.reorder_point + avg_daily_demand * lead_time_days
                                                 - current_inventory, 1)
        out["note"] = "No cost data given, so order quantity tops up to reorder point plus one lead time of demand."
    return out


def list_at_risk_skus(service_level: float = 0.95, limit: int = 10, category: str | None = None) -> dict:
    """SKUs whose inventory position is at or below the reorder point, most urgent first."""
    at_risk = []
    for sku in db_client.list_skus():
        if category and sku["category"] != category:
            continue
        rec = recommend_reorder(sku["sku_id"], service_level)
        if rec["reorder_now"]:
            at_risk.append({k: rec[k] for k in ("sku_id", "name", "on_hand", "on_order", "reorder_point",
                                                 "days_of_cover", "lead_time_mean", "order_qty", "order_value")})
    at_risk.sort(key=lambda r: r["days_of_cover"] - r["lead_time_mean"])
    return {"count": len(at_risk), "items": at_risk[: max(1, int(limit))]}


REGISTRY: dict[str, Callable[..., Any]] = {
    "get_sku": get_sku,
    "get_demand_stats": get_demand_stats,
    "recommend_reorder": recommend_reorder,
    "calculate_reorder_manual": calculate_reorder_manual,
    "list_at_risk_skus": list_at_risk_skus,
}

_SL = {"type": "number", "description": "Target cycle service level, 0.5 to 0.999. Default 0.95."}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_sku",
        "description": "Master data and current stock for one SKU: name, category, supplier, lead time, costs, MOQ, on_hand, on_order.",
        "parameters": {"type": "object", "properties": {"sku_id": {"type": "string"}}, "required": ["sku_id"]}}},
    {"type": "function", "function": {
        "name": "get_demand_stats",
        "description": "Demand summary from daily sales history: mean, standard deviation, last-7-day mean, trend %, share of zero-sale days.",
        "parameters": {"type": "object", "properties": {
            "sku_id": {"type": "string"},
            "window_days": {"type": "integer", "description": "Days of history to use, 7 to 730. Default 90."}},
            "required": ["sku_id"]}}},
    {"type": "function", "function": {
        "name": "recommend_reorder",
        "description": "Reorder decision for one SKU from its own data: safety stock, reorder point, EOQ, whether to order now and how many units (MOQ-rounded), order value, days of cover.",
        "parameters": {"type": "object", "properties": {
            "sku_id": {"type": "string"}, "service_level": _SL,
            "window_days": {"type": "integer", "description": "Demand history window. Default 90."}},
            "required": ["sku_id"]}}},
    {"type": "function", "function": {
        "name": "calculate_reorder_manual",
        "description": "What-if reorder calculation when the user gives the numbers themselves rather than a SKU id.",
        "parameters": {"type": "object", "properties": {
            "current_inventory": {"type": "integer"}, "avg_daily_demand": {"type": "number"},
            "lead_time_days": {"type": "number"}, "demand_std": {"type": "number"},
            "lead_time_std": {"type": "number"}, "service_level": _SL,
            "unit_cost": {"type": "number"}, "order_cost": {"type": "number"}},
            "required": ["current_inventory", "avg_daily_demand", "lead_time_days"]}}},
    {"type": "function", "function": {
        "name": "list_at_risk_skus",
        "description": "All SKUs that need a reorder now, most urgent first (least days of cover relative to lead time).",
        "parameters": {"type": "object", "properties": {
            "service_level": _SL, "limit": {"type": "integer", "description": "Max items. Default 10."},
            "category": {"type": "string", "enum": ["beverages", "snacks", "personal_care", "home_cleaning", "electronics_acc"]}}}}},
]


def call(name: str, args: dict) -> Any:
    fn = REGISTRY.get(name)
    if fn is None:
        return {"error": f"unknown tool '{name}'"}
    try:
        return fn(**args)
    except (TypeError, ValueError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
