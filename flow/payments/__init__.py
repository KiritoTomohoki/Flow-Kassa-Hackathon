"""Explicit fake or test-store MCP adapter for Flow's v1 contracts."""

import os

from contracts.flow_v1 import PaymentGateway

from .errors import PaymentError
from .gateway import TEST_SHOP_ID, Gateway
from .receipts import Receipts
from .store import Journal
from .trace import configure_trace
from .transport import McpTransport

__all__ = ["make_gateway"]


def make_gateway() -> PaymentGateway:
    mode = os.getenv("FLOW_GATEWAY")
    if mode not in {"fake", "mcp"}:
        raise PaymentError("Set FLOW_GATEWAY to fake or mcp explicitly")
    db_path = os.getenv("FLOW_PAYMENT_DB", f".flow/payments-{mode}.sqlite")
    if mode == "fake":
        from .fake import FakeGateway
        return FakeGateway(Journal(db_path))
    if os.getenv("YOOKASSA_SHOP_ID") != TEST_SHOP_ID:
        raise PaymentError("Set YOOKASSA_SHOP_ID to the assigned test shop 1548828")
    transport = McpTransport(os.getenv("YOOKASSA_MCP_TOKEN", ""))
    receipts = Receipts.from_env()
    journal = Journal(db_path, mode="mcp")
    configure_trace(os.getenv("FLOW_PAYMENT_TRACE"), journal.path)
    return Gateway(transport, journal, receipts, live=True)
