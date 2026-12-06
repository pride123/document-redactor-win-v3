import tempfile
import tkinter as tk
from types import SimpleNamespace
import time
from unittest.mock import patch
import unittest
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment

from redactor.batch import ExportJob, ExportResult, prepare_batch
from redactor.jobs import RunControl, Stopped
from redactor.ui import App
from redactor.verify import VerificationError
from redactor.detect import Mark
from redactor.geometry import Box
from redactor.replacements import PROFILES, replacement
from redactor.sheet import SheetDocument
from redactor.sources import discover


def spreadsheet(path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Пример"
    sheet["A1"] = "ИНН"
    sheet["B1"] = "9900000017"
    sheet["C1"] = "+7 (000) 555-01-42"
    sheet["B1"].comment = Comment("COMMENT_PRIVATE", "synthetic")
    sheet["D1"] = "=SUM(E1:E2)"
    sheet["E1"] = 25.75
    sheet["E2"] = 2
    hidden = book.create_sheet("Скрытый")
    hidden.sheet_state = "hidden"
    hidden.column_dimensions["A"].hidden = True
    hidden.row_dimensions[1].hidden = True
    hidden["A1"] = "secret@example.invalid"
    book.save(path)


class Version3(unittest.TestCase):
    def test_hidden_excel_values_and_comments_are_cleaned(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source, out = folder / "demo.xlsx", folder / "clean.xlsx"
            spreadsheet(source)
            original = source.read_bytes()
            doc = SheetDocument(source)
            try:
                marks = [doc.scan(i)[0] for i in range(doc.pages)]
                edited = [[replace(mark, replacement=replacement(mark, PROFILES[0])) for mark in row] for row in marks]
                doc.export_editable(out, edited)
            finally:
                doc.close()
            result = load_workbook(out)
            try:
                self.assertEqual(result["Пример"]["B1"].value, "1111111111")
                self.assertEqual(result["Пример"]["B1"].data_type, "s")
                self.assertEqual(result["Пример"]["D1"].value, "=SUM(E1:E2)")
                self.assertEqual(result["Пример"]["E1"].value, 25.75)
                self.assertEqual(result["Скрытый"].sheet_state, "hidden")
                self.assertTrue(result["Скрытый"].row_dimensions[1].hidden)
                self.assertTrue(result["Скрытый"].column_dimensions["A"].hidden)
                self.assertEqual(result["Скрытый"]["A1"].value, "[ПОЧТА]")
            finally:
                result.close()
            with ZipFile(out) as archive:
                self.assertTrue(all(b"COMMENT_PRIVATE" not in archive.read(n)
                                    and b"example.invalid" not in archive.read(n)
                                    and b"9900000017" not in archive.read(n) for n in archive.namelist()))
            self.assertEqual(original, source.read_bytes())

    def test_second_pass_excludes_readable_unedited_sensitive_value(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "demo.xlsx"
            spreadsheet(source)
            item = next(discover([source]))
            doc = item.open()
            try:
                marks = [doc.scan(i)[0] for i in range(doc.pages)]
            finally:
                doc.close()
            good = [[replace(mark, replacement=replacement(mark, PROFILES[1])) for mark in row] for row in marks]
            jobs = [
                ExportJob("bad.xlsx", item, [[] for _ in marks], "xlsx", marks=[[] for _ in marks]),
                ExportJob("good.xlsx", item, [[] for _ in marks], "xlsx", marks=good),
            ]
            destination = folder / "result.zip"
            with prepare_batch(destination, jobs) as prepared:
                self.assertEqual([r.saved for r in prepared.results], [False, True])
                self.assertFalse(destination.exists())
                prepared.pack()
            with ZipFile(destination) as archive:
                self.assertEqual(len(archive.namelist()), 1)
                self.assertEqual("Документ 002 — очищено.xlsx", archive.namelist()[0])

    def test_folder_walk_and_profiles(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            deep = folder / "Подпапка"
            deep.mkdir()
            spreadsheet(deep / "Пример.xlsx")
            (deep / "ignored.txt").write_text("fictional", encoding="utf-8")
            rows = list(discover([folder]))
            self.assertEqual(2, len(rows))
            self.assertEqual(1, sum(bool(row.reason) for row in rows))
        mark = Mark("СНИЛС", "999-000-000 14", Box(0, 0, 1, 1))
        self.assertEqual(replacement(mark, PROFILES[0]), "11111111111")
        self.assertEqual(replacement(mark, PROFILES[1], "<{тип}>"), "<СНИЛС>")

    def test_prepared_copy_cannot_change_and_cancel_leaves_no_stage(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "demo.xlsx"
            spreadsheet(source)
            item = next(discover([source]))
            doc = item.open()
            try:
                marks = [[replace(mark, replacement=replacement(mark, PROFILES[1]))
                          for mark in doc.scan(page)[0]] for page in range(doc.pages)]
            finally:
                doc.close()
            job = ExportJob("demo.xlsx", item, [[] for _ in marks], "xlsx", marks=marks)
            target = folder / "result.zip"
            with prepare_batch(target, [job]) as prepared:
                self.assertTrue(prepared.results[0].saved)
                staged = Path(prepared.stage.name) / prepared.results[0].detail
                staged.write_bytes(b"synthetic extra bytes")
                with self.assertRaises(VerificationError):
                    prepared.pack()
            self.assertFalse(target.exists())
            control = RunControl()

            def event(index, state, page, total, reason):
                if state == "Перепроверка":
                    control.cancel()

            with self.assertRaises(Stopped):
                prepare_batch(target, [job], checkpoint=control.checkpoint, event=event)
            self.assertEqual(list(folder.glob(".cleaned-*")), [])

    def test_mode_switch_keeps_cell_edit_and_undo(self):
        class ScaledApp(App):
            def _style(self):
                self.tk.call("tk", "scaling", 120 / 72)
                super()._style()

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "demo.xlsx"
            spreadsheet(source)
            app = ScaledApp()
            app.geometry("1332x675+25+30")
            try:
                app.import_paths([source])
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    app.update()
                    if app.photo and not app.scanning:
                        break
                    time.sleep(.025)
                self.assertTrue(app.photo)
                self.assertEqual(app.format_var.get(), "Excel (.xlsx)")
                app.findings.selection_set("0")
                app.update()
                self.assertTrue(app.change_button.winfo_ismapped())
                with patch("redactor.editor_tools.simpledialog.askstring", return_value="ЗАМЕНЕНО"):
                    app.change_mark()
                self.assertEqual(app.marks[0][0].replacement, "ЗАМЕНЕНО")
                app._mode(True)
                app.update()
                self.assertTrue(app.batch_table.winfo_ismapped())
                self.assertTrue(app.pack_button.winfo_ismapped())
                self.assertFalse(app.export_button.winfo_ismapped())
                app._confirm_package(SimpleNamespace(results=[
                    ExportResult(f"Файл №{number}", True, f"Документ {number:03d}.xlsx") for number in range(1, 8)
                ]))
                app.update()
                dialog = next(widget for widget in app.winfo_children() if isinstance(widget, tk.Toplevel))
                buttons = [child for group in dialog.winfo_children() for child in group.winfo_children()
                           if isinstance(child, tk.ttk.Button)]
                self.assertEqual(len(buttons), 2)
                self.assertTrue(all(button.winfo_ismapped() and button.winfo_height() >= button.winfo_reqheight()
                                    for button in buttons))
                dialog.destroy()
                app._mode(False)
                app.update()
                self.assertEqual(app.active, 0)
                self.assertEqual(app.marks[0][0].replacement, "ЗАМЕНЕНО")
                self.assertTrue(app.current.dirty)
                app.undo_mark()
                self.assertIsNone(app.marks[0][0].replacement)
            finally:
                if app.current:
                    app.current.dirty = False
                app.attempt_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
