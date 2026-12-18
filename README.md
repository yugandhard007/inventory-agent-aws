# Inventory Planning Agent on AWS

An LLM agent that tells a planner **what to reorder, when, and how much**, backed by real inventory maths rather than the model's guesses. Chat UI on Gradio, FastAPI backend, OpenAI tool calling, SQLite on EFS, deployed to **AWS ECS Fargate** with CloudFormation and a GitHub Actions pipeline (OIDC, no stored AWS keys).

[Read the case study and watch the demo](https://yugandhard007.github.io/projects/inventory-agent-aws.html)

![Demo: at-risk SKUs, reorder decisions and what-if questions, answered live by Claude Haiku 5.5](docs/demo.gif)

[Watch the full demo video (MP4)](docs/demo.mp4) · At-risk SKUs, reorder decisions and what-if questions, answered live by Claude Haiku 5.5.

**Headline result (365-day back-test, 40 SKUs):** the agent's reorder policy keeps the same service as the simple rule it replaces (99.7 % vs 99.6 % fill rate) while holding **78 % less inventory** ($98k vs $448k) and cutting holding plus ordering cost by **77 %**.

![Back-test: service vs inventory held](docs/assets/backtest.png)

## How it works

```mermaid
flowchart LR
    U[Planner] -->|HTTP| ALB[Application Load Balancer]
    ALB --> FE[Gradio UI<br/>Fargate task :7860]
    FE -->|X-API-Key, private DNS| BE[FastAPI + agent loop<br/>Fargate task :8000]
    BE <-->|tool calls| LLM[(LLM via OpenAI-compatible API<br/>gpt-4o-mini or Claude)]
    BE --> T[Tools]
    T --> P[planning.py<br/>safety stock, ROP, EOQ]
    T --> DB[(SQLite on EFS<br/>SKUs, stock, 3 yrs demand,<br/>request log)]
    GH[GitHub Actions] -->|OIDC role| CFN[CloudFormation stack]
    CFN -.creates.-> ALB & FE & BE & DB
```

1. The planner asks a question ("Which beverages need ordering this week?").
2. The agent (`backend/agent.py`, a short explicit loop over the Chat Completions API) picks tools. **Every number in the answer comes from a tool**; the prompt forbids invented figures and the eval checks for it.
3. Tools (`backend/tools.py`) read SKU master data, stock and daily sales history from SQLite and call the planning maths.
4. Each request is logged with latency, tokens and the tools used; `GET /metrics` reports p50/p95 latency and average tokens.

### Agent tools

| Tool | Answers |
|---|---|
| `recommend_reorder(sku_id, service_level)` | Order now? How many (EOQ, rounded to supplier MOQ)? Order value, reorder point, days of cover |
| `list_at_risk_skus(category?)` | Everything below its reorder point, most urgent first |
| `get_demand_stats(sku_id, window_days)` | Mean, spread, last-7-day level, trend, share of zero-sale days |
| `get_sku(sku_id)` | Supplier, lead time, costs, MOQ, on hand, on order |
| `calculate_reorder_manual(...)` | What-if questions with the user's own numbers |

### The planning maths (`backend/planning.py`)

Continuous-review (s, Q) policy, re-estimated from the last 90 days of sales:

- **Safety stock** `SS = z · sqrt(L·σd² + d²·σL²)`: covers both demand noise and supplier lead-time noise, sized to a chosen service level.
- **Reorder point** `s = d·L + SS`, compared against the *inventory position* (on hand + on order).
- **Order quantity** `Q = EOQ = sqrt(2·D·S / H)`, rounded up to the supplier's minimum order quantity.

## Results

### Policy back-test (`evals/backtest.py`)

Day-by-day simulation of the final 365 days for all 40 SKUs, with lost sales on stock-outs and random supplier lead times. Parameters are re-estimated daily from the trailing 90 days only, so there is no look-ahead. All policies see identical demand and identical lead-time draws.

| Policy | Mean fill rate | Worst-10 % SKU fill rate | Stock-out days | Orders | Avg inventory held | Holding + ordering cost |
|---|---:|---:|---:|---:|---:|---:|
| A: starter rule (fixed 2-day buffer, ignores stock on order) | 99.6 % | 98.9 % | 46 | 1,400 | $448k | $186k |
| B: starter rule, on-order bug fixed | 95.0 % | 91.1 % | 676 | 1,563 | $35k | $92k |
| C: (s,Q) at 90 % service | 99.2 % | 97.5 % | 122 | 384 | $89k | $40k |
| **C: (s,Q) at 95 % service (default)** | **99.5 %** | **98.1 %** | **79** | **385** | **$93k** | **$41k** |
| C: (s,Q) at 98 % service | 99.7 % | 99.1 % | 47 | 391 | $98k | $43k |

What this shows: the starter rule only looked good because it ignored stock already on order, so it re-ordered every day during the lead time and buried the problem under $448k of stock. Fixing that bug alone exposes how thin a fixed buffer is (95 % fill, 676 stock-out days). Sizing safety stock from measured variability and ordering in economic batches gets both: high service and low capital. The service level is a dial the planner can turn (90 to 98 % above).

### Agent evaluation (`evals/run_agent_evals.py`)

26 cases across five question types (reorder decisions, at-risk lists, demand questions, what-ifs, unknown SKUs). The expected answer for each case is computed from the tools, so the score checks that the agent chose the right tool **and** reported its numbers faithfully. Every answer is saved for manual review.

| Model | Tool accuracy | Answer accuracy | Latency p50 / p95 | Tokens per query (in / out) | Cost per 1k queries |
|---|---:|---:|---:|---:|---:|
| claude-haiku-5-5 (via the OpenAI-compatible endpoint) | 26/26 (100 %) | 25/26 as run, 26/26 re-graded | 2.2 s / 3.8 s | 3,450 / 355 | $0.52 |

Run on 9 Dec 2026 from a laptop. The one miss in the original grading was a grader gap, not an agent error: the answer for SKU040 was correct ("No, don't order SKU040 yet", position 46 vs reorder point 29.4), but the grader did not recognise "don't order" as a no-reorder phrase. The phrase list was fixed and the saved answers re-graded offline with `--rescore`, without calling the model again. Cost uses $0.10 / $0.50 per million input / output tokens; latency includes the tool calls. Raw answers: `evals/results/agent_eval_claude-haiku-5-5.jsonl`.

### AWS cost (us-east-1, default stack, idle)

| Resource | Size | ≈ $/month |
|---|---|---:|
| Fargate backend | 1 vCPU, 2 GB | 36 |
| Fargate frontend | 0.5 vCPU, 1 GB | 18 |
| Application Load Balancer | 1 ALB, low traffic | 17 to 20 |
| Public IPv4 addresses | 2 tasks + ALB in 2 AZs | 15 |
| EFS, CloudWatch Logs (7-day), ECR | < 1 GB each | ~1 |
| **Total** | | **≈ 87 (≈ $0.12 per hour)** |

Rates: Fargate $0.0405 per vCPU-hour and $0.00445 per GB-hour, ALB $0.0225 per hour plus $0.008 per LCU-hour (AWS pricing pages, Dec 2026). The backend does no model inference, so 0.5 vCPU / 1 GB would cut about $18. For a portfolio demo, deploy, record, and tear down: a two-hour session costs well under $1. LLM cost is in the eval table above.

## Run it locally

```bash
cp .env.example .env              # add OPENAI_API_KEY and a long random API_KEY
                                  # any OpenAI-compatible endpoint works: set OPENAI_BASE_URL and OPENAI_MODEL
docker compose up --build         # UI http://localhost:7860, API http://localhost:8000/docs
```

Without Docker:

```bash
pip install -r backend/requirements.txt -r frontend/requirements.txt -r requirements-dev.txt
cd backend && python init_db.py && uvicorn api:app --port 8000      # terminal 1
cd frontend && BACKEND_URL=http://localhost:8000 python app.py       # terminal 2
```

Tests, evals and the back-test:

```bash
pytest -q                                   # planning maths, tools, API (no API key needed)
python evals/backtest.py                    # policy comparison, writes evals/results/ and the chart
python evals/run_agent_evals.py             # real model run, needs OPENAI_API_KEY
python evals/run_agent_evals.py --rescore evals/results/agent_eval_<model>.jsonl   # re-grade saved answers
python evals/run_agent_evals.py --fake      # harness check only (used in CI)
```

## Deploy to AWS

One-time: create the GitHub OIDC role (`infra/github-oidc.yaml`), then set the repo variables and secrets. After that every push to `main` runs lint, tests, the eval harness and the back-test, then builds both images, pushes them to ECR, stores secrets in SSM Parameter Store and deploys the CloudFormation stack. Step-by-step commands, including a manual deploy and teardown: [docs/deploy.md](docs/deploy.md).

## Data

`data/` holds a reproducible catalogue made by `data/generate_demand.py` (seeded): 40 SKUs across five categories, three years of daily sales with trend, weekly and yearly seasonality, promotions and some slow intermittent items, plus supplier lead times (mean and spread), unit, ordering and holding costs, MOQs and a current stock snapshot. It is synthetic, so the back-test shows how the policies behave, not a forecast for a real business. Swapping in real data means loading the same three CSV shapes.

## Repository layout

```
backend/      FastAPI app, agent loop, tools, planning maths, Dockerfile
frontend/     Gradio UI and Dockerfile
db/           SQLite schema
data/         seeded data generator and CSVs
evals/        policy back-test, agent eval cases and runner, results
tests/        pytest: planning maths, tools, API
infra/        CloudFormation: VPC, ALB, ECS Fargate, EFS, Cloud Map, IAM, logs; GitHub OIDC role
.github/      CI (lint, tests, evals) and deploy / destroy workflows
```

## Design choices

- **Plain tool loop instead of a framework agent.** About 60 lines, easy to trace and test; a scripted fake client drives the same loop in CI.
- **Maths outside the model.** The LLM chooses tools and explains; it never computes quantities. That keeps answers auditable and makes the eval meaningful.
- **SQLite on EFS with one worker.** Fine for a single-team tool and keeps the stack cheap. Next step for multi-user write load: RDS Postgres or DynamoDB.
- **Secrets** live in SSM Parameter Store and are injected into the task at start; GitHub deploys through an OIDC role with no long-lived AWS keys.

## What I'd do next

- Demand forecasting (seasonal model per SKU) instead of a trailing mean, scored on the same back-test.
- Multi-SKU order consolidation per supplier to share ordering cost.
- Human approval step: the agent drafts purchase orders, a planner confirms.
- Tracing (OpenTelemetry or LangSmith) and an input guardrail for off-topic requests.

## Credits

Started from a starter template that provided the FastAPI and Gradio skeleton, a two-tool demo agent, and the CloudFormation and GitHub Actions deployment. My additions: the planning model and its back-test, the demand and supplier data, the new tool set and agent loop, the eval harness, request-level latency and token logging, tests and CI, and the fixes listed in the commit history.

## License

MIT for the original work in this repository, see [LICENSE](LICENSE). Files derived from the starter template are listed in [NOTICE](NOTICE) and keep their original terms.
