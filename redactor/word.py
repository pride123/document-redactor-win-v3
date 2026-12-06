"""Safe subset of WordprocessingML, with a preview backed by the same content."""
import os
import posixpath
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageDraw, ImageFont

from .detect import Mark, find_marks
from .document import Document, OpenError, read_source, rgb_image
from .geometry import Box
from .output import publish, raster_pdf
from .word_output import A, R, W, WordPackage, el, tag

SIZE = (1050, 1440)
POINTS = (595, 842)
MARGIN = 70
MAX_WORD_BYTES = 192 * 1024 * 1024
MAX_XML = 12 * 1024 * 1024
MAX_TEXT = 400_000
MAX_PAGES = 400
V = "urn:schemas-microsoft-com:vml"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
IGNORE = {tag(name) for name in ("del", "moveFrom", "delText", "instrText", "delInstrText",
                                 "pPr", "rPr", "tblPr", "tblGrid", "trPr", "tcPr", "sectPr",
                                 "commentRangeStart", "commentRangeEnd", "commentReference")}
UNSUPPORTED = {
    tag("altChunk"): "внешний или альтернативный блок",
    tag("subDoc"): "вложенный документ",
    tag("footnoteReference"): "сноска",
    tag("endnoteReference"): "концевая сноска",
    tag("sym"): "специальный символ",
    tag("contentPart"): "связанное содержимое",
    tag("oMath", "http://schemas.openxmlformats.org/officeDocument/2006/math"): "формула",
}


@dataclass(eq=False)
class Paragraph:
    text: str
    bold: bool = False


@dataclass(eq=False)
class Picture:
    image: Image.Image


@dataclass(frozen=True)
class PageBreak:
    pass


@dataclass(eq=False)
class Table:
    rows: list


def relationship_part(part):
    folder, name = posixpath.split(part)
    return posixpath.join(folder, "_rels", name + ".rels")


