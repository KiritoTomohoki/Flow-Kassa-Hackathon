"""PaymentGateway backed by the discovered ЮKassa MCP tools."""

import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from contracts.flow_v1 import Checkout, CheckoutRequest, Context, Payment, Refund, RefundRequest

from .errors import ManualReview, NotSubmitted, PaymentError
from .receipts import Receipts, kopecks, money
from .store import Journal, Operation
from .trace import record

TEST_SHOP_ID = "1548828"
CHECKOUT_TOOLS = (
    ("invoice", "create_invoice", "get_invoice"),
    ("payment", "create_payment", "get_payment"),
)
PAYMENT_LIST = ("get_payments", "get_payments_list")
REFUND_LIST = ("get_refunds", "get_refunds_list")
PAYMENT_READ = {"get_payment", *PAYMENT_LIST}
REFUND_MUTATION = {"create_refund", "get_refund"}


def list_tool(schemas, names):
    return next((name for name in names if name in schemas), None)


def refund_supported(schemas):
    return (
        REFUND_MUTATION <= schemas.keys()
        and bool(PAYMENT_READ & schemas.keys())
        and list_tool(schemas, REFUND_LIST) is not None
    )


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value):
        raise PaymentError("Invalid payment operation or provider ID")
    return value


def authorize_owner(ctx: Context, operation: Operation | None):
    if operation is None or (ctx.role != "admin" and ctx.customer_id != operation.owner):
        raise PaymentError("Payment operation is outside this context")
    return operation


def payment_url(raw):
    if not isinstance(raw, str) or any(c.isspace() for c in raw):
        return None
    try:
        url = urlsplit(raw)
        host = url.hostname or ""
        if (
            url.scheme == "https"
            and url.username is None and url.password is None
            and url.port in (None, 443)
            and (
                host == "yookassa.ru" or host.endswith(".yookassa.ru")
                or (host == "yoomoney.ru" and url.path.startswith((
                    "/checkout/payments/", "/api-pages/v2/payment-confirm/",
                )))
            )
        ):
            return raw
    except ValueError:
        pass
    return None


def checkout_url(kind, raw):
    if kind == "invoice":
        return payment_url(raw.get("url"))
    details = raw.get("confirmation")
    nested = details.get("confirmation_url") if isinstance(details, dict) else None
    return payment_url(raw.get("confirmation_url") or nested)


async def pages(tools, name, filters):
    schema = tools.schemas[name]
    fields = schema.get("properties", {})
    query = dict(filters)
    if "limit" in fields:
        query["limit"] = 100
    cursor_field = next((f for f in ("next_cursor", "cursor") if f in fields), None)
    seen = set()
    for _ in range(100):
        page = await tools.call(name, query)
        if not isinstance(page.get("items"), list):
            raise PaymentError("MCP collection is incomplete")
        for item in page["items"]:
            if not isinstance(item, dict):
                raise PaymentError("MCP collection contains an invalid item")
            yield item
        cursor = page.get("next_cursor")
        if cursor is None:
            return
        if not cursor_field or not isinstance(cursor, str) or not cursor or cursor in seen:
            break
        seen.add(cursor)
        query[cursor_field] = cursor
    raise ManualReview("MCP pagination did not complete")


