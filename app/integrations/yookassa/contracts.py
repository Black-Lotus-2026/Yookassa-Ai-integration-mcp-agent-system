from datetime import datetime
from typing import Annotated, Protocol

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.schemas import MAX_MINOR, ExternalID, as_utc

PaymentStatus = {"pending", "waiting_for_capture", "succeeded", "canceled"}
RefundStatus = {"pending", "succeeded", "canceled"}


class SourceError(Exception):
    pass


class SourceMissing(SourceError):
    pass


class SourceDenied(SourceError):
    pass


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    external_id: ExternalID
    amount_minor: int = Field(strict=True, gt=0, le=MAX_MINOR)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    status: str = Field(min_length=1, max_length=32)
    created_at: Annotated[datetime, AfterValidator(as_utc)] | None = None


class PaymentSnapshot(Snapshot):
    pass


class RefundSnapshot(Snapshot):
    payment_external_id: ExternalID
    reason: str | None = Field(default=None, max_length=128)


class RefundPage(BaseModel):
    items: list[RefundSnapshot]
    next_cursor: str | None = Field(default=None, min_length=1, max_length=4096)


class PaymentReader(Protocol):
    async def get_payment(self, external_id: str) -> PaymentSnapshot: ...

    async def list_refunds(self, payment_id: str, cursor: str | None) -> RefundPage: ...

    async def get_refund(self, external_id: str) -> RefundSnapshot: ...
