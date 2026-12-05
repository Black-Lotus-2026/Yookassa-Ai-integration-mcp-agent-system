from datetime import datetime, timedelta
from secrets import token_urlsafe
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from app.core import auth
from app.core.context import OperationError, require_demo
from app.core.db import utcnow
from app.core.models import Invoice, Payment, RefundCase, Task
from app.core.schemas import CaseDraft, InvoiceDraft, PaymentLookup, Resolution, SignIn
from app.modules.audit import service as audit
from app.modules.invoices import service as invoices
from app.modules.payments import service as payments
from app.modules.refunds import service as refunds
from app.web import queries
from app.web.api import User
from app.web.presentation import MOSCOW, templates
from app.web.security import request_key, session_cookie_name, set_session_cookie, verify_csrf

router = APIRouter()


def go(path):
    return RedirectResponse(path, status_code=303)


def render(request, page, title, *, status_code=200, **values):
    return templates.TemplateResponse(
        request,
        f"{page}.html",
        {
            "title": title,
            "user": getattr(request.state, "actor", None),
            "mode": request.app.state.settings.app_mode,
            **values,
        },
        status_code=status_code,
    )


def validate(model, fields):
    try:
        return model.model_validate(fields)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_context=False)[0]
        if issue["type"] == "value_error":
            raise OperationError(422, issue["msg"].removeprefix("Value error, ")) from None
        raise OperationError(422, "Проверьте заполнение полей формы.") from None


async def write_form(request, user):
    form = dict(await request.form())
    verify_csrf(request, user.csrf_token, form.pop("csrf_token", None))
    return form


def login_page(request, error=None, status_code=200):
    csrf = token_urlsafe(32)
    response = render(request, "login", "Вход в кабинет", status_code=status_code, login_csrf=csrf, error=error)
    response.set_cookie(
        f"{session_cookie_name(request)}_csrf",
        csrf,
        max_age=900,
        httponly=True,
        samesite="strict",
        secure=request.app.state.settings.cookie_secure,
    )
    return response


@router.get("/login")
def show_login(request: Request):
    return login_page(request)


@router.post("/login")
async def sign_in(request: Request):
    form = dict(await request.form())
    csrf_cookie = f"{session_cookie_name(request)}_csrf"
    try:
        cookie = request.cookies.get(csrf_cookie)
        verify_csrf(request, cookie or "-", form.pop("csrf_token", None) if cookie else None)
        data = validate(SignIn, form)
        token, _ = auth.login(
            request.app.state.sessions,
            request.app.state.settings,
            username=data.username,
            password=data.password,
            organization_slug=data.organization,
        )
    except OperationError as error:
        return login_page(request, error.message, error.status_code)
    response = set_session_cookie(go("/"), request, token)
    response.delete_cookie(csrf_cookie)
    return response


@router.post("/logout")
async def sign_out(request: Request, user: User):
    await write_form(request, user)
    cookie = session_cookie_name(request)
    auth.logout(request.app.state.sessions, request.cookies[cookie])
    response = go("/login")
    response.delete_cookie(cookie)
    return response


@router.get("/")
def overview(request: Request, user: User):
    stats = queries.dashboard(request.app.state.sessions, user)
    return render(request, "overview", "Обзор", section="overview", **stats, today=utcnow().astimezone(MOSCOW))


@router.get("/invoices")
def invoice_list(request: Request, user: User):
    rows = queries.list_rows(request.app.state.sessions, user, Invoice)
    return render(request, "invoices", "Счета", section="invoices", rows=rows)


@router.get("/invoices/new")
def invoice_form(request: Request, user: User):
    require_demo(user.scope.source)
    due = (utcnow().astimezone(MOSCOW) + timedelta(days=1)).replace(second=0, microsecond=0)
    return render(
        request,
        "invoice_form",
        "Новый счёт",
        section="invoices",
        default_due=due.strftime("%Y-%m-%dT%H:%M"),
        key=uuid4().hex,
    )


@router.post("/invoices")
async def invoice_create(request: Request, user: User):
    fields = await write_form(request, user)
    key = request_key(fields.pop("request_key", None))
    try:
        due = datetime.fromisoformat(fields["due_at"])
        if due.tzinfo is not None:
            raise ValueError
        fields["due_at"] = due.replace(tzinfo=MOSCOW)
    except ValueError, KeyError, TypeError:
        raise OperationError(422, "Укажите дату и время оплаты по Москве.") from None
    invoice = invoices.create_draft(request.app.state.sessions, user, validate(InvoiceDraft, fields), key)
    return go(f"/invoices/{invoice.id}")


