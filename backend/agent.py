"""Tool-calling agent: a short, explicit loop over the OpenAI Chat Completions API.

The model decides which tools to call; every number in the answer comes from a tool.
Each run returns a trace (tool calls, latency, tokens) that the API logs per request.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import tools

MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
# Optional. Some newer models reject an explicit temperature, so it is only sent when set.
TEMPERATURE = os.getenv("LLM_TEMPERATURE")
MAX_STEPS = 6

SYSTEM_PROMPT = """You are an inventory planning assistant for a consumer-goods distributor.
You help planners decide what to reorder, when, and how much.

Rules:
- Never invent numbers. Get every figure from a tool.
- If the user names a SKU, use recommend_reorder for reorder questions and get_demand_stats for demand questions.
- For "what should I order / what is at risk" questions across the catalogue, use list_at_risk_skus.
- If the user gives their own numbers instead of a SKU, use calculate_reorder_manual.
- If a SKU is not found, say so and do not guess.
- Answer in plain English: the decision first, then quantity and order value, then the one or two numbers that drive it
  (reorder point, days of cover vs lead time). Keep it under 120 words unless asked for detail.
"""


@dataclass
class AgentResult:
    answer: str
    tool_calls: list[dict] = field(default_factory=list)  # [{"name":..., "args":..., "result":...}]
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = MODEL

    @property
    def tool_names(self) -> list[str]:
        return [c["name"] for c in self.tool_calls]


_client = None


def get_client():
    global _client
    if _client is None:
        from openai import OpenAI
        # OPENAI_BASE_URL (read by the SDK) points this at any OpenAI-compatible endpoint
        _client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=45, max_retries=2)
    return _client


def run(query: str, history: list[dict] | None = None, client: Any = None, model: str | None = None) -> AgentResult:
    client = client or get_client()
    model = model or MODEL
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for m in history or []:
        if m.get("role") in ("user", "assistant") and m.get("content"):
            messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": query})

    result = AgentResult(answer="", model=model)
    t0 = time.perf_counter()
    for _ in range(MAX_STEPS):
        kwargs = {"temperature": float(TEMPERATURE)} if TEMPERATURE else {}
        resp = client.chat.completions.create(model=model, messages=messages, tools=tools.SCHEMAS, **kwargs)
        if getattr(resp, "usage", None):
            result.prompt_tokens += resp.usage.prompt_tokens
            result.completion_tokens += resp.usage.completion_tokens
        msg = resp.choices[0].message
        if not msg.tool_calls:
            result.answer = msg.content or ""
            break
        messages.append({"role": "assistant", "content": msg.content,
                         "tool_calls": [{"id": tc.id, "type": "function",
                                         "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                        for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            out = tools.call(tc.function.name, args)
            result.tool_calls.append({"name": tc.function.name, "args": args, "result": out})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(out, default=str)})
    else:
        result.answer = "I could not finish this within the step limit. Please narrow the question."
    result.latency_ms = int((time.perf_counter() - t0) * 1000)
    return result
