from contextlib import closing
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops
from pypdf import PdfReader
from tesserocr import PSM, PyTessBaseAPI
from tkinterdnd2 import COPY

from redactor.detect import digits, find_marks, snils_status, valid_inn
from redactor.document import MODEL_DIR, Document, set_ocr_image
from redactor.geometry import Box
from redactor.ui import App
from tests.fixtures import ATTACHMENT, HIDDEN, META, OCR_PRIVATE, generate

FOLDER = Path("build/acceptance").resolve()
FIXTURES = FOLDER / "fixtures"


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_structure(case, target, num_pages):
    reader = PdfReader(target, strict=True)
    case.assertEqual(len(reader.pages), num_pages)
    case.assertIsNone(reader.metadata)
    case.assertEqual(set(reader.trailer), {"/Root", "/Size"})
    case.assertEqual(set(reader.root_object), {"/Type", "/Pages"})
    case.assertFalse(reader.attachments)
    case.assertIsNone(reader.get_fields())
    for page in reader.pages:
        case.assertEqual(set(page), {"/Type", "/Parent", "/MediaBox", "/Resources", "/Contents"})
        case.assertEqual(set(page["/Resources"]), {"/XObject"})
        case.assertEqual(len(page.images), 1)
        case.assertEqual(page.extract_text(), "")
    return reader


