import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from conftest import signed_in
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.db import make_sessions, utcnow
from app.core.models import Invoice, Organization, RefundCase, Task
from app.integrations.yookassa.contracts import PaymentSnapshot, RefundPage, RefundSnapshot, SourceDenied, SourceError
from app.main import create_app
from app.modules.tasks.service import sync_deadlines
from app.seed import DEMO_PAYMENT, DEMO_PENDING, seed

API = "/api/v1"


def draft(client, *, key="invoice-create"):
    data = {"title": "Сопровождение сайта", "amount": "1250,25", "due_at": (utcnow() - timedelta(hours=1)).isoformat()}
    response = client.post(f"{API}/invoices", json=data, headers={"Idempotency-Key": key})
    assert response.status_code == 201
    assert (
        client.post(f"{API}/invoices", json=data, headers={"Idempotency-Key": key}).json()["id"]
        == response.json()["id"]
    )
    assert (
        client.post(f"{API}/invoices", json=dict(data, amount="12"), headers={"Idempotency-Key": key}).status_code
        == 409
    )
    return response.json()["id"]


def test_invoice_worker_payment_permissions_and_audit(demo):
    app, sessions, _ = demo
    with (
        signed_in(app) as operator,
        signed_in(app, "manager") as manager,
        signed_in(app, "partner", "partner") as partner,
    ):
        invoice_id = draft(operator)
        url = f"{API}/invoices/{invoice_id}"
        assert partner.get(url).status_code == 404
        assert partner.post(f"{url}/issue").status_code == 404
        assert operator.post(f"{url}/issue").status_code == 403
        assert operator.get(f"{API}/audit-events").status_code == 403
        assert manager.post(f"{url}/issue", headers={"X-CSRF-Token": "invalid"}).status_code == 403
        issued = manager.post(f"{url}/issue").json()
        assert issued["state"] == "open" and issued["amount_minor"] == 125025
        assert manager.post(f"{url}/issue").json()["demo_url"] == issued["demo_url"]

        with TestClient(app) as anonymous:
            public = anonymous.get(issued["demo_url"])
            assert public.status_code == 200
            assert "Сопровождение сайта" not in public.text
            assert anonymous.get(f"{API}/invoices").status_code == 401

        with ThreadPoolExecutor(max_workers=2) as pool:
            changes = list(pool.map(lambda _: sync_deadlines(sessions, uuid4().hex), range(2)))
        assert sum(changes) == 1
        assert sync_deadlines(sessions, uuid4().hex) == 0
        tasks = [task for task in manager.get(f"{API}/tasks").json() if task["invoice_id"] == invoice_id]
        assert len(tasks) == 1 and tasks[0]["state"] == "open"

        pay_url = f"{API}/demo/invoices/{invoice_id}/simulate-payment"
        assert operator.post(pay_url).status_code == 403
        payment = manager.post(pay_url).json()
        assert payment["provider_status"] == "succeeded"
        assert manager.post(pay_url).json()["id"] == payment["id"]
        assert manager.get(url).json()["state"] == "paid"
        task = next(item for item in manager.get(f"{API}/tasks").json() if item["id"] == tasks[0]["id"])
        assert task["state"] == "closed" and task["close_reason"] == "paid"
        actions = {(event["action"], event["object_id"]) for event in manager.get(f"{API}/audit-events").json()}
        assert {
            ("invoice.issued", invoice_id),
            ("invoice.paid", invoice_id),
            ("task.closed", task["id"]),
            ("payment.simulated", payment["id"]),
        } <= actions
        assert manager.get(f"/invoices/{invoice_id}").status_code == 200


