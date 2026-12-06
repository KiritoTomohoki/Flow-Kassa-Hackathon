"""Exercise the pinned SDK over an in-memory HTTP transport."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from flow.payments.errors import PaymentError
from flow.payments.gateway import Gateway
from flow.payments.receipts import Receipts
from flow.payments.store import Journal
from flow.payments.transport import ENDPOINT, McpTransport

from test_gateway import ALEX, checkout


def schema(*fields, required=()):
    return {
        "type": "object",
        "properties": dict.fromkeys(fields, {}),
        "required": list(required),
        "additionalProperties": False,
    }


class SDKTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "live.sqlite"
        self.gateway = Gateway(
            McpTransport("mock-token"), Journal(path, mode="mcp"),
            Receipts("receipt@example.com", 2, 1), live=True,
        )

    def client(self, handler):
        async_client = httpx.AsyncClient
        return patch("httpx.AsyncClient", side_effect=lambda **kw: async_client(
            transport=httpx.MockTransport(handler), **kw,
        ))

    async def test_sdk_discovery_receipt_and_financial_status(self):
        calls = []
        schemas = {
            "create_invoice": schema("amount", "receipt", "expires_at", "cart",
                                     required=("amount", "receipt", "expires_at", "cart")),
            "get_invoice": schema("id", required=("id",)),
            "get_payment": schema("id", required=("id",)),
            "get_receipts": schema("payment_id", "limit", "cursor", required=("payment_id",)),
        }
        amount = {"value": "2000.00", "currency": "RUB"}

        async def handler(request):
            self.assertEqual(str(request.url), ENDPOINT)
            self.assertEqual(request.headers["Authorization"], "Bearer mock-token")
            msg = json.loads(request.content)
            method = msg["method"]
            params = msg.get("params", {})
            calls.append(method)
            if method == "initialize":
                result = {"protocolVersion": params["protocolVersion"],
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "local", "version": "1"}}
            elif method == "notifications/initialized":
                return httpx.Response(202)
            elif method == "tools/list":
                selected = (list(schemas)[2:] if params.get("cursor") else list(schemas)[:2])
                result = {"tools": [{"name": t, "inputSchema": schemas[t]} for t in selected]}
                if not params.get("cursor"):
                    result["nextCursor"] = "page-2"
            else:
                name, args = params["name"], params["arguments"]
                calls.append(name)
                raw = {"id": "invoice-1", "status": "pending", "amount": amount}
                if name == "create_invoice":
                    self.assertEqual(args["cart"][0]["price"], amount)
                    self.assertEqual(args["receipt"]["customer"], {"email": "receipt@example.com"})
                    self.assertEqual(args["receipt"]["tax_system_code"], 2)
                    self.assertEqual(args["receipt"]["items"][0]["payment_mode"], "partial_prepayment")
                    raw["url"] = "https://yookassa.ru/pay/test"
                elif name == "get_invoice":
                    self.assertEqual(args, {"id": "invoice-1"})
                    raw.update(status="succeeded", payment_details={"id": "payment-1", "status": "succeeded"})
                elif name == "get_payment":
                    self.assertEqual(args, {"id": "payment-1"})
                    raw.update(id="payment-1", status="succeeded", test=True)
                elif name == "get_receipts":
                    if args.get("cursor"):
                        raw = {"items": [{"payment_id": "payment-1", "status": "canceled"}]}
                    else:
                        raw = {"items": [], "next_cursor": "next"}
                result = {"content": [{"type": "text", "text": json.dumps(raw)}]}
                if name == "get_payment":
                    result["structuredContent"] = raw
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

        with self.client(handler):
            before = await self.gateway.create_checkout(ALEX, checkout("sdk", total=400_000))
            after = await self.gateway.get_checkout(ALEX, before.checkout_id)
        self.assertEqual(before.status, "pending")
        self.assertEqual((after.status, after.payment_id, after.receipt_status), ("paid", "payment-1", "canceled"))
        self.assertEqual(calls.count("create_invoice"), 1)
        self.assertEqual(calls.count("tools/list"), 4)
        self.assertEqual(calls.count("get_receipts"), 2)

    async def test_sdk_never_follows_redirect_with_token(self):
        requests = []

        async def handler(request):
            requests.append(str(request.url))
            return httpx.Response(307, headers={"location": "https://example.invalid/elsewhere"})

        with self.client(handler), self.assertRaises(PaymentError):
            await self.gateway.capabilities(ALEX)
        self.assertEqual(requests, [ENDPOINT])