@router.get("/invoices/{invoice_id}")
def invoice_detail(invoice_id: int, request: Request, user: User):
    sessions = request.app.state.sessions
    invoice, payment, task = invoices.related_records(sessions, user, invoice_id)
    events = audit.list_events(sessions, user, item=invoice, related=[obj for obj in (payment, task) if obj])
    return render(
        request,
        "invoice_detail",
        f"Счёт № {invoice.id:04d}",
        section="invoices",
        invoice=invoice,
        payment=payment,
        task=task,
        events=events,
        can_simulate=invoice.state == "open" and invoice.link_expires_at > utcnow(),
    )


@router.post("/invoices/{invoice_id}/issue")
async def issue_invoice(invoice_id: int, request: Request, user: User):
    await write_form(request, user)
    invoices.issue(request.app.state.sessions, user, invoice_id)
    return go(f"/invoices/{invoice_id}")


@router.post("/invoices/{invoice_id}/simulate-payment")
async def simulate_payment(invoice_id: int, request: Request, user: User):
    await write_form(request, user)
    invoices.simulate_payment(request.app.state.sessions, user, invoice_id)
    return go(f"/invoices/{invoice_id}")


@router.get("/demo/pay/{token}")
def show_demo_link(token: str, request: Request):
    state = request.app.state
    invoice = invoices.public_invoice(state.sessions, state.settings.app_mode, token)
    return render(request, "demo_link", "Демоссылка", invoice=invoice)


@router.get("/payments")
def payment_list(request: Request, user: User):
    rows = queries.list_rows(request.app.state.sessions, user, Payment)
    return render(request, "payments", "Платежи", section="payments", rows=rows)


@router.post("/payments/refresh")
async def refresh_payment(request: Request, user: User):
    fields = await write_form(request, user)
    state = request.app.state
    try:
        data = validate(PaymentLookup, fields)
        payment = await payments.refresh(state.sessions, user, data.external_id, state.readers)
    except OperationError as error:
        if error.status_code not in (404, 422):
            raise
        return render(
            request,
            "payments",
            "Платежи",
            section="payments",
            rows=queries.list_rows(state.sessions, user, Payment),
            entered_id=fields.get("external_id", ""),
            error=error.message,
            status_code=error.status_code,
        )
    return go(f"/payments/{payment.id}")


@router.get("/payments/{payment_id}")
def payment_detail(payment_id: int, request: Request, user: User):
    sessions = request.app.state.sessions
    payment = queries.get_row(sessions, user, Payment, payment_id)
    return render(
        request,
        "payment_detail",
        "Карточка платежа",
        section="payments",
        payment=payment,
        cases=queries.cases_for_payment(sessions, user, payment.id),
        key=uuid4().hex,
    )


@router.get("/refund-cases")
def case_list(request: Request, user: User):
    rows = queries.case_rows(request.app.state.sessions, user)
    return render(request, "cases", "Дела о возвратах", section="refunds", rows=rows)


@router.post("/refund-cases")
async def case_create(request: Request, user: User):
    fields = await write_form(request, user)
    key = request_key(fields.pop("request_key", None))
    state = request.app.state
    case = await refunds.open_case(state.sessions, user, validate(CaseDraft, fields), state.readers, key)
    return go(f"/refund-cases/{case.id}")


@router.get("/refund-cases/{case_id}")
def case_detail(case_id: int, request: Request, user: User):
    state = request.app.state
    case = queries.get_row(state.sessions, user, RefundCase, case_id)
    payment = queries.get_row(state.sessions, user, Payment, case.payment_id)
    return render(
        request,
        "case_detail",
        f"Дело № {case.id:04d}",
        section="refunds",
        case=case,
        payment=payment,
        events=audit.list_events(state.sessions, user, item=case),
        llm_enabled=bool(state.settings.neuraldeep_api_key.get_secret_value()),
    )


@router.post("/refund-cases/{case_id}/investigate")
async def investigate_case(case_id: int, request: Request, user: User):
    await write_form(request, user)
    state = request.app.state
    await refunds.investigate(state.sessions, user, case_id, state.readers)
    return go(f"/refund-cases/{case_id}")


@router.post("/refund-cases/{case_id}/explain")
async def explain_case(case_id: int, request: Request, user: User):
    await write_form(request, user)
    state = request.app.state
    await refunds.explain(state.sessions, user, case_id, state.llm)
    return go(f"/refund-cases/{case_id}")


@router.post("/refund-cases/{case_id}/resolve")
async def resolve_case(case_id: int, request: Request, user: User):
    fields = await write_form(request, user)
    refunds.resolve(request.app.state.sessions, user, case_id, validate(Resolution, fields).comment)
    return go(f"/refund-cases/{case_id}")


@router.get("/tasks")
def task_list(request: Request, user: User):
    rows = queries.list_rows(request.app.state.sessions, user, Task)
    return render(request, "tasks", "Задачи", section="tasks", rows=rows)