def test_expiry_and_repeat_seed(demo):
    app, sessions, settings = demo
    with signed_in(app, "manager") as manager:
        invoice = next(
            row for row in manager.get(f"{API}/invoices").json() if row["title"] == "Поддержка интернет-магазина"
        )
        now = utcnow() + timedelta(days=8)
        assert sync_deadlines(sessions, uuid4().hex, now=now) == 2
        assert sync_deadlines(sessions, uuid4().hex, now=now) == 0
        pay_url = f"{API}/demo/invoices/{invoice['id']}/simulate-payment"
        assert manager.post(pay_url).status_code == 409
        assert manager.get(invoice["demo_url"]).status_code == 404
    seed(sessions, settings)
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Organization)) == 2
        assert db.scalar(select(func.count()).select_from(Invoice)) == 4
        assert db.scalar(select(func.count()).select_from(RefundCase)) == 1
        assert db.scalar(select(func.count()).select_from(Task).where(Task.close_reason == "expired")) == 1


@pytest.mark.parametrize(("external_id", "remaining"), [(DEMO_PAYMENT, 4_000_000), (DEMO_PENDING, 3_500_000)])
def test_refund_case_from_payment_to_finance_resolution(demo, external_id, remaining):
    app, _, _ = demo
    with (
        signed_in(app) as operator,
        signed_in(app, "finance") as finance,
        signed_in(app, "partner", "partner") as partner,
    ):
        payment = operator.post(f"{API}/payments/refresh", json={"external_id": external_id}).json()
        assert payment["provider_status"] == "succeeded" and payment["check_state"] == "confirmed"
        assert partner.get(f"{API}/payments/{payment['id']}").status_code == 404
        case_input = {"payment_id": payment["id"], "description": "Клиент уточняет, когда вернут частичный возврат."}
        assert partner.post(f"{API}/refund-cases", json=case_input).status_code == 404
        headers = {"Idempotency-Key": "create-refund-case"}
        case = operator.post(f"{API}/refund-cases", json=case_input, headers=headers).json()
        assert operator.post(f"{API}/refund-cases", json=case_input, headers=headers).json()["id"] == case["id"]
        facts = case["facts"]
        assert facts["remaining_minor"] == remaining and facts["returned_minor"] == 1_000_000
        assert facts["payment_received_at"] and facts["refunds_received_at"]
        assert any(row["status"] == "canceled" and row["reason"] is None for row in facts["refunds"])
        url = f"{API}/refund-cases/{case['id']}"
        assert partner.get(url).status_code == 404
        explanation = operator.post(f"{url}/explain").json()
        assert explanation["explanation"]["source"] == "template"
        assert explanation["explanation_state"] == "unconfigured"
        assert operator.post(f"{url}/resolve", json={"comment": "Сверено"}).status_code == 403
        assert finance.post(f"{url}/resolve", json={"comment": "  "}).status_code == 422
        closed = finance.post(f"{url}/resolve", json={"comment": "Сверено"}).json()
        assert closed["state"] == "resolved"
        assert finance.post(f"{url}/resolve", json={"comment": "Повтор"}).json()["resolution"] == "Сверено"
        assert finance.post(f"{url}/investigate").status_code == 409
        assert "Причина не подтверждена" in finance.get(f"/refund-cases/{case['id']}").text


