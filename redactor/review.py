"""Queue and review state for the Tk document window."""
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

from .batch import ExportJob, export_batch, export_document
from .document import OpenError
from .sources import discover

TITLE = "Обезличивание документов"
FORMATS = {"PDF": "pdf", "Word (.docx)": "docx"}


@dataclass(eq=False)
class Review:
    source: object
    document: object = None
    marks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    auto_counts: list = field(default_factory=list)
    bad_preview: set = field(default_factory=set)
    format: str = "PDF"
    page: int = 0
    zoom: float | None = None
    ready: bool = False
    saved: bool = False
    dirty: bool = False
    reason: str = ""

    @property
    def scanned(self):
        return self.document is not None and all(warning is not None for warning in self.warnings)

    @property
    def incomplete(self):
        return bool(self.bad_preview or (self.document and self.document.is_word
                    and (self.document.warning or any(self.warnings))))

    @property
    def state(self):
        if self.reason:
            return "Пропущен"
        if not self.scanned:
            return "Поиск…"
        if self.incomplete:
            return "Есть пропуски"
        if self.saved:
            return "Сохранён"
        return "Готов" if self.ready else "Проверить"

    def job(self):
        reason = self.reason
        if not reason and self.incomplete:
            reason = ("Предпросмотр недоступен." if self.bad_preview else self.document.warning
                      or next((warning for warning in self.warnings if warning), "Есть необработанные участки."))
        if not reason and not self.ready:
            reason = "Ручная проверка не подтверждена."
        return ExportJob(self.source.name, self.document,
                         [[mark.box for mark in page] for page in self.marks],
                         FORMATS[self.format], reason)


