from datetime import timedelta
from secrets import token_urlsafe

from sqlalchemy import select

from app.core.context import OperationError, require_demo
from app.core.db import utcnow
from app.core.models import Integration, Invoice, Payment, Task
from app.core.schemas import minor_units
from app.modules.audit.service import record
from app.modules.tasks.service import close_for_invoice


def create_draft(sessions, actor, data, request_key=None):
    scope = actor.scope
    require_demo(scope.source)
    amount = minor_units(data.amount)
    with sessions.begin() as db:
        if request_key:
            scope.lock_integration(db)
            existing = db.scalar(scope.query(Invoice).where(Invoice.request_key == request_key))
            if existing is not None:
                if (existing.title, existing.amount_minor, existing.due_at) != (data.title, amount, data.due_at):
                    raise OperationError(409, "Ключ запроса уже использован для другого счёта.")
                return existing
        invoice = Invoice(
            organization_id=scope.organization_id,
            integration_id=scope.integration_id,
            request_key=request_key,
            title=data.title,
            amount_minor=amount,
            due_at=data.due_at,
        )
        db.add(invoice)
        db.flush()
        record(db, scope, actor.request_id, "invoice.created", invoice, actor_id=actor.user_id, state="draft")
        return invoice


def issue(sessions, actor, invoice_id):
    actor.require("manager")
    scope = actor.scope
    require_demo(scope.source)
    with sessions.begin() as db:
        invoice = scope.get(db, Invoice, invoice_id, lock=True)
        if invoice.issued_at is not None:
            return invoice
        if invoice.state != "draft":
            raise OperationError(409, "Выставить можно черновик счёта.")
        now = utcnow()
        invoice.state = "open"
        invoice.issued_at = now
        invoice.issued_by = actor.user_id
        invoice.demo_token = token_urlsafe(32)
        invoice.link_expires_at = max(invoice.due_at, now) + timedelta(days=7)
        record(db, scope, actor.request_id, "invoice.issued", invoice, actor_id=actor.user_id, state="open")
        return invoice


def simulate_payment(sessions, actor, invoice_id):
    """Record a demo payment and close the invoice and its overdue task atomically.

    Args:
        sessions: SQLAlchemy session factory.
        actor: Authenticated manager and the scope of the operation.
        invoice_id: Internal ID of the invoice to pay.

    Returns:
        The payment created for the invoice, including on repeated calls.

    Raises:
        OperationError: The actor lacks access or the invoice cannot be paid.
    """
    actor.require("manager")
    scope = actor.scope
    require_demo(scope.source)
    with sessions.begin() as db:
        invoice = scope.get(db, Invoice, invoice_id, lock=True)
        existing = db.scalar(scope.query(Payment).where(Payment.invoice_id == invoice.id))
        if existing is not None:
            return existing
        now = utcnow()
        if invoice.state != "open" or invoice.link_expires_at is None or invoice.link_expires_at <= now:
            raise OperationError(409, "Оплата доступна для выставленного счёта с действующей ссылкой.")
        payment = Payment(
            organization_id=scope.organization_id,
            integration_id=scope.integration_id,
            invoice_id=invoice.id,
            external_id=f"demo-invoice-{invoice.id:06d}",
            amount_minor=invoice.amount_minor,
            currency=invoice.currency,
            provider_status="succeeded",
            provider_created_at=now,
            verified_at=now,
            attempted_at=now,
            check_state="confirmed",
        )
        invoice.state = "paid"
        db.add(payment)
        db.flush()
        record(
            db,
            scope,
            actor.request_id,
            "invoice.paid",
            invoice,
            actor_id=actor.user_id,
            state="paid",
            payment_id=payment.id,
        )
        record(db, scope, actor.request_id, "payment.simulated", payment, actor_id=actor.user_id, invoice_id=invoice.id)
        close_for_invoice(
            db, scope, invoice.id, reason="paid", now=now, request_id=actor.request_id, actor_id=actor.user_id
        )
        return payment


def public_invoice(sessions, mode, token):
    require_demo(mode)
    if len(token) != 43:
        raise OperationError(404, "Демоссылка не найдена или истекла.")
    with sessions() as db:
        invoice = db.scalar(
            select(Invoice)
            .join(Integration, Integration.id == Invoice.integration_id)
            .where(
                Integration.source == "demo",
                Invoice.demo_token == token,
                Invoice.state.in_(["open", "paid"]),
                Invoice.link_expires_at > utcnow(),
            )
        )
        if invoice is None:
            raise OperationError(404, "Демоссылка не найдена или истекла.")
        return invoice


def related_records(sessions, actor, invoice_id):
    scope = actor.scope
    with sessions() as db:
        invoice = scope.get(db, Invoice, invoice_id)
        payment = db.scalar(scope.query(Payment).where(Payment.invoice_id == invoice_id))
        task = db.scalar(scope.query(Task).where(Task.invoice_id == invoice_id))
        return invoice, payment, task
