from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.db import utcnow
from app.integrations.yookassa.contracts import (
    PaymentSnapshot,
    RefundSnapshot,
    RefundStatus,
    SourceDenied,
    SourceError,
)


class RefundFacts(BaseModel):
    source: Literal["demo", "yookassa_test"]
    payment: PaymentSnapshot | None
    payment_received_at: datetime | None
    refunds: list[RefundSnapshot] = Field(default_factory=list)
    refunds_received_at: datetime | None = None
    result: Literal["confirmed", "unverified", "payment_unsuccessful"] = "unverified"
    problem: (
        Literal[
            "payment_unavailable",
            "payment_forbidden",
            "history_unavailable",
            "history_forbidden",
            "conflicting_history",
            "check_interrupted",
        ]
        | None
    ) = None
    returned_minor: int | None = None
    pending_minor: int | None = None
    remaining_minor: int | None = None


async def collect_history(reader, facts):
    """Collect and validate paginated refunds for a verified payment.

    Args:
        reader: Payment provider reader for the selected integration.
        facts: Facts to update in place. Must contain a verified payment.

    Returns:
        The updated facts. Missing or conflicting history leaves the balance unverified.
    """
    payment = facts.payment
    refunds = {}
    seen_cursors = set()
    cursor = None
    for _ in range(250):
        try:
            page = await reader.list_refunds(payment.external_id, cursor)
        except SourceDenied:
            facts.problem = "history_forbidden"
            break
        except SourceError:
            facts.problem = facts.problem or "history_unavailable"
            break
        for refund in page.items:
            if (
                refund.payment_external_id != payment.external_id
                or refund.currency != payment.currency
                or refund.status not in RefundStatus
                or (refund.external_id in refunds and refunds[refund.external_id] != refund)
            ):
                facts.problem = "conflicting_history"
                continue
            refunds[refund.external_id] = refund
        facts.refunds = list(refunds.values())
        cursor = page.next_cursor
        if cursor is None:
            if facts.problem is None:
                facts.refunds_received_at = utcnow()
                calculate(facts)
            return facts
        if cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
    facts.problem = facts.problem or "history_unavailable"
    return facts


def calculate(facts):
    if facts.payment.status != "succeeded":
        facts.result = "payment_unsuccessful"
        return facts
    returned = sum(refund.amount_minor for refund in facts.refunds if refund.status == "succeeded")
    pending = sum(refund.amount_minor for refund in facts.refunds if refund.status == "pending")
    remaining = facts.payment.amount_minor - returned - pending
    if remaining < 0:
        facts.problem = "conflicting_history"
        return facts
    facts.result = "confirmed"
    facts.returned_minor = returned
    facts.pending_minor = pending
    facts.remaining_minor = remaining
    return facts
