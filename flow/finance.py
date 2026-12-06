from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import HTTPException

from contracts.flow_v1 import CheckoutRequest, RefundRequest

from .calendar import free
from .payment_process import NotSubmitted
from .store import day, event, now, rub, short, span, stamp, uid


def require(condition, code=409):
    if not condition:
        raise HTTPException(code, "Действие недоступно")


def find(d, table, id):
    item = next((x for x in d[table] if x["id"] == id), None)
    require(item, 404)
    return item


def reserve(d, o):
    require(
        not d["dirty"]
        and o["status"] == "open"
        and o["start"] > stamp(now())
        and free(d, o["start"], o["end"])
    )
    o["status"] = "accepted"
    d["queue"].pop(o["customer_id"], None)
    d["dirty"] = True
    b = {
        k: o[k]
        for k in ("branch_id", "customer_id", "start", "end", "total", "source_id")
    }
    b.update(id=uid(), status="held", received=0, payment_id=None)
    d["bookings"].append(b)
    event(
        d,
        "hold",
        f"Клиент согласился на {span(d, o)} за {rub(o['total'])}. "
        f"Слот удержан, открываем счёт на {rub(o['due'])}",
        o["customer_id"],
    )
    x = dict(
        id=uid(),
        branch_id=d["branch_id"],
        customer_id=o["customer_id"],
        booking_id=b["id"],
        offer_id=o["id"],
        amount=o["due"],
        status="unknown",
        url=None,
        payment_id=None,
        receipt_status="unknown",
        expires_at=stamp(now() + timedelta(minutes=15)),
        external=None,
    )
    d["checkouts"].append(x)
    return x


def pay_link(url):
    u = urlsplit(url)
    host = u.hostname or ""
    return (
        u.scheme == "https"
        and not u.username
        and u.port in (None, 443)
        and (
            host in ("yookassa.ru", "yoomoney.ru")
            or host.endswith((".yookassa.ru", ".yoomoney.ru"))
        )
    )


def valid(v, ctx, amount):
    return (
        v.shop_id == ctx.shop_id
        and v.currency == "RUB"
        and type(v.amount) == int
        and v.amount == amount
        and amount > 0
    )


async def paid(g, ctx, pid, amount):
    rows = await g.list_payments(ctx, pid)
    return (
        len(rows) == 1
        and rows[0].payment_id == pid
        and rows[0].status == "succeeded"
        and valid(rows[0], ctx, amount)
    )


async def reconcile(d, x, g, ctx, *, initial=False):
    if x["status"] in ("paid", "expired", "canceled"):
        return
    b = find(d, "bookings", x["booking_id"])
    try:
        if x["external"]:
            v = await g.get_checkout(ctx, x["external"])
        elif not initial and d["gateway"] != "fixture":
            # A lost response is not permission to submit another financial operation.
            lookup = getattr(g, "recover_checkout", None)
            if not lookup:
                x["review_required"] = True
                return
            try:
                v = await lookup(ctx, x["id"])
            except NotSubmitted:
                # The adapter journal proves nothing reached ЮKassa: create once.
                v = await create_checkout(g, ctx, x, b, d)
        else:
            v = await create_checkout(g, ctx, x, b, d)
        require(
            valid(v, ctx, x["amount"])
            and v.checkout_id
            and (not x["external"] or x["external"] == v.checkout_id)
        )
        require(
            not any(y != x and y["external"] == v.checkout_id for y in d["checkouts"])
        )
        x["review_required"] = False
        created = not x["external"]
        x["external"] = v.checkout_id
        x["receipt_status"] = v.receipt_status
        if v.url and pay_link(v.url):
            x["url"] = v.url
        require(v.status in ("pending", "paid", "expired", "canceled", "unknown"))
        if v.status == "paid":
            require(
                v.payment_id
                and not any(y["payment_id"] == v.payment_id for y in d["bookings"])
            )
            require(await paid(g, ctx, v.payment_id, x["amount"]))
            b.update(
                status="confirmed",
                received=x["amount"],
                payment_id=v.payment_id,
                paid_at=stamp(now()),
            )
            x.update(payment_id=v.payment_id, url=None)
        elif v.status in ("expired", "canceled"):
            require(not v.payment_id)
            b["status"] = "canceled"
            x["url"] = None
            d["dirty"] = True
        previous, x["status"] = x["status"], v.status
        tool = tools(d, v.kind)
        ref = short(v.checkout_id)
        if created:
            event(
                d,
                "mcp",
                f"{tool[0]} → {v.status}, счёт {ref}, {rub(x['amount'])}. "
                "Решение: часы удерживаются до подтверждённой оплаты",
                x["customer_id"],
            )
        if v.status != previous and not (created and v.status == "pending"):
            decision = {
                "paid": f"платёж {short(v.payment_id)} сверен, бронь {span(d, b)} "
                f"подтверждена, поступило {rub(x['amount'])}"
                + (f", остаток {rub(b['total'] - x['amount'])}" if b["total"] > x["amount"] else ""),
                "expired": "срок счёта истёк без оплаты, часы освобождены и "
                "предлагаются следующему",
                "canceled": "счёт отменён без оплаты, часы освобождены",
                "pending": "ждём оплату, часы удерживаются",
                "unknown": "статус неясен, часы удерживаются до сверки",
            }[v.status]
            event(d, "mcp", f"{tool[1]} → {v.status}. Решение: {decision}", x["customer_id"])
        if v.status == "paid" and v.receipt_status not in ("succeeded", "unknown"):
            event(
                d,
                "receipt",
                "Чек: "
                + {"pending": "в обработке", "canceled": "не доставлен"}.get(
                    v.receipt_status, v.receipt_status
                )
                + ". Оплата засчитана, доставка чека отслеживается отдельно",
                x["customer_id"],
            )
    except HTTPException:
        # The provider answered, but the answer failed verification: never trust it.
        unverified(d, x, "Ответ ЮKassa не прошёл проверку суммы, магазина или связи с бронью")
        x["status"] = "unknown"
    except Exception:
        # No answer at all. A failed read does not change the provider state, so an
        # open invoice stays pending; without a provider ID the outcome is unknown.
        if not (x["external"] and x["status"] == "pending"):
            x["status"] = "unknown"
        unverified(d, x, "Платёжный сервис не ответил вовремя")
        x["review_required"] = not x["external"] and d["gateway"] != "fixture"
    else:
        x["stale"] = False
    x["checked_at"] = stamp(now())


