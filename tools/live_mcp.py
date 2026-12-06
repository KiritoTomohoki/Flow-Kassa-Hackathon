"""Operator helper for the test shop 1548828 only. Prints private payment links to
this terminal; never paste them into Git, screenshots or reports.

    set -a; . ~/.flow-secrets/yookassa.env; set +a
    FLOW_GATEWAY=mcp .venv/bin/python -m tools.live_mcp seed-old      # 3 000 ₽ prepayment of the booking that will be canceled
    FLOW_GATEWAY=mcp .venv/bin/python -m tools.live_mcp status <checkout_id>
Then start a fresh database with FLOW_OLD_TEST_PAYMENT_ID=<payment_id> to demo the refund."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from contracts.flow_v1 import CheckoutRequest, Context
from flow.payments import make_gateway

ADMIN = Context("studio", "1548828", "admin", None, "live-helper")


async def main(cmd, *args):
    g = make_gateway()
    if cmd == "seed-old":
        expires = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        req = CheckoutRequest(
            "seed-old-" + uuid4().hex[:12], "old-" + uuid4().hex[:8], 300000, 600000,
            expires, "Аренда зала 16:00–19:00, исходная бронь", "original@example.com",
        )
        c = await g.create_checkout(ADMIN, req)
        print("checkout", c.checkout_id, c.status, c.amount)
        print("pay (private):", c.url)
    elif cmd == "status":
        c = await g.get_checkout(ADMIN, args[0])
        print("checkout", c.checkout_id, c.status, "payment", c.payment_id, "receipt", c.receipt_status)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
