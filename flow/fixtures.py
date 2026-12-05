"""Offline script for core acceptance only. No network or model."""

import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from contracts.flow_v1 import (
    Checkout,
    Clarification,
    Intent,
    Payment,
    Proposal,
    Refund,
    Slot,
)

from .store import dt, stamp


class Agent:
    async def interpret(self, ctx, text, calendar):
        if calendar.current and ("час" in text or "после нас" in text):
            return Intent("extend", calendar.current.end, 1)
        history = " ".join(calendar.history + [text]).lower()
        if "17" not in history or "час" not in history:
            return Clarification("Уточните время и длительность")
        budgets = re.findall(r"(\d[ \d]*?)\s*(?:₽|руб)", history)
        budget = int(budgets[-1].replace(" ", "")) * 100 if budgets else None
        a = (
            dt(calendar.openings[0].start)
            .astimezone(ZoneInfo(calendar.timezone))
            .replace(hour=17)
        )
        return Intent(
            "new", stamp(a), 2, budget, "white", stamp(a + timedelta(hours=2))
        )

    async def propose(self, ctx, intent, calendar):
        if intent.budget is not None and intent.budget < calendar.hourly * intent.hours:
            return Clarification("Стоимость выше бюджета. Изменить лимит?")
        return [
            Proposal(
                Slot(
                    "white",
                    intent.earliest,
                    stamp(dt(intent.earliest) + timedelta(hours=intent.hours)),
                ),
                "Продление в том же зале"
                if intent.kind == "extend"
                else "Белый фон, два часа подряд",
            )
        ]


class Gateway:
    def __init__(self, d):
        self.d = d

    async def capabilities(self, ctx):
        return ["create_refund"]

    async def create_checkout(self, ctx, request):
        self.d["sim"].setdefault(
            request.operation_id, dict(status="pending", amount=request.amount)
        )
        return await self.get_checkout(ctx, request.operation_id)

    async def get_checkout(self, ctx, checkout_id):
        x = self.d["sim"][checkout_id]
        return Checkout(
            checkout_id,
            x["status"],
            x["amount"],
            ctx.shop_id,
            "p-" + checkout_id if x["status"] == "paid" else None,
        )

    async def list_payments(self, ctx, payment_id):
        if payment_id == "old-payment":
            amount = self.d["bookings"][1]["received"]
        else:
            x = self.d["sim"].get(payment_id.removeprefix("p-"))
            if not x or x["status"] != "paid":
                return []
            amount = x["amount"]
        return [Payment(payment_id, ctx.shop_id, amount, "succeeded")]

    async def list_refunds(self, ctx, payment_id):
        return [
            await self.get_refund(ctx, r["id"])
            for r in self.d["refunds"]
            if r["status"] == "succeeded"
        ]

    async def create_refund(self, ctx, request):
        return await self.get_refund(ctx, request.operation_id)

    async def get_refund(self, ctx, refund_id):
        r = next(r for r in self.d["refunds"] if r["id"] == refund_id)
        return Refund(refund_id, "old-payment", ctx.shop_id, r["amount"], "succeeded")
