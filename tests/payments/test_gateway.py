import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from contracts.flow_v1 import CheckoutRequest, Context, RefundRequest
from flow.payments import make_gateway
from flow.payments.errors import ManualReview, PaymentError
from flow.payments.fake import FakeGateway, FakeTools
from flow.payments.store import Journal
from flow.payments.transport import TOOLS

ALEX = Context("studio", "1548828", "guest", "alex", "r")
ANNA = replace(ALEX, customer_id="anna")
ADMIN = replace(ALEX, role="admin", customer_id=None)


def checkout(name, *, total=200_000):
    expiry = datetime.now(timezone.utc) + timedelta(minutes=15)
    return CheckoutRequest(
        name, "booking-" + name, 200_000, total,
        expiry.strftime("%Y-%m-%dT%H:%M:%SZ"), "Аренда зала", "fixture@example.com",
    )


def refund(name, pid, amount=50_000):
    return RefundRequest(name, pid, amount, "Отмена", "fixture@example.com")


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "payments.sqlite"
        self.gateway = self.reopen()

    def reopen(self, **kwargs):
        return FakeGateway(Journal(self.path), **kwargs)

    async def paid(self, *, ctx=ALEX, name="first", receipt_status="succeeded"):
        initial = await self.gateway.create_checkout(ctx, checkout(name))
        self.gateway.simulate_checkout(ctx, initial.checkout_id, "paid", receipt_status=receipt_status)
        return await self.gateway.get_checkout(ctx, initial.checkout_id)

    async def test_two_equal_amounts_linked_to_distinct_bookings_after_restart(self):
        first_request = checkout("extension")
        second_request = checkout("deposit", total=400_000)
        first = await self.gateway.create_checkout(ALEX, first_request)
        second = await self.gateway.create_checkout(ANNA, second_request)
        self.assertNotEqual(first.checkout_id, second.checkout_id)
        self.gateway.simulate_checkout(ALEX, first.checkout_id, "paid")
        self.gateway.simulate_checkout(ANNA, second.checkout_id, "paid")
        restarted = self.reopen()
        a = await restarted.recover_checkout(ALEX, first_request.operation_id)
        b = await restarted.recover_checkout(ANNA, second_request.operation_id)
        self.assertEqual((a.status, b.status, a.amount, b.amount), ("paid", "paid", 200_000, 200_000))
        self.assertEqual(restarted.journal.payment_checkout(ALEX, a.payment_id).subject, first_request.booking_id)
        self.assertEqual(restarted.journal.payment_checkout(ANNA, b.payment_id).subject, second_request.booking_id)
        self.assertNotEqual(a.payment_id, b.payment_id)
        self.assertNotEqual(a.payment_id, a.checkout_id)
        self.assertNotIn("create_invoice", restarted.transport.calls)
        for wrong in (ANNA, replace(ALEX, branch_id="second"), replace(ALEX, shop_id="wrong")):
            with self.assertRaises(PaymentError):
                await restarted.get_checkout(wrong, first.checkout_id)
            with self.assertRaises(PaymentError):
                await restarted.list_payments(wrong, a.payment_id)

    async def test_paid_with_failed_receipt_does_not_create_again(self):
        request = checkout("first")
        initial = await self.gateway.create_checkout(ALEX, request)
        self.gateway.simulate_checkout(ALEX, initial.checkout_id, "paid", receipt_status="canceled")
        result = await self.gateway.get_checkout(ALEX, initial.checkout_id)
        again = await self.reopen().create_checkout(ALEX, request)
        self.assertEqual(again, result)
        self.assertEqual((result.status, result.receipt_status), ("paid", "canceled"))
        self.assertEqual(len(await self.gateway.list_payments(ALEX, result.payment_id)), 1)
        self.assertEqual(self.gateway.transport.calls.count("create_invoice"), 1)

    async def test_refusal_indeterminate_expired(self):
        for state in ("unknown", "canceled", "expired"):
            start = await self.gateway.create_checkout(ALEX, checkout(state))
            self.gateway.simulate_checkout(ALEX, start.checkout_id, state)
            confirmed = await self.gateway.get_checkout(ALEX, start.checkout_id)
            self.assertEqual(confirmed.status, state)
            self.assertIsNone(confirmed.payment_id)

    async def test_timeout_after_creation_and_second_operation_for_same_booking(self):
        request = checkout("timeout")
        self.gateway.transport.timeout_after.add("create_invoice")
        with self.assertRaises(PaymentError):
            await self.gateway.create_checkout(ALEX, request)
        restarted = self.reopen()
        with self.assertRaises(ManualReview):
            await restarted.create_checkout(ALEX, request)
        with self.assertRaises(ManualReview):
            await restarted.create_checkout(ALEX, replace(request, operation_id="another"))
        with self.assertRaises(ManualReview):
            await restarted.recover_checkout(ALEX, request.operation_id)
        self.assertNotIn("create_invoice", restarted.transport.calls)

    async def test_same_operation_cannot_change_payload(self):
        request = checkout("double")
        entered, release = asyncio.Event(), asyncio.Event()
        real_call = FakeTools.call

        async def stalled(tools, name, args):
            if name == "create_invoice":
                entered.set()
                await release.wait()
            return await real_call(tools, name, args)

        with patch.object(FakeTools, "call", stalled):
            task = asyncio.create_task(self.gateway.create_checkout(ALEX, request))
            await asyncio.wait_for(entered.wait(), 1)
            try:
                with self.assertRaises(ManualReview):
                    await self.reopen().create_checkout(ALEX, request)
            finally:
                release.set()
                first = await task
        second = await self.reopen().create_checkout(ALEX, request)
        self.assertEqual(first.checkout_id, second.checkout_id)
        self.assertEqual(self.gateway.transport.calls.count("create_invoice"), 1)
        with self.assertRaises(PaymentError):
            await self.gateway.create_checkout(ALEX, replace(request, amount=100_000))

    async def test_payment_fallback_waits_for_provider_after_local_expiry(self):
        self.gateway = self.reopen(enabled=TOOLS - {"create_invoice", "get_invoice"})
        request = checkout("link")
        started = await self.gateway.create_checkout(ALEX, request)
        self.assertEqual(started.kind, "payment")
        with patch("flow.payments.gateway.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(hours=1)
            result = await self.gateway.get_checkout(ALEX, started.checkout_id)
        self.assertEqual(result.status, "pending")
        self.gateway.simulate_checkout(ALEX, started.checkout_id, "paid")
        paid = await self.gateway.get_checkout(ALEX, started.checkout_id)
        self.assertEqual((paid.status, paid.payment_id), ("paid", started.checkout_id))

    async def test_partial_refund_repeat_full_history_and_admin_guard(self):
        self.gateway = self.reopen(page_size=1)
        paid = await self.paid()
        request = refund("r-one", paid.payment_id, 70_000)
        with self.assertRaises(PaymentError):
            await self.gateway.create_refund(ALEX, request)
        self.gateway.transport.refund_status = "pending"
        one = await self.gateway.create_refund(ADMIN, request)
        self.assertEqual(one.status, "pending")
        # A pending refund must count against the captured amount.
        restarted = self.reopen(page_size=1)
        two = await restarted.create_refund(ADMIN, refund("r-two", paid.payment_id, 50_000))
        self.assertNotEqual(one.refund_id, two.refund_id)
        self.assertEqual(await restarted.create_refund(ADMIN, request), one)
        self.assertEqual(len(await restarted.list_refunds(ADMIN, paid.payment_id)), 2)
        with self.assertRaises(ManualReview):
            await restarted.create_refund(ADMIN, refund("too-much", paid.payment_id, 90_000))
        self.assertEqual(await restarted.get_refund(ADMIN, two.refund_id), two)
        restarted.transport.set_refund_status(ADMIN, one.refund_id, "canceled")
        self.assertEqual((await restarted.get_refund(ADMIN, one.refund_id)).status, "canceled")
        final = await restarted.create_refund(ADMIN, refund("now-fits", paid.payment_id, 150_000))
        self.assertEqual(final.status, "succeeded")

    async def test_lost_refund_counts_when_not_listed_and_is_not_resubmitted(self):
        paid = await self.paid()
        first = refund("lost", paid.payment_id, 130_000)
        self.gateway.transport.timeout_after.add("create_refund")
        with self.assertRaises(PaymentError):
            await self.gateway.create_refund(ADMIN, first)
        # Simulate that provider collection visibility lags its accepted mutation.
        with self.gateway.journal.connect(write=True) as db:
            db.execute("DELETE FROM fake_objects WHERE kind='refund'")
        restarted = self.reopen()
        for retry in (first, refund("another", paid.payment_id, 80_000)):
            with self.assertRaises(ManualReview):
                await restarted.create_refund(ADMIN, retry)
        self.assertNotIn("create_refund", restarted.transport.calls)

    async def test_unsupported_refund_has_manual_outcome(self):
        self.gateway = self.reopen(enabled=TOOLS - {"create_refund"})
        paid = await self.paid()
        self.assertNotIn("create_refund", await self.gateway.capabilities(ADMIN))
        with self.assertRaises(ManualReview):
            await self.gateway.create_refund(ADMIN, refund("manual", paid.payment_id))

    async def test_payment_list_fallback_paginates_and_matches_id(self):
        self.gateway = self.reopen(enabled=TOOLS - {"get_payment"}, page_size=1)
        a = await self.paid()
        b = await self.paid(ctx=ANNA, name="second")
        for supported, unavailable in (
            ("get_payments", "get_payments_list"),
            ("get_payments_list", "get_payments"),
        ):
            with self.subTest(tool=supported):
                gateway = self.reopen(enabled=TOOLS - {"get_payment", unavailable}, page_size=1)
                result = await gateway.list_payments(ANNA, b.payment_id)
                self.assertEqual(result[0].payment_id, b.payment_id)
                self.assertNotEqual(a.payment_id, b.payment_id)
                self.assertEqual(gateway.transport.calls, [supported, supported])

    async def test_hackathon_refund_tool_and_cursor_without_public_list_alias(self):
        self.gateway = self.reopen(
            enabled=TOOLS - {"get_refunds_list", "get_payments_list"}, page_size=1,
        )
        self.assertIn("create_refund", await self.gateway.capabilities(ADMIN))
        paid = await self.paid()
        for name in ("one", "two"):
            await self.gateway.create_refund(ADMIN, refund(name, paid.payment_id))
        self.gateway.transport.calls.clear()
        history = await self.gateway.list_refunds(ADMIN, paid.payment_id)
        self.assertEqual(len(history), 2)
        self.assertEqual(self.gateway.transport.calls, ["get_refunds", "get_refunds"])

    def test_explicit_mode_and_separate_storage(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(PaymentError):
            make_gateway()
        with patch.dict("os.environ", {"FLOW_GATEWAY": "fake", "FLOW_PAYMENT_DB": str(self.path)}):
            self.assertIsInstance(make_gateway(), FakeGateway)
        with self.assertRaises(PaymentError):
            Journal(self.path, mode="mcp")
