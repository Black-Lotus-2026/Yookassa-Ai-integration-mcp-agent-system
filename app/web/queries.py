from sqlalchemy import func

from app.core.db import utcnow
from app.core.models import Invoice, Payment, RefundCase, Task


def list_rows(sessions, actor, model, *, limit=100):
    with sessions() as db:
        return db.scalars(actor.scope.query(model).order_by(model.id.desc()).limit(limit)).all()


def get_row(sessions, actor, model, item_id):
    with sessions() as db:
        return actor.scope.get(db, model, item_id)


def dashboard(sessions, actor):
    scope = actor.scope
    now = utcnow()
    active = (Invoice.state == "open") & (Invoice.link_expires_at > now)
    open_tasks = scope.query(Task).where(Task.state == "open")
    open_cases = scope.query(RefundCase).where(RefundCase.state == "open")
    active_invoices = scope.query(Invoice).where(active)
    with sessions() as db:

        def count(query):
            return db.scalar(query.with_only_columns(func.count()))

        tasks = db.execute(
            open_tasks.add_columns(Invoice.title)
            .join(Invoice, Invoice.id == Task.invoice_id)
            .order_by(Task.due_at, Task.id)
            .limit(6)
        ).all()
        return dict(
            invoice_count=count(active_invoices),
            overdue_count=count(active_invoices.where(Invoice.due_at <= now)),
            task_count=count(open_tasks),
            case_count=count(open_cases),
            tasks=tasks,
            recent_invoices=db.scalars(
                scope.query(Invoice).order_by(Invoice.created_at.desc(), Invoice.id.desc()).limit(6)
            ).all(),
            recent_cases=db.scalars(open_cases.order_by(RefundCase.created_at.desc()).limit(4)).all(),
        )


def cases_for_payment(sessions, actor, payment_id):
    with sessions() as db:
        return db.scalars(
            actor.scope.query(RefundCase)
            .where(RefundCase.payment_id == payment_id)
            .order_by(RefundCase.id.desc())
            .limit(100)
        ).all()


def case_rows(sessions, actor):
    with sessions() as db:
        return db.execute(
            actor.scope.query(RefundCase)
            .add_columns(Payment.external_id)
            .join(Payment, Payment.id == RefundCase.payment_id)
            .order_by(RefundCase.id.desc())
            .limit(100)
        ).all()
