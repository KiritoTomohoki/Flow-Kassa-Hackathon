import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from contracts.flow_v1 import Clarification, Context

from . import fixtures
from .calendar import calendar, match, report
from .finance import find, reconcile, refresh_receipt, refund, require, reserve
from .store import Store, event, hm, now, rub, short, span, stamp, uid


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(Empty):
    text: str = Field(min_length=1, max_length=1500)


class Simulation(Empty):
    status: Literal["pending", "paid", "expired", "canceled", "unknown"]


def context(d, c=None):
    return Context(d["branch_id"], d["shop_id"], "guest" if c else "admin", c, uid())


def view(d, c, agent, llm):
    state = {
        k: d[k]
        for k in ("branch_id", "timezone", "hourly", "deposit_percent", "gateway")
    }
    state.update(role="guest" if c else "admin", customer_id=c, agent=agent, llm=llm)
    for table in ("messages", "bookings", "offers", "checkouts", "refunds", "events"):
        state[table] = [
            {k: v for k, v in x.items() if k != "external"}
            for x in d.get(table, [])
            if not c or x["customer_id"] == c
        ]
    if not c:
        # Short provider reference for the operator, as in the journal. Never links.
        for x, raw in zip(state["checkouts"], d["checkouts"]):
            x["ref"] = short(raw["external"])
    return state


def describe(d, i):
    if i.kind == "extend":
        what = f"продление на {i.hours} ч сразу после текущей съёмки"
    else:
        what = f"новая бронь с {hm(d, i.earliest)} на {i.hours} ч"
    if i.feature == "white":
        what += ", белый фон"
    if i.budget:
        what += f", бюджет до {rub(i.budget)}"
    return what + ". Цену и свободные часы проверяет сервер"


RECEIPT_ENV = (
    "YOOKASSA_RECEIPT_TAX_SYSTEM_CODE",
    "YOOKASSA_RECEIPT_VAT_CODE",
    "YOOKASSA_TEST_RECEIPT_EMAIL",
)


