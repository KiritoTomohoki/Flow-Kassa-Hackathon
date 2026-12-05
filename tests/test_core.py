import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from contracts.flow_v1 import Refund
from flow.api import build
from flow.fixtures import Gateway
from flow.store import uid

demo = json.loads(Path("contracts/demo.json").read_text())


class Session:
    def __init__(self, client, branch="studio"):
        self.client = client
        self.db = client.app.state.db
        self.branch = branch
        self.tokens = self.db.read(branch)["tokens"]

    def call(self, c, path, body=None, code=200, key=None):
        headers = {
            "Authorization": "Bearer " + self.tokens[c],
            "Idempotency-Key": key or uid(),
        }
        url = "/api/v1/" + path
        r = (
            self.client.get(url, headers=headers)
            if body is None
            else self.client.post(url, headers=headers, json=body)
        )
        assert r.status_code == code, (path, r.status_code, r.text)
        return r.json()

    def start(self):
        for m in demo:
            self.call(m["customer_id"], "messages", {"text": m["text"]})
        self.call("admin", "bookings/old/cancel", {})
        return self.call("admin", "state")["offers"]

    def accept(self, o):
        return self.call(o["customer_id"], "offers/" + o["id"] + "/accept", {})[
            "checkout_id"
        ]


@pytest.fixture
def s(tmp_path):
    with TestClient(build(tmp_path / "db", 0.1)) as client:
        yield Session(client)


def test_story(s):
    a, b = s.start()
    assert a["end"] == b["start"]
    assert a["due"] == b["due"] == 200000
    for o in [a, b]:
        x = s.accept(o)
        assert s.accept(o) == x
        s.call("admin", f"checkouts/{x}/simulate", {"status": "paid"})
        for _ in range(2):
            assert s.call("admin", f"checkouts/{x}/refresh", {})["status"] == "paid"
    r = s.call("admin", "state")["refunds"][0]
    path = "refunds/" + r["id"] + "/approve"
    s.call("anna", path, {}, 403)
    for _ in range(2):
        assert s.call("admin", path, {})["status"] == "succeeded"
    report = s.call("admin", "report")
    assert [
        report[k]
        for k in ["hours", "released_hours", "total", "received", "balance", "refunded"]
    ] == [3, 3, 600000, 400000, 200000, 300000]
    assert len({r["payment_id"] for r in report["rows"]}) == 2
    assert all(
        r["source_id"] == "old" and r["seconds_to_paid"] >= 0 for r in report["rows"]
    )


def test_isolation(s):
    a, b = s.start()
    other = Session(s.client, "second")
    assert other.call("admin", "state")["messages"] == []
    other.call("alex", "offers/" + a["id"] + "/accept", {}, 404)
    s.call("anna", "offers/" + a["id"] + "/accept", {}, 403)
    s.call("anna", "report", code=403)
    assert len(s.call("alex", "state")["messages"]) == 1
    assert other.start()[1]["due"] == 90000
    assert s.client.get("/api/v1/state").status_code == 401
    s.call("anna", "messages", {"text": "x", "role": "admin"}, 422)


def test_budget(s):
    assert "Уточните" in s.call("anna", "messages", {"text": "Хочу зал"})["reply"]
    _, b = s.start()
    s.call("anna", "messages", {"text": "Теперь до 3 000 ₽"}, key="budget")
    s.call("anna", "messages", {"text": "Теперь до 3 000 ₽"}, key="budget")
    s.call("anna", "messages", {"text": "Другое"}, 409, key="budget")
    s.call("anna", "offers/" + b["id"] + "/accept", {}, 409)
    assert len(s.call("anna", "state")["messages"]) == 3


@pytest.mark.parametrize("status", ["expired", "canceled"])
def test_queue(s, status):
    _, b = s.start()
    s.call("next", "messages", {"text": demo[1]["text"]})
    x = s.accept(b)
    for outcome in ["unknown", status]:
        s.call("anna", f"checkouts/{x}/simulate", {"status": outcome})
        s.call("anna", f"checkouts/{x}/refresh", {})
        assert bool(s.call("next", "state")["offers"]) == (outcome == status)


def test_race(s):
    _, b = s.start()
    # Inject a stale competing offer, bypassing normal FIFO suppression.
    d = s.db.read("studio")
    rival = dict(b, id=uid(), customer_id="next")
    d["offers"].append(rival)
    s.db.save(d)

    def race(o):
        return s.client.post(
            "/api/v1/offers/" + o["id"] + "/accept",
            json={},
            headers={
                "Authorization": "Bearer " + s.tokens[o["customer_id"]],
                "Idempotency-Key": uid(),
            },
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(race, [b, rival])) == [200, 409]
    assert len(s.call("admin", "state")["checkouts"]) == 1


