from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import HTTPException

from contracts.flow_v1 import CheckoutRequest, RefundRequest

from .calendar import free
from .store import now, stamp, uid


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
            v = await lookup(ctx, x["id"])
        else:
            v = await g.create_checkout(
                ctx,
                CheckoutRequest(
                    x["id"],
                    b["id"],
                    x["amount"],
                    b["total"],
                    x["expires_at"],
                    "Аренда зала " + b["start"],
                    b["customer_id"] + "@example.com",
                ),
            )
        require(
            valid(v, ctx, x["amount"])
            and v.checkout_id
            and (not x["external"] or x["external"] == v.checkout_id)
        )
        require(
            not any(y != x and y["external"] == v.checkout_id for y in d["checkouts"])
        )
        x["review_required"] = False
        x["external"] = v.checkout_id
        x["receipt_status"] = v.receipt_status
        if v.url:
            u = urlsplit(v.url)
            if (
                u.scheme == "https"
                and u.hostname
                and (u.hostname == "yookassa.ru" or u.hostname.endswith(".yookassa.ru"))
                and not u.username
            ):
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
        x["status"] = v.status
    except Exception:
        x["status"] = "unknown"
    x["checked_at"] = stamp(now())


async def refund(d, r, g, ctx, save):
    if r["status"] in ("succeeded", "canceled", "manual"):
        return
    b = find(d, "bookings", r["booking_id"])
    pid = b["payment_id"]
    require(b["status"] == "canceled" and pid and r["amount"] > 0)
    try:
        if r.get("external"):
            v = await g.get_refund(ctx, r["external"])
        elif r.get("submitted") and d["gateway"] != "fixture":
            lookup = getattr(g, "recover_refund", None)
            if not lookup:
                r["status"] = "manual"
                return
            v = await lookup(ctx, r["id"])
        else:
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
                return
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
        r.update(external=v.refund_id, status=v.status)
    except Exception:
        r["status"] = "unknown" if r.get("approved") else "requested"
