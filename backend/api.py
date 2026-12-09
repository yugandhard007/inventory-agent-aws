import os
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Security
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel, Field

load_dotenv()

import agent as agent_module  # noqa: E402
import db_client  # noqa: E402
import tools  # noqa: E402

API_KEY = os.getenv("API_KEY")
if not API_KEY:
    raise RuntimeError("API_KEY is not set")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=True)



@asynccontextmanager
async def lifespan(_app: FastAPI):
    db_client.init_db()
    db_client.seed_if_empty()
    yield


app = FastAPI(title="Inventory Planning Agent API", version="2.0", lifespan=lifespan)


def verify_api_key(key: str = Security(api_key_header)) -> str:
    if key != API_KEY:
        raise HTTPException(status_code=403, detail="Invalid API key")
    return key


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    session_id: Optional[str] = None
    sku_id: Optional[str] = None
    history: Optional[list[dict]] = None


class ChatResponse(BaseModel):
    session_id: str
    response: str
    tool_calls: list[str]
    latency_ms: int


class StockUpdate(BaseModel):
    on_hand: int = Field(ge=0)
    on_order: int = Field(default=0, ge=0)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/chat", response_model=ChatResponse, dependencies=[Depends(verify_api_key)])
def chat(req: ChatRequest):
    session_id = req.session_id or str(uuid.uuid4())
    query = f"[SKU: {req.sku_id}] {req.query}" if req.sku_id else req.query
    try:
        res = agent_module.run(query, history=(req.history or [])[-12:])
    except Exception as e:  # surface LLM errors to the caller instead of a bare 500
        raise HTTPException(status_code=502, detail=f"Agent error ({type(e).__name__}): {e}") from e
    db_client.log_session(session_id, req.query, res.answer, req.sku_id, model=res.model,
                          latency_ms=res.latency_ms, prompt_tokens=res.prompt_tokens,
                          completion_tokens=res.completion_tokens, tool_calls=res.tool_names)
    return ChatResponse(session_id=session_id, response=res.answer, tool_calls=res.tool_names,
                        latency_ms=res.latency_ms)


@app.get("/inventory/{sku_id}", dependencies=[Depends(verify_api_key)])
def get_inventory(sku_id: str):
    row = db_client.get_sku(sku_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"SKU '{sku_id}' not found")
    return row


@app.get("/inventory/{sku_id}/plan", dependencies=[Depends(verify_api_key)])
def get_plan(sku_id: str, service_level: float = 0.95):
    out = tools.recommend_reorder(sku_id, service_level)
    if "error" in out:
        raise HTTPException(status_code=404, detail=out["error"])
    return out


@app.get("/at-risk", dependencies=[Depends(verify_api_key)])
def at_risk(service_level: float = 0.95, limit: int = 10):
    return tools.list_at_risk_skus(service_level, limit)


@app.put("/inventory/{sku_id}/stock", dependencies=[Depends(verify_api_key)])
def update_stock(sku_id: str, body: StockUpdate):
    if not db_client.get_sku(sku_id):
        raise HTTPException(status_code=404, detail=f"SKU '{sku_id}' not found")
    db_client.set_stock(sku_id, body.on_hand, body.on_order)
    return {"status": "ok", "sku_id": sku_id.upper()}


@app.get("/metrics", dependencies=[Depends(verify_api_key)])
def metrics():
    return db_client.usage_summary()
