from anyio import fail_after

from app.ai.neuraldeep import template
from app.core.context import OperationError
from app.core.db import utcnow
from app.core.models import Payment, Refund, RefundCase
from app.integrations.yookassa.contracts import SourceError
from app.modules.audit.service import record
from app.modules.payments import service as payments
from app.modules.refunds.facts import RefundFacts, collect_history


async def open_case(sessions, actor, data, reader_factory, request_key=None):
    scope = actor.scope
    with sessions.begin() as db:
        if request_key:
            scope.lock_integration(db)
            existing = db.scalar(scope.query(RefundCase).where(RefundCase.request_key == request_key))
            if existing is not None:
                if (existing.payment_id, existing.description) != (data.payment_id, data.description):
                    raise OperationError(409, "Ключ запроса уже использован для другого дела.")
                return existing
        payment = scope.get(db, Payment, data.payment_id)
        case = RefundCase(
            organization_id=scope.organization_id,
            integration_id=scope.integration_id,
            request_key=request_key,
            payment_id=payment.id,
            description=data.description,
        )
        db.add(case)
        db.flush()
        record(db, scope, actor.request_id, "case.created", case, actor_id=actor.user_id, payment_id=payment.id)
    return await investigate(sessions, actor, case.id, reader_factory)


def require_open(case):
    if case.state != "open":
        raise OperationError(409, "Дело уже закрыто.")


async def investigate(sessions, actor, case_id, reader_factory):
    scope = actor.scope
    with sessions.begin() as db:
        case = scope.get(db, RefundCase, case_id, lock=True)
        require_open(case)
        payment = scope.get(db, Payment, case.payment_id)
        case.revision += 1
        revision = case.revision
        case.investigation_state = "checking"

    _, payment_revision = payments.begin_check(sessions, scope, payment.external_id)
    facts = RefundFacts(source=scope.source, payment=None, payment_received_at=None)
    try:
        with fail_after(48):
            async with reader_factory(scope) as reader:
                facts.payment = await payments.read_payment(reader, payment.external_id)
                facts.payment_received_at = utcnow()
                await collect_history(reader, facts)
    except SourceError, TimeoutError:
        if facts.payment is None:
            facts.problem = "payment_unavailable"
        elif facts.refunds_received_at is None:
            facts.problem = facts.problem or "history_unavailable"
    payments.finish_check(sessions, actor, payment.id, payment_revision, facts.payment, facts.payment_received_at)

    with sessions.begin() as db:
        if facts.refunds_received_at is not None:
            scope.lock_integration(db)
        case = scope.get(db, RefundCase, case_id, lock=True)
        if case.revision != revision or case.state != "open":
            return case
        if facts.refunds_received_at is not None and facts.problem is None:
            if not store_refunds(db, scope, payment.id, facts):
                facts.result = "unverified"
                facts.problem = "conflicting_history"
                facts.returned_minor = facts.pending_minor = facts.remaining_minor = None
        case.investigated_at = utcnow()
        case.investigation_state = facts.result
        case.facts = facts.model_dump(mode="json")
        case.explanation_state = "stale" if case.explanation_state in ("generated", "stale") else None
        case.explanation = template(facts)
        record(
            db,
            scope,
            actor.request_id,
            "case.investigated",
            case,
            actor_id=actor.user_id,
            result=case.investigation_state,
        )
        return case


def store_refunds(db, scope, payment_id, facts):
    existing = {}
    if facts.refunds:
        existing = {
            row.external_id: row
            for row in db.scalars(
                scope.query(Refund).where(Refund.external_id.in_([item.external_id for item in facts.refunds]))
            )
        }
    if any(row.payment_id != payment_id for row in existing.values()):
        return False
    for item in facts.refunds:
        row = existing.get(item.external_id)
        if row is not None and row.verified_at > facts.refunds_received_at:
            continue
        if row is None:
            row = Refund(
                organization_id=scope.organization_id,
                integration_id=scope.integration_id,
                payment_id=payment_id,
                external_id=item.external_id,
            )
            db.add(row)
        row.amount_minor = item.amount_minor
        row.currency = item.currency
        row.provider_status = item.status
        row.provider_created_at = item.created_at
        row.reason = item.reason
        row.verified_at = facts.refunds_received_at
    return True


async def explain(sessions, actor, case_id, client):
    scope = actor.scope
    with sessions.begin() as db:
        case = scope.get(db, RefundCase, case_id, lock=True)
        require_open(case)
        if not case.facts or case.investigation_state == "checking":
            raise OperationError(409, "Сначала дождитесь завершения проверки.")
        facts = RefundFacts.model_validate(case.facts)
        case.explanation_revision += 1
        revision = (case.revision, case.explanation_revision)
    explanation, state = await client.explain(facts, case.description)
    with sessions.begin() as db:
        case = scope.get(db, RefundCase, case_id, lock=True)
        if case.state != "open" or (case.revision, case.explanation_revision) != revision:
            return case
        case.explanation = explanation
        case.explanation_state = state
        record(
            db,
            scope,
            actor.request_id,
            "case.explained",
            case,
            actor_id=actor.user_id,
            source_kind=explanation["source"],
        )
        return case


def resolve(sessions, actor, case_id, comment):
    actor.require("finance")
    scope = actor.scope
    with sessions.begin() as db:
        case = scope.get(db, RefundCase, case_id, lock=True)
        if case.state == "resolved":
            return case
        if case.facts is None or case.investigation_state == "checking":
            raise OperationError(409, "Дождитесь проверки фактов перед закрытием дела.")
        case.state = "resolved"
        case.resolved_at = utcnow()
        case.resolved_by = actor.user_id
        case.resolution = comment
        record(db, scope, actor.request_id, "case.resolved", case, actor_id=actor.user_id, state="resolved")
        return case
