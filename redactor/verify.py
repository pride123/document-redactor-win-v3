"""Independent inspection of files reopened from the export directory."""
from contextlib import closing
import os
from io import BytesIO
from pathlib import Path
import re
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from PIL import Image
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from tesserocr import OEM, PSM, PyTessBaseAPI

from .detect import digits, find_marks
from .document import Document, MODEL_DIR, set_ocr_image
from .geometry import Box

WORD_PART = re.compile(r"(?:\[Content_Types\]\.xml|_rels/\.rels|word/(?:document|header1|footer1)\.xml|"
                       r"word/_rels/(?:document|header1|footer1)\.xml\.rels|word/media/image[0-9]+\.png)")
SHEET_PART = re.compile(r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:app|core)\.xml|"
                        r"xl/(?:styles|workbook|sharedStrings)\.xml|xl/theme/theme1\.xml|"
                        r"xl/_rels/workbook\.xml\.rels|xl/worksheets/sheet[0-9]+\.xml)")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
FORBIDDEN = {"comment", "commentReference", "commentRangeStart", "commentRangeEnd", "del", "delText",
             "ins", "moveFrom", "moveTo", "object", "customXml", "fldSimple", "instrText", "vanish",
             "externalReferences", "externalReference", "definedName", "oleObject", "extLst"}


class VerificationError(Exception):
    pass


def folded(value):
    return "".join(char for char in value.casefold() if not char.isspace())


class Rules:
    def __init__(self, marks):
        self.literal = set()
        self.numbers = set()
        for page in marks:
            for mark in page:
                value = mark.value
                if value == "Область на странице":
                    continue
                number = digits(value)
                if len(number) >= 5 and not any(char.isalpha() for char in value):
                    self.numbers.add(number)
                elif len(folded(value)) >= 3:
                    self.literal.add(folded(value))

    def text(self, value):
        compact = folded(value)
        if any(original in compact for original in self.literal):
            raise VerificationError("В копии осталось отмеченное значение.")
        number_runs = re.findall(r"[0-9][0-9() \u00a0+–-]{3,}[0-9]", value)
        if self.numbers and any(original in digits(run) for run in number_runs for original in self.numbers):
            raise VerificationError("В копии остался отмеченный номер.")
        if find_marks(value, lambda *_: Box(0, 0, 1, 1)):
            raise VerificationError("Повторный поиск нашёл подозрительное значение.")

    def image(self, image):
        marks, warning = Document._scan_bitmap(image)
        if warning:
            raise VerificationError("Повторный OCR не завершился.")
        if marks:
            raise VerificationError("Повторный OCR нашёл подозрительное значение.")
        if not self.literal and not self.numbers:
            return
        with image.convert("L") as gray, PyTessBaseAPI(
                path=str(MODEL_DIR), lang="rus+eng", oem=OEM.LSTM_ONLY, psm=PSM.AUTO,
                variables={"debug_file": os.devnull}) as reader:
            gray.thumbnail((4500, 4500))
            set_ocr_image(reader, gray)
            value = reader.GetUTF8Text() or ""
            self.text(value)


def verify_pdf(path, rules, checkpoint):
    with closing(pdfium.PdfDocument(path)) as document:
        if not len(document) or document.count_attachments() or document.get_metadata_dict(skip_empty=True):
            raise VerificationError("В PDF есть вложения, метаданные или отсутствуют страницы.")
        for index in range(len(document)):
            checkpoint()
            with closing(document[index]) as page, closing(page.get_textpage()) as text:
                if text.get_text_bounded().strip() or pdfium_c.FPDFPage_GetAnnotCount(page):
                    raise VerificationError("В PDF сохранились текстовый слой или аннотации.")
                objects = list(page.get_objects())
                if len(objects) != 1 or objects[0].type != pdfium_c.FPDF_PAGEOBJ_IMAGE:
                    raise VerificationError("Страница PDF не состоит из одного очищенного изображения.")
                with closing(Document._render(page, 300 / 72)) as bitmap, bitmap.to_pil().convert("RGB") as image:
                    rules.image(image)


def verify_parts(path, rules, checkpoint, word):
    pattern = WORD_PART if word else SHEET_PART
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if (len(entries) > 1800 or len({entry.filename for entry in entries}) != len(entries)
                or sum(entry.file_size for entry in entries) > 256 * 1024 * 1024):
            raise VerificationError("Структура выходного файла превышает пределы перепроверки.")
        for entry in entries:
            checkpoint()
            part = entry.filename
            if pattern.fullmatch(part) is None:
                raise VerificationError("В копии обнаружена лишняя часть, метаданные или вложение.")
            data = archive.read(entry)
            if part.endswith(".png"):
                with Image.open(BytesIO(data), formats=["PNG"]) as image:
                    if image.info:
                        raise VerificationError("В PNG сохранились дополнительные свойства.")
                    rules.image(image)
                continue
            if part in ("xl/theme/theme1.xml", "xl/styles.xml"):
                # Styling may contain user-originated custom font family names.
                if part.endswith("styles.xml"):
                    for node in fromstring(data).iter(X + "name"):
                        if node.attrib.get("val"):
                            rules.text(node.attrib["val"])
                continue
            root = fromstring(data)
            for node in root.iter():
                local = node.tag.rsplit("}", 1)[-1]
                if local in FORBIDDEN or node.attrib.get("TargetMode", "").casefold() == "external":
                    raise VerificationError("В копии обнаружены скрытые данные, правки, комментарии или внешняя связь.")
                if local in {"creator", "lastModifiedBy", "description", "keywords", "subject"} and node.text:
                    raise VerificationError("В копии обнаружены свойства исходного документа.")
            if word and part in ("word/document.xml", "word/header1.xml", "word/footer1.xml"):
                for paragraph in root.iter(W + "p"):
                    rules.text("".join(node.text or "" for node in paragraph.iter(W + "t")))
            elif not word:
                for node in root.iter():
                    if node.tag == X + "c":
                        cache = node.find(X + "v")
                        formula = node.find(X + "f")
                        if formula is not None and cache is not None and cache.text:
                            raise VerificationError("В книге сохранён кэш результата формулы.")
                        rules.text("".join(item.text or "" for item in node.iter()
                                           if item.tag in {X + "v", X + "t", X + "f"}))
                    elif node.tag == X + "si":
                        rules.text("".join(item.text or "" for item in node.iter(X + "t")))
                    elif node.tag == X + "sheet" and node.attrib.get("name"):
                        rules.text(node.attrib["name"])


def verify_output(path, marks, checkpoint=lambda: None):
    path = Path(path)
    rules = Rules(marks)
    if path.suffix == ".pdf":
        verify_pdf(path, rules, checkpoint)
    elif path.suffix in {".docx", ".xlsx"}:
        verify_parts(path, rules, checkpoint, path.suffix == ".docx")
    else:
        raise VerificationError("Формат результата не поддерживается перепроверкой.")
