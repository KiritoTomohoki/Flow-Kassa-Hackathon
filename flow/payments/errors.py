class PaymentError(RuntimeError):
    """Payment state could not be verified."""


class ManualReview(PaymentError):
    """Keep the hold or refund reservation until an operator reconciles it."""


class NotSubmitted(PaymentError):
    """No operation was reserved, so the provider never received a request."""
