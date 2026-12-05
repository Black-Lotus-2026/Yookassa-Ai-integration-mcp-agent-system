import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from alembic import command
from alembic.config import Config
from conftest import signed_in
from sqlalchemy import select

from app.core.config import Settings
from app.core.db import make_sessions, utcnow
from app.core.models import Payment, Refund, RefundCase
from app.integrations.yookassa.contracts import PaymentSnapshot, RefundPage, RefundSnapshot, SourceError
from app.main import create_app
from app.modules.payments.service import mark_checking
from app.modules.refunds.service import MAX_AUTOMATIC_CHECKS
from app.modules.refunds.worker import run_due_checks
from app.seed import DEMO_PAYMENT, DEMO_PENDING, seed

API = "/api/v1"


def open_demo_case(client, external_id=DEMO_PENDING):
    payment = next(row for row in client.get(f"{API}/payments").json() if row["external_id"] == external_id)
    response = client.post(
        f"{API}/refund-cases", json={"payment_id": payment["id"], "description": "Уточнение возврата"}
    )
    assert response.status_code == 201
    return response.json()


def make_due(sessions, case_id):
    with sessions.begin() as db:
        db.get(RefundCase, case_id).next_check_at = utcnow() - timedelta(seconds=1)


def cancel_demo_refund(sessions, payment_id):
    with sessions.begin() as db:
        refund = db.scalar(select(Refund).where(Refund.payment_id == payment_id, Refund.provider_status == "pending"))
        refund.provider_status = "canceled"


def test_worker_rechecks_pending_refund_and_records_system_audit(demo):
    app, sessions, settings = demo
    with signed_in(app, "manager") as client:
        case = open_demo_case(client)
        case_url = f"{API}/refund-cases/{case['id']}"
        assert case["next_check_at"]
        assert case["facts"]["remaining_minor"] == 3_500_000
        assert "Следующая автопроверка" in client.get(f"/refund-cases/{case['id']}").text
        assert asyncio.run(run_due_checks(sessions, settings, app.state.readers)) == 0

        cancel_demo_refund(sessions, case["payment_id"])
        make_due(sessions, case["id"])
        assert asyncio.run(run_due_checks(sessions, settings, app.state.readers)) == 1
        updated = client.get(case_url).json()
        assert updated["facts"]["remaining_minor"] == 4_000_000
        assert updated["facts"]["pending_minor"] == 0
        assert updated["state"] == "open" and updated["next_check_at"] is None
        assert updated["automatic_checks"] == 1
        assert asyncio.run(run_due_checks(sessions, settings, app.state.readers)) == 0

        events = [row for row in client.get(f"{API}/audit-events").json() if row["action"] == "case.rechecked"]
        assert len(events) == 1
        assert events[0]["object_id"] == case["id"]
        assert events[0]["actor_id"] is None and events[0]["changes"]["result"] == "confirmed"


def test_worker_bounds_transient_retries_and_preserves_known_payment(demo):
    _, sessions, settings = demo

    class Unavailable:
        async def get_payment(self, _):
            raise SourceError

    @asynccontextmanager
    async def readers(_):
        yield Unavailable()

    app = create_app(settings, sessions=sessions, readers=readers)
    with signed_in(app) as client:
        case = open_demo_case(client, DEMO_PAYMENT)
        assert case["automatic_checks"] == 0 and case["facts"]["problem"] == "payment_unavailable"
        for attempt in range(MAX_AUTOMATIC_CHECKS):
            delay = datetime.fromisoformat(case["next_check_at"]) - datetime.fromisoformat(case["investigated_at"])
            assert delay == timedelta(seconds=30 * 2**attempt)
            make_due(sessions, case["id"])
            assert asyncio.run(run_due_checks(sessions, settings, readers)) == 1
            case = client.get(f"{API}/refund-cases/{case['id']}").json()
            assert case["automatic_checks"] == attempt + 1
        assert case["next_check_at"] is None
        assert asyncio.run(run_due_checks(sessions, settings, readers)) == 0
        payment = client.get(f"{API}/payments/{case['payment_id']}").json()
        assert payment["check_state"] == "unverified"
        assert payment["verified_at"] and payment["provider_status"] == "succeeded"
        assert "Лимит автопроверок исчерпан" in client.get(f"/refund-cases/{case['id']}").text


