from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates

from app.core.db import utcnow

WEB_DIR = Path(__file__).parent
MOSCOW = ZoneInfo("Europe/Moscow")

LABELS = {
    "draft": "Черновик",
    "open": "Открыт",
    "expired": "Истёк",
    "paid": "Оплачен",
    "closed": "Закрыта",
    "resolved": "Закрыто",
    "succeeded": "Успешно",
    "canceled": "Отменён",
    "pending": "В ожидании",
    "waiting_for_capture": "Ожидает списания",
    "confirmed": "Подтверждено",
    "unverified": "Не подтверждено",
    "checking": "Проверяется",
    "payment_unsuccessful": "Остаток не рассчитан",
    "operator": "Оператор",
    "manager": "Менеджер",
    "finance": "Финансист",
    "demo": "Демо",
    "yookassa_test": "ЮKassa · тестовый магазин",
    "neuraldeep": "NeuralDeep",
    "template": "Шаблон",
    "payment_unavailable": "Источник не подтвердил данные платежа.",
    "payment_forbidden": "ЮKassa отклонила чтение платежа через MCP.",
    "history_unavailable": "Получить полную историю возвратов не удалось.",
    "history_forbidden": "ЮKassa отклонила чтение истории возвратов через MCP.",
    "conflicting_history": "В данных платежа и истории возвратов обнаружено противоречие.",
    "check_interrupted": "Автоматические попытки исчерпаны. Проверьте факты вручную.",
    "invoice.created": "Создан черновик",
    "invoice.issued": "Счёт выставлен",
    "invoice.paid": "Счёт оплачен",
    "invoice.expired": "Срок демоссылки истёк",
    "payment.simulated": "Демоплатёж проведён",
    "payment.checked": "Платёж проверен",
    "task.created": "Создана задача о просрочке",
    "task.closed": "Задача закрыта",
    "case.created": "Дело открыто",
    "case.investigated": "Факты собраны",
    "case.rechecked": "Фоновая проверка дела",
    "case.explained": "Пояснение обновлено",
    "case.resolved": "Решение зафиксировано",
}


def money(amount):
    if amount is None:
        return "—"
    whole, fractional = divmod(amount, 100)
    rubles = f"{whole:,}".replace(",", "\u202f")
    return f"{rubles},{fractional:02d}\u00a0₽" if fractional else f"{rubles}\u00a0₽"


def local_time(value):
    if value is None:
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(MOSCOW).strftime("%d.%m.%Y, %H:%M МСК")


def overdue(invoice):
    now = utcnow()
    return invoice.state == "open" and invoice.due_at <= now < invoice.link_expires_at


templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.filters.update(money=money, local_time=local_time, label=lambda value: LABELS.get(value, value or "—"))
templates.env.globals.update(overdue=overdue)
