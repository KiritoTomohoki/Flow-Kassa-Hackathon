"""Private payment journal. Reserve an operation before calling its provider."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from contracts.flow_v1 import Context, Refund

from .errors import ManualReview, PaymentError


@dataclass(frozen=True)
class Operation:
    kind: str
    operation_id: str
    subject: str
    owner: str | None
    amount: int
    fingerprint: str
    result: dict | None


def scope(ctx: Context) -> tuple[str, str]:
    return ctx.shop_id, ctx.branch_id


def fingerprint(request) -> str:
    payload = json.dumps(asdict(request), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class Journal:
    def __init__(self, path: str | Path, *, mode="fake"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                raise PaymentError("Payment database must have permissions 0600")
        finally:
            os.close(fd)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS gateway_mode (id INTEGER PRIMARY KEY, mode TEXT);
                CREATE TABLE IF NOT EXISTS operations (
                    shop TEXT NOT NULL, branch TEXT NOT NULL, kind TEXT NOT NULL,
                    operation_id TEXT NOT NULL, subject TEXT NOT NULL,
                    owner TEXT, amount INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                    provider_id TEXT, payment_id TEXT, result TEXT,
                    PRIMARY KEY (shop, branch, kind, operation_id),
                    UNIQUE (shop, branch, kind, provider_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS checkout_booking
                    ON operations (shop, branch, subject) WHERE kind = 'checkout';
                CREATE UNIQUE INDEX IF NOT EXISTS checkout_payment
                    ON operations (shop, branch, payment_id) WHERE kind = 'checkout';
            """)
        with self.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO gateway_mode VALUES (1, ?)", (mode,))
            if db.execute("SELECT mode FROM gateway_mode WHERE id=1").fetchone()[0] != mode:
                raise PaymentError("Fake and MCP must use separate databases")

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def row(record):
        if record is None:
            return None
        return Operation(
            record["kind"], record["operation_id"], record["subject"], record["owner"],
            record["amount"], record["fingerprint"],
            json.loads(record["result"]) if record["result"] else None,
        )

    def operation(self, ctx, kind, operation_id):
        with self.connect() as db:
            return self.row(db.execute(
                """SELECT * FROM operations
                WHERE shop=? AND branch=? AND kind=? AND operation_id=?""",
                (*scope(ctx), kind, operation_id),
            ).fetchone())

    def provider(self, ctx, kind, provider_id):
        with self.connect() as db:
            return self.row(db.execute(
                """SELECT * FROM operations
                WHERE shop=? AND branch=? AND kind=? AND provider_id=?""",
                (*scope(ctx), kind, provider_id),
            ).fetchone())

    def payment_checkout(self, ctx, payment_id):
        with self.connect() as db:
            return self.row(db.execute(
                """SELECT * FROM operations WHERE shop=? AND branch=?
                AND kind='checkout' AND payment_id=?""",
                (*scope(ctx), payment_id),
            ).fetchone())

    def reserve(
        self, ctx, kind, request, subject, *, captured=0, refunds: list[Refund] = (),
    ):
        """Return False if an identical operation has already been reserved."""
        with self.connect(write=True) as db:
            key = (*scope(ctx), kind, request.operation_id)
            sig = fingerprint(request)
            existing = db.execute(
                """SELECT * FROM operations
                WHERE shop=? AND branch=? AND kind=? AND operation_id=?""", key,
            ).fetchone()
            if existing is not None:
                if existing["fingerprint"] != sig or existing["owner"] != ctx.customer_id:
                    raise PaymentError("Operation payload or owner changed")
                return False
            if kind == "refund":
                self.check_refund_balance(db, ctx, subject, request.amount, captured, refunds)
            try:
                db.execute(
                    """INSERT INTO operations
                    (shop, branch, kind, operation_id, subject, owner, amount, fingerprint)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*key, subject, ctx.customer_id, request.amount, sig),
                )
            except sqlite3.IntegrityError:
                raise ManualReview("Booking already has a checkout operation") from None
        return True

    @staticmethod
    def check_refund_balance(db, ctx, payment_id, amount, captured, refunds):
        remote = {r.refund_id: r for r in refunds}
        committed = sum(r.amount for r in remote.values() if r.status != "canceled")
        local = db.execute(
            """SELECT amount, provider_id, result FROM operations
            WHERE shop=? AND branch=? AND kind='refund' AND subject=?""",
            (*scope(ctx), payment_id),
        )
        for row in local:
            reported = remote.get(row["provider_id"])
            if reported is not None:
                if (
                    reported.amount != row["amount"]
                    or (reported.status == "canceled" and row["result"]
                        and json.loads(row["result"])["status"] == "succeeded")
                ):
                    raise ManualReview("Refund totals require reconciliation")
                continue
            if row["result"] and json.loads(row["result"])["status"] == "canceled":
                continue
            committed += row["amount"]
        if amount > captured - committed:
            raise ManualReview("Refund exceeds the verified available amount")

    def save(self, ctx, operation, result):
        payload = asdict(result)
        kind = operation.kind
        provider_id = payload["checkout_id" if kind == "checkout" else "refund_id"]
        with self.connect(write=True) as db:
            prior = db.execute(
                """SELECT result FROM operations
                WHERE shop=? AND branch=? AND kind=? AND operation_id=?""",
                (*scope(ctx), kind, operation.operation_id),
            ).fetchone()
            if prior["result"]:
                old = json.loads(prior["result"])
                terminal = {"paid", "expired", "canceled", "succeeded"}
                if old["status"] in terminal and payload["status"] != old["status"]:
                    raise ManualReview("Provider status conflicts with a terminal result")
                if old.get("payment_id") and old["payment_id"] != payload["payment_id"]:
                    raise ManualReview("Provider payment ID changed")
            try:
                db.execute(
                    """UPDATE operations SET provider_id=?, payment_id=?, result=?
                    WHERE shop=? AND branch=? AND kind=? AND operation_id=?""",
                    (provider_id, payload["payment_id"], json.dumps(payload),
                     *scope(ctx), kind, operation.operation_id),
                )
            except sqlite3.IntegrityError:
                raise ManualReview("Provider ID already belongs to another operation") from None
