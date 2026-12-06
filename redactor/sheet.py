"""Review and rebuild editable spreadsheets, including hidden cells."""
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import Workbook, load_workbook
from openpyxl.formula.tokenizer import Tokenizer, TokenizerError
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.styles.numbers import BUILTIN_FORMATS
from PIL import Image, ImageDraw

from .detect import Mark, find_marks
from .document import OpenError, read_source
from .geometry import Box
from .output import publish
from .word import font

WIDTH, HEIGHT = 1240, 900
COLS, ROWS = 5, 23
CELL_W, CELL_H = 228, 34
LEFT, TOP = 76, 80
MAX_PARTS = 1800
MAX_BYTES = 160 * 1024 * 1024
MAX_CELLS = 100_000
MAX_PAGES = 800
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEADER = re.compile(r"^(инн|снилс|телефон|идентификатор|id|номер клиента)$", re.I)
FUNCTIONS = set(("SUM AVERAGE MIN MAX COUNT COUNTA COUNTIF COUNTIFS SUMIF SUMIFS IF IFERROR AND OR NOT ABS "
                 "ROUND ROUNDUP ROUNDDOWN MOD INT CONCAT CONCATENATE LEFT RIGHT MID LEN TRIM VALUE "
                 "DATE YEAR MONTH DAY TODAY NOW INDEX MATCH VLOOKUP HLOOKUP ROW COLUMN "
                 "PRODUCT SUBTOTAL SUMPRODUCT ISNUMBER ISTEXT ISBLANK LOOKUP XLOOKUP TEXT").split())
UNSUPPORTED = ("xl/drawings/drawing", "xl/charts/", "xl/media/", "xl/pivot", "xl/tables/",
               "xl/slicers/", "xl/querytables/", "xl/externallinks/", "xl/connections",
               "xl/embeddings/", "xl/activex/", "xl/vba", "xl/threadedcomments/", "xl/model/")


@dataclass
class Area:
    sheet: str
    row: int
    col: int
    cells: list


def inspect_parts(payload):
    with ZipFile(BytesIO(payload)) as archive:
        entries = archive.infolist()
        if (len(entries) > MAX_PARTS or len(set(archive.namelist())) != len(entries)
                or sum(item.file_size for item in entries) > MAX_BYTES):
            raise OpenError("Книга превышает лимит структуры XLSX или распакованного размера.")
        count = 0
        unknown = []
        for entry in entries:
            name = entry.filename.casefold()
            if name.startswith(UNSUPPORTED):
                unknown.append("объекты, связи или расширения Excel")
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                if entry.file_size > 32 * 1024 * 1024:
                    raise OpenError("Один лист превышает 32 МБ XML.")
                root = fromstring(archive.read(entry))
                count += sum(1 for _ in root.iter(X + "c"))
                if count > MAX_CELLS:
                    raise OpenError("В книге больше 100 000 ячеек.")
                if any(node.tag.rsplit("}", 1)[-1] in {"extLst", "smartTags", "legacyDrawingHF",
                            "oleObjects", "controls", "dataValidations", "conditionalFormatting"}
                       for node in root):
                    unknown.append("расширенные свойства или правила листа")
        return set(unknown)


def references(formula, sheet):
    refs = []
    for token in Tokenizer(formula).items:
        if token.type == "FUNC" and token.subtype == "OPEN":
            if token.value[:-1].upper().removeprefix("_XLFN.") not in FUNCTIONS:
                raise ValueError("Unsupported formula")
        if token.type != "OPERAND" or token.subtype != "RANGE":
            continue
        target, separator, address = token.value.rpartition("!")
        if not separator:
            target = sheet
        else:
            target = target.strip("'").replace("''", "'")
        if any(c in target for c in "[]:"):
            raise ValueError("Unsupported reference")
        bounds = range_boundaries(address.replace("$", ""))
        c1, r1, c2, r2 = bounds
        refs.append((target.casefold(), c1 or 1, r1 or 1, c2 or 16384, r2 or 1048576))
    return refs


def cell_box(row, column):
    x = LEFT + column * CELL_W
    y = TOP + row * CELL_H
    return Box.from_pixels((x + 2, y + 2, x + CELL_W - 2, y + CELL_H - 2), (WIDTH, HEIGHT))


