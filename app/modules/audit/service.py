from sqlalchemy import or_

from app.core.models import AuditEvent


def record(db, scope, request_id, action, item, *, actor_id=None, **changes):
    db.add(
        AuditEvent(
            organization_id=scope.organization_id,
            integration_id=scope.integration_id,
            actor_id=actor_id,
            action=action,
            object_type=item.__tablename__,
            object_id=item.id,
            source=scope.source,
            request_id=request_id,
            changes=changes,
        )
    )


def list_events(sessions, actor, *, item=None, related=None):
    query = actor.scope.query(AuditEvent)
    if item is None:
        actor.require("manager", "finance")
    else:
        objects = [item, *(related or [])]
        query = query.where(
            or_(*((AuditEvent.object_type == obj.__tablename__) & (AuditEvent.object_id == obj.id) for obj in objects))
        )
    with sessions() as db:
        return db.scalars(query.order_by(AuditEvent.id.desc()).limit(100)).all()
