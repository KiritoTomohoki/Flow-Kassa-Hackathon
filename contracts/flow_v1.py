"""Python 3.11+. ISO UTC strings ending Z, half-open slots, integer RUB kopecks."""

from dataclasses import dataclass
from typing import Literal, Protocol

Status = Literal["pending", "paid", "expired", "canceled", "unknown"]
Role = Literal["guest", "admin"]


@dataclass(frozen=True)
class Context:
    branch_id: str
    shop_id: str
    role: Role
    customer_id: str | None
    request_id: str


@dataclass(frozen=True)
class CheckoutRequest:
    operation_id: str
    booking_id: str
    amount: int
    total: int
    expires_at: str
    description: str
    email: str


@dataclass(frozen=True)
class Checkout:
    checkout_id: str  # provider ID
    status: Status
    amount: int
    shop_id: str
    payment_id: str | None = None
    url: str | None = None
    kind: str = "invoice"
    currency: str = "RUB"
    receipt_status: str = "unknown"


@dataclass(frozen=True)
class Payment:
    payment_id: str
    shop_id: str
    amount: int
    status: str  # succeeded required
    currency: str = "RUB"


@dataclass(frozen=True)
class RefundRequest:
    operation_id: str
    payment_id: str
    amount: int
    description: str
    email: str


@dataclass(frozen=True)
class Refund:
    refund_id: str
    payment_id: str
    shop_id: str
    amount: int
    status: Literal["pending", "succeeded", "canceled", "unknown"]
    currency: str = "RUB"


class PaymentGateway(Protocol):
    async def capabilities(self, ctx: Context) -> list[str]: ...
    async def create_checkout(
        self, ctx: Context, request: CheckoutRequest
    ) -> Checkout: ...
    async def get_checkout(self, ctx: Context, checkout_id: str) -> Checkout: ...
    async def list_payments(self, ctx: Context, payment_id: str) -> list[Payment]: ...
    async def list_refunds(self, ctx: Context, payment_id: str) -> list[Refund]: ...
    async def create_refund(self, ctx: Context, request: RefundRequest) -> Refund: ...
    async def get_refund(self, ctx: Context, refund_id: str) -> Refund: ...


@dataclass(frozen=True)
class Slot:
    room_id: str
    start: str
    end: str


@dataclass(frozen=True)
class Calendar:
    timezone: str
    hourly: int
    deposit_percent: int
    features: list[str]
    current: Slot | None
    openings: list[Slot]
    history: list[str]


@dataclass(frozen=True)
class Intent:
    kind: Literal["extend", "new"]
    earliest: str
    hours: int
    budget: int | None = None
    feature: str | None = None
    latest_end: str | None = None


@dataclass(frozen=True)
class Clarification:
    question: str


@dataclass(frozen=True)
class Proposal:
    slot: Slot
    reason: str


class BookingAgent(Protocol):
    async def interpret(
        self, ctx: Context, text: str, calendar: Calendar
    ) -> Intent | Clarification: ...
    async def propose(
        self, ctx: Context, intent: Intent, calendar: Calendar
    ) -> list[Proposal] | Clarification: ...
