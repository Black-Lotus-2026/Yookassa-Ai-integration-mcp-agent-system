from sqlalchemy import exists, or_, select

from app.core.context import Scope
from app.core.db import utcnow
from app.core.models import Integration, Invoice, Task
from app.modules.audit.service import record


def close_for_invoice(db, scope, invoice_id, *, reason, now, request_id, actor_id=None):
    task = db.scalar(scope.query(Task).where(Task.invoice_id == invoice_id, Task.state == "open"))
    if task is not None:
        task.state = "closed"
        task.closed_at = now
        task.close_reason = reason
        record(db, scope, request_id, "task.closed", task, actor_id=actor_id, reason=reason, invoice_id=invoice_id)


def sync_deadlines(sessions, request_id, *, now=None):
    now = now or utcnow()
    with sessions.begin() as db:
        integrations = db.scalars(
            select(Integration).where(Integration.source == "demo").order_by(Integration.id)
        ).all()
        changed = 0
        for integration in integrations:
            scope = Scope(integration.organization_id, integration.id, integration.source)
            has_task = exists().where(
                Task.organization_id == Invoice.organization_id,
                Task.integration_id == Invoice.integration_id,
                Task.invoice_id == Invoice.id,
                Task.kind == "invoice_overdue",
            )
            invoices = db.scalars(
                scope.query(Invoice)
                .where(
                    Invoice.state == "open",
                    or_(Invoice.link_expires_at <= now, (Invoice.due_at <= now) & ~has_task),
                )
                .order_by(Invoice.id)
                .with_for_update(skip_locked=True)
            ).all()
            for invoice in invoices:
                if invoice.link_expires_at <= now:
                    invoice.state = "expired"
                    record(db, scope, request_id, "invoice.expired", invoice, state="expired")
                    close_for_invoice(db, scope, invoice.id, reason="expired", now=now, request_id=request_id)
                else:
                    # Recheck after the lock because another worker could have committed a task.
                    if db.scalar(scope.query(Task).where(Task.invoice_id == invoice.id)) is not None:
                        continue
                    task = Task(
                        organization_id=scope.organization_id,
                        integration_id=scope.integration_id,
                        invoice_id=invoice.id,
                        due_at=invoice.due_at,
                    )
                    db.add(task)
                    db.flush()
                    record(db, scope, request_id, "task.created", task, invoice_id=invoice.id)
                changed += 1
        return changed