def test_browser_forms_pass_through_to_services(demo):
    app, _, _ = demo
    with TestClient(app) as client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/login"
        login = client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login.text)[1]
        credentials = dict(organization="studio", username="manager", password="demo-operations", csrf_token=csrf)
        assert client.post("/login", data=credentials, follow_redirects=False).status_code == 303
        for path, heading in (
            ("/", "Обзор"),
            ("/invoices", "Счета"),
            ("/payments", "Платежи"),
            ("/refund-cases", "Дела о возвратах"),
            ("/tasks", "Задачи"),
        ):
            response = client.get(path)
            assert response.status_code == 200 and heading in response.text

        form = client.get("/invoices/new")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', form.text)[1]
        key = re.search(r'name="request_key" value="([^"]+)"', form.text)[1]
        data = dict(
            title="Проверка формы", amount="1200,00", due_at="2025-01-01T10:00", csrf_token=csrf, request_key=key
        )
        created = client.post("/invoices", data=data, follow_redirects=False)
        url = created.headers["location"]
        assert created.status_code == 303 and "Черновик" in client.get(url).text
        assert client.post(f"{url}/issue", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
        assert "Открыть демоссылку" in client.get(url).text
        assert (
            client.post(f"{url}/simulate-payment", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
        )
        assert "Счёт оплачен" in client.get(url).text
        missing = client.post("/payments/refresh", data={"external_id": "missing", "csrf_token": csrf})
        assert missing.status_code == 404 and "Платёж с таким ID не найден" in missing.text


class TestShopReader:
    result = "full"

    async def get_payment(self, external_id):
        if self.result == "offline":
            raise SourceError
        return PaymentSnapshot(external_id=external_id, amount_minor=5_000_000, currency="RUB", status="succeeded")

    async def list_refunds(self, payment_id, cursor):
        if self.result == "forbidden":
            raise SourceDenied
        if cursor and self.result == "partial":
            raise SourceError
        refund = RefundSnapshot(
            external_id="refund-2" if cursor else "refund-1",
            payment_external_id=payment_id,
            amount_minor=500_000,
            currency="USD" if cursor and self.result == "wrong_currency" else "RUB",
            status="unknown" if cursor and self.result == "unknown_status" else ("pending" if cursor else "succeeded"),
        )
        return RefundPage(items=[refund], next_cursor=None if cursor else "page2")


def test_test_shop_scope_history_failure_and_historical_status(database_url):
    settings = Settings(
        _env_file=None,
        app_mode="yookassa_test",
        database_url=database_url,
        demo_password="synthetic-store-demo-key",
        yookassa_mcp_token="stub",
        yookassa_test_shop_id="1234",
    )
    sessions = make_sessions(database_url)
    seed(sessions, settings)
    reader = TestShopReader()

    @asynccontextmanager
    async def readers(_):
        yield reader

    app = create_app(settings, sessions=sessions, readers=readers)
    with TestClient(app) as partner:
        denied = partner.post(
            f"{API}/session",
            json=dict(
                username="partner",
                organization="partner",
                password="synthetic-store-demo-key",
            ),
        )
        assert denied.status_code == 403
    with signed_in(app, password="synthetic-store-demo-key") as user:
        assert (
            user.post(
                f"{API}/invoices", json={"title": "demo", "amount": "100", "due_at": utcnow().isoformat()}
            ).status_code
            == 409
        )
        lookup = {"external_id": "test-provider-id"}
        payment = user.post(f"{API}/payments/refresh", json=lookup).json()
        case = user.post(f"{API}/refund-cases", json={"payment_id": payment["id"], "description": "Проверка"}).json()
        assert case["facts"]["remaining_minor"] == 4_000_000
        for mode, problem in (
            ("partial", "history_unavailable"),
            ("forbidden", "history_forbidden"),
            ("wrong_currency", "conflicting_history"),
            ("unknown_status", "conflicting_history"),
        ):
            reader.result = mode
            checked = user.post(f"{API}/refund-cases/{case['id']}/investigate").json()
            result = checked["facts"]
            assert (
                result["result"] == "unverified" and result["remaining_minor"] is None and result["problem"] == problem
            )
            assert result["payment_received_at"] and result["refunds_received_at"] is None
            assert bool(checked["next_check_at"]) == (mode == "partial")
        historical = user.get(f"{API}/payments/{payment['id']}").json()
        reader.result = "offline"
        failed = user.post(f"{API}/payments/refresh", json=lookup).json()
        assert failed["check_state"] == "unverified" and failed["provider_status"] == "succeeded"
        assert failed["source"] == "yookassa_test" and failed["verified_at"] == historical["verified_at"]
        assert "Последний известный статус" in user.get(f"/payments/{payment['id']}").text
    sessions.kw["bind"].dispose()
