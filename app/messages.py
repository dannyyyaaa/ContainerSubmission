"""Все пользовательские тексты интерфейса на русском.

Подписи форм и кнопок, статусы, подсказки, пустые состояния, сообщения об
успехе и отказы. Технические коды ошибок остаются в JSON, логах и тестах;
HTML показывает только тексты этого модуля. Каждый отказ из-за невыполненного
условия состоит из причины простыми словами, следующего шага и, если действие
доступно этой роли, ссылки на него.
"""

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

# --- Роли -----------------------------------------------------------------

ROLE_RU = {
    "dispatcher": "диспетчер",
    "manager": "менеджер",
    "terminal": "сотрудник терминала",
    "accountant": "бухгалтер",
}

# --- Статусы и загрузка словами --------------------------------------------

STATUS_WORDS = {
    "unknown": "нет данных",
    "idle": "Простаивает",
    "in_use": "В работе",
    "damaged": "Повреждён",
    "repair": "В ремонте",
}

LOAD_WORDS = {
    "empty": "Порожний",
    "laden": "Гружёный",
}

# --- Подписи форм, кнопок, подсказки, пустые состояния ----------------------

LABELS = {
    "time_msk": "Время (Москва)",
    "reason": "Причина",
    "terminal": "Терминал",
    "load": "Загрузка",
    "condition": "Состояние",
    "trip": "Рейс",
    "tenant": "Арендатор",
    "rate": "Ставка, руб./сутки",
    "free_days": "Бесплатных дней",
    "contractor": "Подрядчик",
    "cost": "Стоимость, руб.",
}

BUTTONS = {
    "arrived": "Записать прибытие",
    "assigned": "Назначить рейс",
    "unassigned": "Снять назначение",
    "load_set": "Изменить загрузку",
    "issue": "Выдать в аренду",
    "return": "Принять возврат",
    "repair_start": "Начать ремонт",
    "repair_finish": "Завершить ремонт",
    "search": "Найти",
    "logout": "Выйти",
}

HINTS = {
    "trip_example": "Например, TR-204",
    "tenant_example": "Например, ООО «Демо»",
    "rate_example": "Например, 1500.00",
    "time_msk": "Дата и время указываются по Москве (UTC+3)",
    "csrf_resubmit": "Страница сама подставит новый ключ при обновлении",
}

EMPTY_STATES = {
    "board": "Пока нет ни одного контейнера. Импортируйте реестр, чтобы начать.",
    "history": "Событий пока нет.",
    "inspections": "Осмотров пока нет.",
}

OK_KIND_RU = {
    "ARRIVED": "Прибытие",
    "ASSIGNED": "Назначение рейса",
    "UNASSIGNED": "Снятие назначения",
    "LOAD_SET": "Изменение загрузки",
    "ISSUED": "Выдача в аренду",
    "RETURNED": "Возврат из аренды",
    "INSPECTED": "Осмотр",
    "REPAIR": "Ремонт",
}

INVOICE_WORDS = {
    "pending": "Ожидает отправки",
    "issued": "Выставлен",
    "sent": "Отправлен",
    "signed": "Подписан",
    "paid": "Оплачен",
    "rejected": "Отклонён",
    "error": "Ошибка отправки",
}

IMPORT_RESULT_WORDS = {
    "OK": "Готово к импорту",
    "EMPTY": "Пустой номер",
    "FORMAT": "Неверный формат",
    "CATEGORY": "Неверная категория",
    "CHECK_DIGIT": "Ошибка контрольной цифры",
    "DUPLICATE": "Дубль",
    "REVIEW": "Требует проверки",
    "TYPE_CONFLICT": "Конфликт типов",
    "SKIP": "Пропущено",
    "APPLIED": "Записано",
    "NO_CONTAINER": "Нет в реестре",
    "BAD_KIND": "Неизвестное событие",
    "BAD_TIME": "Неверное время",
    "BAD_FIELD": "Неверное поле",
    "APPLY_ERROR": "Отклонено",
}


