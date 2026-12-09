import agent
from run_agent_evals import FakeClient


class Recording(FakeClient):
    def __init__(self):
        super().__init__()
        self.kwargs = []
        inner = self.chat.completions.create

        def create(**kw):
            self.kwargs.append(kw)
            return inner(**kw)

        self.chat.completions.create = create


def test_no_temperature_sent_by_default(monkeypatch):
    monkeypatch.setattr(agent, "TEMPERATURE", None)
    c = Recording()
    res = agent.run("Should I reorder SKU014?", client=c, model="x")
    assert res.tool_names == ["recommend_reorder"]
    assert all("temperature" not in kw for kw in c.kwargs)


def test_temperature_sent_when_configured(monkeypatch):
    monkeypatch.setattr(agent, "TEMPERATURE", "0")
    c = Recording()
    agent.run("Should I reorder SKU014?", client=c, model="x")
    assert all(kw["temperature"] == 0.0 for kw in c.kwargs)
