"""Persistent in-process provider for fixtures. Never makes network requests."""

import json
from contextlib import asynccontextmanager
from uuid import uuid4

from .errors import PaymentError
from contracts.flow_v1 import Checkout

from .gateway import Gateway, authorize_owner
from .receipts import Receipts
from .store import scope
from .transport import TOOLS


class FakeTransport:
    def __init__(self, journal, *, enabled=TOOLS, page_size=100):
        self.journal = journal
        self.schemas = {name: {"properties": {}} for name in enabled}
        for name in ("get_payments_list", "get_refunds_list", "get_receipts"):
            if name in self.schemas:
                cursor = "cursor" if name == "get_receipts" else "next_cursor"
                self.schemas[name]["properties"] = {"limit": {}, cursor: {}}
        self.page_size = page_size
        self.timeout_after = set()
        self.refund_status = "succeeded"
        self.calls = []
        with journal.connect(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS fake_objects (
                    shop TEXT NOT NULL, branch TEXT NOT NULL,
                    kind TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY (shop, branch, kind, id)
                )
            """)

    @asynccontextmanager
    async def open(self, ctx):
        yield FakeTools(self, ctx)

    def simulate(self, ctx, checkout, status, *, receipt_status):
        with self.journal.connect(write=True) as db:
            raw = load(db, ctx, checkout.kind, checkout.checkout_id)
            if raw["status"] in {"succeeded", "canceled", "expired"}:
                if raw["status"] != status:
                    raise PaymentError("Fixture checkout is terminal")
                return
            raw["status"] = status
            if status == "succeeded":
                pid = "payment-" + uuid4().hex if checkout.kind == "invoice" else checkout.checkout_id
                raw["payment_details"] = {"id": pid, "status": "succeeded"}
                save(db, ctx, "payment", {"id": pid, "amount": raw["amount"], "status": status})
                save(db, ctx, "receipt", {
                    "id": "receipt-" + pid, "payment_id": pid, "status": receipt_status,
                })
            save(db, ctx, checkout.kind, raw)

    def set_refund_status(self, ctx, refund_id, status):
        with self.journal.connect(write=True) as db:
            raw = load(db, ctx, "refund", refund_id)
            raw["status"] = status
            save(db, ctx, "refund", raw)


def load(db, ctx, kind, id):
    row = db.execute(
        "SELECT data FROM fake_objects WHERE shop=? AND branch=? AND kind=? AND id=?",
        (*scope(ctx), kind, id),
    ).fetchone()
    if row is None:
        raise PaymentError("Fixture provider object does not exist")
    return json.loads(row["data"])


def save(db, ctx, kind, raw):
    db.execute(
        "INSERT OR REPLACE INTO fake_objects VALUES (?, ?, ?, ?, ?)",
        (*scope(ctx), kind, raw["id"], json.dumps(raw)),
    )


class FakeTools:
    def __init__(self, transport, ctx):
        self.transport = transport
        self.ctx = ctx
        self.schemas = transport.schemas

    def validate(self, tool, args):
        if tool not in self.schemas:
            raise PaymentError("Fixture tool is unavailable")

    async def call(self, tool, args):
        self.validate(tool, args)
        self.transport.calls.append(tool)
        journal = self.transport.journal
        if tool.startswith("create_"):
            kind = tool.removeprefix("create_")
            with journal.connect(write=True) as db:
                raw = self.create(db, kind, args)
            if tool in self.transport.timeout_after:
                self.transport.timeout_after.remove(tool)
                raise PaymentError("Fixture lost the response after creating the operation")
            return raw
        with journal.connect() as db:
            if tool in {"get_payments_list", "get_refunds_list", "get_receipts"}:
                return self.list(db, tool, args)
            return load(db, self.ctx, tool.removeprefix("get_"), args["id"])

    def create(self, db, kind, args):
        item, = args["receipt"]["items"]
        if item["amount"] != args["amount"] or item["quantity"] != 1:
            raise PaymentError("Receipt does not match fixture amount")
        raw = {
            "id": kind + "-" + uuid4().hex,
            "status": "pending",
            "amount": args["amount"],
        }
        if kind == "refund":
            raw.update(payment_id=args["payment_id"], status=self.transport.refund_status)
        save(db, self.ctx, kind, raw)
        return raw

    def list(self, db, tool, args):
        kind = {
            "get_payments_list": "payment", "get_refunds_list": "refund", "get_receipts": "receipt",
        }[tool]
        objects = db.execute(
            "SELECT data FROM fake_objects WHERE shop=? AND branch=? AND kind=? ORDER BY id",
            (*scope(self.ctx), kind),
        )
        rows = [json.loads(row["data"]) for row in objects]
        if "payment_id" in args:
            rows = [row for row in rows if row.get("payment_id") == args["payment_id"]]
        start = int(args.get("next_cursor", args.get("cursor", "0")))
        end = start + self.transport.page_size
        return {"items": rows[start:end], "next_cursor": str(end) if end < len(rows) else None}


class FakeGateway(Gateway):
    def __init__(self, journal, *, enabled=TOOLS, page_size=100):
        super().__init__(
            FakeTransport(journal, enabled=enabled, page_size=page_size),
            journal, Receipts(None, 1, 1), live=False,
        )

    def simulate_checkout(self, ctx, checkout_id, status, *, receipt_status="succeeded"):
        self.check_context(ctx)
        if status not in {"paid", "canceled", "expired", "pending", "unknown"}:
            raise PaymentError("Invalid fixture checkout status")
        if receipt_status not in {"succeeded", "canceled", "pending"}:
            raise PaymentError("Invalid fixture receipt status")
        operation = authorize_owner(ctx, self.journal.provider(ctx, "checkout", checkout_id))
        checkout = Checkout(**operation.result)
        self.transport.simulate(
            ctx, checkout, "succeeded" if status == "paid" else status, receipt_status=receipt_status,
        )
