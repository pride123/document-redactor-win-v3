"""Replacement profiles for editable Word text and Excel cells."""
from .detect import digits

PROFILES = ("Единицы по длине", "Метки по типу")
DEFAULT_TEMPLATE = "[{тип}]"
LABELS = {
    "Почта": "ПОЧТА", "Телефон": "ТЕЛЕФОН", "СНИЛС": "СНИЛС", "ИНН": "ИНН",
    "ФИО": "ФИО", "Адрес": "АДРЕС", "Идентификатор": "ID", "Вручную": "УДАЛЕНО",
}
NUMERIC = {"ИНН", "СНИЛС", "Телефон", "Идентификатор", "Вручную"}


def replacement(mark, profile, template=DEFAULT_TEMPLATE):
    kind = mark.kind.partition(" · ")[0]
    number = digits(mark.value)
    if profile == PROFILES[0] and kind in NUMERIC and number:
        if kind != "Вручную" or mark.value.strip().isascii() and mark.value.strip().isdigit():
            return "1" * len(number)
    return template.replace("{тип}", LABELS.get(kind, "УДАЛЕНО"))


def effective(mark, profile, template):
    return mark.replacement if mark.replacement is not None else replacement(mark, profile, template)
