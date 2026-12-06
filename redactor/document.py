import math
import os
import sys
import tempfile
from pathlib import Path
from contextlib import closing

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageOps
from tesserocr import OEM, PSM, RIL, PyTessBaseAPI

from .detect import combine, find_marks
from .geometry import Box
from .pdf_output import ImagePdf

MAX_PDF_PIXELS = 24_000_000
MAX_IMAGE_PIXELS = 48_000_000
MAX_INPUT_BYTES = 512 * 1024 * 1024
SUPPORTED = (".pdf", ".png", ".jpg", ".jpeg")
MODEL_DIR = Path(sys._MEIPASS) / "tessdata" if getattr(sys, "frozen", False) else Path("assets/tessdata")


class OpenError(Exception):
    pass


class Document:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.pdf = None
        self.image = None
        self.analysis = None
        if self.path.suffix.lower() not in SUPPORTED:
            raise OpenError("Выберите PDF, PNG или JPEG.")
        with self.path.open("rb") as stream:
            payload = stream.read(MAX_INPUT_BYTES + 1)
        if len(payload) > MAX_INPUT_BYTES:
            raise OpenError("Размер исходного файла превышает 512 МБ.")
        if self.path.suffix.lower() == ".pdf":
            try:
                self.pdf = pdfium.PdfDocument(payload)
            except pdfium.PdfiumError as exc:
                raise OpenError("Не удалось открыть PDF. Проверьте файл и защиту паролем.") from exc
            self.pages = len(self.pdf)
            if not self.pages:
                self.close()
                raise OpenError("В PDF нет страниц.")
        else:
            from io import BytesIO

            with Image.open(BytesIO(payload), formats=["PNG", "JPEG"]) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise OpenError("Размер изображения превышает 48 мегапикселей.")
                if getattr(image, "n_frames", 1) != 1:
                    raise OpenError("Выберите статическое изображение.")
                upright = ImageOps.exif_transpose(image)
                alpha = upright.convert("RGBA")
                self.image = Image.new("RGB", alpha.size, "white")
                self.image.paste(alpha, mask=alpha.getchannel("A"))
            self.pages = 1

    def close(self):
        if self.pdf is not None:
            self.pdf.close()
        if self.image is not None:
            self.image.close()

    @staticmethod
    def _render(page, scale):
        width, height = page.get_size()
        if not (math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0):
            raise OpenError("У страницы недопустимый размер.")
        scale = min(scale, math.sqrt(MAX_PDF_PIXELS / (width * height)), 12000 / max(width, height))
        return page.render(scale=scale, draw_annots=False, may_draw_forms=False)

    def preview(self, index):
        if self.image is not None:
            with self.image.copy() as image:
                image.thumbnail((2100, 2100), Image.Resampling.LANCZOS)
                return image.copy()
        with closing(self.pdf[index]) as page, closing(self._render(page, 2)) as bitmap:
            return bitmap.to_pil().convert("RGB")

    def scan(self, index):
        if self.image is not None:
            return self._scan_bitmap(self.image)
        with closing(self.pdf[index]) as page, closing(self._render(page, 300 / 72)) as bitmap:
            native, has_text = self._scan_text(page, bitmap)
            has_images = next(page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]), None) is not None
            if has_images or not has_text:
                image = bitmap.to_pil()
                try:
                    ocr = self._scan_bitmap(image, extra_turn=(page.get_rotation() // 90) % 4)
                except RuntimeError:
                    return native, "Ошибка OCR. Проверьте страницу вручную."
                return combine(native, ocr[0]), ocr[1]
        return native, ""

    @staticmethod
    def _scan_text(page, bitmap):
        where = bitmap.get_posconv(page)
        size = bitmap.width, bitmap.height
        matches = []
        contains_text = False
        with closing(page.get_textpage()) as text:
            line = []
            indices = []

            def locate(start, end):
                points = []
                for index in indices[start:end]:
                    left, bottom, right, top = text.get_charbox(index)
                    if left < right or bottom < top:
                        points.extend(where.to_bitmap(x, y) for x in (left, right) for y in (bottom, top))
                if not points:
                    return None
                xs, ys = zip(*points)
                return Box.from_pixels((min(xs), min(ys), max(xs), max(ys)), size, 3)

            count = text.count_chars()
            for index in range(count + 1):
                code = pdfium_c.FPDFText_GetUnicode(text, index) if index < count else 10
                if code in (10, 13):
                    matches.extend(find_marks("".join(line), locate))
                    line.clear()
                    indices.clear()
                elif 0 < code <= 0x10FFFF:
                    char = chr(code)
                    line.append(" " if char == "\t" else char)
                    indices.append(index)
                    contains_text |= char.isalnum()
        return matches, contains_text

    @staticmethod
    def _scan_bitmap(image, extra_turn=0):
        with image.convert("L") as gray:
            gray.thumbnail((4500, 4500), Image.Resampling.LANCZOS)
            return ocr_marks(gray, extra_turn), ""

    def export(self, target, boxes_by_page, progress=lambda *_: None):
        target = Path(target).resolve()
        if target == self.path or target.exists():
            raise FileExistsError(target)
        if len(boxes_by_page) != self.pages:
            raise ValueError("Page count mismatch")
        temporary = None
        try:
            # The only file written before publication contains already redacted pixels.
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=target.parent, prefix=".redacted-", suffix=".part", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                writer = ImagePdf(stream, self.pages)
                for index, marks in enumerate(boxes_by_page):
                    progress(index + 1, self.pages)
                    if self.image is None:
                        with closing(self.pdf[index]) as page, closing(self._render(page, 300 / 72)) as bitmap:
                            image = bitmap.to_pil().convert("RGB")
                            points = page.get_size()
                    else:
                        image = self.image.copy()
                        points = image.width * 72 / 150, image.height * 72 / 150
                    with image:
                        for box in marks:
                            image.paste((0, 0, 0), box.pixels(image.size))
                        writer.add_page(image, points)
                writer.finish()
                stream.flush()
                os.fsync(stream.fileno())
            # Windows rename publishes atomically and refuses an existing destination.
            temporary.rename(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def set_ocr_image(engine, image):
    engine.SetImageBytes(image.tobytes(), image.width, image.height, 1, image.width)
    engine.SetSourceResolution(300)


def ocr_marks(gray, extra_turn=0):
    with PyTessBaseAPI(path=str(MODEL_DIR), lang="rus+eng", oem=OEM.LSTM_ONLY, psm=PSM.AUTO,
                      variables={"debug_file": os.devnull}) as engine:
        matches, confidence = ocr_at_turn(engine, gray, 0)
        if extra_turn:
            turned, turned_confidence = ocr_at_turn(engine, gray, extra_turn)
            matches = combine(matches, turned) if turned_confidence >= 40 else matches
        elif not matches and confidence < 45:
            for turn in (1, 3, 2):
                turned, turned_confidence = ocr_at_turn(engine, gray, turn)
                if turned_confidence > confidence:
                    matches, confidence = turned, turned_confidence
                if confidence >= 70:
                    break
        return matches

def ocr_at_turn(engine, gray, turn):
    turns = {1: Image.Transpose.ROTATE_90, 2: Image.Transpose.ROTATE_180, 3: Image.Transpose.ROTATE_270}
    with gray.transpose(turns[turn]) if turn else gray.copy() as image:
        set_ocr_image(engine, image)
        engine.Recognize()
        iterator = engine.GetIterator()
        if iterator is None:
            return [], 0
        matches = []
        chars = []
        boxes = []

        def locate(start, end):
            bounds = [box for box in boxes[start:end] if box is not None]
            if not bounds:
                return None
            rect = (min(b[0] for b in bounds), min(b[1] for b in bounds),
                    max(b[2] for b in bounds), max(b[3] for b in bounds))
            return Box.from_pixels(rect, image.size, 4).undo_quarter_turn(turn)

        while True:
            if chars and iterator.IsAtBeginningOf(RIL.TEXTLINE):
                matches.extend(find_marks("".join(chars), locate))
                chars.clear()
                boxes.clear()
            if chars and iterator.IsAtBeginningOf(RIL.WORD):
                chars.append(" ")
                boxes.append(None)
            try:
                symbol = iterator.GetUTF8Text(RIL.SYMBOL)
            except RuntimeError:
                symbol = None
            if symbol:
                chars.extend(symbol)
                boxes.extend([iterator.BoundingBox(RIL.SYMBOL)] * len(symbol))
            if not iterator.Next(RIL.SYMBOL):
                break
        matches.extend(find_marks("".join(chars), locate))
        return matches, engine.MeanTextConf()
