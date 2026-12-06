"""One bounded MCP SDK session per gateway call."""

import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta

from .errors import PaymentError
from .trace import LOG

ENDPOINT = "https://mcp.yookassa.ru/hackathon"
TOOLS = frozenset({
    "create_invoice", "get_invoice", "create_payment", "get_payment",
    "get_payments", "get_payments_list", "create_refund", "get_refund",
    "get_refunds", "get_refunds_list", "get_receipts",
})


class McpTransport:
    def __init__(self, token: str):
        if not token or any(c.isspace() for c in token):
            raise PaymentError("Missing or invalid YOOKASSA_MCP_TOKEN")
        self._token = token

    @asynccontextmanager
    async def open(self, ctx):
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async def verify_destination(request):
            if str(request.url) != ENDPOINT:
                raise PaymentError("Unexpected MCP request destination")

        # Run in the payment process; keep SDK payload and session logging out of traces.
        for logger in ("mcp.client.streamable_http", "mcp.client.session", "mcp.shared.session"):
            logging.getLogger(logger).disabled = True
        operation_error = None
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {self._token}"},
                follow_redirects=False,
                # Direct HTTPS by default. FLOW_PAYMENT_PROXY=1 opts into the
                # system proxy and CA bundle for sandboxes with an egress proxy.
                trust_env=os.getenv("FLOW_PAYMENT_PROXY") == "1",
                timeout=httpx.Timeout(8.0),
                event_hooks={"request": [verify_destination]},
            ) as http:
                async with streamable_http_client(
                    ENDPOINT, http_client=http, terminate_on_close=False,
                ) as (read, write, _):
                    async with ClientSession(
                        read, write, read_timeout_seconds=timedelta(seconds=8),
                    ) as session:
                        await session.initialize()
                        tools = await discover(session)
                        try:
                            yield McpTools(session, tools)
                        except PaymentError as error:
                            operation_error = error
        except Exception:
            # SDK exceptions can carry entire replies, tool arguments or headers.
            raise PaymentError("MCP session or operation requires verification") from None
        if operation_error:
            raise operation_error from None


async def discover(session):
    from mcp.types import PaginatedRequestParams

    schemas = {}
    seen = set()
    cursor = None
    for _ in range(100):
        page = await session.list_tools(
            params=PaginatedRequestParams(cursor=cursor) if cursor is not None else None,
        )
        for tool in page.tools:
            if tool.name in schemas:
                raise PaymentError("MCP returned a duplicate tool")
            if tool.name in TOOLS:
                schemas[tool.name] = tool.inputSchema
        cursor = page.nextCursor
        if cursor is None:
            LOG.info("tools/list ok")
            return schemas
        if cursor in seen:
            break
        seen.add(cursor)
    raise PaymentError("MCP catalog pagination did not complete")


class McpTools:
    def __init__(self, session, schemas):
        self.session = session
        self.schemas = schemas

    def validate(self, tool, args):
        from jsonschema.validators import validator_for
        from referencing import Registry

        if tool not in self.schemas:
            raise PaymentError("Required MCP tool is unavailable")
        schema = self.schemas[tool]
        try:
            validator_for(schema)(schema, registry=Registry()).validate(args)
        except Exception:
            raise PaymentError("MCP input schema differs from the supported request") from None

    async def call(self, tool, args):
        self.validate(tool, args)
        try:
            result = await self.session.call_tool(tool, arguments=args)
            body = result_object(result)
        except Exception:
            LOG.info("%s unverified", tool)
            raise PaymentError("MCP tool outcome requires verification") from None
        LOG.info("%s response_received", tool)
        return body


def result_object(result):
    if result.isError:
        raise PaymentError("MCP tool reported an error")
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    if len(result.content) == 1 and result.content[0].type == "text":
        data = json.loads(result.content[0].text)
        if isinstance(data, dict):
            return data
    raise PaymentError("MCP returned an unsupported result format")
