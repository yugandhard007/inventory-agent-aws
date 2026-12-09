"""SQLite access. The database file lives on a persistent volume (EFS on AWS,
a named volume locally); the schema and seed CSVs ship inside the image."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.getenv("DB_PATH", str(ROOT / "data" / "inventory.db"))
SCHEMA_PATH = ROOT / "db" / "schema.sql"
SEED_DIR = Path(os.getenv("SEED_DIR", str(ROOT / "data")))


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    Path(DB_PATH).resolve().parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(SCHEMA_PATH.read_text())


def _read_csv(name: str) -> list[dict]:
    with open(SEED_DIR / name, newline="") as f:
        return list(csv.DictReader(f))


def seed_if_empty() -> bool:
    """Load the committed CSVs once. Later edits via the API survive restarts."""
    with _connect() as conn:
        if conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0]:
            return False
        skus = _read_csv("skus.csv")
        conn.executemany(
            "INSERT INTO skus VALUES (:sku_id, :name, :category, :supplier_id, :lead_time_mean,"
            " :lead_time_std, :unit_cost, :order_cost, :holding_rate, :moq)",
            skus,
        )
        conn.executemany(
            "INSERT INTO stock (sku_id, on_hand, on_order) VALUES (:sku_id, :on_hand, :on_order)",
            _read_csv("stock_snapshot.csv"),
        )
        conn.executemany(
            "INSERT INTO demand_history VALUES (:date, :sku_id, :units_sold)",
            _read_csv("demand_history.csv"),
        )
    return True


def get_sku(sku_id: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT s.*, st.on_hand, st.on_order FROM skus s LEFT JOIN stock st USING (sku_id)"
            " WHERE s.sku_id = ?",
            (sku_id.upper(),),
        ).fetchone()
    return dict(row) if row else None


def list_skus() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT s.*, st.on_hand, st.on_order FROM skus s LEFT JOIN stock st USING (sku_id) ORDER BY s.sku_id"
        ).fetchall()
    return [dict(r) for r in rows]


def demand_series(sku_id: str, window_days: int) -> list[int]:
    """Last `window_days` of daily sales, oldest first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT units_sold FROM demand_history WHERE sku_id = ? ORDER BY date DESC LIMIT ?",
            (sku_id.upper(), int(window_days)),
        ).fetchall()
    return [r[0] for r in reversed(rows)]


def set_stock(sku_id: str, on_hand: int, on_order: int = 0) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO stock (sku_id, on_hand, on_order) VALUES (?, ?, ?)"
            " ON CONFLICT(sku_id) DO UPDATE SET on_hand = excluded.on_hand,"
            " on_order = excluded.on_order, updated_at = datetime('now')",
            (sku_id.upper(), int(on_hand), int(on_order)),
        )


def log_session(session_id: str, user_query: str, agent_response: str, sku_ref: Optional[str] = None,
                model: str | None = None, latency_ms: int | None = None, prompt_tokens: int | None = None,
                completion_tokens: int | None = None, tool_calls: list[str] | None = None) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, user_query, agent_response, sku_ref, model, latency_ms,"
            " prompt_tokens, completion_tokens, tool_calls) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, user_query, agent_response, sku_ref, model, latency_ms, prompt_tokens,
             completion_tokens, json.dumps(tool_calls or [])),
        )


def usage_summary() -> dict:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT latency_ms, prompt_tokens, completion_tokens FROM sessions WHERE latency_ms IS NOT NULL"
        ).fetchall()
    lat = sorted(r[0] for r in rows)
    if not lat:
        return {"requests": 0}
    pct = lambda p: lat[min(len(lat) - 1, int(round(p * (len(lat) - 1))))]
    return {
        "requests": len(lat),
        "latency_ms_p50": pct(0.5),
        "latency_ms_p95": pct(0.95),
        "avg_prompt_tokens": round(sum(r[1] or 0 for r in rows) / len(rows), 1),
        "avg_completion_tokens": round(sum(r[2] or 0 for r in rows) / len(rows), 1),
    }