class WordReader:
    def __init__(self, archive):
        self.archive = archive
        self.names = set(archive.namelist())
        infos = archive.infolist()
        if (len(self.names) != len(infos) or len(infos) > 1024
                or sum(item.file_size for item in infos) > MAX_WORD_BYTES):
            raise OpenError("DOCX превышает лимит структуры или распакованного размера.")
        self.warning = set()
        self.images = {}
        self.image_pixels = 0

    def xml(self, part):
        if self.archive.getinfo(part).file_size > MAX_XML:
            raise OpenError("Раздел DOCX превышает 12 МБ.")
        raw = self.archive.read(part)
        if b"<!DOCTYPE" in raw.replace(b"\x00", b"").upper():
            raise OpenError("DOCX содержит неподдерживаемое объявление XML.")
        return ET.fromstring(raw)

    def relations(self, part):
        relation_name = relationship_part(part) if part else "_rels/.rels"
        if relation_name not in self.names:
            return {}
        result = {}
        for element in self.xml(relation_name):
            target = unquote(element.get("Target", ""))
            resolved = posixpath.normpath(
                target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(part), target)
            )
            if (element.get("TargetMode", "").casefold() == "external" or ":" in target or "\\" in target
                    or resolved.startswith("../") or resolved not in self.names):
                resolved = None
            result[element.get("Id")] = (element.get("Type", "").rsplit("/", 1)[-1], resolved)
        return result

    def read(self):
        main = next((target for kind, target in self.relations("").values() if kind == "officeDocument"), None)
        if main is None:
            raise OpenError("В DOCX нет основного документа Word.")
        root = self.xml(main)
        body = root.find(tag("body"))
        if body is None:
            raise OpenError("В DOCX не найдено содержимое Word.")
        relations = self.relations(main)
        result = {"document": self.blocks(body, relations), "header": [], "footer": []}
        for kind, target in dict.fromkeys(relations.values()):
            if kind in ("header", "footer"):
                if not target:
                    self.warning.add("недоступный колонтитул")
                else:
                    result[kind].extend(self.blocks(self.xml(target), self.relations(target)))
        return result

    def blocks(self, parent, relations, depth=0):
        if depth > 30:
            raise OpenError("Слишком глубокая вложенность в DOCX.")
        blocks = []
        for child in parent:
            if child.tag in IGNORE:
                continue
            if child.tag == tag("p"):
                blocks.extend(self.paragraph(child, relations, depth))
            elif child.tag == tag("tbl"):
                rows = [
                    [self.blocks(cell, relations, depth + 1) for cell in row.findall(tag("tc"))]
                    for row in self.table_rows(child, depth + 1)
                ]
                if any(rows):
                    blocks.append(Table([row for row in rows if row]))
            elif child.tag in UNSUPPORTED:
                self.warning.add(UNSUPPORTED[child.tag])
            else:
                blocks.extend(self.blocks(child, relations, depth + 1))
        return blocks

    def table_rows(self, parent, depth):
        if depth > 30:
            raise OpenError("Слишком глубокая вложенность таблицы.")
        for child in parent:
            if child.tag in IGNORE:
                continue
            if child.tag == tag("tr"):
                properties = child.find(tag("trPr"))
                if properties is None or properties.find(tag("del")) is None:
                    yield child
            else:
                yield from self.table_rows(child, depth + 1)

    def paragraph(self, paragraph, relations, depth):
        result = []
        text = []
        prop = paragraph.find(f"{tag('pPr')}/{tag('pStyle')}")
        style = prop.get(tag("val"), "") if prop is not None else ""
        bold = style.lower().startswith(("title", "heading", "заголовок"))
        break_before = paragraph.find(f"{tag('pPr')}/{tag('pageBreakBefore')}")
        if break_before is not None and break_before.get(tag("val"), "1") not in ("0", "false", "off"):
            result.append(PageBreak())
        if not bold:
            visible_runs = [run.find(f"{tag('rPr')}/{tag('b')}") for run in paragraph.findall(tag("r"))
                            if run.find(tag("t")) is not None]
            bold = bool(visible_runs) and all(flag is not None and flag.get(tag("val"), "1")
                                             not in ("0", "false", "off") for flag in visible_runs)

        def flush():
            if text:
                result.append(Paragraph("".join(text), bold))
                text.clear()

        def walk(node, level):
            if level > 60:
                raise OpenError("Слишком глубокая вложенность текста DOCX.")
            if node.tag in IGNORE:
                return
            if node.tag == tag("t"):
                text.append(node.text or "")
            elif node.tag == tag("tab"):
                text.append("    ")
            elif node.tag == tag("br") and node.get(tag("type")) == "page":
                flush()
                result.append(PageBreak())
            elif node.tag in (tag("br"), tag("cr")):
                text.append("\n")
            elif node.tag == tag("noBreakHyphen"):
                text.append("‑")
            elif node.tag == tag("softHyphen"):
                # The optional glyph is invisible unless it falls on a wrap.
                return
            elif node.tag == tag("txbxContent"):
                flush()
                result.extend(self.blocks(node, relations, depth + 1))
            elif node.tag in (tag("blip", A), tag("imagedata", V)):
                flush()
                rid = node.get(tag("embed", R)) or node.get(tag("id", R))
                picture = self.picture(relations.get(rid))
                if picture:
                    result.append(picture)
            elif node.tag == tag("object"):
                # OLE packages are not document content. Their preview is not emitted either.
                return
            elif node.tag == tag("AlternateContent", MC):
                choice = node.find(tag("Choice", MC))
                if choice is None:
                    choice = node.find(tag("Fallback", MC))
                if choice is not None:
                    walk(choice, level + 1)
            elif node.tag in UNSUPPORTED:
                self.warning.add(UNSUPPORTED[node.tag])
            elif node.tag in (tag("drawing"), tag("pict")):
                before = len(result)
                for child in node:
                    walk(child, level + 1)
                if len(result) == before:
                    self.warning.add("неподдерживаемая фигура или рисунок")
            else:
                for child in node:
                    walk(child, level + 1)

        walk(paragraph, 0)
        flush()
        return result or [Paragraph("")]

    def picture(self, relation):
        if not relation or relation[0] != "image" or relation[1] is None:
            self.warning.add("недоступное или связанное изображение")
            return None
        name = relation[1]
        if name not in self.images:
            try:
                info = self.archive.getinfo(name)
                if info.file_size > 32 * 1024 * 1024:
                    raise OpenError("Размер изображения превышает 32 МБ.")
                image = rgb_image(self.archive.read(name))
                pixels = image.width * image.height
                if self.image_pixels + pixels > 36_000_000:
                    image.close()
                    raise OpenError("Суммарный размер изображений превышает 36 мегапикселей.")
                self.image_pixels += pixels
                self.images[name] = image
            except (OSError, ValueError, OpenError, Image.DecompressionBombError):
                self.warning.add("нечитаемое или неподдерживаемое изображение")
                return None
        # The same embedded image can occur more than once. Each occurrence has its own regions.
        return Picture(self.images[name])