def cell_marks(sheet, cell):
    value = cell.value
    if isinstance(value, bool) or cell.data_type in ("f", "d", "e") or value is None:
        return []
    label = None
    for index in range(min(cell.row - 1, 8), 0, -1):
        header = sheet.cell(index, cell.column).value
        if isinstance(header, str):
            label = HEADER.fullmatch(header.strip())
            if label:
                break
    if not isinstance(value, str):
        if not label or not isinstance(value, int) or value < 0:
            return []
        value = str(value)
    kind = label.group().upper() if label else ""
    if kind in ("ID", "ИДЕНТИФИКАТОР", "НОМЕР КЛИЕНТА") and re.fullmatch(r"[0-9]{3,30}", value):
        return [(0, len(value), "Идентификатор", value)]
    if not isinstance(cell.value, str) and kind == "ТЕЛЕФОН" and re.fullmatch(r"[0-9]{7,15}", value):
        return [(0, len(value), "Телефон", value)]
    prefix = f"{kind}: " if kind in ("ИНН", "СНИЛС") else ""
    spans = []
    found = find_marks(prefix + value, lambda a, b: spans.append((a - len(prefix), b - len(prefix)))
                       or Box(0, 0, 1, 1))
    return [(lo, hi, mark.kind, mark.value) for (lo, hi), mark in zip(spans, found) if lo >= 0]


