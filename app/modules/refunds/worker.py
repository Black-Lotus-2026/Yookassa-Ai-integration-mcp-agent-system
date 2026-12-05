from uuid import uuid4

from sqlalchemy import func, or_, select

from app.core.context import Scope, SystemActor
from app.core.db import utcnow
from app.core.models import Integration, Organization, RefundCase
from app.modules.refunds.service import investigate

BATCH_SIZE = 5


async def run_due_checks(sessions, settings, reader_factory):
    """Run one batch of due cases for the configured payment source.

    Args:
        sessions: SQLAlchemy session factory.
        settings: Active application mode and test shop configuration.
        reader_factory: Context manager factory for the provider reader.

    Returns:
        The number of cases processed during this pass.
    """
    now = utcnow()
    query = (
        select(RefundCase.id, RefundCase.organization_id, RefundCase.integration_id)
        .join(
            Integration,
            (Integration.id == RefundCase.integration_id) & (Integration.organization_id == RefundCase.organization_id),
        )
        .join(Organization, Organization.id == Integration.organization_id)
        .where(
            Integration.source == settings.app_mode,
            RefundCase.state == "open",
            or_(RefundCase.next_check_at <= now, RefundCase.check_lease_until <= now),
        )
        .order_by(func.coalesce(RefundCase.check_lease_until, RefundCase.next_check_at), RefundCase.id)
        .limit(BATCH_SIZE)
    )
    if settings.app_mode == "demo":
        query = query.where(Integration.shop_key == Organization.slug)
    else:
        query = query.where(
            Organization.slug == settings.yookassa_test_organization,
            Integration.shop_key == settings.yookassa_test_shop_id,
        )
    with sessions() as db:
        candidates = db.execute(query).all()

    processed = 0
    for case_id, organization_id, integration_id in candidates:
        actor = SystemActor(Scope(organization_id, integration_id, settings.app_mode), uuid4().hex)
        if await investigate(sessions, actor, case_id, reader_factory) is not None:
            processed += 1
    return processed