def ok_message(kind: str) -> str:
    """Сообщение об успешной записи события."""
    label = OK_KIND_RU.get(kind, kind)
    return f"Событие записано: {label}."


# --- Отказы -----------------------------------------------------------------


@dataclass(frozen=True)
class Refusal:
    """Отказ: причина простыми словами, следующий шаг, ссылка на действие."""

    reason: str
    next_step: str
    action_url: Optional[str] = None
    action_label: Optional[str] = None


_LATE_RE = re.compile(
    r"время ([0-9T:-]+Z) раньше последнего события ([0-9T:-]+Z)"
)


def _msk(value: str) -> str:
    moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    return moment.astimezone(timezone(timedelta(hours=3))).strftime(
        "%d.%m.%Y %H:%M"
    )


GENERIC_NEXT_STEP = "Исправьте данные и отправьте форму ещё раз."


def refusal_from_error(text: str, number: Optional[str] = None) -> Refusal:
    """Перевести техническое сообщение об ошибке в отказ для пользователя.

    Причина и следующий шаг формулируются простыми словами; ссылка на нужное
    действие добавляется, когда оно доступно в интерфейсе роли.
    """
    card_url = f"/containers/{number}" if number else "/"
    card = ("Открыть карточку контейнера", card_url)

    late = _LATE_RE.search(text)
    if late:
        return Refusal(
            reason=(
                "Нельзя записать событие задним числом — это поздний ввод: "
                f"указанное время {_msk(late.group(1))} (Москва) раньше последнего "
                f"события {_msk(late.group(2))} (Москва)."
            ),
            next_step=(
                "Укажите дату и время не раньше последнего события "
                "и отправьте форму снова."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "ключ уже использован" in text:
        return refusal_duplicate_key(number)
    if "вторая открытая аренда" in text:
        return Refusal(
            reason=(
                "Контейнер уже выдан клиенту: "
                "вторая открытая аренда запрещена."
            ),
            next_step=(
                "Сначала оформите возврат текущей аренды "
                "кнопкой «Принять возврат», затем выдавайте снова."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "выдача повреждённого" in text:
        return Refusal(
            reason=(
                "Контейнер повреждён: выдача повреждённого контейнера "
                "запрещена."
            ),
            next_step=(
                "Дождитесь, пока сотрудник терминала завершит ремонт, "
                "и только потом повторите выдачу."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "выдача в ремонте" in text:
        return Refusal(
            reason=(
                "Контейнер сейчас в ремонте: выдача ремонтируемого "
                "контейнера запрещена."
            ),
            next_step=(
                "Дождитесь завершения ремонта — после этого контейнер "
                "снова можно выдавать."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "возврат без выдачи" in text:
        return Refusal(
            reason=(
                "Контейнер не выдавался в аренду: возврат без выдачи "
                "невозможен."
            ),
            next_step=(
                "Сначала оформите выдачу контейнера кнопкой "
                "«Выдать в аренду»."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "ремонт в аренде" in text:
        return Refusal(
            reason=(
                "Контейнер выдан клиенту: ремонт контейнера в аренде "
                "запрещён."
            ),
            next_step=(
                "Дождитесь возврата контейнера от арендатора "
                "и только потом начинайте ремонт."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "ремонт уже открыт" in text:
        return Refusal(
            reason="По этому контейнеру ремонт уже открыт.",
            next_step=(
                "Сначала завершите текущий ремонт кнопкой "
                "«Завершить ремонт»."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if (
        "ремонт без повреждения" in text
        or "нет осмотра с дефектом" in text
        or "контейнер не повреждён" in text
    ):
        return Refusal(
            reason=(
                "Ремонт без осмотра с повреждением открыть нельзя: "
                "контейнер не повреждён, повреждение пока не зафиксировано."
            ),
            next_step=(
                "Сначала проведите осмотр: опишите дефект простыми словами "
                "и приложите фото повреждения."
            ),
            action_url=(
                f"/containers/{number}/inspection" if number else None
            ),
            action_label="Перейти к осмотру" if number else None,
        )
    if "завершение без начала" in text or "нет открытого ремонта" in text:
        return Refusal(
            reason=(
                "Завершение ремонта без начала невозможно: "
                "нет открытого ремонта по этому контейнеру."
            ),
            next_step=(
                "Сначала начните ремонт, указав подрядчика, "
                "и только потом завершайте его со стоимостью."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    if "двойное назначение" in text:
        return Refusal(
            reason=(
                "Контейнер уже назначен на рейс: двойное назначение "
                "на рейс запрещено."
            ),
            next_step=(
                "Сначала снимите текущее назначение кнопкой "
                "«Снять назначение», затем назначьте новый рейс."
            ),
            action_url=card_url,
            action_label=card[0],
        )
    return Refusal(reason=text, next_step=GENERIC_NEXT_STEP)


def refusal_duplicate_key(number: Optional[str] = None) -> Refusal:
    """Повторный ключ идемпотентности с другим телом."""
    return Refusal(
        reason=(
            "Эта отправка уже выполнялась с другими данными: "
            "повторный ключ отклонён, дубль не создан."
        ),
        next_step=(
            "Обновите страницу карточки контейнера и заполните форму "
            "заново — страница сама подставит новый ключ."
        ),
        action_url=f"/containers/{number}" if number else "/",
        action_label="Открыть карточку контейнера" if number else "На доску",
    )


def refusal_page(refusal: Refusal, heading: str = "Действие не выполнено") -> str:
    """Автономная HTML-страница отказа (для ответов 403/409)."""
    parts = [
        "<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        f"<title>{html.escape(heading)}</title>",
        '<link rel="stylesheet" href="/static/style.css"></head><body><main>',
        f'<div class="error" role="alert">',
        f"<h1>{html.escape(heading)}</h1>",
        f"<p>Причина: {html.escape(refusal.reason)}</p>",
        f"<p>Что сделать сначала: {html.escape(refusal.next_step)}</p>",
    ]
    if refusal.action_url:
        parts.append(
            f'<p><a class="button" href="{html.escape(refusal.action_url)}">'
            f"{html.escape(refusal.action_label or 'Перейти')}</a></p>"
        )
    parts.append('</div><p><a href="/">На доску</a></p></main></body></html>')
    return "".join(parts)


def forbidden(action_ru: str, allowed_roles: tuple[str, ...]) -> str:
    """Отказ «действие не своей роли»: какая роль может и к кому обратиться."""
    roles_ru = [ROLE_RU[r] for r in allowed_roles]
    if len(roles_ru) == 1:
        who = roles_ru[0]
        who_many = who
    else:
        who = " или ".join(roles_ru)
        who_many = ", ".join(roles_ru)
    logins = ", ".join(f"логин {r}" for r in allowed_roles)
    return refusal_page(
        Refusal(
            reason=(
                f"Действие «{action_ru}» доступно не вашей роли. "
                f"Его может выполнить: {who}."
            ),
            next_step=(
                f"Обратитесь к пользователю с ролью «{who_many}» ({logins}) "
                "или войдите под его учётной записью и повторите действие."
            ),
            action_url="/",
            action_label="На доску",
        ),
        heading="Действие недоступно вашей роли",
    )


def check_digit_reason(expected: Optional[int]) -> str:
    """Причина отказа по контрольной цифре ISO с ожидаемой цифрой."""
    if expected is None:
        return (
            "Неверная контрольная цифра: номер не соответствует ISO 6346. "
            "Сверьте номер с документами и исправьте его в исходном файле, "
            "затем импортируйте файл снова."
        )
    return (
        f"Неверная контрольная цифра: по правилам ISO 6346 ожидалась цифра "
        f"{expected}. Исправьте номер в исходном файле и импортируйте его "
        "снова."
    )
