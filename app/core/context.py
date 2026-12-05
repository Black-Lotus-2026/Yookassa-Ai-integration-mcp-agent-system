from dataclasses import dataclass
from typing import ClassVar

from sqlalchemy import select

from app.core.models import Integration


class OperationError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class Scope:
    organization_id: int
    integration_id: int
    source: str

    def query(self, model):
        return select(model).where(
            model.organization_id == self.organization_id,
            model.integration_id == self.integration_id,
        )

    def lock_integration(self, db):
        db.execute(
            select(Integration.id)
            .where(
                Integration.organization_id == self.organization_id,
                Integration.id == self.integration_id,
            )
            .with_for_update()
        ).scalar_one()

    def get(self, db, model, item_id, *, lock=False):
        query = self.query(model).where(model.id == item_id)
        item = db.scalar(query.with_for_update() if lock else query)
        if item is None:
            raise OperationError(404, "Запись не найдена.")
        return item


@dataclass(frozen=True)
class Actor:
    scope: Scope
    user_id: int
    name: str
    role: str
    organization: str
    csrf_token: str
    request_id: str

    def require(self, *roles):
        if self.role not in roles:
            raise OperationError(403, "У вашей роли нет прав на это действие.")


@dataclass(frozen=True)
class SystemActor:
    """Identify a background operation within one integration."""

    scope: Scope
    request_id: str
    user_id: ClassVar[None] = None


def require_demo(source):
    if source != "demo":
        raise OperationError(409, "Действие доступно в режиме демо.")