def words(image):
    with image.convert("L") as gray, PyTessBaseAPI(path=str(MODEL_DIR), lang="rus+eng", psm=PSM.AUTO) as api:
        set_ocr_image(api, gray)
        return api.GetUTF8Text()


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generate(FIXTURES)

    def test_checksums_and_patterns(self):
        self.assertTrue(valid_inn("9900000017"))
        self.assertTrue(valid_inn("990000000041"))
        self.assertFalse(valid_inn("9900000003"))
        self.assertEqual(snils_status("99900000014"), "valid")
        self.assertEqual(snils_status("99900000015"), "invalid")
        self.assertEqual(snils_status("00100199899"), "legacy")
        self.assertEqual(snils_status("00100199999"), "invalid")
        locate = lambda *_: Box(0, 0, 1, 1)
        self.assertEqual(find_marks("ИНН: 9900000003", locate)[0].kind, "ИНН · проверьте цифры")
        self.assertFalse(find_marks("9900000003", locate))
        self.assertEqual(find_marks("+1 (202) 555-0142", locate)[0].kind, "Телефон")

    def check_export(self, fixture, expected, check_visual=True):
        original = FIXTURES / fixture
        before = hash_file(original)
        target = FOLDER / (original.stem + "-" + original.suffix[1:] + "-redacted.pdf")
        target.unlink(missing_ok=True)
        document = Document(original)
        try:
            all_marks = []
            for index in range(document.pages):
                marks, warning = document.scan(index)
                self.assertFalse(warning)
                all_marks.append(marks)
            self.assertTrue(set(expected) <= {mark.kind for mark in all_marks[0]}, all_marks[0])
            document.export(target, [[mark.box for mark in marks] for marks in all_marks])
            self.assertEqual(before, hash_file(original))
            with self.assertRaises(FileExistsError):
                document.export(original, [[] for _ in range(document.pages)])
            with self.assertRaises(FileExistsError):
                document.export(target, [[] for _ in range(document.pages)])
            reader = check_structure(self, target, document.pages)
            exported = reader.pages[0].images[0].image.convert("RGB")
            for mark in all_marks[0]:
                area = mark.box.pixels(exported.size)
                self.assertTrue(all(extrema == (0, 0) for extrema in exported.crop(area).getextrema()))
            if check_visual:
                if document.pdf:
                    with closing(document.pdf[0]) as page, closing(document._render(page, 300 / 72)) as bitmap:
                        source = bitmap.to_pil().convert("RGB")
                else:
                    source = document.image.copy()
                with source:
                    expected_pixels = source.copy()
                    for mark in all_marks[0]:
                        expected_pixels.paste((0, 0, 0), mark.box.pixels(source.size))
                    self.assertIsNone(ImageChops.difference(exported, expected_pixels).getbbox())
                baseline = words(exported)
                for value in ("9900000017", "99900000014", "70005550142"):
                    self.assertNotIn(value, digits(baseline))
                self.assertNotIn("example.invalid", baseline.casefold())
                self.assertRegex(baseline.casefold(), "контрольная|бумажная")
            self.assertEqual(before, hash_file(original))
        finally:
            document.close()
        return target

    def test_text_and_pages(self):
        self.check_export("text.pdf", ("ИНН", "СНИЛС", "Телефон", "Почта"))

    def test_scan_pdf_png_and_jpeg_with_exif(self):
        for fixture in ("scan.pdf", "scan.png", "scan.jpg"):
            with self.subTest(file=fixture):
                self.check_export(fixture, ("СНИЛС", "Почта"))

    def test_rotated_cropbox(self):
        target = self.check_export("rotated.pdf", ("ИНН", "СНИЛС", "Телефон", "Почта"), check_visual=False)
        reader = PdfReader(target)
        self.assertEqual(tuple(reader.pages[0].mediabox)[2:], (562, 470))
        image = reader.pages[0].images[0].image.transpose(Image.Transpose.ROTATE_90)
        original = Document(FIXTURES / "rotated.pdf")
        try:
            source = original.preview(0).transpose(Image.Transpose.ROTATE_90)
            self.assertIn("9900000017", digits(words(source)))
        finally:
            original.close()
        after = words(image).casefold()
        self.assertRegex(after, "контрольная")
        self.assertNotIn("9900000017", digits(after))
        self.assertNotIn("99900000014", digits(after))
        self.assertNotIn("example.invalid", after)

    def test_mixed_image_and_native_text(self):
        self.check_export("hybrid.pdf", ("ИНН", "СНИЛС", "Почта"))

    def test_hidden_attachment_forms_annotations_metadata_incremental(self):
        path = FIXTURES / "hidden.pdf"
        before = hash_file(path)
        original = PdfReader(path)
        self.assertIn(HIDDEN, original.pages[0].extract_text())
        self.assertEqual(original.attachments["fictional.txt"], [ATTACHMENT])
        self.assertIn(b"/Prev ", path.read_bytes())
        self.assertTrue(original.get_fields())
        self.assertTrue(original.pages[0]["/Annots"])
        target = FOLDER / "hidden-redacted.pdf"
        target.unlink(missing_ok=True)
        doc = Document(path)
        try:
            doc.export(target, [[Box(.09, .16, .62, .27)]])
        finally:
            doc.close()
        reader = check_structure(self, target, 1)
        result = target.read_bytes()
        for token in (HIDDEN.encode(), ATTACHMENT, META.encode(), b"/Prev", b"SYNTHETIC_FORM_VALUE"):
            self.assertNotIn(token, result)
        self.assertEqual(before, hash_file(path))
        image = reader.pages[0].images[0].image
        after = words(image).casefold()
        self.assertIn("visible control", after)
        self.assertNotIn("private demo", after)

    def test_gui_drop_zoom_draw_remove_and_save(self):
        app = App()

        def wait_for(condition, timeout=40):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                app.update()
                if condition():
                    return
                time.sleep(.02)
            self.fail("Timed out waiting for UI")

        source = FIXTURES / "rotated.pdf"
        before = hash_file(source)
        target = FOLDER / "ui-redacted.pdf"
        target.unlink(missing_ok=True)
        try:
            self.assertTrue(app.TkdndVersion)
            self.assertEqual(app._drop(SimpleNamespace(data="{" + str(source) + "}")), COPY)
            wait_for(lambda: bool(app.photo) and not app.scanning)
            original_marks = len(app.marks[0])
            self.assertGreaterEqual(original_marks, 4)
            app._step_zoom(1.25)
            app._step_zoom(1.25)
            app.canvas.xview_moveto(.15)
            app.canvas.yview_moveto(.15)
            app.update()
            left, top, width, height = app.page_bounds
            x = round(left + width * .25 - app.canvas.canvasx(0))
            y = round(top + height * .25 - app.canvas.canvasy(0))
            app.canvas.event_generate("<ButtonPress-1>", x=x, y=y)
            app.canvas.event_generate("<B1-Motion>", x=x+30, y=y+22)
            app.canvas.event_generate("<ButtonRelease-1>", x=x+30, y=y+22)
            self.assertEqual(len(app.marks[0]), original_marks + 1)
            manual = app.marks[0][-1].box
            self.assertAlmostEqual(manual.left, .25, delta=2/width)
            self.assertAlmostEqual(manual.top, .25, delta=2/height)
            app.canvas.event_generate("<Button-3>", x=x+8, y=y+8)
            self.assertEqual(len(app.marks[0]), original_marks)
            app.canvas.event_generate("<ButtonPress-1>", x=x, y=y)
            app.canvas.event_generate("<ButtonRelease-1>", x=x+30, y=y+22)
            self.assertEqual(len(app.marks[0]), original_marks + 1)
            app.confirm_review()
            with patch("redactor.review.filedialog.asksaveasfilename", return_value=str(target)), \
                 patch("redactor.review.messagebox.showinfo"), patch("redactor.review.messagebox.showerror") as error:
                app.export_button.invoke()
                wait_for(lambda: not app.exporting)
                error.assert_not_called()
            reader = check_structure(self, target, 1)
            raster = reader.pages[0].images[0].image
            self.assertTrue(all(extrema == (0, 0) for extrema in raster.crop(manual.pixels(raster.size)).getextrema()))
            self.assertEqual(before, hash_file(source))
        finally:
            app.dirty = False
            app.attempt_close()

    def test_cleans_sanitized_staging_on_failed_export(self):
        doc = Document(FIXTURES / "text.pdf")
        try:
            with tempfile.TemporaryDirectory(dir=FOLDER) as directory:
                target = Path(directory) / "interrupted.pdf"

                def abort(second, total):
                    if second == 2:
                        raise OSError("test interruption")

                with self.assertRaises(OSError):
                    doc.export(target, [[], []], abort)
                self.assertEqual(list(target.parent.iterdir()), [])
        finally:
            doc.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
