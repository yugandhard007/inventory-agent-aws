"""Generate a reproducible demand history for the inventory planning agent.

The catalogue is synthetic but shaped like a mid-sized consumer-goods distributor:
40 SKUs across 5 categories, 3 years of daily unit sales with trend, weekly and
yearly seasonality, promotion spikes, and a few slow-moving intermittent items.
Each SKU has a supplier with a mean and variable lead time, and unit, ordering
and holding costs, so reorder policies can be compared in money, not just units.

Outputs (committed to the repo so every run and test sees the same data):
  data/skus.csv            SKU master data, supplier lead times, costs
  data/demand_history.csv  date, sku_id, units_sold
  data/stock_snapshot.csv  on-hand and on-order units on the last day ("today")

Usage:  python data/generate_demand.py [--seed 7]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

OUT_DIR = Path(__file__).resolve().parent
START, DAYS = "2023-01-01", 3 * 365

CATEGORIES = {
    # name: (base daily demand range, unit cost range, yearly seasonality amplitude, peak day of year)
    "beverages": ((20, 90), (0.6, 2.5), 0.35, 200),       # summer peak
    "snacks": ((15, 70), (0.8, 3.0), 0.15, 330),          # festive peak
    "personal_care": ((5, 30), (2.0, 9.0), 0.08, 1),
    "home_cleaning": ((4, 25), (1.5, 7.0), 0.10, 90),     # spring cleaning
    "electronics_acc": ((0.3, 4), (6.0, 40.0), 0.30, 330),  # slow movers, festive peak
}


def make_catalogue(rng: np.random.Generator) -> pd.DataFrame:
    rows, n = [], 0
    for cat, ((lo, hi), (clo, chi), _, _) in CATEGORIES.items():
        for _ in range(8):
            n += 1
            lt_mean = int(rng.choice([3, 5, 7, 10, 14, 21]))
            rows.append({
                "sku_id": f"SKU{n:03d}",
                "name": f"{cat.replace('_', ' ').title()} item {n:03d}",
                "category": cat,
                "base_demand": round(float(rng.uniform(lo, hi)), 2),
                "trend_per_year": round(float(rng.normal(0.05, 0.12)), 3),
                "supplier_id": f"SUP{int(rng.integers(1, 9)):02d}",
                "lead_time_mean": lt_mean,
                "lead_time_std": round(lt_mean * float(rng.uniform(0.1, 0.35)), 2),
                "unit_cost": round(float(rng.uniform(clo, chi)), 2),
                "order_cost": float(rng.choice([25, 40, 60, 80])),
                "holding_rate": 0.25,            # annual holding cost as a share of unit cost
                "moq": int(rng.choice([1, 12, 24, 48])) if cat != "electronics_acc" else 1,
            })
    return pd.DataFrame(rows)


def make_demand(cat_df: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    dates = pd.date_range(START, periods=DAYS, freq="D")
    doy = dates.dayofyear.to_numpy()
    dow = dates.dayofweek.to_numpy()
    t_years = np.arange(DAYS) / 365.0
    weekly = np.array([0.9, 0.92, 0.95, 1.0, 1.12, 1.25, 1.06])[dow]
    frames = []
    for row in cat_df.itertuples():
        _, _, amp, peak = CATEGORIES[row.category]
        yearly = 1 + amp * np.cos(2 * np.pi * (doy - peak) / 365.0)
        trend = (1 + row.trend_per_year) ** t_years
        promo = np.ones(DAYS)
        for start in rng.choice(DAYS - 7, size=int(rng.integers(3, 9)), replace=False):
            promo[start:start + int(rng.integers(3, 8))] *= rng.uniform(1.6, 2.6)
        mu = row.base_demand * yearly * trend * weekly * promo
        # negative binomial: overdispersed counts; low means become intermittent
        dispersion = 4.0 if row.base_demand > 3 else 0.8
        p = dispersion / (dispersion + mu)
        units = rng.negative_binomial(dispersion, p)
        frames.append(pd.DataFrame({"date": dates.date, "sku_id": row.sku_id, "units_sold": units}))
    return pd.concat(frames, ignore_index=True)


def make_stock(demand: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    """Current stock: between 2 and 45 days of recent demand, so some SKUs need a reorder."""
    recent = demand[demand.date >= demand.date.max() - pd.Timedelta(days=89)]
    mean90 = recent.groupby("sku_id").units_sold.mean()
    rows = []
    for sku, m in mean90.items():
        days = float(rng.uniform(2, 45))
        on_order = int(round(m * float(rng.uniform(5, 15)))) if rng.random() < 0.2 else 0
        rows.append({"sku_id": sku, "on_hand": int(round(m * days)), "on_order": on_order})
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    cat = make_catalogue(rng)
    demand = make_demand(cat, rng)
    demand["date"] = pd.to_datetime(demand["date"])
    stock = make_stock(demand, rng)
    demand["date"] = demand["date"].dt.date
    cat.drop(columns=["base_demand", "trend_per_year"]).to_csv(OUT_DIR / "skus.csv", index=False)
    demand.to_csv(OUT_DIR / "demand_history.csv", index=False)
    stock.to_csv(OUT_DIR / "stock_snapshot.csv", index=False)
    print(f"{len(cat)} SKUs, {len(demand):,} demand rows, {demand.date.min()} to {demand.date.max()}")


if __name__ == "__main__":
    main()
