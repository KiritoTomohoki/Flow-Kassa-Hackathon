import os
import re
from dataclasses import dataclass

from .errors import PaymentError


def money(amount: int) -> dict:
    if type(amount) is not int or amount <= 0:
        raise PaymentError("Use a positive integer amount in kopecks")
    rubles, kopecks = divmod(amount, 100)
    return {"value": f"{rubles}.{kopecks:02}", "currency": "RUB"}


def kopecks(raw: dict) -> int:
    amount = raw.get("amount")
    if not isinstance(amount, dict) or amount.get("currency") != "RUB":
        raise PaymentError("Provider did not return a RUB amount")
    value = amount.get("value")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,14}\.[0-9]{2}", value):
        raise PaymentError("Provider amount format is invalid")
    return int(value.replace(".", ""))


@dataclass(frozen=True)
class Receipts:
    email: str | None
    tax_system: int
    vat: int
    refund_mode: str = "partial_prepayment"

    @classmethod
    def from_env(cls):
        try:
            tax = int(os.environ["YOOKASSA_RECEIPT_TAX_SYSTEM_CODE"])
            vat = int(os.environ["YOOKASSA_RECEIPT_VAT_CODE"])
            email = os.environ["YOOKASSA_TEST_RECEIPT_EMAIL"].strip()
            mode = os.getenv("YOOKASSA_REFUND_PAYMENT_MODE", "partial_prepayment")
            if mode not in {"partial_prepayment", "full_payment", "prepayment"}:
                raise ValueError
            if tax not in range(1, 7) or vat not in range(1, 13) or not valid_email(email):
                raise ValueError
        except (KeyError, ValueError):
            raise PaymentError("Configure test receipt email, tax system and VAT codes") from None
        return cls(email, tax, vat, mode)

    def build(self, request, *, partial=False, refund=False):
        email = self.email or request.email
        if not valid_email(email) or not request.description.strip():
            raise PaymentError("Receipt requires an email and service description")
        prefix = "Предоплата. " if partial else ""
        mode = "partial_prepayment" if partial else "full_payment"
        if refund:
            mode = self.refund_mode
        return {
            "customer": {"email": email},
            "items": [{
                "description": (prefix + request.description)[:128],
                "quantity": 1,
                "amount": money(request.amount),
                "vat_code": self.vat,
                "measure": "piece",
                "payment_subject": "service",
                "payment_mode": mode,
            }],
            "internet": True,
            "tax_system_code": self.tax_system,
        }


def valid_email(email: str) -> bool:
    return len(email) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) is not None