def test_worker_recovers_expired_lease_and_rejects_late_result(demo):
    app, sessions, settings = demo
    with signed_in(app, "manager") as client:
        case = open_demo_case(client)
        make_due(sessions, case["id"])

        async def scenario():
            entered, release = asyncio.Event(), asyncio.Event()

            class SlowReader:
                async def get_payment(self, external_id):
                    entered.set()
                    await release.wait()
                    return PaymentSnapshot(
                        external_id=external_id, amount_minor=6_000_000, currency="RUB", status="succeeded"
                    )

                async def list_refunds(self, payment_id, _):
                    return RefundPage(
                        items=[
                            RefundSnapshot(
                                external_id="old-pending",
                                payment_external_id=payment_id,
                                amount_minor=500_000,
                                currency="RUB",
                                status="pending",
                            )
                        ]
                    )

            @asynccontextmanager
            async def slow_readers(_):
                yield SlowReader()

            first = asyncio.create_task(run_due_checks(sessions, settings, slow_readers))
            await asyncio.wait_for(entered.wait(), timeout=3)
            try:
                assert await run_due_checks(sessions, settings, app.state.readers) == 0
                manual = client.post(f"{API}/refund-cases/{case['id']}/investigate").json()
                assert manual["investigation_state"] == "checking" and manual["automatic_checks"] == 1
                with sessions.begin() as db:
                    db.get(RefundCase, case["id"]).check_lease_until = utcnow() - timedelta(seconds=1)
                cancel_demo_refund(sessions, case["payment_id"])
                assert await run_due_checks(sessions, settings, app.state.readers) == 1
            finally:
                release.set()
                await first

        asyncio.run(scenario())
        updated = client.get(f"{API}/refund-cases/{case['id']}").json()
        assert updated["facts"]["remaining_minor"] == 4_000_000
        assert updated["automatic_checks"] == 2 and updated["next_check_at"] is None
        payment = client.get(f"{API}/payments/{case['payment_id']}").json()
        assert payment["amount_minor"] == 5_000_000 and payment["check_state"] == "confirmed"
        rows = [row for row in client.get(f"{API}/audit-events").json() if row["action"] == "case.rechecked"]
        assert len(rows) == 1


def test_worker_finalizes_interrupted_last_attempt(demo):
    app, sessions, settings = demo
    with signed_in(app) as client:
        case = open_demo_case(client)
        with sessions.begin() as db:
            row = db.get(RefundCase, case["id"])
            payment = db.get(Payment, row.payment_id)
            mark_checking(payment, utcnow())
            row.checking_payment_revision = payment.revision
            row.investigation_state = "checking"
            row.automatic_checks = MAX_AUTOMATIC_CHECKS
            row.check_lease_until = utcnow() - timedelta(seconds=1)
            row.next_check_at = None

        def no_reader(_):
            raise AssertionError("The exhausted case must not call the provider")

        assert asyncio.run(run_due_checks(sessions, settings, no_reader)) == 1
        updated = client.get(f"{API}/refund-cases/{case['id']}").json()
        assert updated["facts"]["problem"] == "check_interrupted"
        assert updated["investigation_state"] == "unverified" and updated["next_check_at"] is None
        payment = client.get(f"{API}/payments/{case['payment_id']}").json()
        assert payment["check_state"] == "unverified" and payment["provider_status"] == "succeeded"


def test_worker_limits_reads_to_configured_test_shop(database_url):
    sessions = make_sessions(database_url)
    searches = []

    class Reader:
        async def get_payment(self, external_id):
            searches.append(external_id)
            return PaymentSnapshot(external_id=external_id, amount_minor=1_000, currency="RUB", status="pending")

        async def list_refunds(self, *_):
            return RefundPage(items=[])

    @asynccontextmanager
    async def readers(_):
        yield Reader()

    def prepare_shop(shop_id, organization, username):
        test_settings = Settings(
            _env_file=None,
            database_url=database_url,
            app_mode="yookassa_test",
            demo_password="synthetic-store-demo-key",
            yookassa_mcp_token="stub",
            yookassa_test_shop_id=shop_id,
            yookassa_test_organization=organization,
        )
        seed(sessions, test_settings)
        test_app = create_app(test_settings, sessions=sessions, readers=readers)
        with signed_in(test_app, username, organization, password="synthetic-store-demo-key") as user:
            payment = user.post(f"{API}/payments/refresh", json={"external_id": shop_id}).json()
            case = user.post(
                f"{API}/refund-cases", json={"payment_id": payment["id"], "description": "Проверка"}
            ).json()
            make_due(sessions, case["id"])
        return test_settings, case

    first, first_case = prepare_shop("shop-1", "studio", "manager")
    _, second_case = prepare_shop("shop-2", "partner", "partner")
    searches.clear()
    assert asyncio.run(run_due_checks(sessions, first, readers)) == 1
    assert searches == ["shop-1"]
    with sessions() as db:
        assert db.get(RefundCase, first_case["id"]).automatic_checks == 1
        assert db.get(RefundCase, second_case["id"]).automatic_checks == 0
    sessions.kw["bind"].dispose()


def test_migration_schedules_existing_open_cases_only(demo):
    app, sessions, _ = demo
    with sessions.begin() as db:
        payment = db.scalar(select(Payment).where(Payment.external_id == DEMO_PENDING))
        payment.amount_minor = 5_000_000_000
        refund = db.scalar(select(Refund).where(Refund.payment_id == payment.id, Refund.provider_status == "pending"))
        refund.amount_minor = 3_000_000_000
    with signed_in(app, "finance") as client:
        pending = open_demo_case(client)
        settled = open_demo_case(client, DEMO_PAYMENT)
        closed = open_demo_case(client)
        response = client.post(f"{API}/refund-cases/{closed['id']}/resolve", json={"comment": "Обращение обработано"})
        assert response.status_code == 200 and response.json()["next_check_at"] is None

    config = Config("alembic.ini")
    command.downgrade(config, "0001")
    command.upgrade(config, "head")

    with sessions() as db:
        assert db.get(RefundCase, pending["id"]).next_check_at is not None
        assert db.get(RefundCase, settled["id"]).next_check_at is None
        resolved = db.get(RefundCase, closed["id"])
        assert resolved.state == "resolved" and resolved.next_check_at is None
