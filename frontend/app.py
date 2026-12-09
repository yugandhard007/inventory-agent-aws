import os
import uuid

import gradio as gr
import requests
from dotenv import load_dotenv

load_dotenv()

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
API_KEY = os.getenv("API_KEY", "")
HEADERS = {"X-API-Key": API_KEY}

# One session ID per server instance (good enough for local/single-user)
SESSION_ID = str(uuid.uuid4())


def chat(user_message: str, history: list, sku_id: str) -> tuple[str, list]:
    """Send message to backend and return updated history."""
    # Convert gradio history format (list of dicts) to backend format
    backend_history = []
    for msg in history:
        if isinstance(msg, dict):
            backend_history.append({"role": msg["role"], "content": msg["content"]})
        else:
            # fallback for tuple format
            human, assistant = msg
            backend_history.append({"role": "user", "content": human})
            if assistant:
                backend_history.append({"role": "assistant", "content": assistant})

    payload = {
        "query": user_message,
        "session_id": SESSION_ID,
        "sku_id": sku_id.strip() or None,
        "history": backend_history,
    }

    try:
        resp = requests.post(f"{BACKEND_URL}/chat", json=payload, headers=HEADERS, timeout=60)
        resp.raise_for_status()
        body = resp.json()
        agent_reply = body["response"]
        if body.get("tool_calls"):
            agent_reply += f"\n\n<sub>tools: {' → '.join(body['tool_calls'])} · {body['latency_ms']} ms</sub>"
    except requests.exceptions.ConnectionError:
        agent_reply = "Error: Cannot reach the backend. Make sure the backend server is running."
    except requests.exceptions.HTTPError as e:
        agent_reply = f"Backend error {e.response.status_code}: {e.response.text}"
    except Exception as e:
        agent_reply = f"Unexpected error: {e}"

    history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": agent_reply})
    return "", history


def at_risk_table() -> str:
    try:
        resp = requests.get(f"{BACKEND_URL}/at-risk", params={"limit": 15}, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return f"Error: {e}"
    if not data["items"]:
        return "No SKUs need a reorder right now."
    lines = [f"**{data['count']} SKUs need a reorder** (most urgent first)\n",
             "| SKU | On hand | Days of cover | Lead time | Order qty |", "|---|---:|---:|---:|---:|"]
    for r in data["items"]:
        lines.append(f"| {r['sku_id']} | {r['on_hand']} | {r['days_of_cover']:.1f} | {r['lead_time_mean']:.0f} | {r['order_qty']} |")
    return "\n".join(lines)


def lookup_sku(sku_id: str) -> str:
    if not sku_id.strip():
        return "Enter a SKU ID above and click Lookup."
    try:
        resp = requests.get(f"{BACKEND_URL}/inventory/{sku_id.strip().upper()}", headers=HEADERS, timeout=10)
        if resp.status_code == 404:
            return f"SKU '{sku_id}' not found in database."
        resp.raise_for_status()
        data = resp.json()
        return (
            f"**{data['sku_id']}** — {data.get('name', 'N/A')}\n"
            f"- Category: {data['category']} · Supplier: {data['supplier_id']}\n"
            f"- On hand: {data['on_hand']} units · On order: {data['on_order']}\n"
            f"- Lead time: {data['lead_time_mean']} ± {data['lead_time_std']} days · MOQ: {data['moq']}\n"
            f"- Unit cost: {data['unit_cost']}"
        )
    except Exception as e:
        return f"Error: {e}"


# ---------------------------------------------------------------------------
# UI Layout
# ---------------------------------------------------------------------------

with gr.Blocks(title="Inventory Planning Agent") as demo:
    gr.Markdown("# Inventory Planning Agent\nAsk me about reorder decisions, stock levels, or supply planning.")

    with gr.Row():
        with gr.Column(scale=1):
            gr.Markdown("### SKU Context (optional)")
            sku_input = gr.Textbox(label="SKU ID", placeholder="e.g. SKU001")
            lookup_btn = gr.Button("Lookup SKU")
            sku_info = gr.Markdown("Enter a SKU ID above and click Lookup.")

            risk_btn = gr.Button("Show SKUs to reorder")
            risk_out = gr.Markdown()

            gr.Markdown("### Example Questions")
            gr.Markdown(
                "- Should I reorder SKU007?\n"
                "- Which beverages need ordering this week?\n"
                "- How has demand for SKU033 moved over the last 60 days?\n"
                "- I have 50 units, demand is 8/day, lead time 5 days. What do I do?"
            )

        with gr.Column(scale=2):
            chatbot = gr.Chatbot(height=500, label="Chat")  # Gradio 6: messages format (list of dicts)
            msg_input = gr.Textbox(
                placeholder="Ask about inventory...",
                label="Your message",
                lines=2,
            )
            with gr.Row():
                send_btn = gr.Button("Send", variant="primary")
                clear_btn = gr.Button("Clear")

    # Events
    send_btn.click(
        fn=chat,
        inputs=[msg_input, chatbot, sku_input],
        outputs=[msg_input, chatbot],
    )
    msg_input.submit(
        fn=chat,
        inputs=[msg_input, chatbot, sku_input],
        outputs=[msg_input, chatbot],
    )
    clear_btn.click(fn=lambda: ([], ""), outputs=[chatbot, msg_input])
    lookup_btn.click(fn=lookup_sku, inputs=[sku_input], outputs=[sku_info])
    risk_btn.click(fn=at_risk_table, outputs=[risk_out])


if __name__ == "__main__":
    port = int(os.getenv("PORT", 7860))
    demo.queue()
    demo.launch(server_name="0.0.0.0", server_port=port)