async def refresh_receipt(d, x, g, ctx):
    """Receipt delivery is tracked apart from the payment: a paid booking stays paid."""
    try:
        v = await g.get_checkout(ctx, x["external"])
    except Exception:
        return
    if v.checkout_id == x["external"] and v.status == "paid" and v.receipt_status != x["receipt_status"]:
        x["receipt_status"] = v.receipt_status
        event(d, "receipt", f"Чек по оплате {short(v.payment_id)}: " + {"succeeded": "отправлен", "canceled": "не доставлен, оплата засчитана"}.get(v.receipt_status, v.receipt_status), x["customer_id"])


def unverified(d, x, why):
    if not x.get("stale"):
        event(
            d,
            "mcp",
            f"{why}. Решение: часы удерживаются, повторный счёт не создаётся, "
            "сверка повторяется каждые 2 с",
            x["customer_id"],
        )
    x["stale"] = True


def tools(d, kind="invoice"):
    if d["gateway"] == "fixture":
        return "Симулятор: создан счёт", "Симулятор: статус счёта"
    if kind == "payment":
        return "ЮKassa MCP create_payment", "ЮKassa MCP get_payment"
    return "ЮKassa MCP create_invoice", "ЮKassa MCP get_invoice"


def create_checkout(g, ctx, x, b, d):
    return g.create_checkout(
        ctx,
        CheckoutRequest(
            x["id"],
            b["id"],
            x["amount"],
            b["total"],
            x["expires_at"],
            f"Аренда зала {day(d, b)}, {span(d, b)}",
            b["customer_id"] + "@example.com",
        ),
    )


async def refund(d, r, g, ctx, save):
    if r["status"] in ("succeeded", "canceled", "manual"):
        return
    b = find(d, "bookings", r["booking_id"])
    pid = b["payment_id"]
    require(b["status"] == "canceled" and pid and r["amount"] > 0)
    try:
        if r.get("external"):
            v = await g.get_refund(ctx, r["external"])
        else:
            v = None
            if r.get("submitted") and d["gateway"] != "fixture":
                lookup = getattr(g, "recover_refund", None)
                if not lookup:
                    r["status"] = "manual"
                    return
                try:
                    v = await lookup(ctx, r["id"])
                except NotSubmitted:
                    r["submitted"] = False
        if v is None:
            if "create_refund" not in await g.capabilities(ctx):
                r["status"] = "manual"
                return
            require(await paid(g, ctx, pid, b["received"]))
            prior = await g.list_refunds(ctx, pid)
            require(all(t.payment_id == pid and valid(t, ctx, t.amount) for t in prior))
            available = b["received"] - sum(
                t.amount for t in prior if t.status != "canceled"
            )
            if available < r["amount"]:
                r["status"] = "manual"
                event(
                    d,
                    "refund",
                    f"Возврат {rub(r['amount'])} передан администратору: "
                    f"с учётом прошлых возвратов доступно {rub(max(available, 0))}",
                )
                return
            r["prior"] = sum(t.amount for t in prior if t.status != "canceled")
            r["submitted"] = True
            r["status"] = "unknown"
            save(d)
            v = await g.create_refund(
                ctx,
                RefundRequest(
                    r["id"],
                    pid,
                    r["amount"],
                    "Отмена " + b["id"],
                    "original@example.com",
                ),
            )
        require(
            v.refund_id
            and v.payment_id == pid
            and valid(v, ctx, r["amount"])
            and v.status in ("pending", "succeeded", "canceled", "unknown")
        )
        require(not r.get("external") or r["external"] == v.refund_id)
        if r.get("external") != v.refund_id or r["status"] != v.status:
            label = "Симулятор" if d["gateway"] == "fixture" else "ЮKassa MCP " + (
                "get_refund" if r.get("external") else "create_refund"
            )
            event(
                d,
                "refund",
                f"{label} → {v.status}. Возврат {rub(r['amount'])} по исходному платежу "
                f"{short(pid)} одобрен администратором; прошлые возвраты "
                f"{rub(r.get('prior', 0))}. Считается отдельно от новых поступлений",
            )
        r.update(external=v.refund_id, status=v.status)
    except Exception:
        r["status"] = "unknown" if r.get("approved") else "requested"
