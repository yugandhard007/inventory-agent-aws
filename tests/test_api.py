import agent
import api
from fastapi.testclient import TestClient
from run_agent_evals import FakeClient

H = {"X-API-Key": "test-key"}


def client():
    return TestClient(api.app)


def test_requires_api_key():
    with client() as c:
        assert c.get("/inventory/SKU001").status_code in (401, 403)
        assert c.get("/inventory/SKU001", headers={"X-API-Key": "wrong"}).status_code == 403


def test_plan_and_stock_update():
    with client() as c:
        assert c.get("/inventory/SKU001/plan", headers=H).status_code == 200
        assert c.put("/inventory/SKU001/stock", json={"on_hand": 0}, headers=H).status_code == 200
        assert c.get("/inventory/SKU001/plan", headers=H).json()["reorder_now"] is True
        assert c.put("/inventory/SKU001/stock", json={"on_hand": -1}, headers=H).status_code == 422
        c.put("/inventory/SKU001/stock", json={"on_hand": 2067}, headers=H)


def test_chat_logs_trace(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(agent, "get_client", lambda: fake)
    with client() as c:
        r = c.post("/chat", json={"query": "Should I reorder SKU014?"}, headers=H)
        assert r.status_code == 200
        body = r.json()
        assert body["tool_calls"] == ["recommend_reorder"]
        assert c.get("/metrics", headers=H).json()["requests"] >= 1
