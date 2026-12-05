import asyncio
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy import select

from app.core.auth import hash_password
from app.core.config import Settings
from app.core.context import Actor, Scope
from app.core.db import make_sessions, utcnow
from app.core.models import Integration, Invoice, Membership, Organization, Payment, Refund, User
from app.core.schemas import CaseDraft
from app.integrations.yookassa.readers import Readers
from app.modules.audit.service import record
from app.modules.refunds.service import investigate, open_case
from app.modules.tasks.service import sync_deadlines

DEMO_PAYMENT = "demo-refund-50000"
DEMO_PENDING = "demo-refund-reserved"


def ensure(db, model, keys, **values):
    row = db.scalar(select(model).filter_by(**keys))
    if row is None:
        row = model(**keys, **values)
        db.add(row)
        db.flush()
    return row


def seed_accounts(db, settings):
    results = {}
    password_hash = hash_password(settings.demo_password.get_secret_value())
    for slug, organization_name, accounts in (
        (
            "studio",
            "Студия Маяк",
            [
                ("operator", "Анна Белова", "operator"),
                ("manager", "Илья Соколов", "manager"),
                ("finance", "Мария Волкова", "finance"),
            ],
        ),
        ("partner", "Бюро Север", [("partner", "Олег Новиков", "manager")]),
    ):
        org = ensure(db, Organization, {"slug": slug}, name=organization_name)
        users = {}
        for login, name, role in accounts:
            user = ensure(db, User, {"login": login}, name=name, password_hash=password_hash)
            ensure(db, Membership, {"organization_id": org.id, "user_id": user.id}, role=role)
            users[role] = user
        results[slug] = (org, users)
    return results


def seed_demo(db, org, users, request_id):
    integration = ensure(db, Integration, {"source": "demo", "shop_key": org.slug}, organization_id=org.id)
    scope = Scope(org.id, integration.id, "demo")
    ids = {"organization_id": org.id, "integration_id": integration.id}
    now = utcnow()
    manager = users["manager"]
    payment = ensure(
        db,
        Payment,
        dict(ids, external_id=DEMO_PAYMENT),
        amount_minor=5_000_000,
        currency="RUB",
        provider_status="succeeded",
        provider_created_at=now - timedelta(days=3),
        verified_at=now,
        check_state="confirmed",
        attempted_at=now,
    )
    seed_invoices = (
        [
            ("seed-invoice-overdue", "Поддержка интернет-магазина", 1_850_000, now - timedelta(days=1), True),
            ("seed-invoice-renewal", "Лицензия на декабрь", 3_200_000, now + timedelta(days=2), True),
            ("seed-invoice-draft", "Подготовка каталога", 975_000, now + timedelta(days=4), False),
        ]
        if org.slug == "studio"
        else [
            ("seed-partner-invoice", "Подписка на сервис", 240_000, now + timedelta(days=1), False),
        ]
    )
    for key, title, amount, due_at, issued in seed_invoices:
        invoice = db.scalar(scope.query(Invoice).where(Invoice.request_key == key))
        if invoice is not None:
            continue
        invoice = Invoice(**ids, request_key=key, title=title, amount_minor=amount, due_at=due_at)
        if issued:
            invoice.state = "open"
            invoice.demo_token = token_urlsafe(32)
            invoice.issued_by = manager.id
            invoice.issued_at = now - timedelta(days=2)
            invoice.link_expires_at = now + timedelta(days=7)
        db.add(invoice)
        db.flush()
        record(
            db,
            scope,
            request_id,
            "invoice.issued" if issued else "invoice.created",
            invoice,
            actor_id=manager.id,
            state=invoice.state,
        )

    if org.slug != "studio":
        return None

    with_reserve = ensure(
        db,
        Payment,
        dict(ids, external_id=DEMO_PENDING),
        amount_minor=5_000_000,
        currency="RUB",
        provider_status="succeeded",
        provider_created_at=now - timedelta(days=3),
        verified_at=now,
        check_state="confirmed",
        attempted_at=now,
    )
    for row, prefix in ((payment, "base"), (with_reserve, "reserve")):
        history = [("done", 1_000_000, "succeeded"), ("canceled", 2_000_000, "canceled")]
        if prefix == "reserve":
            history.append(("pending", 500_000, "pending"))
        for suffix, amount, status in history:
            ensure(
                db,
                Refund,
                dict(ids, external_id=f"demo-{prefix}-{suffix}"),
                payment_id=row.id,
                amount_minor=amount,
                currency="RUB",
                provider_status=status,
                provider_created_at=now - timedelta(days=2),
                verified_at=now,
            )
    operator = users["operator"]
    actor = Actor(scope, operator.id, operator.name, "operator", org.name, "", request_id)
    return actor, payment.id


def seed(sessions, settings):
    request_id = uuid4().hex
    sample = None
    with sessions.begin() as db:
        accounts = seed_accounts(db, settings)
        if settings.app_mode == "demo":
            for organization, users in accounts.values():
                sample = seed_demo(db, organization, users, request_id) or sample
        else:
            if settings.yookassa_test_organization not in accounts:
                raise ValueError("Укажите studio или partner в YOOKASSA_TEST_ORGANIZATION.")
            org, _ = accounts[settings.yookassa_test_organization]
            integration = ensure(
                db,
                Integration,
                {"source": "yookassa_test", "shop_key": settings.yookassa_test_shop_id},
                organization_id=org.id,
            )
            if integration.organization_id != org.id:
                raise ValueError("Тестовый магазин уже привязан к другой организации.")

    if sample:
        actor, payment_id = sample
        case = asyncio.run(
            open_case(
                sessions,
                actor,
                CaseDraft(
                    payment_id=payment_id,
                    description="Клиент уточняет доступную сумму частичного возврата.",
                ),
                Readers(sessions, settings),
                "seed-refund-case",
            )
        )
        if case.state == "open" and case.facts is None:
            asyncio.run(investigate(sessions, actor, case.id, Readers(sessions, settings)))
        sync_deadlines(sessions, request_id)


if __name__ == "__main__":
    settings = Settings()
    seed(make_sessions(settings.database_url), settings)
    print(f"Данные режима {settings.app_mode} готовы.")
