"""Persist automated refund investigations.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("refund_cases", sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("refund_cases", sa.Column("check_lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("refund_cases", sa.Column("automatic_checks", sa.Integer(), server_default="0", nullable=False))
    op.add_column("refund_cases", sa.Column("checking_payment_revision", sa.Integer(), nullable=True))
    op.create_index("ix_refund_cases_next_check_at", "refund_cases", ["next_check_at"])
    op.create_index("ix_refund_cases_check_lease_until", "refund_cases", ["check_lease_until"])

    cases = sa.table(
        "refund_cases",
        sa.column("state", sa.String()),
        sa.column("investigated_at", sa.DateTime(timezone=True)),
        sa.column("investigation_state", sa.String()),
        sa.column("facts", sa.JSON()),
        sa.column("next_check_at", sa.DateTime(timezone=True)),
    )
    facts = cases.c.facts
    op.execute(
        cases.update()
        .where(
            cases.c.state == "open",
            sa.or_(
                cases.c.investigated_at.is_(None),
                cases.c.investigation_state == "checking",
                facts["problem"].as_string().in_(["payment_unavailable", "history_unavailable"]),
                (facts["result"].as_string() == "confirmed") & (facts["pending_minor"].as_numeric(20, 0) > 0),
                (facts["result"].as_string() == "payment_unsuccessful")
                & facts["payment"]["status"].as_string().in_(["pending", "waiting_for_capture"]),
            ),
        )
        .values(next_check_at=sa.func.now())
    )


def downgrade():
    op.drop_index("ix_refund_cases_check_lease_until", table_name="refund_cases")
    op.drop_index("ix_refund_cases_next_check_at", table_name="refund_cases")
    for name in ("checking_payment_revision", "automatic_checks", "check_lease_until", "next_check_at"):
        op.drop_column("refund_cases", name)
