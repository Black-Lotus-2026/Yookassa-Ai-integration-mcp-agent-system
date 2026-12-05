import sqlalchemy as sa
from alembic import context

from app.core.config import Settings
from app.core.db import Base, UTCDateTime, make_engine
from app.core import models  # noqa: F401 — register model metadata


def render_item(kind, item, autogen_context):
    if kind == "type" and isinstance(item, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run_migrations():
    url = Settings().database_url
    options = dict(target_metadata=Base.metadata, render_item=render_item)
    if context.is_offline_mode():
        context.configure(url=url, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = make_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
