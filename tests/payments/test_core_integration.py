"""Run this case once the payment branch is merged into flow/core."""

import importlib.util
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flow.payments.fake import FakeGateway
from flow.payments.store import Journal

from test_gateway import ALEX, ANNA


@unittest.skipUnless(importlib.util.find_spec("flow.finance"), "requires flow/core")
class BookingIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_core_confirms_each_booking_once_with_receipt_failure(self):
        from flow.finance import reconcile, reserve
        from flow.store import stamp

        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "payments.sqlite"
        gateway = FakeGateway(Journal(path))
        d = {
            "branch_id": ALEX.branch_id, "bookings": [], "checkouts": [],
            "queue": {}, "dirty": False, "gateway": "mcp",
        }
        start = datetime.now(timezone.utc) + timedelta(days=1)
        for ctx, offset, hours, total in ((ALEX, 0, 1, 200_000), (ANNA, 1, 2, 400_000)):
            offer = dict(
                id=f"offer-{ctx.customer_id}", customer_id=ctx.customer_id,
                branch_id=ctx.branch_id, source_id="old", status="open",
                start=stamp(start + timedelta(hours=offset)),
                end=stamp(start + timedelta(hours=offset + hours)),
                total=total, due=200_000,
            )
            state = reserve(d, offer)
            await reconcile(d, state, gateway, ctx, initial=True)
            self.assertEqual(state["status"], "pending")
            gateway.simulate_checkout(ctx, state["external"], "paid", receipt_status="canceled")
            d["dirty"] = False

        restarted = FakeGateway(Journal(path))
        for ctx, state in zip((ALEX, ANNA), d["checkouts"], strict=True):
            await reconcile(d, state, restarted, ctx)
            await reconcile(d, state, restarted, ctx)
            self.assertEqual((state["status"], state["receipt_status"]), ("paid", "canceled"))
        self.assertEqual(len(d["bookings"]), 2)
        self.assertEqual(len({b["payment_id"] for b in d["bookings"]}), 2)
        self.assertTrue(all(b["status"] == "confirmed" for b in d["bookings"]))
        total = sum(b["total"] for b in d["bookings"])
        received = sum(b["received"] for b in d["bookings"])
        self.assertEqual((total, received, total - received), (600_000, 400_000, 200_000))
        self.assertNotIn("create_invoice", restarted.transport.calls)
