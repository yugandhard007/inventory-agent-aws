"""Evaluate the agent end to end on evals/agent_cases.jsonl.

For every case the expected answer is computed from the tools themselves, so the
score checks that the agent (1) picked the right tool and (2) reported the tool's
decision and numbers faithfully, rather than inventing its own.

  python evals/run_agent_evals.py                 # real model, needs OPENAI_API_KEY
  python evals/run_agent_evals.py --fake          # scripted model, checks the harness only (CI)
  python evals/run_agent_evals.py --rescore FILE  # re-grade saved answers without calling a model

Writes evals/results/agent_eval_<model>.jsonl (every answer, for manual review) and
prints a summary: tool accuracy, answer accuracy, latency p50/p95, tokens and cost per query.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("DB_PATH", str(ROOT / "evals" / "results" / "eval.db"))

import agent  # noqa: E402
import db_client  # noqa: E402
import tools  # noqa: E402

NO_REORDER = ("no reorder", "don't order", "do not order", "not need", "no need", "don't need", "do not need", "not required",
              "no immediate", "above the reorder point", "above its reorder point", "not yet", "hold off",
              "no order", "not necessary", "doesn't need", "does not need", "no action")
NOT_FOUND = ("not found", "no record", "doesn't exist", "does not exist", "couldn't find", "could not find",
             "no sku", "unable to find", "isn't in", "is not in", "no data")


def numbers_in(text: str) -> list[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", text)]


def has_number(text: str, target: float, rel: float = 0.02, abs_tol: float = 1.0) -> bool:
    return any(abs(n - target) <= max(abs_tol, rel * abs(target)) for n in numbers_in(text))


def expected(case: dict) -> dict:
    k = case["kind"]
    if k == "reorder_decision":
        return tools.recommend_reorder(case["sku_id"], case["service_level"])
    if k == "at_risk":
        return tools.list_at_risk_skus(limit=10, category=case.get("category"))
    if k == "demand":
        return tools.get_demand_stats(case["sku_id"], case["window_days"])
    if k == "manual":
        return tools.calculate_reorder_manual(**case["args"])
    return {}


def score(case: dict, truth: dict, answer: str, called: list[str]) -> tuple[bool, bool, str]:
    a = answer.lower()
    k = case["kind"]
    tool_ok = case["expect_tool"] in called or (k == "not_found" and bool(called))
    if k in ("reorder_decision", "manual"):
        if truth["reorder_now"]:
            ok = has_number(answer, truth["order_qty"])
            why = f"expected reorder of {truth['order_qty']}"
        else:
            ok = any(p in a for p in NO_REORDER)
            why = "expected no reorder"
    elif k == "at_risk":
        top = [i["sku_id"].lower() for i in truth["items"][: case["top_k"]]]
        ok = all(s in a for s in top)
        why = f"expected top {case['top_k']}: {top}"
    elif k == "demand":
        ok = has_number(answer, truth["mean_daily"], rel=0.03, abs_tol=0.1)
        why = f"expected mean {truth['mean_daily']}"
    else:
        ok = any(p in a for p in NOT_FOUND)
        why = "expected a not-found reply"
    return tool_ok, ok, why


class FakeClient:
    """Scripted stand-in for the OpenAI client: routes by keywords, then echoes the
    tool output. It tests the loop, logging and scoring, not model quality."""

    def __init__(self):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    @staticmethod
    def _msg(content=None, tool_calls=None):
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content,
                                                                                tool_calls=tool_calls))],
                               usage=usage)

    def _create(self, model, messages, tools, **_kwargs):  # noqa: ARG002
        last = messages[-1]
        if last["role"] == "tool":
            out = json.loads(last["content"])
            if "error" in out:
                return self._msg("That SKU was not found.")
            if "items" in out:
                return self._msg("Reorder: " + ", ".join(i["sku_id"] for i in out["items"]))
            if "mean_daily" in out:
                return self._msg(f"Average {out['mean_daily']} units/day.")
            if out.get("reorder_now"):
                return self._msg(f"Reorder {out['order_qty']} units.")
            return self._msg("No reorder needed yet.")
        q = last["content"]
        sku = re.search(r"sku\s?-?(\d{3})", q, re.I)
        m_nf = re.search(r"(SKU\d{3}|[A-Z]{3}-\d{3})", q, re.I)
        nums = numbers_in(q)
        if re.search(r"which|most urgent|anything|need to be reordered", q, re.I):
            cat = next((c for c in ("beverages", "personal care") if c in q.lower()), None)
            name, args = "list_at_risk_skus", ({"category": cat.replace(" ", "_")} if cat else {})
        elif re.search(r"average|per day on average|daily sales|demand for", q, re.I) and not q.startswith("I have"):
            wd = next((int(n) for n in nums if n in (30, 60, 90)), 90)
            name, args = "get_demand_stats", {"sku_id": (f"SKU{sku.group(1)}" if sku else m_nf.group(1)), "window_days": wd}
        elif sku or (m_nf and "SKU" in q.upper()):
            sl = 0.98 if "98%" in q else 0.90 if "90%" in q else 0.95
            name, args = "recommend_reorder", {"sku_id": f"SKU{sku.group(1)}" if sku else m_nf.group(1), "service_level": sl}
        else:
            inv, dem, lt = [n for n in nums][:3]
            name, args = "calculate_reorder_manual", {"current_inventory": int(inv), "avg_daily_demand": dem, "lead_time_days": lt}
        tc = SimpleNamespace(id="call_1", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
        return self._msg(None, [tc])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true", help="scripted model, no API calls")
    ap.add_argument("--model", default=os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    ap.add_argument("--price-in", type=float, default=0.15, help="USD per 1M input tokens (check current pricing)")
    ap.add_argument("--rescore", help="re-grade a saved agent_eval_*.jsonl without calling a model")
    ap.add_argument("--price-out", type=float, default=0.60, help="USD per 1M output tokens (check current pricing)")
    args = ap.parse_args()

    Path(os.environ["DB_PATH"]).parent.mkdir(parents=True, exist_ok=True)
    db_client.init_db()
    db_client.seed_if_empty()
    if args.rescore:
        cases = {json.loads(x)["id"]: json.loads(x) for x in (ROOT / "evals" / "agent_cases.jsonl").read_text().splitlines() if x}
        saved = [json.loads(x) for x in Path(args.rescore).read_text().splitlines() if x]
        ok = 0
        for r in saved:
            c = cases[r["id"]]
            t, a, why = score(c, expected(c), r["answer"], r["tools"])
            ok += t and a
            if not (t and a):
                print(f"FAIL {r['id']}: {why}")
        print(f"rescored end-to-end pass: {ok}/{len(saved)}")
        return 0
    client = FakeClient() if args.fake else None
    model = "fake" if args.fake else args.model

    cases = [json.loads(line) for line in (ROOT / "evals" / "agent_cases.jsonl").read_text().splitlines() if line]
    rows = []
    for c in cases:
        truth = expected(c)
        res = agent.run(c["query"], client=client, model=model)
        tool_ok, ans_ok, why = score(c, truth, res.answer, res.tool_names)
        rows.append({"id": c["id"], "kind": c["kind"], "query": c["query"], "tools": res.tool_names,
                     "tool_ok": tool_ok, "answer_ok": ans_ok, "check": why, "answer": res.answer,
                     "latency_ms": res.latency_ms, "prompt_tokens": res.prompt_tokens,
                     "completion_tokens": res.completion_tokens})
        print(f"{'PASS' if tool_ok and ans_ok else 'FAIL'}  {c['id']:<14} tools={res.tool_names}  {res.latency_ms} ms")

    out = ROOT / "evals" / "results" / f"agent_eval_{model}.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))

    n = len(rows)
    lat = sorted(r["latency_ms"] for r in rows)
    p = lambda q: lat[min(n - 1, int(round(q * (n - 1))))]
    pin = statistics.fmean(r["prompt_tokens"] for r in rows)
    pout = statistics.fmean(r["completion_tokens"] for r in rows)
    summary = {
        "model": model, "cases": n,
        "tool_accuracy": round(sum(r["tool_ok"] for r in rows) / n, 3),
        "answer_accuracy": round(sum(r["answer_ok"] for r in rows) / n, 3),
        "end_to_end_pass": round(sum(r["tool_ok"] and r["answer_ok"] for r in rows) / n, 3),
        "latency_ms_p50": p(0.5), "latency_ms_p95": p(0.95),
        "avg_prompt_tokens": round(pin), "avg_completion_tokens": round(pout),
        "est_cost_per_1k_queries_usd": round((pin * args.price_in + pout * args.price_out) / 1e6 * 1000, 2),
    }
    by_kind = {}
    for r in rows:
        by_kind.setdefault(r["kind"], []).append(r["tool_ok"] and r["answer_ok"])
    summary["pass_by_kind"] = {k: f"{sum(v)}/{len(v)}" for k, v in by_kind.items()}
    (ROOT / "evals" / "results" / f"agent_eval_{model}_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