@lru_cache(maxsize=2)
def font(bold):
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / ("arialbd.ttf" if bold else "arial.ttf")),
                              25, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=4096)
def advance(char, bold):
    return font(bold).getlength(char)


@dataclass
class Line:
    paragraph: Paragraph
    start: int
    edges: list
    x: int
    y: int
    width: int
    height: int = 34


@dataclass
class ImageArea:
    picture: Picture
    x: int
    y: int
    width: int
    height: int

    def project(self, area):
        return Box.from_pixels((self.x + area.left * self.width, self.y + area.top * self.height,
                                self.x + area.right * self.width, self.y + area.bottom * self.height), SIZE)

    def unproject(self, area):
        return Box.from_pixels((area.left * SIZE[0] - self.x, area.top * SIZE[1] - self.y,
                                area.right * SIZE[0] - self.x, area.bottom * SIZE[1] - self.y),
                               (self.width, self.height))


@dataclass
class Rule:
    x: int
    y: int
    width: int
    height: int


def lines(paragraph, x, width):
    text = paragraph.text
    if not text:
        yield Line(paragraph, 0, [0], x, 0, width)
    start = end = 0
    while end < len(text):
        edges = [0]
        last_space = None
        while end < len(text) and text[end] != "\n":
            distance = edges[-1] + advance(text[end], paragraph.bold)
            if distance > width and end > start:
                if last_space is not None:
                    end = last_space
                    edges = edges[:end - start + 1]
                break
            end += 1
            edges.append(distance)
            if text[end - 1].isspace():
                last_space = end
        yield Line(paragraph, start, edges, x, 0, width)
        if end < len(text) and text[end] == "\n":
            end += 1
        start = end


