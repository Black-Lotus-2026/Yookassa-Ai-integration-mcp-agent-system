import argparse
import logging
from time import sleep
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.db import make_sessions
from app.modules.tasks.service import sync_deadlines


def main():
    parser = argparse.ArgumentParser(description="Проверка сроков демосчетов")
    parser.add_argument("--once", action="store_true", help="выполнить один проход")
    args = parser.parse_args()
    settings = Settings()
    if settings.app_mode != "demo":
        return

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sessions = make_sessions(settings.database_url)
    while True:
        try:
            changed = sync_deadlines(sessions, uuid4().hex)
            if args.once or changed:
                logging.info("Обновлено счетов и задач: %d", changed)
        except SQLAlchemyError:
            if args.once:
                raise
            logging.error("Проверка сроков не выполнена. Повтор после паузы.")
        if args.once:
            return
        sleep(settings.worker_interval_seconds)


if __name__ == "__main__":
    main()
