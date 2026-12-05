from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, UTCDateTime, utcnow


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(180))


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (CheckConstraint("role IN ('operator', 'manager', 'finance')", name="membership_role"),)

    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))


class LoginSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "user_id"], ["memberships.organization_id", "memberships.user_id"]),
        ForeignKeyConstraint(
            ["organization_id", "integration_id"], ["integrations.organization_id", "integrations.id"]
        ),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    organization_id: Mapped[int]
    user_id: Mapped[int]
    integration_id: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)


class Integration(Base):
    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("source", "shop_key"),
        CheckConstraint("source IN ('demo', 'yookassa_test')", name="integration_source"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    shop_key: Mapped[str] = mapped_column(String(100))


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id"], ["integrations.organization_id", "integrations.id"]
        ),
        UniqueConstraint("organization_id", "integration_id", "id"),
        UniqueConstraint("organization_id", "integration_id", "request_key"),
        CheckConstraint("state IN ('draft', 'open', 'paid', 'expired')", name="invoice_state"),
        CheckConstraint("amount_minor > 0 AND currency = 'RUB'", name="invoice_money"),
        Index("ix_invoices_scope", "organization_id", "integration_id", "state"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    request_key: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(160))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    state: Mapped[str] = mapped_column(String(16), default="draft")
    due_at: Mapped[datetime] = mapped_column(UTCDateTime())
    link_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    demo_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id"], ["integrations.organization_id", "integrations.id"]
        ),
        ForeignKeyConstraint(
            ["organization_id", "integration_id", "invoice_id"],
            ["invoices.organization_id", "invoices.integration_id", "invoices.id"],
        ),
        UniqueConstraint("organization_id", "integration_id", "id"),
        UniqueConstraint("organization_id", "integration_id", "external_id"),
        CheckConstraint("amount_minor IS NULL OR amount_minor > 0", name="payment_positive_money"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    external_id: Mapped[str] = mapped_column(String(128))
    invoice_id: Mapped[int | None] = mapped_column(unique=True)
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    provider_status: Mapped[str | None] = mapped_column(String(32))
    provider_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    attempted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    check_state: Mapped[str] = mapped_column(String(24), default="unverified")
    revision: Mapped[int] = mapped_column(default=0)


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id", "payment_id"],
            ["payments.organization_id", "payments.integration_id", "payments.id"],
        ),
        UniqueConstraint("organization_id", "integration_id", "external_id"),
        CheckConstraint("amount_minor > 0", name="refund_positive_money"),
        Index("ix_refunds_payment", "organization_id", "integration_id", "payment_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    payment_id: Mapped[int]
    external_id: Mapped[str] = mapped_column(String(128))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    provider_status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(128))
    provider_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    verified_at: Mapped[datetime] = mapped_column(UTCDateTime())


class RefundCase(Base):
    __tablename__ = "refund_cases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id", "payment_id"],
            ["payments.organization_id", "payments.integration_id", "payments.id"],
        ),
        CheckConstraint("state IN ('open', 'resolved')", name="refund_case_state"),
        Index("ix_refund_cases_scope", "organization_id", "integration_id"),
        UniqueConstraint("organization_id", "integration_id", "request_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    payment_id: Mapped[int]
    request_key: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), default="open")
    facts: Mapped[dict | None] = mapped_column(JSON)
    investigation_state: Mapped[str] = mapped_column(String(24), default="unverified")
    investigated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    next_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    check_lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)
    automatic_checks: Mapped[int] = mapped_column(default=0, server_default="0")
    checking_payment_revision: Mapped[int | None]
    explanation: Mapped[dict | None] = mapped_column(JSON)
    explanation_state: Mapped[str | None] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column(default=0)
    explanation_revision: Mapped[int] = mapped_column(default=0)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolution: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id", "invoice_id"],
            ["invoices.organization_id", "invoices.integration_id", "invoices.id"],
        ),
        UniqueConstraint("organization_id", "invoice_id", "kind"),
        CheckConstraint("state IN ('open', 'closed')", name="task_state"),
        Index("ix_tasks_scope", "organization_id", "integration_id", "state"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    invoice_id: Mapped[int]
    kind: Mapped[str] = mapped_column(String(32), default="invoice_overdue")
    state: Mapped[str] = mapped_column(String(16), default="open")
    due_at: Mapped[datetime] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    close_reason: Mapped[str | None] = mapped_column(String(16))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "integration_id"], ["integrations.organization_id", "integrations.id"]
        ),
        Index("ix_audit_scope_object", "organization_id", "integration_id", "object_type", "object_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int]
    integration_id: Mapped[int]
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(40))
    object_type: Mapped[str] = mapped_column(String(24))
    object_id: Mapped[int]
    source: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(32))
    changes: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