def build(path=None, interval=2):
    mode = os.getenv("FLOW_GATEWAY", "fixture")
    # The Claude agent module is the default. Without a model endpoint it replays
    # the scripted parser and labels every answer, so the demo needs no secrets.
    agent_mode = os.getenv("FLOW_AGENT", "module")
    if mode not in ("fixture", "mcp") or agent_mode not in ("fixture", "module"):
        raise ValueError("FLOW_GATEWAY: fixture|mcp, FLOW_AGENT: module|fixture")
    if mode == "mcp":
        missing = [
            k for k in ("YOOKASSA_MCP_TOKEN", *RECEIPT_ENV) if not os.getenv(k)
        ]
        if os.getenv("YOOKASSA_SHOP_ID") != "1548828" or missing:
            raise RuntimeError(
                "FLOW_GATEWAY=mcp: нужны YOOKASSA_SHOP_ID=1548828 и "
                + ", ".join(missing or ["YOOKASSA_SHOP_ID"])
            )
        from .payment_process import PaymentProcess

        external = PaymentProcess()
    else:
        os.environ.pop("YOOKASSA_MCP_TOKEN", None)
    if agent_mode == "module":
        from flow.agent import make_agent

        agent = make_agent()
    else:
        agent = fixtures.Agent()
    # Shown in the UI: which reasoning actually runs. Never the key or the URL.
    llm = getattr(agent, "llm", None)
    llm_info = dict(live=bool(llm), model=llm.model if llm else None)

    def gateway(d):
        return fixtures.Gateway(d) if d["gateway"] == "fixture" else external

    locks = {b: asyncio.Lock() for b in ("studio", "second")}

    async def rematch(d):
        if d["dirty"]:
            try:
                async with asyncio.timeout(20):
                    await match(d, agent, lambda c: context(d, c))
            except Exception:
                d["dirty"] = True

    async def tick(b):
        async with locks[b]:
            d = db.read(b)
            g = gateway(d)
            changed = d["dirty"]
            for x in d["checkouts"]:
                if x["status"] in ("pending", "unknown"):
                    await reconcile(d, x, g, context(d, x["customer_id"]))
                    changed = True
                elif x["status"] == "paid" and x["receipt_status"] == "pending":
                    await refresh_receipt(d, x, g, context(d, x["customer_id"]))
                    changed = True
            for r in d["refunds"]:
                if r.get("approved") and r["status"] in ("pending", "unknown"):
                    await refund(d, r, g, context(d), db.save)
                    changed = True
            if changed:
                await rematch(d)
                db.save(d)

    async def poll(b):
        while True:
            await asyncio.sleep(interval)
            try:
                async with asyncio.timeout(60):
                    await tick(b)
            except Exception:
                print("Сверка отложена", b)

    db = None

    @asynccontextmanager
    async def lifespan(app):
        nonlocal db
        default = ".flow/demo.sqlite" if mode == "fixture" else ".flow/live-mcp.sqlite"
        db = Store(path or os.getenv("FLOW_DB", default), mode)
        app.state.db = db
        tasks = [asyncio.create_task(poll(b)) for b in locks]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            db.close()
            if mode == "mcp":
                external.close()

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )
    root = Path(__file__).resolve().parents[1]
    static = root / "web"
    if static.is_dir():
        app.mount("/web", StaticFiles(directory=static))

    @app.get("/")
    async def home():
        return FileResponse(
            static / "index.html"
            if (static / "index.html").exists()
            else root / "flow/console.html"
        )

    @app.get("/console")
    async def console():
        return FileResponse(root / "flow/console.html")

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    def identity(req):
        auth = req.headers.get("authorization", "").encode()
        for b in locks:
            for c, t in db.read(b)["tokens"].items():
                if secrets.compare_digest(auth, ("Bearer " + t).encode()):
                    return b, None if c == "admin" else c
        raise HTTPException(401, "Нужна ссылка роли из терминала")

    prefix = "/api/v1"

    @app.get(prefix + "/state")
    async def state(request: Request):
        b, c = identity(request)
        return view(db.read(b), c, agent_mode, llm_info)

    @app.get(prefix + "/report")
    async def summary(request: Request):
        b, c = identity(request)
        require(not c, 403)
        return report(db.read(b))

    async def action(req, body, kind, id=""):
        b, c = identity(req)
        key = req.headers.get("Idempotency-Key", "")
        require(0 < len(key) <= 128, 422)
        signature = [kind, id, body.model_dump()]
        key = (c or "admin") + "/" + key
        async with locks[b]:
            d = db.read(b)
            if key in d["keys"]:
                sig, result = d["keys"][key]
                require(sig == signature)
                return result
            g = gateway(d)
            ctx = context(d, c)
            if kind == "message":
                require(c, 403)
                require(body.text.strip(), 422)
                try:
                    async with asyncio.timeout(25):
                        intent = await agent.interpret(
                            ctx, body.text, calendar(d, c, True)
                        )
                except Exception:
                    raise HTTPException(
                        503,
                        "Языковая модель не ответила. Сообщение не сохранено, "
                        "цены и брони не изменились. Отправьте ещё раз.",
                    ) from None
                source = (
                    "LLM " + llm_info["model"]
                    if llm_info["live"]
                    else "сценарный разбор"
                )
                if isinstance(intent, Clarification):
                    d["queue"].pop(c, None)
                    reply = intent.question
                    event(d, "agent", f"{source}: не хватает данных, уточняем: «{reply}»", c)
                else:
                    d["queue"][c] = asdict(intent)
                    reply = "Заявка в очереди"
                    event(d, "agent", f"{source}: {describe(d, intent)}", c)
                m = dict(
                    id=uid(), branch_id=b, customer_id=c, text=body.text, reply=reply
                )
                d["messages"].append(m)
                d["dirty"] = True
                await rematch(d)
                result = dict(reply=m["reply"])
            elif kind == "cancel":
                require(not c, 403)
                old = find(d, "bookings", id)
                require(id == "old")
                if old["status"] != "canceled":
                    old.update(status="canceled", canceled_at=stamp(now()))
                    event(
                        d,
                        "cancel",
                        f"Отменена бронь {span(d, old)}: освободилось 3 ч на "
                        f"{rub(old['total'])}. Агент сверяет заявки из чатов с календарём",
                    )
                    if old["received"]:
                        d["refunds"].append(
                            dict(
                                branch_id=b,
                                id=uid(),
                                customer_id=old["customer_id"],
                                booking_id=id,
                                amount=old["received"],
                                status="requested",
                            )
                        )
                    d["dirty"] = True
                    db.save(d)
                result = dict(status="canceled")
            elif kind == "accept":
                o = find(d, "offers", id)
                require(c == o["customer_id"], 403)
                x = next((x for x in d["checkouts"] if x["offer_id"] == id), None)
                if not x:
                    x = reserve(d, o)
                    db.save(d)
                    await reconcile(d, x, g, ctx, initial=True)
                result = dict(checkout_id=x["id"])
            elif kind == "approve":
                require(not c, 403)
                r = find(d, "refunds", id)
                r["approved"] = True
                await refund(d, r, g, ctx, db.save)
                result = dict(status=r["status"])
            else:
                x = find(d, "checkouts", id)
                require(not c or c == x["customer_id"], 403)
                if kind == "simulate":
                    require(d["gateway"] == "fixture", 403)
                    require(id in d["sim"])
                    sim = d["sim"][id]
                    require(
                        sim["status"] in ("pending", "unknown")
                        or sim["status"] == body.status
                    )
                    sim["status"] = body.status
                    result = dict(status=body.status)
                else:
                    await reconcile(d, x, g, context(d, x["customer_id"]))
                    result = dict(status=x["status"])
            d["keys"][key] = [signature, result]
            db.save(d)
            await rematch(d)
            db.save(d)
            return result

    @app.post(prefix + "/messages")
    async def message(request: Request, body: Message):
        return await action(request, body, "message")

    @app.post(prefix + "/bookings/{id}/cancel")
    async def cancel(request: Request, id: str, body: Empty):
        return await action(request, body, "cancel", id)

    @app.post(prefix + "/offers/{id}/accept")
    async def accept(request: Request, id: str, body: Empty):
        return await action(request, body, "accept", id)

    @app.post(prefix + "/checkouts/{id}/refresh")
    async def refresh(request: Request, id: str, body: Empty):
        return await action(request, body, "refresh", id)

    @app.post(prefix + "/checkouts/{id}/simulate")
    async def simulate(request: Request, id: str, body: Simulation):
        return await action(request, body, "simulate", id)

    @app.post(prefix + "/refunds/{id}/approve")
    async def approve(request: Request, id: str, body: Empty):
        return await action(request, body, "approve", id)

    return app
