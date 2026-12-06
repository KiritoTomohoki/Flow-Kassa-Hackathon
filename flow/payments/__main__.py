"""Read-only shop catalog probe. Writes a schema summary free of provider payloads."""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
from importlib.metadata import version

from contracts.flow_v1 import Context

from .errors import PaymentError
from .gateway import PAYMENT_LIST, REFUND_LIST, TEST_SHOP_ID, list_tool
from .transport import McpTransport


def field_names(fields):
    return sorted(x for x in fields if re.fullmatch(r"[a-z][a-z0-9_]{0,39}", x))


async def catalog(*, check_reads=False):
    if os.getenv("YOOKASSA_SHOP_ID") != TEST_SHOP_ID:
        raise PaymentError("Set YOOKASSA_SHOP_ID=1548828")
    transport = McpTransport(os.getenv("YOOKASSA_MCP_TOKEN", ""))
    ctx = Context("studio", TEST_SHOP_ID, "admin", None, "catalog")
    async with transport.open(ctx) as session:
        tools = {}
        for name, schema in sorted(session.schemas.items()):
            fields = schema.get("properties", {})
            receipt = fields.get("receipt", {})
            tools[name] = {
                "properties": field_names(fields),
                "required": field_names(schema.get("required", [])),
                "receipt_fields": field_names(receipt.get("properties", {}))
                if isinstance(receipt, dict) else [],
                "schema_sha256": hashlib.sha256(
                    json.dumps(schema, sort_keys=True).encode(),
                ).hexdigest(),
            }
            report = {"shop_id": TEST_SHOP_ID, "sdk": version("mcp"), "tools": tools}
        if check_reads:
            names = [
                list_tool(session.schemas, PAYMENT_LIST),
                list_tool(session.schemas, REFUND_LIST),
                "get_receipts" if "get_receipts" in session.schemas else None,
            ]
            if None in names:
                raise PaymentError("One or more read-only MCP tools are unavailable")
            reads = {}
            for name in names:
                result = await session.call(name, {"limit": 1})
                items = result.get("items")
                if not isinstance(items, list):
                    raise PaymentError("MCP read probe did not receive an items list")
                reads[name] = {"sample_count": len(items), "has_next_page": bool(result.get("next_cursor"))}
            report["read_probe"] = reads
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-reads", action="store_true", help="probe payment, refund and receipt lists")
    args = parser.parse_args()
    try:
        asyncio.run(catalog(check_reads=args.check_reads))
    except PaymentError as error:
        raise SystemExit(str(error)) from None
