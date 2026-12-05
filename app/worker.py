import argparse
import asyncio
import logging
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.db import make_sessions
from app.integrations.yookassa.readers import Readers
from app.modules.refunds.worker import run_due_checks
from app.modules.tasks.service import sync_deadlines

logger = logging.getLogger(__name__)


async def run_worker(settings, *, once):
    sessions = make_sessions(settings.database_url)
    readers = Readers(sessions, settings)
    while True:
        try:
            deadlines = sync_deadlines(sessions, uuid4().hex) if settings.app_mode == "demo" else 0
            cases = await run_due_checks(sessions, settings, readers)
            if once or deadlines or cases:
                logger.info("Обновлено счетов и задач: %d. Проверено дел о возвратах: %d.", deadlines, cases)
        except SQLAlchemyError:
            if once:
                raise
            logger.error("Фоновые проверки прерваны. Повтор после паузы.")
        if once:
            return
        await asyncio.sleep(settings.worker_interval_seconds)


def main():
    parser = argparse.ArgumentParser(description="Проверка сроков счетов и дел о возвратах")
    parser.add_argument("--once", action="store_true", help="выполнить один проход")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(run_worker(Settings(), once=args.once))


if __name__ == "__main__":
    main()
