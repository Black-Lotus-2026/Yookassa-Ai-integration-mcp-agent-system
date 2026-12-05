import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, field_validator

MAX_MINOR = 999_999_999_999_999

ExternalID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Укажите часовой пояс даты.")
    return value.astimezone(UTC)


def minor_units(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,13}(?:[.,][0-9]{1,2})?", value):
        raise ValueError("Укажите сумму в рублях с точностью до копеек.")
    amount = int(Decimal(value.replace(",", ".")) * 100)
    if not 0 < amount <= MAX_MINOR:
        raise ValueError("Сумма должна быть положительной.")
    return amount


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SignIn(Input):
    username: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    password: Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=256)]
    organization: Annotated[str, StringConstraints(min_length=1, max_length=64)]


class InvoiceDraft(Input):
    title: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    amount: Annotated[str, StringConstraints(min_length=1, max_length=16)]
    due_at: Annotated[datetime, AfterValidator(as_utc)]

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value):
        minor_units(value)
        return value


class PaymentLookup(Input):
    external_id: ExternalID


class CaseDraft(Input):
    payment_id: int
    description: Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class Resolution(Input):
    comment: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
