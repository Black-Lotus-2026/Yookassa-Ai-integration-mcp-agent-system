from datetime import timedelta

from anyio import fail_after

from app.ai.neuraldeep import template
from app.core.context import Actor, OperationError, SystemActor
from app.core.db import utcnow
from app.core.models import Payment, Refund, RefundCase
from app.integrations.yookassa.contracts import SourceDenied, SourceError
from app.modules.audit.service import record
from app.modules.payments import service as payments
from app.modules.refunds.facts import RefundFacts, collect_history

CHECK_TIMEOUT = 48
CHECK_LEASE = timedelta(seconds=90)
MAX_AUTOMATIC_CHECKS = 5
PENDING_RECHECK_INTERVAL = timedelta(minutes=5)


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
            next_check_at=utcnow() + CHECK_LEASE,
        )
        db.add(case)
        db.flush()
        record(db, scope, actor.request_id, "case.created", case, actor_id=actor.user_id, payment_id=payment.id)
    return await investigate(sessions, actor, case.id, reader_factory)


def require_open(case):
    if case.state != "open":
        raise OperationError(409, "Дело уже закрыто.")


async def investigate(sessions, actor: Actor | SystemActor, case_id, reader_factory):
    """Run a case investigation using the same workflow for users and the worker.

    The database lease covers provider I/O and enables a worker to recover an
    abandoned attempt. Revisions protect both the case and the payment from late
    results. Facts, the template, scheduling and audit commit together.

    Args:
        sessions: SQLAlchemy session factory.
        actor: User for manual checks or scoped worker identity for due checks.
        case_id: Internal case ID in the actor's scope.
        reader_factory: Context manager factory for the configured payment reader.

    Returns:
        The case after the attempt, or None when a worker's candidate is no longer due.
    """
    scope = actor.scope
    automatic = isinstance(actor, SystemActor)
    with sessions.begin() as db:
        case = scope.get(db, RefundCase, case_id, lock=True)
        now = utcnow()
        if automatic:
            due_at = case.check_lease_until or case.next_check_at
            if case.state != "open" or due_at is None or due_at > now:
                return None
        else:
            require_open(case)
            if case.check_lease_until is not None and case.check_lease_until > now:
                return case
        payment = scope.get(db, Payment, case.payment_id, lock=True)
        case.revision += 1
        if automatic and case.automatic_checks >= MAX_AUTOMATIC_CHECKS:
            facts = RefundFacts(
                source=scope.source, payment=None, payment_received_at=None, problem="check_interrupted"
            )
            return _complete_check(db, actor, case, payment, facts, now)
        case.automatic_checks = case.automatic_checks + 1 if automatic else 0
        case.investigation_state = "checking"
        case.next_check_at = None
        case.check_lease_until = now + CHECK_LEASE
        payments.mark_checking(payment, now)
        case.checking_payment_revision = payment.revision

    facts = await _read_facts(scope, payment.external_id, reader_factory)
    with sessions.begin() as db:
        if facts.refunds_received_at is not None and facts.problem is None:
            scope.lock_integration(db)
        current = scope.get(db, RefundCase, case_id, lock=True)
        if current.revision != case.revision or current.state != "open":
            return current
        payment = scope.get(db, Payment, current.payment_id, lock=True)
        return _complete_check(db, actor, current, payment, facts, utcnow())


async def _read_facts(scope, external_id, reader_factory):
    facts = RefundFacts(source=scope.source, payment=None, payment_received_at=None)
    try:
        with fail_after(CHECK_TIMEOUT):
            async with reader_factory(scope) as reader:
                try:
                    facts.payment = await payments.read_payment(reader, external_id)
                except SourceDenied:
                    facts.problem = "payment_forbidden"
                else:
                    facts.payment_received_at = utcnow()
                    await collect_history(reader, facts)
    except SourceError, TimeoutError:
        if facts.payment is None:
            facts.problem = facts.problem or "payment_unavailable"
        elif facts.refunds_received_at is None:
            facts.problem = facts.problem or "history_unavailable"
    return facts


def _recheck_delay(facts, attempts):
    if facts.problem in {"payment_unavailable", "history_unavailable"}:
        return timedelta(seconds=30 * 2**attempts)
    if facts.problem is None and (
        facts.pending_minor or (facts.payment and facts.payment.status in {"pending", "waiting_for_capture"})
    ):
        return PENDING_RECHECK_INTERVAL
    return None


def _complete_check(db, actor, case, payment, facts, now):
    payments.apply_check_result(
        db, actor, payment, case.checking_payment_revision, facts.payment, facts.payment_received_at
    )
    if (
        facts.refunds_received_at is not None
        and facts.problem is None
        and not store_refunds(db, actor.scope, payment.id, facts)
    ):
        facts.result = "unverified"
        facts.problem = "conflicting_history"
        facts.returned_minor = facts.pending_minor = facts.remaining_minor = None
    case.investigated_at = now
    case.investigation_state = facts.result
    case.facts = facts.model_dump(mode="json")
    case.explanation_state = "stale" if case.explanation_state in ("generated", "stale") else None
    case.explanation = template(facts)
    case.check_lease_until = None
    case.checking_payment_revision = None
    delay = _recheck_delay(facts, case.automatic_checks)
    has_budget = case.automatic_checks < MAX_AUTOMATIC_CHECKS
    case.next_check_at = now + delay if delay is not None and has_budget else None
    record(
        db,
        actor.scope,
        actor.request_id,
        "case.rechecked" if isinstance(actor, SystemActor) else "case.investigated",
        case,
        actor_id=actor.user_id,
        result=facts.result,
        problem=facts.problem,
        automatic_checks=case.automatic_checks,
        automatic_checks_exhausted=not has_budget and (delay is not None or facts.problem == "check_interrupted"),
        next_check_at=case.next_check_at.isoformat() if case.next_check_at else None,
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
        case.next_check_at = None
        record(db, scope, actor.request_id, "case.resolved", case, actor_id=actor.user_id, state="resolved")
        return case