def groups(block, x, width):
    if isinstance(block, PageBreak):
        return
    if isinstance(block, Paragraph):
        for line in lines(block, x, width):
            yield [line], line.height
    elif isinstance(block, Picture):
        image = block.image
        scale = min(width / image.width, 760 / image.height, 1)
        w, h = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        yield [ImageArea(block, x, 0, w, h)], h + 8
    else:
        columns = max(len(row) for row in block.rows)
        step = max(1, width // columns)
        for row in block.rows:
            cell_groups = [
                [group for current in cell for group in groups(current, x + position * step + 6, max(1, step - 12))]
                for position, cell in enumerate(row)
            ]
            row_height = max(sum(height for _, height in items) for items in cell_groups) + 10
            if row_height > SIZE[1] - 2 * MARGIN:
                # A row higher than a preview page flows cell by cell. Word retains its table.
                for cell in cell_groups:
                    yield from cell
                continue
            objects = []
            for position, items in enumerate(cell_groups):
                top = 5
                for objects_in_cell, height in items:
                    for obj in objects_in_cell:
                        obj.y += top
                        objects.append(obj)
                    top += height
                objects.append(Rule(x + position * step, 0, step, row_height))
            yield objects, row_height


class WordDocument:
    def __init__(self, path, payload=None):
        self.path = Path(path).resolve()
        self.images = {}
        self.paragraphs = {}
        self.is_sheet = False
        self.is_word = True
        payload = read_source(self.path) if payload is None else payload
        try:
            with ZipFile(BytesIO(payload)) as archive:
                reader = WordReader(archive)
                self.images = reader.images
                self.stories = reader.read()
                self.warning = ("Не обработано: " + ", ".join(sorted(reader.warning)) + ".") if reader.warning else ""
            self.layout = [[]]
            self.text_marks = defaultdict(list)
            self.image_marks = {}
            self.failed_ocr = set()
            self._layout()
            self.pages = len(self.layout)
        except (BadZipFile, ET.ParseError, KeyError, RuntimeError, NotImplementedError) as exc:
            self.close()
            raise OpenError("Не удалось прочитать DOCX. Проверьте формат и защиту паролем.") from exc
        except Exception:
            self.close()
            raise

    def _layout(self):
        y = MARGIN
        count = 0
        order = (("header", "Колонтитулы сверху"), ("document", ""), ("footer", "Колонтитулы снизу"))
        matches = {}
        for story, description in order:
            blocks = self.stories[story]
            if not blocks:
                continue
            if description:
                blocks = [Paragraph(description, True), *blocks]
            for block in blocks:
                if isinstance(block, PageBreak):
                    if self.layout[-1] and story == "document":
                        self.layout.append([])
                        if len(self.layout) > MAX_PAGES:
                            raise OpenError("DOCX превышает 400 страниц предпросмотра.")
                        y = MARGIN
                    continue
                for items, height in groups(block, MARGIN, SIZE[0] - 2 * MARGIN):
                    if y + height > SIZE[1] - MARGIN:
                        self.layout.append([])
                        y = MARGIN
                    if len(self.layout) > MAX_PAGES:
                        raise OpenError("DOCX превышает 400 страниц предпросмотра.")
                    for item in items:
                        item.y += y
                        self.layout[-1].append(item)
                        if not isinstance(item, Line):
                            continue
                        paragraph = item.paragraph
                        if paragraph not in matches:
                            self.paragraphs[paragraph] = len(self.paragraphs)
                            count += len(paragraph.text)
                            if count > MAX_TEXT:
                                raise OpenError("В DOCX больше 400 000 символов.")
                            spans = []

                            def locate(start, end):
                                spans.append((start, end))
                                return Box(0, 0, 1, 1)

                            found = find_marks(paragraph.text, locate)
                            matches[paragraph] = list(zip(spans, found))
                        for (start, end), mark in matches[paragraph]:
                            left = max(0, start - item.start)
                            right = min(len(item.edges) - 1, end - item.start)
                            if left < right:
                                area = Box.from_pixels((item.x + item.edges[left], item.y,
                                                        item.x + item.edges[right], item.y + item.height), SIZE)
                                self.text_marks[len(self.layout) - 1].append(Mark(mark.kind, mark.value, area, (self.paragraphs[paragraph], start, end)))
                    y += height
                y += 6

    def close(self):
        for image in self.images.values():
            image.close()
        self.images.clear()

    def scan(self, index):
        marks = list(self.text_marks[index])
        warning = self.warning
        for item in self.layout[index]:
            if isinstance(item, ImageArea):
                image = item.picture.image
                key = id(image)
                if key not in self.image_marks:
                    try:
                        self.image_marks[key], _ = Document._scan_bitmap(image)
                    except (RuntimeError, ValueError):
                        self.image_marks[key] = []
                        self.failed_ocr.add(key)
                if key in self.failed_ocr:
                    warning = warning or "OCR изображения не завершён."
                marks.extend(Mark(mark.kind, mark.value, item.project(mark.box)) for mark in self.image_marks[key])
        return sorted(marks, key=lambda mark: (mark.box.top, mark.box.left)), warning

    def preview(self, index):
        image = Image.new("RGB", SIZE, "white")
        draw = ImageDraw.Draw(image)
        for item in self.layout[index]:
            rect = (item.x, item.y, item.x + item.width, item.y + item.height)
            if isinstance(item, Line):
                text = item.paragraph.text[item.start:item.start + len(item.edges) - 1]
                for char, edge in zip(text, item.edges):
                    draw.text((item.x + edge, item.y + 2), char, font=font(item.paragraph.bold), fill="#192b34")
            elif isinstance(item, ImageArea):
                with item.picture.image.resize((item.width, item.height), Image.Resampling.LANCZOS) as scaled:
                    image.paste(scaled, (item.x, item.y))
            else:
                draw.rectangle(rect, outline="#8b9aa0")
        return image

    def raster(self, index, boxes):
        image = self.preview(index)
        for box in boxes:
            image.paste((0, 0, 0), box.pixels(image.size))
        return image, POINTS

    def export(self, target, boxes_by_page, progress=lambda *_: None):
        raster_pdf(self, target, boxes_by_page, progress)

    def manual_marks(self, index, box):
        result = []
        for item in self.layout[index]:
            if isinstance(item, Line):
                spans = self._line_chars(item, box)
                if spans:
                    start = item.start + spans[0]
                    end = item.start + spans[-1] + 1
                    region = Box.from_pixels((item.x + item.edges[spans[0]], item.y,
                                              item.x + item.edges[spans[-1] + 1], item.y + item.height), SIZE)
                    result.append(Mark("Вручную", item.paragraph.text[start:end], region,
                                       (self.paragraphs[item.paragraph], start, end)))
            elif isinstance(item, ImageArea) and item.unproject(box).area:
                result.append(Mark("Вручную", "Область на странице", box))
        if not result:
            return []
        return list(dict.fromkeys(result))

    @staticmethod
    def _line_chars(item, box):
        if box.top * SIZE[1] + .1 >= item.y + item.height or box.bottom * SIZE[1] - .1 <= item.y:
            return []
        return [offset for offset, (left, right) in enumerate(zip(item.edges, item.edges[1:]))
                if box.left * SIZE[0] + .05 < item.x + right
                and box.right * SIZE[0] - .05 > item.x + left]

    def export_editable(self, target, marks_by_page, progress=lambda *_: None):
        edits = defaultdict(dict)
        for marks in marks_by_page:
            for mark in marks:
                if mark.target is not None:
                    paragraph, lo, hi = mark.target
                    edits[paragraph][lo, hi] = mark.replacement if mark.replacement is not None else "█"
        boxes = [[mark.box for mark in marks if mark.target is None] for marks in marks_by_page]
        self.export_word(target, boxes, progress, edits)

    def export_word(self, target, boxes_by_page, progress=lambda *_: None, edits=None):
        if len(boxes_by_page) != self.pages:
            raise ValueError("Page count mismatch")
        if self.warning or self.failed_ocr:
            raise OpenError("В DOCX есть необработанные участки.")
        edits = edits or {}
        removed = defaultdict(set)
        covered = defaultdict(list)
        for index, (items, marks) in enumerate(zip(self.layout, boxes_by_page)):
            progress(index + 1, self.pages)
            for item in items:
                if isinstance(item, Line):
                    for box in marks:
                        removed[item.paragraph].update(item.start + index for index in self._line_chars(item, box))
                elif isinstance(item, ImageArea):
                    for box in marks:
                        local = item.unproject(box)
                        if local.area:
                            covered[item.picture].append(local)
        with publish(target, self.path) as stream:
            package = WordPackage(stream)
            try:
                self._write_blocks(package, self.stories["document"], package.body, "document", removed, covered, edits)
                for kind in ("header", "footer"):
                    if self.stories[kind]:
                        part, container = package.story(kind)
                        self._write_blocks(package, self.stories[kind], container, part, removed, covered, edits)
                package.finish()
            finally:
                package.zip.close()

    def _write_blocks(self, package, blocks, parent, part, removed, covered, edits):
        for block in blocks:
            if isinstance(block, PageBreak):
                paragraph = el(parent, "p")
                el(el(paragraph, "r"), "br", **{tag("type"): "page"})
                continue
            if isinstance(block, Paragraph):
                mask = removed.get(block, set())
                text = []
                for offset, char in enumerate(block.text):
                    if offset not in mask:
                        text.append(char)
                    elif offset - 1 not in mask:
                        text.append("█")
                replacements = edits.get(self.paragraphs.get(block), {})
                if replacements:
                    text = []
                    last = 0
                    for (left, right), new in sorted(replacements.items()):
                        if left < last:
                            raise OpenError("Замены в одном абзаце перекрываются.")
                        text.append(block.text[last:left])
                        text.append(new)
                        last = right
                    text.append(block.text[last:])
                package.paragraph(parent, "".join(text), block.bold)
            elif isinstance(block, Picture):
                with block.image.copy() as image:
                    for box in covered[block]:
                        image.paste((0, 0, 0), box.pixels(image.size))
                    max_width = 460 if parent.tag != tag("tc") else 140
                    max_height = 110 if part != "document" else 350
                    scale = min(max_width / image.width, max_height / image.height, 0.75)
                    package.picture(parent, part, image, image.width * scale, image.height * scale)
            else:
                columns = max(len(row) for row in block.rows)
                table = package.table(parent, columns)
                for row in block.rows:
                    row_node = el(table, "tr")
                    for column in range(columns):
                        cell = el(row_node, "tc")
                        if column < len(row):
                            self._write_blocks(package, row[column], cell, part, removed, covered, edits)
                        if not len(cell) or cell[-1].tag != tag("p"):
                            package.paragraph(cell)