def test_restart_timeout(tmp_path, monkeypatch):
    path = tmp_path / "db"
    original = Gateway.create_checkout

    async def lost(self, ctx, request):
        await original(self, ctx, request)
        raise TimeoutError

    with TestClient(build(path, 100)) as client:
        s = Session(client)
        a, _ = s.start()
        monkeypatch.setattr(Gateway, "create_checkout", lost)
        x = s.accept(a)
        assert s.call("alex", "state")["checkouts"][0]["status"] == "unknown"
    monkeypatch.setattr(Gateway, "create_checkout", original)
    with TestClient(build(path, 0.03)) as client:
        s = Session(client)
        assert s.accept(a) == x
        s.call("alex", f"checkouts/{x}/simulate", {"status": "paid"})
        for _ in range(100):
            if s.call("admin", "report")["hours"] == 1:
                break
            time.sleep(0.03)
        assert s.call("admin", "report")["hours"] == 1
        assert list(s.db.read("studio")["sim"]) == [x]


def test_wrong_shop(s, monkeypatch):
    a, _ = s.start()
    x = s.accept(a)
    original = Gateway.list_payments

    async def wrong(self, ctx, payment_id):
        return [
            replace((await original(self, ctx, payment_id))[0], shop_id="fixture-2")
        ]

    monkeypatch.setattr(Gateway, "list_payments", wrong)
    s.call("alex", f"checkouts/{x}/simulate", {"status": "paid"})
    assert s.call("alex", f"checkouts/{x}/refresh", {})["status"] == "unknown"
    assert s.call("admin", "report")["hours"] == 0


def test_prior_refund(s, monkeypatch):
    s.start()

    async def prior(self, ctx, payment_id):
        return [Refund("prior", payment_id, ctx.shop_id, 100, "pending")]

    monkeypatch.setattr(Gateway, "list_refunds", prior)
    r = s.call("admin", "state")["refunds"][0]
    assert (
        s.call("admin", "refunds/" + r["id"] + "/approve", {})["status"] != "succeeded"
    )
    assert s.call("admin", "report")["refunded"] == 0


def test_no_blind_external_retry(s):
    import asyncio

    from flow.api import context
    from flow.finance import reconcile, refund

    a, _ = s.start()
    x = s.accept(a)
    d = s.db.read("studio")
    d["gateway"] = "mcp"
    checkout = d["checkouts"][0]
    checkout.update(external=None, status="unknown")

    class NoCalls:
        def __init__(self):
            self.called = False

        async def create_checkout(self, *args):
            self.called = True

        async def create_refund(self, *args):
            self.called = True

    g = NoCalls()
    asyncio.run(reconcile(d, checkout, g, context(d, "alex")))
    assert checkout["review_required"] and checkout["id"] == x
    r = d["refunds"][0]
    r.update(approved=True, submitted=True, status="unknown")
    asyncio.run(refund(d, r, g, context(d), s.db.save))
    assert r["status"] == "manual" and not g.called


def test_receipt_failure(s, monkeypatch):
    a, _ = s.start()
    x = s.accept(a)
    original = Gateway.get_checkout

    async def failed(self, ctx, id):
        return replace(await original(self, ctx, id), receipt_status="failed")

    monkeypatch.setattr(Gateway, "get_checkout", failed)
    s.call("alex", f"checkouts/{x}/simulate", {"status": "paid"})
    assert s.call("alex", f"checkouts/{x}/refresh", {})["status"] == "paid"
    assert s.call("alex", "state")["checkouts"][0]["receipt_status"] == "failed"
    assert s.call("admin", "report")["received"] == 200000


def test_payment_pipe(tmp_path, monkeypatch):
    import asyncio
    import os
    import shutil

    from contracts.flow_v1 import CheckoutRequest, Context
    from flow.payment_process import PaymentProcess

    # Run a real child interpreter with a temporary offline adapter.
    for name in [
        "contracts/__init__.py",
        "contracts/flow_v1.py",
        "flow/__init__.py",
        "flow/payment_process.py",
    ]:
        dest = tmp_path / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(name, dest)
    (tmp_path / "flow/payments.py").write_text("""
import os
from contracts.flow_v1 import Checkout
class Fake:
    def __getattr__(self,name):return self.capabilities
    async def create_checkout(self,ctx,request):
        assert os.environ.get('YOOKASSA_MCP_TOKEN')
        return Checkout(request.operation_id,'pending',request.amount,ctx.shop_id)
    async def capabilities(self,ctx):
        return [os.environ['YOOKASSA_MCP_TOKEN']]
def make_gateway():return Fake()
""")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YOOKASSA_MCP_TOKEN", uid())
    g = PaymentProcess()
    try:
        assert "YOOKASSA_MCP_TOKEN" not in os.environ
        ctx = Context("studio", "1548828", "guest", "anna", uid())
        req = CheckoutRequest(
            uid(),
            uid(),
            200000,
            400000,
            "2030-01-01T00:00:00Z",
            "test",
            "anna@example.com",
        )
        assert asyncio.run(g.create_checkout(ctx, req)).checkout_id == req.operation_id
        with pytest.raises(RuntimeError):
            asyncio.run(g.capabilities(ctx))
    finally:
        g.close()
