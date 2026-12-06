"""Private pipe to the payment adapter. Only contract DTOs cross the boundary."""

import asyncio
import json
import os
import subprocess
import sys
import threading
from contextlib import redirect_stdout
from dataclasses import asdict

from contracts.flow_v1 import (
    Checkout,
    CheckoutRequest,
    Context,
    Payment,
    Refund,
    RefundRequest,
)

RESULTS = {
    "capabilities": None,
    "create_checkout": Checkout,
    "get_checkout": Checkout,
    "list_payments": Payment,
    "list_refunds": Refund,
    "create_refund": Refund,
    "get_refund": Refund,
    "recover_checkout": Checkout,
    "recover_refund": Refund,
}
REQUESTS = {"create_checkout": CheckoutRequest, "create_refund": RefundRequest}


BASE_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "SSL_CERT_FILE")
PROXY_ENV = ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")


class NotSubmitted(LookupError):
    """The payment journal holds no reservation: nothing was sent to the provider."""


def child_env(environ, token):
    """Only what the adapter needs. The LLM key and other server settings stay out."""
    allowed = BASE_ENV + (PROXY_ENV if environ.get("FLOW_PAYMENT_PROXY") == "1" else ())
    env = {
        k: v
        for k, v in environ.items()
        if k in allowed or k.startswith(("YOOKASSA_", "FLOW_PAYMENT"))
    }
    env["FLOW_GATEWAY"] = "mcp"  # make_gateway requires an explicit mode
    env["YOOKASSA_MCP_TOKEN"] = token
    return env


class PaymentProcess:
    def __init__(self):
        token = os.environ.pop("YOOKASSA_MCP_TOKEN")
        env = child_env(os.environ, token)
        self.lock = threading.Lock()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "flow.payment_process"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
        )
        hello = self.proc.stdout.readline().split()
        self.methods = set(hello[1:])
        if (
            hello[:1] != ["ready"]
            or not (RESULTS.keys() - {"recover_checkout", "recover_refund"})
            <= self.methods
        ):
            self.close()
            raise RuntimeError(
                "Payment module unavailable. Check installation and server configuration."
            )

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=5)
        self.proc.stdin.close()
        self.proc.stdout.close()

    def exchange(self, data):
        with self.lock:
            self.proc.stdin.write(json.dumps(data) + "\n")
            self.proc.stdin.flush()
            return json.loads(self.proc.stdout.readline())

    def __getattr__(self, name):
        if name not in self.methods:
            raise AttributeError(name)

        async def call(ctx, *args):
            if ctx.shop_id != "1548828" or ctx.branch_id != "studio":
                raise ValueError("Wrong shop")
            result = await asyncio.to_thread(
                self.exchange,
                [
                    name,
                    asdict(ctx),
                    [asdict(a) if name in REQUESTS else a for a in args],
                ],
            )
            if result.get("error") == "not_submitted":
                raise NotSubmitted(name)
            if "error" in result:
                raise RuntimeError("Payment verification required")
            data = result["data"]
            cls = RESULTS[name]
            if cls is None:
                return data
            return [cls(**x) for x in data] if name.startswith("list_") else cls(**data)

        return call


async def serve(out):
    from flow.payments import make_gateway

    gateway = make_gateway()
    print(
        "ready",
        *(name for name in RESULTS if callable(getattr(gateway, name, None))),
        file=out,
        flush=True,
    )
    while line := await asyncio.to_thread(sys.stdin.readline):
        try:
            name, raw, args = json.loads(line)
            ctx = Context(**raw)
            if (
                name not in RESULTS
                or ctx.shop_id != "1548828"
                or ctx.branch_id != "studio"
            ):
                raise ValueError
            if name in REQUESTS:
                args = [REQUESTS[name](**args[0])]
            async with asyncio.timeout(30):
                result = await getattr(gateway, name)(ctx, *args)
            payload = json.dumps({"data": result}, default=asdict)
            if os.environ["YOOKASSA_MCP_TOKEN"] in payload:
                raise ValueError
        except Exception as error:
            # Adapter errors carry no payload across; only "never submitted" is told apart.
            payload = (
                '{"error":"not_submitted"}'
                if type(error).__name__ == "NotSubmitted"
                else '{"error":true}'
            )
        print(payload, file=out, flush=True)


if __name__ == "__main__":
    out = sys.stdout
    with redirect_stdout(sys.stderr):
        asyncio.run(serve(out))
