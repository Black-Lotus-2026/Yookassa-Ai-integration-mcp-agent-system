from app.core.context import OperationError
from app.core.db import utcnow
from app.core.models import Payment
from app.integrations.yookassa.contracts import PaymentStatus, SourceError, SourceMissing
from app.modules.audit.service import record


def mark_checking(payment, attempted_at):
    payment.revision += 1
    payment.check_state = "checking"
    payment.attempted_at = attempted_at


def begin_check(sessions, scope, external_id):
    with sessions.begin() as db:
        scope.lock_integration(db)
        payment = db.scalar(scope.query(Payment).where(Payment.external_id == external_id).with_for_update())
        if payment is None:
            if scope.source == "demo":
                raise OperationError(404, "Платёж с таким ID не найден.")
            payment = Payment(
                organization_id=scope.organization_id,
                integration_id=scope.integration_id,
                external_id=external_id,
                revision=0,
            )
            db.add(payment)
        mark_checking(payment, utcnow())
        db.flush()
        return payment.id, payment.revision


async def read_payment(reader, external_id):
    snapshot = await reader.get_payment(external_id)
    if snapshot.external_id != external_id or snapshot.status not in PaymentStatus or snapshot.currency != "RUB":
        raise SourceError
    return snapshot


def apply_check_result(db, actor, payment, revision, snapshot, received_at):
    if payment.revision != revision:
        return
    payment.check_state = "unverified"
    if snapshot is not None:
        payment.amount_minor = snapshot.amount_minor
        payment.currency = snapshot.currency
        payment.provider_status = snapshot.status
        payment.provider_created_at = snapshot.created_at
        payment.verified_at = received_at
        payment.check_state = "confirmed"
    record(
        db,
        actor.scope,
        actor.request_id,
        "payment.checked",
        payment,
        actor_id=actor.user_id,
        result=payment.check_state,
    )


def finish_check(sessions, actor, payment_id, revision, snapshot, received_at):
    with sessions.begin() as db:
        payment = actor.scope.get(db, Payment, payment_id, lock=True)
        apply_check_result(db, actor, payment, revision, snapshot, received_at)
        return payment


async def refresh(sessions, actor, external_id, reader_factory):
    payment_id, revision = begin_check(sessions, actor.scope, external_id)
    snapshot = None
    received_at = None
    try:
        async with reader_factory(actor.scope) as reader:
            snapshot = await read_payment(reader, external_id)
            received_at = utcnow()
    except SourceMissing:
        if actor.scope.source == "demo":
            finish_check(sessions, actor, payment_id, revision, None, None)
            raise OperationError(404, "Платёж с таким ID не найден.") from None
    except SourceError:
        pass
    return finish_check(sessions, actor, payment_id, revision, snapshot, received_at)
