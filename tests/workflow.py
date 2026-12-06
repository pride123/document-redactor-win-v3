import hashlib
import time
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
from pypdf import PdfReader
from tkinterdnd2 import COPY

from tests.acceptance import check_structure, words

from redactor.document import Document
from redactor.sources import discover
from redactor.word import WordDocument
from redactor.batch import ExportJob, export_batch
from redactor.detect import digits
from redactor.ui import App
from redactor.word_output import WordPackage
from tests.fixtures import generate


ROOT = Path("build/workflow").resolve()
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'


def fake_word(path):
    with BytesIO() as skeleton, Image.open(ROOT / "scan.png") as image:
        package = WordPackage(skeleton)
        picture = package.picture(package.body, "document", image, 380, 275)
        picture_xml = ET.tostring(picture, encoding="unicode").replace('r:embed="rId1"', 'r:embed="r4"')
        package.zip.close()
    with ZipFile(path, 'w') as z:
        z.writestr("[Content_Types].xml", """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Default Extension="png" ContentType="image/png"/>
          <Default Extension="bin" ContentType="application/octet-stream"/>
          <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
          <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
          <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
          <Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>
          <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
        </Types>""")
        z.writestr('_rels/.rels', f'<Relationships xmlns="{PKG}"><Relationship Id="r1" Type="{R}/officeDocument" Target="word/document.xml"/><Relationship Id="rProps" Type="{PKG}/metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
        z.writestr('word/document.xml', f'''<w:document xmlns:w="{W}" xmlns:r="{R}"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><w:body>
            <w:p><w:r><w:t>ИСПЫТАТЕЛЬНЫЙ ДОКУМЕНТ</w:t></w:r></w:p>
            <w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="4400"/><w:gridCol w:w="4400"/></w:tblGrid><w:tr><w:tc><w:p><w:r><w:t>Почта: person@</w:t></w:r>
            <w:ins w:id="1" w:author="PRIVATEAUTHOR"><w:r><w:t>example.invalid</w:t></w:r></w:ins>
            <w:del w:id="2" w:author="PRIVATEAUTHOR"><w:r><w:delText>DELETEDSECRET</w:delText></w:r></w:del>
            <w:commentRangeStart w:id="0"/><w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>
            </w:p></w:tc><w:tc><w:p><w:r><w:t>Контроль</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
            <w:p><w:r><w:pict><w:txbxContent><w:p><w:r><w:t>box@example.invalid</w:t></w:r></w:p></w:txbxContent></w:pict></w:r></w:p>
            {picture_xml}
            <w:sectPr><w:headerReference w:type="default" r:id="r2"/><w:footerReference w:type="default" r:id="r3"/></w:sectPr>
            </w:body></w:document>''')
        z.writestr('word/_rels/document.xml.rels', f'''<Relationships xmlns="{PKG}">
            <Relationship Id="r2" Type="{R}/header" Target="header1.xml"/>
            <Relationship Id="r3" Type="{R}/footer" Target="footer1.xml"/>
            <Relationship Id="r4" Type="{R}/image" Target="media/image1.png"/>
            <Relationship Id="r5" Type="{R}/comments" Target="comments.xml"/>
            </Relationships>''')
        z.writestr('word/header1.xml', f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>header@example.invalid</w:t></w:r></w:p></w:hdr>')
        z.writestr('word/footer1.xml', f'<w:ftr xmlns:w="{W}"><w:p><w:r><w:t>footer@example.invalid</w:t></w:r></w:p></w:ftr>')
        z.writestr('word/comments.xml', f'<w:comments xmlns:w="{W}"><w:comment w:id="0"><w:p><w:r><w:t>COMMENTSECRET</w:t></w:r></w:p></w:comment></w:comments>')
        z.writestr('docProps/core.xml', '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>METADATASECRET</dc:creator></cp:coreProperties>')
        z.writestr('word/embeddings/demo.bin', b'EMBEDDEDSECRET')
        z.write(ROOT / 'scan.png', 'word/media/image1.png')


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generate(ROOT)
        fake_word(ROOT / 'example.docx')

    def test_word_rebuild_replaces_marked_contents(self):
        original = ROOT / 'example.docx'
        before = hashlib.sha256(original.read_bytes()).digest()
        doc = WordDocument(original)
        boxes = []
        values = set()
        for page in range(doc.pages):
            marks, warning = doc.scan(page)
            self.assertFalse(warning)
            values.update(m.value for m in marks)
            boxes.append([m.box for m in marks])
        self.assertTrue({'person@example.invalid', 'header@example.invalid',
                         'footer@example.invalid', 'box@example.invalid', 'scan@example.invalid'} <= values)
        target = ROOT / 'clean.docx'
        target.unlink(missing_ok=True)
        doc.export_word(target, boxes)
        with ZipFile(target) as z:
            body = z.read('word/document.xml')
            self.assertIn(b'<w:tbl>', body)
            self.assertIn('Контроль'.encode(), body)
            media = [n for n in z.namelist() if n.startswith("word/media/")]
            self.assertTrue(media)
            with Image.open(BytesIO(z.read(media[0]))) as picture:
                recognized = words(picture).casefold()
                self.assertIn("контрольная", recognized)
                self.assertNotIn("example.invalid", recognized)
                self.assertNotIn("99900000014", digits(recognized))
            for name in z.namelist():
                data = z.read(name)
                for token in (b'example.invalid', b'DELETEDSECRET', b'COMMENTSECRET', b'METADATASECRET',
                              b'PRIVATEAUTHOR', b'EMBEDDEDSECRET'):
                    self.assertNotIn(token, data)
        pdf = ROOT / "clean-word.pdf"
        pdf.unlink(missing_ok=True)
        doc.export(pdf, boxes)
        reader = check_structure(self, pdf, doc.pages)
        for page in reader.pages:
            self.assertNotIn("example.invalid", words(page.images[0].image).casefold())
        self.assertEqual(before, hashlib.sha256(original.read_bytes()).digest())
        doc.close()

    def test_mixed_zip_errors_and_paths_are_isolated(self):
        archive = ROOT / 'mixed.zip'
        with ZipFile(archive, 'w') as z:
            z.write(ROOT / 'text.pdf', 'папка/text.pdf')
            z.write(ROOT / 'example.docx', 'пример/текст.docx')
            z.write(ROOT / 'scan.png', 'scan.png')
            z.writestr('bad.pdf', b'not a PDF')
            z.writestr('bad.csv', b'ignored')
            z.writestr('nested.zip', b'ignored')
            z.writestr('../outside.pdf', b'ignored')
        before = archive.read_bytes()
        self.assertEqual(len(list(discover([archive]))), 7)
        self.assertEqual(before, archive.read_bytes())
        sources = list(discover([archive]))
        self.assertEqual(len(sources), 7)
        documents = []
        try:
            for source in sources[:3]:
                self.assertFalse(source.reason)
                documents.append(source.open())
            with self.assertRaises(Exception):
                sources[3].open()
            self.assertTrue(all(source.reason for source in sources[4:]))
            self.assertFalse((ROOT / 'outside.pdf').exists())
        finally:
            for doc in documents:
                doc.close()

    def test_batch_zip_contains_only_ready_unique_clean_copies(self):
        path = ROOT / 'result.zip'
        path.unlink(missing_ok=True)
        doc = Document(ROOT / 'text.pdf')
        boxes = [[mark.box for mark in doc.scan(i)[0]] for i in range(doc.pages)]
        try:
            results = export_batch(path, [ExportJob('same.pdf', doc, boxes, 'pdf'),
                                         ExportJob('same.pdf', doc, boxes, 'docx'),
                                         ExportJob('same.pdf', doc, boxes, 'pdf'),
                                         ExportJob('skip.pdf', None, [], 'pdf', 'Требует проверки')], zip_output=True)
            self.assertEqual(sum(row.saved for row in results), 3)
            with ZipFile(path) as z:
                self.assertEqual(len(z.namelist()), 3)
                self.assertNotIn('skip.pdf', z.namelist())
                for name in z.namelist():
                    if name.endswith('.pdf'):
                        reader = PdfReader(BytesIO(z.read(name)))
                        self.assertFalse(reader.attachments)
                        self.assertTrue(all(not page.extract_text() for page in reader.pages))
                    else:
                        with ZipFile(BytesIO(z.read(name))) as inner:
                            self.assertNotIn(b'<w:t>', inner.read('word/document.xml'))
        finally:
            doc.close()

    def test_archive_limits_and_encrypted_entry(self):
        too_many = ROOT / "count.zip"
        with ZipFile(too_many, "w") as archive:
            for index in range(201):
                archive.writestr(f"{index}.pdf", b"")
        self.assertIn("200", next(discover([too_many])).reason)
        with patch("redactor.sources.MAX_ZIP_BYTES", 90000):
            from zipfile import ZIP_DEFLATED

            too_large = ROOT / "expand.zip"
            with ZipFile(too_large, "w", ZIP_DEFLATED) as archive:
                archive.writestr("large.pdf", b" " * 100000)
            self.assertIn("Распакованный размер", next(discover([too_large])).reason)
        encrypted = ROOT / "encrypted.zip"
        with ZipFile(encrypted, "w") as archive:
            archive.writestr("locked.pdf", b"dummy")
            archive.write(ROOT / "text.pdf", "good.pdf")
        raw = bytearray(encrypted.read_bytes())
        raw[6] |= 1
        raw[raw.index(b"PK\x01\x02") + 8] |= 1
        encrypted.write_bytes(raw)
        locked, good = list(discover([encrypted]))
        self.assertIn("паролем", locked.reason)
        doc = good.open()
        self.assertEqual(2, doc.pages)
        doc.close()

    def test_folder_collision_preserves_existing_output(self):
        doc = Document(ROOT / "text.pdf")
        folder = ROOT / "folder"
        folder.mkdir(exist_ok=True)
        existing = folder / "text — очищено.pdf"
        existing.write_bytes(b"synthetic existing output")
        target = folder / "text — очищено (2).pdf"
        target.unlink(missing_ok=True)
        first = ExportJob("text.pdf", doc, [[] for _ in range(doc.pages)], "pdf")
        try:
            result = export_batch(folder, [first], zip_output=False)
            self.assertEqual(result[0].detail, target.name)
            self.assertEqual(existing.read_bytes(), b"synthetic existing output")
            check_structure(self, target, 2)
        finally:
            doc.close()

    def test_unprocessed_word_cannot_be_confirmed_and_queue_continues(self):
        path = ROOT / "unhandled.docx"
        with ZipFile(ROOT / "example.docx") as source, ZipFile(path, "w") as target:
            for name in source.namelist():
                data = source.read(name)
                if name == "word/document.xml":
                    data = data.replace(b"</w:body>", b"<w:p><w:r><w:footnoteReference w:id='2'/></w:r></w:p></w:body>")
                target.writestr(name, data)
        broken = ROOT / "broken.pdf"
        broken.write_bytes(b"synthetic malformed PDF")
        app = App()
        folder = ROOT / "app"
        folder.mkdir(exist_ok=True)
        result = folder / "batch.zip"
        result.unlink(missing_ok=True)

        def wait_until(predicate):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                app.update()
                if predicate():
                    return
                time.sleep(.018)
            self.fail("UI did not reach expected state")

        try:
            files = [path, broken, ROOT / "example.docx", ROOT / "text.pdf"]
            data = " ".join("{" + str(file) + "}" for file in files)
            self.assertEqual(COPY, app._drop(SimpleNamespace(data=data)))
            wait_until(lambda: bool(app.reviews) and not app.opening and not app.scanning and bool(app.photo))
            self.assertEqual([row.state for row in app.reviews],
                             ["Есть пропуски", "Пропущен", "Проверить", "Проверить"])
            app.confirm_review()
            self.assertFalse(app.current.ready)
            app._activate(2)
            wait_until(lambda: bool(app.photo))
            app.format_var.set("Word (.docx)")
            app._format_changed()
            self.assertIn("редактируемый", app.format_note["text"])
            app.review_button.invoke()
            self.assertTrue(app.current.ready)
            app._activate(3)
            wait_until(lambda: bool(app.photo))
            app.format_var.set("Word (.docx)")
            app._format_changed()
            self.assertIn("не редактируется", app.format_note["text"])
            app._activate(2)
            wait_until(lambda: bool(app.photo))
            self.assertEqual(app.format_var.get(), "Word (.docx)")
            with patch.object(app, "_show_results") as summary, \
                    patch.object(app, "_confirm_package", side_effect=app._publish_prepared):
                app.batch_path(result, True)
                wait_until(lambda: not app.exporting)
                summary.assert_called_once()
                results = summary.call_args.args[1]
                self.assertEqual([entry.saved for entry in results], [False, False, True, False])
            with ZipFile(result) as archive:
                self.assertEqual(archive.namelist(), ["Документ 003 — очищено.docx"])
        finally:
            app.attempt_close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
