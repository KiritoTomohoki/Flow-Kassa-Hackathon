"""Read-only shop catalog probe. Writes a schema summary free of provider payloads."""

import asyncio
import hashlib
import json
import logging
import os
import re
from importlib.metadata import version

from contracts.flow_v1 import Context

from .errors import PaymentError
from .gateway import TEST_SHOP_ID
from .transport import McpTransport


def field_names(fields):
    return sorted(x for x in fields if re.fullmatch(r"[a-z][a-z0-9_]{0,39}", x))


async def catalog():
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
        print(json.dumps({"shop_id": TEST_SHOP_ID, "sdk": version("mcp"), "tools": tools}, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(catalog())
    except PaymentError as error:
        raise SystemExit(str(error)) from None