class Gateway:
    def __init__(self, transport, journal: Journal, receipts: Receipts, *, live: bool):
        self.transport = transport
        self.journal = journal
        self.receipts = receipts
        self.live = live

    def check_context(self, ctx):
        if not ctx.branch_id or not ctx.shop_id or ctx.role not in {"guest", "admin"}:
            raise PaymentError("Invalid payment context")
        if ctx.role == "guest" and not ctx.customer_id:
            raise PaymentError("Customer identity is required")
        if self.live and (ctx.shop_id != TEST_SHOP_ID or ctx.branch_id != "studio"):
            raise PaymentError("This MCP module is bound to the studio test shop")

    def verify_store(self, ctx, raw):
        recipient = raw.get("recipient")
        if self.live and (
            ("test" in raw and raw["test"] is not True)
            or (
                isinstance(recipient, dict) and "account_id" in recipient
                and str(recipient["account_id"]) != ctx.shop_id
            )
            or ("shop_id" in raw and str(raw["shop_id"]) != ctx.shop_id)
        ):
            raise PaymentError("Provider object is outside the configured test shop")

    async def capabilities(self, ctx):
        self.check_context(ctx)
        async with self.transport.open(ctx) as tools:
            names = set(tools.schemas)
            if not refund_supported(tools.schemas):
                names.discard("create_refund")
            return sorted(names)

    def checkout_operation(self, ctx, operation_id):
        return authorize_owner(ctx, self.journal.operation(ctx, "checkout", operation_id))

    async def recover_checkout(self, ctx, operation_id):
        self.check_context(ctx)
        if self.journal.operation(ctx, "checkout", identifier(operation_id)) is None:
            # Reservation precedes every provider call, so a create may be retried.
            raise NotSubmitted("Checkout was never submitted")
        operation = self.checkout_operation(ctx, operation_id)
        if not operation.result:
            raise ManualReview("Checkout submission has no verified provider ID")
        checkout = Checkout(**operation.result)
        if checkout.status in {"paid", "canceled", "expired"}:
            return checkout
        return await self.get_checkout(ctx, checkout.checkout_id)

    async def create_checkout(self, ctx: Context, request: CheckoutRequest) -> Checkout:
        self.check_context(ctx)
        identifier(request.operation_id)
        if not request.booking_id or request.amount > request.total:
            raise PaymentError("Checkout amount or booking is invalid")
        money(request.total)
        receipt = self.receipts.build(request, partial=request.amount < request.total)
        existing = self.journal.operation(ctx, "checkout", request.operation_id)
        if existing:
            self.journal.reserve(ctx, "checkout", request, request.booking_id)
            return await self.recover_checkout(ctx, request.operation_id)
        try:
            expiry = datetime.strptime(request.expires_at, "%Y-%m-%dT%H:%M:%SZ")
            expiry = expiry.replace(tzinfo=timezone.utc)
        except ValueError:
            raise PaymentError("Checkout expiry must be in UTC") from None
        now = datetime.now(timezone.utc)
        if not now < expiry <= now + timedelta(days=30):
            raise PaymentError("Checkout expiry must be within the next 30 days")

        async with self.transport.open(ctx) as tools:
            selected = next((
                route for route in CHECKOUT_TOOLS
                if route[1] in tools.schemas and route[2] in tools.schemas
                and PAYMENT_READ.intersection(tools.schemas)
            ), None)
            if selected is None:
                raise ManualReview("No MCP checkout route is available")
            kind, create, _ = selected
            item = receipt["items"][0]
            args = {"amount": money(request.amount), "receipt": receipt}
            if kind == "invoice":
                args.update(
                    expires_at=request.expires_at,
                    cart=[{
                        "description": item["description"],
                        "price": item["amount"],
                        "quantity": item["quantity"],
                    }],
                )
            else:
                args["description"] = item["description"]
            tools.validate(create, args)
            if not self.journal.reserve(ctx, "checkout", request, request.booking_id):
                operation = self.checkout_operation(ctx, request.operation_id)
                if operation.result:
                    return Checkout(**operation.result)
                raise ManualReview("Checkout submission has no verified provider ID")
            operation = self.checkout_operation(ctx, request.operation_id)
            raw = await tools.call(create, args)
            provider_id = identifier(raw.get("id"))
            self.verify_store(ctx, raw)
            if kopecks(raw) != request.amount:
                raise ManualReview("Checkout amount changed at the provider")
            url = checkout_url(kind, raw)
            # Record the provider ID before any independent status or receipt reads.
            status = "pending" if raw.get("status") == "pending" else "unknown"
            checkout = Checkout(provider_id, status, request.amount, ctx.shop_id, url=url, kind=kind)
            self.journal.save(ctx, operation, checkout)
            record(create, f"checkout={status}", provider_id, live=self.live)
            return checkout

    async def get_checkout(self, ctx, checkout_id):
        self.check_context(ctx)
        operation = authorize_owner(
            ctx, self.journal.provider(ctx, "checkout", identifier(checkout_id)),
        )
        old = Checkout(**operation.result)
        reader = "get_invoice" if old.kind == "invoice" else "get_payment"
        async with self.transport.open(ctx) as tools:
            raw = await tools.call(reader, {"id": checkout_id})
            self.verify_store(ctx, raw)
            if raw.get("id") != checkout_id or kopecks(raw) != old.amount:
                raise ManualReview("Checkout ID or amount changed at the provider")
            checkout = await self.normalize_checkout(ctx, tools, old, raw)
            self.journal.save(ctx, operation, checkout)
            record(reader, f"checkout={checkout.status} receipt={checkout.receipt_status}",
                   checkout_id, live=self.live)
            return checkout

    async def normalize_checkout(self, ctx, tools, old, raw):
        status = raw.get("status")
        invoice = old.kind == "invoice"
        details = raw.get("payment_details")
        pid = details.get("id") if invoice and isinstance(details, dict) else None
        if status == "succeeded":
            if not invoice:
                pid = old.checkout_id
            if invoice and isinstance(details, dict) and details.get("status") not in (None, "succeeded"):
                return replace(old, status="unknown", url=None)
            if pid:
                payment = (await self.read_payment(ctx, tools, identifier(pid))
                           if invoice else self.payment(ctx, raw))
                if payment.amount != old.amount:
                    raise ManualReview("Linked payment amount does not match checkout")
                if payment.status == "succeeded":
                    receipt = await self.receipt_status(tools, pid, old.receipt_status)
                    return replace(old, status="paid", payment_id=pid, url=None, receipt_status=receipt)
            return replace(old, status="unknown", url=None)
        if status in ("canceled", "expired") and not pid:
            reason = raw.get("cancellation_details")
            expired = invoice and (
                status == "expired" or isinstance(reason, dict) and reason.get("reason") == "expired"
            )
            if status == "expired" and not invoice:
                return replace(old, status="unknown")
            return replace(old, status="expired" if expired else "canceled", url=None)
        if status in ("pending", "waiting_for_capture"):
            return replace(old, status="pending", url=checkout_url(old.kind, raw) or old.url)
        return replace(old, status="unknown", url=old.url)

    async def receipt_status(self, tools, pid, previous):
        if "get_receipts" not in tools.schemas:
            return previous
        try:
            states = set()
            async for row in pages(tools, "get_receipts", {"payment_id": pid}):
                if row.get("payment_id", pid) != pid:
                    raise PaymentError("Receipt refers to a different payment")
                if row.get("type") == "refund":
                    continue
                status = row.get("status")
                if status in ("pending", "succeeded", "canceled"):
                    states.add(status)
            return next((s for s in ("succeeded", "pending", "canceled") if s in states), previous)
        except PaymentError:
            return previous

    def payment(self, ctx, raw):
        self.verify_store(ctx, raw)
        status = raw.get("status")
        if status not in ("pending", "waiting_for_capture", "succeeded", "canceled"):
            status = "unknown"
        return Payment(identifier(raw.get("id")), ctx.shop_id, kopecks(raw), status)

    async def read_payment(self, ctx, tools, pid):
        if "get_payment" in tools.schemas:
            raw = await tools.call("get_payment", {"id": pid})
            if raw.get("id") != pid:
                raise ManualReview("Provider returned a different payment ID")
            return self.payment(ctx, raw)
        name = list_tool(tools.schemas, PAYMENT_LIST)
        if name is None:
            raise ManualReview("MCP payment history is unavailable")
        matches = [
            self.payment(ctx, row) async for row in pages(tools, name, {})
            if row.get("id") == pid
        ]
        if len(matches) != 1:
            raise ManualReview("Payment ID could not be reconciled")
        return matches[0]

    async def list_payments(self, ctx, payment_id):
        self.check_context(ctx)
        pid = identifier(payment_id)
        if ctx.role != "admin":
            authorize_owner(ctx, self.journal.payment_checkout(ctx, pid))
        async with self.transport.open(ctx) as tools:
            return [await self.read_payment(ctx, tools, pid)]

    def refund(self, ctx, raw, pid):
        self.verify_store(ctx, raw)
        if raw.get("payment_id") != pid:
            raise ManualReview("Refund refers to a different payment")
        status = raw.get("status")
        if status not in ("pending", "succeeded", "canceled"):
            status = "unknown"
        return Refund(identifier(raw.get("id")), pid, ctx.shop_id, kopecks(raw), status)

    async def read_refunds(self, ctx, tools, pid):
        name = list_tool(tools.schemas, REFUND_LIST)
        if name is None:
            raise ManualReview("MCP refund history is unavailable")
        rows = [
            self.refund(ctx, row, pid)
            async for row in pages(tools, name, {"payment_id": pid})
        ]
        if len({r.refund_id for r in rows}) != len(rows):
            raise ManualReview("MCP returned duplicate refund IDs")
        return rows

    async def list_refunds(self, ctx, payment_id):
        self.check_context(ctx)
        pid = identifier(payment_id)
        if ctx.role != "admin":
            authorize_owner(ctx, self.journal.payment_checkout(ctx, pid))
        async with self.transport.open(ctx) as tools:
            return await self.read_refunds(ctx, tools, pid)

    def check_admin(self, ctx):
        self.check_context(ctx)
        if ctx.role != "admin":
            raise PaymentError("Refund requires a server-approved administrator context")

    async def recover_refund(self, ctx, operation_id):
        self.check_admin(ctx)
        operation = self.journal.operation(ctx, "refund", identifier(operation_id))
        if operation is None:
            raise NotSubmitted("Refund was never submitted")
        if not operation.result:
            raise ManualReview("Refund submission has no verified provider ID")
        refund = Refund(**operation.result)
        if refund.status in {"succeeded", "canceled"}:
            return refund
        return await self.get_refund(ctx, refund.refund_id)

    async def create_refund(self, ctx: Context, request: RefundRequest) -> Refund:
        self.check_admin(ctx)
        identifier(request.operation_id)
        pid = identifier(request.payment_id)
        receipt = self.receipts.build(request, refund=True)
        if self.journal.operation(ctx, "refund", request.operation_id):
            self.journal.reserve(ctx, "refund", request, pid)
            return await self.recover_refund(ctx, request.operation_id)

        async with self.transport.open(ctx) as tools:
            if not refund_supported(tools.schemas):
                raise ManualReview("MCP refund unavailable. Administrator action is required")
            args = {
                "payment_id": pid,
                "amount": money(request.amount),
                "description": request.description[:250],
                "receipt": receipt,
            }
            tools.validate("create_refund", args)
            payment = await self.read_payment(ctx, tools, pid)
            if payment.status != "succeeded":
                raise ManualReview("Refund requires a verified successful payment")
            previous = await self.read_refunds(ctx, tools, pid)
            if not self.journal.reserve(
                ctx, "refund", request, pid, captured=payment.amount, refunds=previous,
            ):
                operation = self.journal.operation(ctx, "refund", request.operation_id)
                if operation.result:
                    return Refund(**operation.result)
                raise ManualReview("Refund submission has no verified provider ID")
            operation = self.journal.operation(ctx, "refund", request.operation_id)
            raw = await tools.call("create_refund", args)
            result = self.refund(ctx, raw, pid)
            if result.amount != request.amount:
                raise ManualReview("Refund amount changed at the provider")
            self.journal.save(ctx, operation, result)
            record("create_refund", f"refund={result.status}", result.refund_id, live=self.live)
            return result

    async def get_refund(self, ctx, refund_id):
        self.check_admin(ctx)
        operation = self.journal.provider(ctx, "refund", identifier(refund_id))
        if not operation:
            raise PaymentError("Refund is outside this context")
        async with self.transport.open(ctx) as tools:
            raw = await tools.call("get_refund", {"id": refund_id})
            result = self.refund(ctx, raw, operation.subject)
            if result.refund_id != refund_id or result.amount != operation.amount:
                raise ManualReview("Refund ID or amount changed at the provider")
            self.journal.save(ctx, operation, result)
            record("get_refund", f"refund={result.status}", refund_id, live=self.live)
            return result
