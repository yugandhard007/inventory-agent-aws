"""Back-test reorder policies on the demand history.

Simulates the last 365 days day by day for every SKU. Each day: receive due orders,
serve demand from stock (unmet demand is lost), then review the stock and maybe order.
Policy parameters are re-estimated every day from the trailing 90 days only, exactly
as the live agent would see them, so there is no look-ahead.

Policies compared (same demand and same supplier lead-time draws for all):
  A  template rule        reorder point = d*L + 2 days of demand; looks at on-hand only
  B  template, fixed      same rule, but counts stock already on order
  C  (s,Q) this repo      variability-aware safety stock + EOQ, at 90/95/98 % service

Usage:  python evals/backtest.py            (writes evals/results/ and docs/assets/)
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
import planning  # noqa: E402

TEST_DAYS, WINDOW, SEED = 365, 90, 11
OUT = ROOT / "evals" / "results"


def simulate(demand: np.ndarray, sku: pd.Series, lead_draws: np.ndarray, policy: str,
             service_level: float = 0.95) -> dict:
    n = len(demand)
    start = n - TEST_DAYS
    init_mean = demand[start - WINDOW:start].mean()
    on_hand = int(round(init_mean * (sku.lead_time_mean + 14)))   # same opening stock for every policy
    pipeline: list[tuple[int, int]] = []                            # (arrival_day, qty)
    served = lost = orders = stockout_days = 0
    holding_units = 0.0
    k = 0
    for t in range(start, n):
        arrived = sum(q for d, q in pipeline if d == t)
        pipeline = [(d, q) for d, q in pipeline if d != t]
        on_hand += arrived
        dem = int(demand[t])
        sold = min(on_hand, dem)
        served += sold
        lost += dem - sold
        stockout_days += dem > sold
        on_hand -= sold
        holding_units += on_hand

        hist = demand[t - WINDOW + 1:t + 1]
        mean_d, std_d = float(hist.mean()), float(hist.std())
        on_order = sum(q for _, q in pipeline)
        if policy == "A":
            reorder, qty = planning.baseline_plan(on_hand=on_hand, mean_d=mean_d, lt_mean=sku.lead_time_mean,
                                                  safety_units=int(round(2 * mean_d)))
        elif policy == "B":
            reorder, qty = planning.baseline_plan(on_hand=on_hand + on_order, mean_d=mean_d,
                                                  lt_mean=sku.lead_time_mean, safety_units=int(round(2 * mean_d)))
        else:
            plan = planning.reorder_plan(on_hand=on_hand, on_order=on_order, mean_d=mean_d, std_d=std_d,
                                         lt_mean=sku.lead_time_mean, lt_std=sku.lead_time_std,
                                         unit_cost=sku.unit_cost, order_cost=sku.order_cost,
                                         holding_rate=sku.holding_rate, moq=sku.moq,
                                         service_level=service_level)
            reorder, qty = plan.reorder_now, plan.order_qty
        if reorder and qty > 0:
            lt = int(lead_draws[k % len(lead_draws)])
            k += 1
            pipeline.append((t + lt, int(qty)))
            orders += 1

    total = served + lost
    daily_hold_cost = sku.unit_cost * sku.holding_rate / 365
    return {
        "fill_rate": served / total if total else 1.0,
        "stockout_days": stockout_days,
        "lost_units": lost,
        "orders": orders,
        "avg_on_hand_value": holding_units / TEST_DAYS * sku.unit_cost,
        "holding_cost": holding_units * daily_hold_cost,
        "ordering_cost": orders * sku.order_cost,
        "lost_sales_value": lost * sku.unit_cost,
    }


def main() -> None:
    skus = pd.read_csv(ROOT / "data" / "skus.csv")
    hist = pd.read_csv(ROOT / "data" / "demand_history.csv")
    wide = hist.pivot(index="date", columns="sku_id", values="units_sold").sort_index()
    rng = np.random.default_rng(SEED)
    policies = [("A", 0.95, "A: template rule"), ("B", 0.95, "B: template + on-order fix"),
                ("C", 0.90, "C: (s,Q) 90%"), ("C", 0.95, "C: (s,Q) 95%"), ("C", 0.98, "C: (s,Q) 98%")]
    rows = []
    for sku in skus.itertuples(index=False):
        sku = pd.Series(sku._asdict())
        draws = np.clip(np.round(rng.normal(sku.lead_time_mean, sku.lead_time_std, 400)), 1, None)
        demand = wide[sku.sku_id].to_numpy()
        for code, sl, label in policies:
            r = simulate(demand, sku, draws, code, sl)
            rows.append({"sku_id": sku.sku_id, "category": sku.category, "policy": label, **r})
    df = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT / "backtest_by_sku.csv", index=False)

    agg = df.groupby("policy", sort=False).agg(
        fill_rate_mean=("fill_rate", "mean"),
        fill_rate_p10=("fill_rate", lambda s: s.quantile(0.10)),
        stockout_days=("stockout_days", "sum"),
        orders=("orders", "sum"),
        avg_inventory_value=("avg_on_hand_value", "sum"),
        holding_cost=("holding_cost", "sum"),
        ordering_cost=("ordering_cost", "sum"),
        lost_sales_value=("lost_sales_value", "sum"),
    )
    agg["holding_plus_ordering"] = agg.holding_cost + agg.ordering_cost
    agg.round(3).to_csv(OUT / "backtest_summary.csv")
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(agg.round(3))
    plot(df, agg)


def plot(df: pd.DataFrame, agg: pd.DataFrame) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"A: template rule": "#9aa0a6", "B: template + on-order fix": "#5f6368",
              "C: (s,Q) 90%": "#a8c7fa", "C: (s,Q) 95%": "#1a73e8", "C: (s,Q) 98%": "#0b3d91"}
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    for pol, r in agg.iterrows():
        ax.scatter(r.avg_inventory_value / 1000, r.fill_rate_mean * 100, s=90, color=colors[pol], zorder=3)
        ax.annotate(pol, (r.avg_inventory_value / 1000, r.fill_rate_mean * 100), textcoords="offset points",
                    xytext=(8, -4), fontsize=9)
    ax.set_xlim(0, agg.avg_inventory_value.max() / 1000 * 1.45)
    ax.set_xlabel("Average inventory held, all SKUs (thousand $)")
    ax.set_ylabel("Mean fill rate (%)")
    ax.set_title("Service vs capital tied up (365-day back-test)")
    ax.grid(alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)

    ax = axes[1]
    order = list(agg.index)
    data = [df[df.policy == p].fill_rate * 100 for p in order]
    bp = ax.boxplot(data, orientation="horizontal", patch_artist=True, widths=0.6)
    for patch, p in zip(bp["boxes"], order, strict=True):
        patch.set_facecolor(colors[p])
    ax.set_yticks(range(1, len(order) + 1), order, fontsize=9)
    ax.set_xlabel("Fill rate per SKU (%)")
    ax.set_title("Spread across 40 SKUs")
    ax.grid(axis="x", alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    assets = ROOT / "docs" / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    fig.savefig(assets / "backtest.png", dpi=150)


if __name__ == "__main__":
    main()
