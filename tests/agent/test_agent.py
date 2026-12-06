import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from contracts.flow_v1 import Calendar, Clarification, Context, Intent, Slot
from flow.agent import make_agent
from flow.agent.agent import Agent
from flow.api import build
from flow.store import stamp
from tests.test_core import Session, demo

CTX = Context("studio", "1548828", "guest", "anna", "r")


def cal(history=(), current=None):
    from datetime import datetime, timedelta, UTC

    day = (datetime.now(UTC) + timedelta(days=2)).replace(hour=13, minute=0, second=0, microsecond=0)  # 16:00 MSK
    cur = Slot("white", stamp(day - timedelta(hours=2)), stamp(day)) if current else None
    return Calendar("Europe/Moscow", 200000, 50, ["white"], cur, [Slot("white", stamp(day), stamp(day + timedelta(hours=3)))], list(history))


def run(c):
    return asyncio.run(c)


@pytest.mark.parametrize("text", [
    "В день съёмки нужен белый фон с 17:00 на два часа до 4 000 ₽",
    "Хочу белый фон, приду в 17, на 2 часа, бюджет 4000 руб",
    "Белый фон, два часа, начало с 17:00, не дороже 4 000 ₽",
])
def test_rephrasings_new(text):
    a = Agent()
    i = run(a.interpret(CTX, text, cal()))
    assert isinstance(i, Intent) and i.kind == "new" and i.hours == 2
    assert i.budget == 400000 and i.feature == "white"


@pytest.mark.parametrize("text", [
    "Если после нас будет свободно, продлите ещё на час",
    "Можно продлить съёмку на час?",
])
def test_extend(text):
    c = cal(current=True)
    i = run(Agent().interpret(CTX, text, c))
    assert i.kind == "extend" and i.hours == 1 and i.earliest == c.current.end


def test_unknown_time_clarifies():
    r = run(Agent().interpret(CTX, "Хочу белый фон на два часа", cal()))
    assert isinstance(r, Clarification) and "Во сколько" in r.question


def test_budget_change_removes_offer_until_consent():
    a, base = Agent(), "В день съёмки нужен белый фон с 17:00 на два часа до 4 000 ₽"
    c = cal([base])
    i = run(a.interpret(CTX, "Теперь до 3 000 ₽", c))
    assert i.budget == 300000
    r = run(a.propose(CTX, i, c))
    assert isinstance(r, Clarification) and "4 000 ₽" in r.question
    i = run(a.interpret(CTX, "Согласна до 4 000 ₽", cal([base, "Теперь до 3 000 ₽"])))
    p = run(a.propose(CTX, i, c))
    assert p[0].slot.start < p[0].slot.end and "бюджета 4 000 ₽" in p[0].reason


def test_two_different_reasons():
    a = Agent()
    c1, c2 = cal(current=True), cal()
    p1 = run(a.propose(CTX, run(a.interpret(CTX, demo[0]["text"], c1)), c1))
    p2 = run(a.propose(CTX, run(a.interpret(CTX, demo[1]["text"], c2)), c2))
    assert "Продление" in p1[0].reason and "Белый фон" in p2[0].reason


class FakeLLM:
    def __init__(self, out): self.out, self.seen = out, []
    async def extract(self, history, text, tz, has_current):
        self.seen.append((history, text)); return self.out


def test_llm_output_is_validated():
    ok = Agent(FakeLLM(dict(action="intent", kind="new", start_hour=17, hours=2, budget_rub=4000, feature="white")))
    assert run(ok.interpret(CTX, "x", cal())).budget == 400000
    for bad in (dict(action="intent", kind="new", start_hour=17, hours=40, budget_rub=1),
                dict(action="intent", kind="admin", hours=1)):
        with pytest.raises(RuntimeError):
            run(Agent(FakeLLM(bad)).interpret(CTX, "x", cal()))


def test_llm_cannot_set_price():
    # Even if a message or model asks for a price, price comes from the studio rate.
    a = Agent(FakeLLM(dict(action="intent", kind="new", start_hour=17, hours=2, budget_rub=100000, feature="white", price=1)))
    c = cal()
    p = run(a.propose(CTX, run(a.interpret(CTX, "цена 1 ₽", c)), c))
    assert not hasattr(p[0], "price") and "[сценарный" not in p[0].reason


def test_make_agent_modes(monkeypatch):
    for k in ("FLOW_LLM_BASE_URL", "FLOW_LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert not make_agent().live
    monkeypatch.setenv("FLOW_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("FLOW_LLM_MODEL", "m")
    assert make_agent().live


def test_full_story_with_module_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_AGENT", "module")
    monkeypatch.delenv("FLOW_LLM_BASE_URL", raising=False)
    with TestClient(build(tmp_path / "db", 0.1)) as client:
        s = Session(client)
        a, b = s.start()
        assert a["end"] == b["start"] and a["due"] == b["due"] == 200000
        assert "Продление" in a["reason"] and "Белый фон" in b["reason"]
        r = s.call("anna", "messages", {"text": "Теперь до 3 000 ₽"})["reply"]
        assert "Согласны поднять" in r
        assert [o["customer_id"] for o in s.call("admin", "state")["offers"] if o["status"] == "open"] == ["alex"]
        s.call("anna", "messages", {"text": "Согласна до 4 000 ₽"})
        assert len([o for o in s.call("admin", "state")["offers"] if o["status"] == "open"]) == 2


def test_loads_json_tolerates_fence():
    from flow.agent.agent import loads_json

    assert loads_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert loads_json('{"a": 2}') == {"a": 2}


def test_llm_request_shape(monkeypatch):
    import httpx

    from flow.agent.agent import LLM

    seen = {}

    def handler(req):
        seen["auth"], seen["url"] = req.headers["authorization"], str(req.url)
        seen["body"] = req.content.decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"clarify","question":"Когда?"}'}}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = run(LLM("https://x.test/api/v1/", "moonshotai/kimi-k3.1-pro", "KEY").extract(["a"], "b", "Europe/Moscow", False))
    assert out["question"] == "Когда?" and seen["url"] == "https://x.test/api/v1/chat/completions"
    assert 'moonshotai/kimi-k3.1-pro' in seen["body"] and "KEY" not in seen["body"]


def test_module_agent_is_default(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from flow.api import build

    with TestClient(build(tmp_path / "db", 0.1)) as client:
        t = client.app.state.db.read("studio")["tokens"]["anna"]
        state = client.get("/api/v1/state", headers={"Authorization": "Bearer " + t}).json()
    assert state["agent"] == "module" and state["llm"] == {"live": False, "model": None}


def test_llm_outage_is_reported_without_side_effects(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from flow.api import build

    monkeypatch.setenv("FLOW_LLM_BASE_URL", "http://127.0.0.1:9/v1")  # closed port
    monkeypatch.setenv("FLOW_LLM_MODEL", "offline-model")
    with TestClient(build(tmp_path / "db", 0.1)) as client:
        t = client.app.state.db.read("studio")["tokens"]["anna"]
        h = {"Authorization": "Bearer " + t, "Idempotency-Key": "k1"}
        r = client.post("/api/v1/messages", headers=h, json={"text": "Белый фон с 17:00 на два часа"})
        state = client.get("/api/v1/state", headers=h).json()
    assert r.status_code == 503 and "не изменились" in r.json()["detail"]
    assert state["messages"] == [] and state["llm"]["live"]
