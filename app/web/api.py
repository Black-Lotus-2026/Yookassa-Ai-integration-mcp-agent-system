from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response

from app.core import auth
from app.core.context import Actor, OperationError
from app.core.models import Invoice, Payment, RefundCase, Task
from app.core.schemas import CaseDraft, InvoiceDraft, PaymentLookup, Resolution, SignIn
from app.modules.audit import service as audit
from app.modules.invoices import service as invoices
from app.modules.payments import service as payments
from app.modules.refunds import service as refunds
from app.web import queries
from app.web.security import actor, protect_origin, request_key, session_cookie_name, set_session_cookie, verify_csrf

router = APIRouter(prefix="/api/v1")
User = Annotated[Actor, Depends(actor)]

FIELDS = {
    Invoice: "id title amount_minor currency state due_at link_expires_at issued_at created_at",
    Payment: "id external_id invoice_id amount_minor currency provider_status provider_created_at verified_at attempted_at check_state",
    RefundCase: (
        "id payment_id description state facts investigation_state investigated_at next_check_at "
        "automatic_checks explanation explanation_state resolved_at resolution created_at"
    ),
    Task: "id invoice_id kind state due_at created_at closed_at close_reason",
}


def serialize(row, source):
    data = {field: getattr(row, field) for field in FIELDS[type(row)].split()}
    data["source"] = source
    if isinstance(row, Invoice):
        data["demo_url"] = f"/demo/pay/{row.demo_token}" if row.demo_token else None
    return data


def write_actor(request: Request, user: User, csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None):
    verify_csrf(request, user.csrf_token, csrf_token)
    return user


Writer = Annotated[Actor, Depends(write_actor)]
RequestKey = Annotated[str | None, Header(alias="Idempotency-Key")]


@router.post("/session")
def sign_in(data: SignIn, request: Request, response: Response):
    protect_origin(request)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise OperationError(415, "Используйте application/json.")
    settings = request.app.state.settings
    token, session = auth.login(
        request.app.state.sessions,
        settings,
        username=data.username,
        password=data.password,
        organization_slug=data.organization,
    )
    set_session_cookie(response, request, token)
    return {"csrf_token": session.csrf_token, "expires_at": session.expires_at}


@router.delete("/session", status_code=204)
def sign_out(request: Request, user: Writer):
    cookie = session_cookie_name(request)
    auth.logout(request.app.state.sessions, request.cookies[cookie])
    response = Response(status_code=204)
    response.delete_cookie(cookie)
    return response


@router.get("/invoices")
def invoice_list(request: Request, user: User):
    return [serialize(row, user.scope.source) for row in queries.list_rows(request.app.state.sessions, user, Invoice)]


@router.post("/invoices", status_code=201)
def invoice_create(data: InvoiceDraft, request: Request, user: Writer, idempotency_key: RequestKey = None):
    row = invoices.create_draft(request.app.state.sessions, user, data, request_key(idempotency_key))
    return serialize(row, user.scope.source)


@router.get("/invoices/{invoice_id}")
def invoice_detail(invoice_id: int, request: Request, user: User):
    row, payment, task = invoices.related_records(request.app.state.sessions, user, invoice_id)
    return dict(
        serialize(row, user.scope.source), payment_id=payment.id if payment else None, task_id=task.id if task else None
    )


@router.post("/invoices/{invoice_id}/issue")
def issue_invoice(invoice_id: int, request: Request, user: Writer):
    return serialize(invoices.issue(request.app.state.sessions, user, invoice_id), user.scope.source)


@router.post("/demo/invoices/{invoice_id}/simulate-payment")
def simulate_payment(invoice_id: int, request: Request, user: Writer):
    return serialize(invoices.simulate_payment(request.app.state.sessions, user, invoice_id), user.scope.source)


@router.get("/payments")
def payment_list(request: Request, user: User):
    return [serialize(row, user.scope.source) for row in queries.list_rows(request.app.state.sessions, user, Payment)]


@router.get("/payments/{payment_id}")
def payment_detail(payment_id: int, request: Request, user: User):
    return serialize(queries.get_row(request.app.state.sessions, user, Payment, payment_id), user.scope.source)


@router.post("/payments/refresh")
async def refresh_payment(data: PaymentLookup, request: Request, user: Writer):
    row = await payments.refresh(request.app.state.sessions, user, data.external_id, request.app.state.readers)
    return serialize(row, user.scope.source)


@router.get("/refund-cases")
def case_list(request: Request, user: User):
    return [
        serialize(row, user.scope.source) for row in queries.list_rows(request.app.state.sessions, user, RefundCase)
    ]


@router.post("/refund-cases", status_code=201)
async def case_create(data: CaseDraft, request: Request, user: Writer, idempotency_key: RequestKey = None):
    state = request.app.state
    row = await refunds.open_case(state.sessions, user, data, state.readers, request_key(idempotency_key))
    return serialize(row, user.scope.source)


@router.get("/refund-cases/{case_id}")
def case_detail(case_id: int, request: Request, user: User):
    return serialize(queries.get_row(request.app.state.sessions, user, RefundCase, case_id), user.scope.source)


@router.post("/refund-cases/{case_id}/investigate")
async def investigate_case(case_id: int, request: Request, user: Writer):
    state = request.app.state
    return serialize(await refunds.investigate(state.sessions, user, case_id, state.readers), user.scope.source)


@router.post("/refund-cases/{case_id}/explain")
async def explain_case(case_id: int, request: Request, user: Writer):
    state = request.app.state
    return serialize(await refunds.explain(state.sessions, user, case_id, state.llm), user.scope.source)


@router.post("/refund-cases/{case_id}/resolve")
def resolve_case(case_id: int, data: Resolution, request: Request, user: Writer):
    return serialize(refunds.resolve(request.app.state.sessions, user, case_id, data.comment), user.scope.source)


@router.get("/tasks")
def task_list(request: Request, user: User):
    return [serialize(row, user.scope.source) for row in queries.list_rows(request.app.state.sessions, user, Task)]


@router.get("/audit-events")
def audit_list(request: Request, user: User):
    rows = audit.list_events(request.app.state.sessions, user)
    return [
        {
            "id": row.id,
            "actor_id": row.actor_id,
            "action": row.action,
            "object_type": row.object_type,
            "object_id": row.object_id,
            "request_id": row.request_id,
            "changes": row.changes,
            "source": row.source,
            "created_at": row.created_at,
        }
        for row in rows
    ]