class ReviewQueue:
    def _init_queue(self):
        self.reviews = []
        self.pending = []
        self.active = None
        self.opening = self.scanning = self.exporting = False
        self.format_var = tk.StringVar(value="PDF")

    @property
    def current(self):
        return self.reviews[self.active] if self.active is not None else None

    @property
    def document(self):
        return self.current.document if self.current else None

    @property
    def marks(self):
        return self.current.marks if self.current else []

    @property
    def scan_warnings(self):
        return self.current.warnings if self.current else []

    @property
    def dirty(self):
        return bool(self.current and self.current.dirty)

    @dirty.setter
    def dirty(self, value):
        if self.current:
            self.current.dirty = value

    def _controls(self):
        current = self.current
        selected = self.selection is not None and self.preview_image is not None
        exportable = bool(current and current.ready and not current.incomplete and not self.exporting)
        self.open_button.configure(state="disabled" if self.opening or self.exporting else "normal")
        self.export_button.configure(state="normal" if exportable else "disabled")
        self.batch_button.configure(state="normal" if len(self.reviews) > 1 and not self.exporting else "disabled")
        self.format_box.configure(state="readonly" if self.document and not self.exporting else "disabled")
        reviewable = bool(current and current.scanned and not current.incomplete
                          and self.preview_image is not None and not self.exporting)
        self.review_button.configure(state="normal" if reviewable else "disabled",
                                     text="Снять подтверждение" if current and current.ready else "Подтвердить проверку")
        for button in (self.fit_button, self.plus_button, self.minus_button):
            button.configure(state="normal" if self.preview_image is not None else "disabled")
        self.goto_button.configure(state="normal" if selected else "disabled")
        self.remove_button.configure(state="normal" if selected and not self.exporting else "disabled")
        self._format_note()

    def _format_note(self):
        if not self.document:
            text = "PDF, DOCX, PNG, JPEG и ZIP. Обработка выполняется без сети."
        elif self.format_var.get() == "PDF":
            text = "PDF сохраняется как изображения страниц. Текст не выделяется, исходная электронная подпись не сохраняется."
        elif self.document.is_word:
            text = "Word сохраняет редактируемый текст. Сложное оформление может измениться."
        else:
            text = "Word будет содержать очищенные изображения страниц. Текст в этом Word не редактируется."
        self.format_note.configure(text=text)

    def _format_changed(self, _=None):
        if self.current and self.document and not self.exporting:
            self.current.format = self.format_var.get()
            self.current.saved = False
            self._update_row(self.active)
        self._format_note()

    def choose_file(self):
        if self.opening or self.exporting:
            return
        files = filedialog.askopenfilenames(parent=self, title="Добавить файлы или ZIP",
                                           filetypes=[("Документы и архивы", "*.pdf *.docx *.png *.jpg *.jpeg *.zip"),
                                                      ("Все файлы", "*.*")])
        if files:
            self.import_paths(tuple(map(Path, files)))

    def open_path(self, path):
        self.import_paths((path,))

    def import_paths(self, paths):
        if self.opening or self.exporting:
            return
        self.opening = True
        self.status.configure(text="Чтение списка файлов…")
        self._controls()

        def done(sources):
            self.opening = False
            first = None
            initial = len(self.reviews)
            for source in sources:
                index = len(self.reviews)
                self.reviews.append(Review(source, reason=source.reason))
                self.files.insert("", "end", iid=str(index))
                self._update_row(index, summary=False)
                if not source.reason:
                    self.pending.append(index)
                    if first is None:
                        first = index
            self._update_summary()
            if self.active is None and sources:
                self._activate(first if first is not None else initial)
            self._controls()
            self._status()
            if not self.scanning:
                self._next_import()

        def failed(_):
            self.opening = False
            self._controls()
            self.status.configure(text="Не удалось прочитать список файлов.")

        self._task(lambda: list(discover(paths)), done, failed)

    def _next_import(self):
        if not self.pending:
            self.scanning = False
            return
        self.scanning = True
        index = self.pending.pop(0)
        review = self.reviews[index]

        def loaded(document):
            review.document = document
            review.marks = [[] for _ in range(document.pages)]
            review.warnings = [None] * document.pages
            review.auto_counts = [0] * document.pages
            if index == self.active:
                self._build_pages()
                self._show_findings()
                self._request_preview()
            self._scan_next(index, 0)

        def failed(exc):
            review.reason = str(exc) if isinstance(exc, OpenError) else "Не удалось прочитать файл."
            self._update_row(index)
            if index == self.active:
                self._show_findings()
                self._draw()
                self._status()
            self._next_import()

        self._task(review.source.open, loaded, failed)

    def _scan_next(self, index, page):
        review = self.reviews[index]

        def done(result):
            found, warning = result
            review.marks[page][0:0] = found
            review.warnings[page] = warning
            review.auto_counts[page] = len(found)
            if index == self.active:
                self._update_page(page)
                if page == self.page:
                    if self.selection is not None:
                        self.selection += len(found)
                    self._show_findings()
                    self._overlay()
                self._status()
            if page + 1 < review.document.pages:
                self._scan_next(index, page + 1)
            else:
                self._update_row(index)
                self._controls()
                self._next_import()

        self._task(lambda: review.document.scan(page), done,
                   lambda _: done(([], "Поиск на странице не завершён. Проверьте её вручную.")))

    def _update_row(self, index, summary=True):
        review = self.reviews[index]
        name = review.source.name.rsplit("/", 1)[-1].rsplit(" › ", 1)[-1]
        self.files.item(str(index), values=(name, review.state))
        if summary:
            self._update_summary()

    def _update_summary(self):
        skipped = sum(bool(row.reason or row.incomplete) for row in self.reviews)
        ready = sum(row.ready and not row.incomplete for row in self.reviews)
        pending = len(self.reviews) - skipped - ready
        self.review_count.configure(text=f"Готово {ready}  ·  Проверить {pending}  ·  Пропуск {skipped}"
                                    if self.reviews else "Файлы появятся здесь.")

    def _activate(self, index):
        if index != self.active and self.current:
            self.current.page, self.current.zoom = self.page, self.zoom
        self.active = index
        self.files.selection_set(str(index))
        self.files.see(str(index))
        review = self.current
        self.filename.configure(text=review.source.name)
        self.format_var.set(review.format)
        self.page, self.zoom = review.page, review.zoom
        self.preview_image = self.selection = self.drag_start = None
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self._build_pages()
        self._draw()
        self._show_findings()
        self._status()
        self._request_preview()

    def _file_selected(self, _):
        selected = self.files.selection()
        if selected and int(selected[0]) != self.active:
            self._activate(int(selected[0]))

    def _build_pages(self):
        self.pages.delete(*self.pages.get_children())
        if self.document:
            for index in range(self.document.pages):
                self.pages.insert("", "end", iid=str(index), text=f"  {index + 1}")
                self._update_page(index)
            self.pages.selection_set(str(self.page))
            self.pages.see(str(self.page))

    def _update_page(self, page):
        if not self.document:
            return
        warning = self.scan_warnings[page]
        if page in self.current.bad_preview:
            status = "Нет просмотра"
        elif warning:
            status = "Есть пропуски"
        elif warning is None:
            status = "Поиск…"
        elif self.current.ready:
            status = "Проверена"
        else:
            status = f"Отметок: {len(self.marks[page])}"
        self.pages.item(str(page), values=(status,))

    def _status(self):
        if self.exporting:
            return
        if self.document:
            count = sum(map(len, self.marks))
            if self.current.incomplete:
                text = "Есть необработанные участки. Документ исключён из экспорта."
            elif self.current.saved:
                text = "Очищенная копия сохранена."
            elif self.current.ready:
                text = "Проверка подтверждена. Документ готов к экспорту."
            elif not self.current.scanned:
                done = sum(warning is not None for warning in self.scan_warnings)
                text = f"Поиск данных · {done} из {self.document.pages} страниц."
            else:
                text = f"Выделений: {count}. Проверьте страницы и подтвердите проверку."
        elif self.current:
            text = self.current.reason or "Чтение документа…"
        else:
            text = "Перетащите файлы или ZIP в окно."
        self.status.configure(text=text)
        self.progress.configure(maximum=max(1, len(self.scan_warnings)),
                                value=sum(warning is not None for warning in self.scan_warnings))

    def confirm_review(self):
        review = self.current
        if not review or not review.scanned or review.incomplete or self.exporting or self.preview_image is None:
            return
        review.ready = not review.ready
        review.saved = False
        for index in range(review.document.pages):
            self._update_page(index)
        self._update_row(self.active)
        self._controls()
        self._status()

    def _edited(self):
        review = self.current
        if review.ready:
            review.ready = review.saved = False
            for index in range(review.document.pages):
                self._update_page(index)
        else:
            self._update_page(self.page)
        review.dirty = True
        self._update_row(self.active)

    def choose_export(self):
        if not self.current or not self.current.ready or self.current.incomplete or self.exporting:
            return
        format = FORMATS[self.current.format]
        source_name = self.current.source.name.rsplit(" › ", 1)[-1].replace("\\", "/")
        target = filedialog.asksaveasfilename(
            parent=self, title="Экспорт очищенной копии", defaultextension=f".{format}",
            filetypes=[("Документ PDF" if format == "pdf" else "Документ Word", f"*.{format}")],
            confirmoverwrite=False, initialdir=str(self.current.source.path.parent),
            initialfile=f"{Path(source_name).stem} — очищено.{format}",
        )
        if target:
            path = Path(target)
            if path.suffix.casefold() != f".{format}":
                messagebox.showerror(TITLE, f"Укажите имя с расширением .{format}.", parent=self)
            else:
                self.export_path(path)

    def export_path(self, target):
        review = self.current
        if not review or not review.ready or review.incomplete or self.exporting:
            return
        job = review.job()

        def done(_):
            review.saved = True
            review.dirty = False
            self._update_row(self.reviews.index(review))
            self._status()
            messagebox.showinfo(TITLE, f"Копия сохранена.\n\n{target.name}", parent=self)

        self._run_export(lambda progress: export_document(job.document, target, job.boxes, job.format, progress),
                         done, "Сохранение копии")

    def choose_batch(self):
        if len(self.reviews) < 2 or self.exporting:
            return
        if not any(row.ready and not row.incomplete for row in self.reviews):
            messagebox.showinfo(TITLE, "Подтвердите проверку хотя бы одного документа. Остальные будут пропущены.",
                                parent=self)
            return
        dialog = tk.Toplevel(self)
        dialog.title("Пакетный экспорт")
        dialog.transient(self)
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Куда сохранить очищенные копии?", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        ttk.Label(panel, text="Попадут только подтверждённые документы. Для каждого используется выбранный формат.",
                  wraplength=385, justify="left").pack(anchor="w", pady=(6, 12))
        row = ttk.Frame(panel)
        row.pack(fill="x")

        def select(as_zip):
            dialog.destroy()
            if as_zip:
                target = filedialog.asksaveasfilename(parent=self, title="Сохранить новый ZIP",
                                                      defaultextension=".zip", confirmoverwrite=False,
                                                      filetypes=[("Архив ZIP", "*.zip")],
                                                      initialfile="Очищенные документы.zip")
            else:
                target = filedialog.askdirectory(parent=self, title="Папка для очищенных копий", mustexist=True)
            if target:
                if as_zip and Path(target).suffix.lower() != ".zip":
                    messagebox.showerror(TITLE, "Укажите имя с расширением .zip.", parent=self)
                else:
                    self.batch_path(Path(target), as_zip)

        ttk.Button(row, text="В папку…", command=lambda: select(False)).pack(side="left")
        ttk.Button(row, text="В новый ZIP…", command=lambda: select(True)).pack(side="left", padx=6)
        ttk.Button(row, text="Отмена", command=dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self._place_dialog(dialog)
        dialog.grab_set()
        dialog.focus_set()

    def batch_path(self, target, zip_output):
        reviews = list(self.reviews)
        jobs = [review.job() for review in reviews]

        def done(results):
            for index, (review, result) in enumerate(zip(reviews, results)):
                if result.saved:
                    review.saved = True
                    review.dirty = False
                    self._update_row(index, summary=False)
            self._update_summary()
            self._status()
            self._show_results(target, results)

        self._run_export(lambda progress: export_batch(target, jobs, zip_output, progress),
                         done, "Пакетный экспорт")

    def _show_results(self, target, results):
        dialog = tk.Toplevel(self)
        dialog.title("Результат пакетного экспорта")
        dialog.transient(self)
        dialog.geometry("760x400")
        saved = sum(result.saved for result in results)
        ttk.Label(dialog, text=f"Сохранено: {saved}    Пропущено: {len(results) - saved}",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        ttk.Label(dialog, text=str(target), wraplength=720).pack(anchor="w", padx=12, pady=(0, 8))
        panel = ttk.Frame(dialog)
        panel.pack(fill="both", expand=True, padx=12)
        grid = ttk.Treeview(panel, columns=("file", "state", "result"), show="headings")
        for column, title, size in (("file", "Исходный файл", 220), ("state", "Статус", 90),
                                    ("result", "Копия или причина", 360)):
            grid.heading(column, text=title, anchor="w")
            grid.column(column, width=size)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        grid.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=grid.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        scroll_x = ttk.Scrollbar(panel, orient="horizontal", command=grid.xview)
        scroll_x.grid(row=1, column=0, sticky="ew")
        grid.configure(yscrollcommand=scroll.set, xscrollcommand=scroll_x.set)
        detail = ttk.Label(dialog, text="", wraplength=705, justify="left")
        detail.pack(fill="x", padx=12, pady=(6, 0))

        def show_detail(_=None):
            selected = grid.selection()
            if selected:
                result = results[int(selected[0])]
                detail.configure(text=f"{result.name}\n{result.detail}")

        for index, result in enumerate(results):
            grid.insert("", "end", iid=str(index), values=(
                result.name, "Сохранён" if result.saved else "Пропущен", result.detail))
        grid.bind("<<TreeviewSelect>>", show_detail)
        if results:
            grid.selection_set("0")
            show_detail()
        ttk.Button(dialog, text="Закрыть", command=dialog.destroy).pack(anchor="e", padx=12, pady=9)
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self._place_dialog(dialog)
        dialog.grab_set()
        grid.focus_set()

    def _place_dialog(self, dialog):
        dialog.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - dialog.winfo_width()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - dialog.winfo_height()) // 2)
        dialog.geometry(f"+{x}+{y}")

    def _run_export(self, operation, on_done, title):
        self.exporting = True
        self.drag_start = None
        self.canvas.delete("drawing")
        self._controls()
        updates = SimpleQueue()
        next_poll = None

        def poll_progress():
            nonlocal next_poll
            if not self.exporting:
                return
            while True:
                try:
                    step, total = updates.get_nowait()
                except Empty:
                    break
                self.progress.configure(maximum=total, value=step)
                self.status.configure(text=f"{title} · {step} из {total}")
            next_poll = self.after(80, poll_progress)

        def done(result):
            self.after_cancel(next_poll)
            self.exporting = False
            self._controls()
            on_done(result)

        def failed(exc):
            self.after_cancel(next_poll)
            self.exporting = False
            self._controls()
            self._status()
            info = ("Файл с таким именем уже существует. Выберите новое имя." if isinstance(exc, FileExistsError)
                    else "Не удалось сохранить копию. Проверьте доступ к папке и свободное место.")
            messagebox.showerror(TITLE, info, parent=self)

        self.progress.configure(value=0)
        self.status.configure(text=f"{title}…")
        self._task(lambda: operation(lambda step, total: updates.put((step, total))), done, failed)
        next_poll = self.after(80, poll_progress)

    def attempt_close(self):
        if self.opening or self.exporting:
            return
        if any(row.dirty for row in self.reviews) and not messagebox.askyesno(
            TITLE, "Закрыть приложение с несохранёнными изменениями отметок?", parent=self,
        ):
            return
        for row in self.reviews:
            if row.document is not None:
                self.worker.submit(row.document.close)
        self.worker.shutdown(wait=False)
        self.destroy()