class SheetDocument:
    is_word = False
    is_sheet = True

    def __init__(self, path, payload=None):
        self.path = Path(path).resolve()
        data = read_source(self.path) if payload is None else payload
        self.book = None
        self.areas = []
        self.dependencies = []
        try:
            flags = inspect_parts(data)
            self.book = load_workbook(BytesIO(data), keep_links=False)
            if self.book.defined_names:
                flags.add("именованные диапазоны")
            for sheet in self.book.worksheets:
                sections = defaultdict(list)
                for cell in tuple(sheet._cells.values()):
                    if cell.value is None:
                        continue
                    tile = ((cell.row - 1) // ROWS, (cell.column - 1) // COLS)
                    sections[tile].append(cell)
                    if cell.data_type == "f":
                        try:
                            if not isinstance(cell.value, str):
                                raise ValueError("Array or data table formula")
                            if find_marks(cell.value, lambda *_: Box(0, 0, 1, 1)):
                                raise ValueError("Sensitive value in formula")
                            self.dependencies.append((f"{sheet.title}!{cell.coordinate}",
                                                      references(cell.value, sheet.title)))
                        except (TokenizerError, ValueError):
                            flags.add(f"сложная формула в {cell.coordinate}")
                for (row, col), cells in (sorted(sections.items()) or [((0, 0), [])]):
                    self.areas.append(Area(sheet.title, row * ROWS, col * COLS, cells))
            if len(self.areas) > MAX_PAGES:
                raise OpenError("Книга превышает 800 областей предпросмотра.")
            self.pages = len(self.areas)
            if not self.pages:
                raise OpenError("В книге нет листов.")
            self.labels = [
                f"{area.sheet}{' (скрыт)' if self.book[area.sheet].sheet_state != 'visible' else ''}"
                f" · {get_column_letter(area.col+1)}{area.row+1}"
                for area in self.areas
            ]
            self.warning = "Не обработано: " + "; ".join(sorted(flags)) + "." if flags else ""
        except (BadZipFile, ValueError, OSError, TypeError, KeyError) as exc:
            self.close()
            raise OpenError("Не удалось прочитать XLSX. Проверьте формат и защиту паролем.") from exc
        except Exception:
            self.close()
            raise

    def close(self):
        if self.book is not None:
            self.book.close()
        self.book = None

    def scan(self, index):
        area = self.areas[index]
        sheet = self.book[area.sheet]
        result = []
        for cell in area.cells:
            box = cell_box(cell.row - area.row - 1, cell.column - area.col - 1)
            for lo, hi, kind, value in cell_marks(sheet, cell):
                result.append(Mark(kind, value, box, (area.sheet, cell.coordinate, lo, hi)))
        return sorted(result, key=lambda mark: (mark.box.top, mark.box.left)), self.warning

    def manual_marks(self, index, box):
        area = self.areas[index]
        result = []
        for cell in area.cells:
            location = cell_box(cell.row - area.row - 1, cell.column - area.col - 1)
            if cell.data_type != "f" and box.overlap(location) > .05:
                value = str(cell.value)
                result.append(Mark("Вручную", value, location, (area.sheet, cell.coordinate, 0, len(value))))
        return result

    def preview(self, index):
        area = self.areas[index]
        sheet = self.book[area.sheet]
        image = Image.new("RGB", (WIDTH, HEIGHT), "#ffffff")
        draw = ImageDraw.Draw(image)
        regular, bold = font(False), font(True)
        draw.text((20, 15), self.labels[index][:62] + "   * скрытая строка или колонка", fill="#162a35", font=bold)
        for column in range(COLS):
            label = get_column_letter(area.col + column + 1)
            hidden = any(dimension.hidden and (dimension.min or 0) <= area.col + column + 1
                         <= (dimension.max or 0) for dimension in sheet.column_dimensions.values())
            draw.text((LEFT + column * CELL_W + 6, 48), label + ("*" if hidden else ""),
                      font=regular, fill="#47606a")
        for row in range(ROWS):
            number = row + area.row + 1
            color = "#846622" if sheet.row_dimensions.get(number) and sheet.row_dimensions[number].hidden else "#47606a"
            hidden = sheet.row_dimensions.get(number) and sheet.row_dimensions[number].hidden
            draw.text((10, TOP + row * CELL_H + 4), str(number) + ("*" if hidden else ""),
                      font=regular, fill=color)
            for col in range(COLS):
                rect = cell_box(row, col).pixels(image.size)
                draw.rectangle(rect, outline="#d6e0e2")
        for cell in area.cells:
            x, y, _, _ = cell_box(cell.row - area.row - 1, cell.column - area.col - 1).pixels(image.size)
            value = str(cell.value).replace("\n", " ")
            text = value[:15] + "…" if len(value) > 16 else value
            draw.text((x + 5, y + 2), text, font=regular, fill="#172c35")
        return image

    def impact(self, marks):
        points = [(sheet.casefold(), *range_boundaries(address)[:2])
                  for page in marks for mark in page if mark.target is not None
                  for sheet, address, _, _ in [mark.target]]
        return tuple(address for address, refs in self.dependencies
                     if any(name == sheet and c1 <= col <= c2 and r1 <= row <= r2
                            for name, c1, r1, c2, r2 in refs for sheet, col, row in points))

    def export_editable(self, target, marks_by_page, progress=lambda *_: None):
        if self.warning or len(marks_by_page) != self.pages:
            raise OpenError("В книге остались непроверенные участки.")
        edits = defaultdict(list)
        for index, marks in enumerate(marks_by_page):
            progress(index + 1, self.pages)
            for mark in marks:
                if mark.target is None:
                    continue
                sheet, address, lo, hi = mark.target
                edits[sheet, address].append((lo, hi, mark.replacement or ""))
        book = Workbook()
        book.remove(book.active)
        book.properties.creator = ""
        book.properties.lastModifiedBy = ""
        book.epoch = self.book.epoch
        try:
            for src in self.book.worksheets:
                dst = book.create_sheet(src.title)
                dst.sheet_state = src.sheet_state
                dst.freeze_panes = src.freeze_panes
                for index, row in src.row_dimensions.items():
                    dst.row_dimensions[index].hidden = row.hidden
                    dst.row_dimensions[index].height = row.height
                for index, column in src.column_dimensions.items():
                    dst.column_dimensions[index].hidden = column.hidden
                    dst.column_dimensions[index].width = column.width
                    dst.column_dimensions[index].min = column.min
                    dst.column_dimensions[index].max = column.max
                for cell in src._cells.values():
                    if cell.value is None and not cell.has_style:
                        continue
                    destination = dst.cell(cell.row, cell.column)
                    current_edits = edits.get((src.title, cell.coordinate))
                    if current_edits:
                        text = str(cell.value)
                        occupied = len(text)
                        for lo, hi, new in sorted(current_edits, reverse=True):
                            if not 0 <= lo < hi <= occupied:
                                raise OpenError("Замены в одной ячейке перекрываются.")
                            text = text[:lo] + new + text[hi:]
                            occupied = lo
                        destination.value = text
                        destination.data_type = "s"
                    else:
                        destination.value = cell.value
                        destination.data_type = cell.data_type
                    if cell.has_style:
                        destination.font = copy(cell.font)
                        destination.fill = copy(cell.fill)
                        destination.border = copy(cell.border)
                        destination.alignment = copy(cell.alignment)
                        if cell.number_format in BUILTIN_FORMATS.values():
                            destination.number_format = cell.number_format
                    if current_edits:
                        destination.number_format = "@"
                for region in src.merged_cells.ranges:
                    dst.merge_cells(str(region))
            active = self.book.active.title if self.book.active else None
            if active and book[active].sheet_state == "visible":
                book.active = book.index(book[active])
            else:
                book.active = next(index for index, sheet in enumerate(book.worksheets)
                                   if sheet.sheet_state == "visible")
            with publish(target, self.path) as stream:
                book.save(stream)
        finally:
            book.close()
