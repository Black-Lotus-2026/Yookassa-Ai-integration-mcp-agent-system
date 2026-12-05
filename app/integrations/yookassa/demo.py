from app.core.models import Payment, Refund
from app.integrations.yookassa.contracts import PaymentSnapshot, RefundPage, RefundSnapshot, SourceMissing


class DemoReader:
    def __init__(self, sessions, scope):
        self.sessions = sessions
        self.scope = scope

    async def get_payment(self, external_id):
        with self.sessions() as db:
            row = db.scalar(
                self.scope.query(Payment).where(
                    Payment.external_id == external_id,
                    Payment.verified_at.is_not(None),
                )
            )
        if row is None:
            raise SourceMissing
        return PaymentSnapshot(
            external_id=row.external_id,
            amount_minor=row.amount_minor,
            currency=row.currency,
            status=row.provider_status,
            created_at=row.provider_created_at,
        )

    @staticmethod
    def refund_snapshot(row, payment_external_id):
        return RefundSnapshot(
            external_id=row.external_id,
            payment_external_id=payment_external_id,
            amount_minor=row.amount_minor,
            currency=row.currency,
            status=row.provider_status,
            reason=row.reason,
            created_at=row.provider_created_at,
        )

    async def list_refunds(self, payment_id, cursor):
        with self.sessions() as db:
            rows = db.scalars(
                self.scope.query(Refund)
                .join(Payment, Payment.id == Refund.payment_id)
                .where(
                    Payment.external_id == payment_id,
                    Refund.id > int(cursor or 0),
                )
                .order_by(Refund.id)
                .limit(2)
            ).all()
        # A small demo page size exercises pagination during the local walkthrough.
        next_cursor = str(rows[0].id) if len(rows) > 1 else None
        return RefundPage(items=[self.refund_snapshot(row, payment_id) for row in rows[:1]], next_cursor=next_cursor)

    async def get_refund(self, external_id):
        with self.sessions() as db:
            result = db.execute(
                self.scope.query(Refund)
                .add_columns(Payment.external_id)
                .join(Payment, Payment.id == Refund.payment_id)
                .where(Refund.external_id == external_id)
            ).one_or_none()
        if result is None:
            raise SourceMissing
        return self.refund_snapshot(*result)
