import re
from dataclasses import dataclass, field

from .geometry import Box

SPACE = r"[ \u00a0\u202f]"
SEP = r"[ \u00a0\u202f\-‐‑–]"
EMAIL = re.compile(r"(?<![\w.+%-])[\w.!#$%&'*+/=?^_{|}~%-]+@(?:[\w](?:[\w-]*[\w])?\.)+[^\W\d_]{2,63}(?![\w-])", re.I)
SNILS = re.compile(rf"(?<![0-9])([0-9]{{3}}{SEP}?[0-9]{{3}}{SEP}?[0-9]{{3}}{SEP}?[0-9]{{2}})(?![0-9])")
INN = re.compile(rf"(?<![0-9])(?:[0-9](?:{SPACE}?[0-9]){{11}}|[0-9](?:{SPACE}?[0-9]){{9}})(?![0-9])")
PHONE = re.compile(
    rf"(?<![\w+])(?:"
    rf"(?:\+7|[78]){SEP}*(?:\([0-9]{{3}}\)|[0-9]{{3}}){SEP}*[0-9]{{3}}{SEP}*[0-9]{{2}}{SEP}*[0-9]{{2}}"
    rf"|\+[1-9][0-9]{{0,2}}{SEP}*(?:\([0-9]{{1,5}}\){SEP}*)?(?:[0-9]{SEP}? ){{6,13}}[0-9]"
    rf"|(?:\([0-9]{{3}}\)|[0-9]{{3}}){SEP}+[0-9]{{3}}{SEP}+[0-9]{{2}}{SEP}?[0-9]{{2}}"
    rf")(?![0-9])", re.X,
)
LABELS = {
    "ИНН": re.compile(r"(?<!\w)ИНН\s*[:№.=–-]?\s*$", re.I),
    "СНИЛС": re.compile(r"(?<!\w)СНИЛС\s*[:№.=–-]?\s*$", re.I),
}


@dataclass(frozen=True)
class Mark:
    kind: str
    value: str = field(repr=False)
    box: Box
    target: tuple | None = None
    replacement: str | None = field(default=None, repr=False)


def digits(value):
    return re.sub(r"[^0-9]", "", value)


def valid_inn(value):
    ns = list(map(int, value))

    def control(weights):
        return sum(n * w for n, w in zip(ns, weights)) % 11 % 10

    if len(set(ns)) <= 1:
        return False
    if len(ns) == 10:
        return ns[9] == control((2, 4, 10, 3, 5, 9, 4, 6, 8))
    return len(ns) == 12 and (
        ns[10] == control((7, 2, 4, 10, 3, 5, 9, 4, 6, 8))
        and ns[11] == control((3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8))
    )


def snils_status(value):
    if len(value) != 11 or len(set(value)) == 1:
        return "invalid"
    if int(value[:9]) <= 1001998:
        return "legacy"
    check = sum(int(n) * w for n, w in zip(value[:9], range(9, 0, -1))) % 101 % 100
    return "valid" if check == int(value[9:]) else "invalid"


def find_marks(line, locate):
    occupied = []
    matches = []
    for kind, pattern in (("Почта", EMAIL), ("СНИЛС", SNILS), ("ИНН", INN), ("Телефон", PHONE)):
        for match in pattern.finditer(line):
            start, end = match.span()
            if any(start < prev_end and end > prev_start for prev_start, prev_end in occupied):
                continue
            value = match.group()
            category = kind
            if kind in LABELS:
                labeled = LABELS[kind].search(line[:start])
                other_label = any(label.search(line[:start]) for key, label in LABELS.items() if key != kind)
                if other_label:
                    continue
                number = digits(value)
                status = snils_status(number) if kind == "СНИЛС" else ("valid" if valid_inn(number) else "invalid")
                # A continuous 11-digit number starting with 7 or 8 may be a phone.
                if kind == "СНИЛС" and not labeled and value == number and number[0] in "78":
                    continue
                if status == "invalid" and not labeled:
                    continue
                if status != "valid":
                    category += " · проверьте цифры" if status == "invalid" else " · старый формат"
            box = locate(start, end)
            if box and box.area:
                matches.append(Mark(category, value, box))
                occupied.append((start, end))
    return sorted(matches, key=lambda mark: (mark.box.top, mark.box.left))


def combine(native, ocr):
    result = list(native)
    for mark in ocr:
        # Keep coverage from both engines when their glyph bounds differ slightly.
        for index, previous in enumerate(result):
            same_value = (
                previous.value.casefold() == mark.value.casefold()
                or (mark.kind.startswith(("ИНН", "СНИЛС", "Телефон"))
                    and digits(previous.value) == digits(mark.value))
            )
            if same_value and previous.box.overlap(mark.box) >= 0.65:
                result[index] = Mark(previous.kind, previous.value, previous.box.union(mark.box))
                break
        else:
            result.append(mark)
    return sorted(result, key=lambda mark: (mark.box.top, mark.box.left))
