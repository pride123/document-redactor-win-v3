"""Queue and review state for the Tk document window."""
import tkinter as tk
from dataclasses import dataclass, field, replace
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

from .batch import ExportJob, export_batch, export_job, prepare_batch
from .document import OpenError
from .jobs import RunControl, Stopped
from .replacements import DEFAULT_TEMPLATE, PROFILES, effective
from .sources import MAX_QUEUE, discover

TITLE = "Обезличивание документов"
FORMATS = {"PDF": "pdf", "Word (.docx)": "docx", "Excel (.xlsx)": "xlsx"}


@dataclass(eq=False)
class Review:
    source: object
    pages: int = 0
    signature: bytes | None = None
    labels: list = field(default_factory=list)
    document_warning: str = ""
    phase: str = "В очереди"
    detail: str = ""
    undo: list = field(default_factory=list)
    profile: str = PROFILES[1]
    template: str = DEFAULT_TEMPLATE
    has_formulas: bool = False
    failed_export: bool = False
    verification_failed: bool = False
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
        return bool(self.pages and all(warning is not None for warning in self.warnings))

    @property
    def incomplete(self):
        return bool(self.bad_preview or self.editable and (self.document_warning or any(self.warnings)))

    @property
    def editable(self):
        return self.source.suffix in {".docx", ".xlsx"}

    @property
    def formats(self):
        return ("Excel (.xlsx)",) if self.source.suffix == ".xlsx" else ("PDF", "Word (.docx)")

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

    @property
    def auto_candidate(self):
        return (self.scanned and not self.ready and not self.dirty and not self.incomplete
                and not self.reason and not self.has_formulas and not self.verification_failed and not any(self.warnings)
                and sum(self.auto_counts) > 0
                and all(" · " not in mark.kind for page in self.marks for mark in page))

    def job(self, automatic=False):
        reason = ""
        if self.reason:
            reason = self.source.reason or "Не удалось открыть входной документ."
        elif self.incomplete:
            reason = "Есть необработанные участки."
        elif not self.ready and not (automatic and self.auto_candidate):
            reason = "Ручная проверка не подтверждена."
        marks = [[replace(mark, replacement=effective(mark, self.profile, self.template))
                  for mark in page] for page in self.marks]
        return ExportJob(self.source.name, self.source, [[mark.box for mark in page] for page in marks],
                         FORMATS[self.format], reason, marks, self.signature)


class ReviewQueue:
    def _init_queue(self):
        self.reviews = []
        self.pending = []
        self.active = None
        self.active_document = None
        self.loading_preview = False
        self.scan_document = None
        self.processing = None
        self.scan_pause = False
        self.scan_cancel = False
        self.scan_next_page = None
        self.run_control = None
        self.prepared = None
        self.retry_indices = set()
        self.batch_feedback = SimpleQueue()
        self.confirming = False
        self.opening = self.scanning = self.exporting = False
        self.format_var = tk.StringVar(value="PDF")

    @property
    def current(self):
        return self.reviews[self.active] if self.active is not None else None

    @property
    def document(self):
        return self.active_document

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
        self.batch_button.configure(state="normal" if bool(self.reviews) and not self.exporting else "disabled")
        self.format_box.configure(values=current.formats if current else ("PDF", "Word (.docx)"),
                                  state="readonly" if self.document and not self.exporting else "disabled")
        reviewable = bool(current and current.scanned and not current.incomplete
                          and self.preview_image is not None and not self.exporting and not self.confirming)
        self.review_button.configure(state="normal" if reviewable else "disabled",
                                     text="Снять подтверждение" if current and current.ready else "Подтвердить проверку")
        for button in (self.fit_button, self.plus_button, self.minus_button):
            button.configure(state="normal" if self.preview_image is not None else "disabled")
        self.goto_button.configure(state="normal" if selected else "disabled")
        self.remove_button.configure(state="normal" if selected and not self.exporting else "disabled")
        self._format_note()
        self._replacement_controls()
        self._batch_controls()

    def _format_note(self):
        if not self.document:
            text = "PDF, DOCX, XLSX, PNG, JPEG и ZIP. Обработка выполняется без сети."
        elif self.format_var.get() == "PDF":
            text = "PDF сохраняется как изображения страниц. Текст не выделяется, исходная электронная подпись не сохраняется."
        elif self.current.source.suffix == ".xlsx":
            text = "Excel сохраняет редактируемые ячейки. Изменения, влияющие на формулы, отмечаются перед экспортом."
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
                                           filetypes=[("Документы и архивы", "*.pdf *.docx *.xlsx *.png *.jpg *.jpeg *.zip"),
                                                      ("Все файлы", "*.*")])
        if files:
            self.import_paths(tuple(map(Path, files)))

    def choose_directory(self):
        if self.opening or self.exporting:
            return
        location = filedialog.askdirectory(parent=self, title="Добавить папку с документами", mustexist=True)
        if location:
            self.import_paths((Path(location),))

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
            for source in sources[:max(0, MAX_QUEUE - initial)]:
                index = len(self.reviews)
                format = {".docx": "Word (.docx)", ".xlsx": "Excel (.xlsx)"}.get(source.suffix, "PDF")
                self.reviews.append(Review(source, reason=source.reason, format=format))
                self.files.insert("", "end", iid=str(index))
                self._update_row(index, summary=False)
                if not source.reason:
                    self.pending.append(index)
                    if first is None:
                        first = index
            self._update_summary()
            if self.active is None and len(self.reviews) > initial:
                self._activate(first if first is not None else initial)
            self._controls()
            self._status()
            if not self.scanning:
                self._next_import()

        def failed(exc):
            self.opening = False
            self._controls()
            self.status.configure(text=str(exc) if isinstance(exc, OpenError) else "Не удалось прочитать список файлов.")

        self._task(lambda: list(discover(paths)), done, failed)

    def _next_import(self):
        if self.scan_pause or self.scan_cancel or not self.pending:
            self.scanning = False
            self._controls()
            return
        self.scanning = True
        index = self.pending.pop(0)
        self.processing = index
        review = self.reviews[index]
        review.phase = "Обработка"
        review.detail = ""
        self._update_row(index)

        def loaded(document):
            self.scan_document = document
            review.pages = document.pages
            review.labels = list(getattr(document, "labels", ()))
            review.signature = document.signature
            review.document_warning = document.warning
            review.has_formulas = bool(getattr(document, 'dependencies', ()))
            review.marks = [[] for _ in range(document.pages)]
            review.warnings = [None] * document.pages
            review.auto_counts = [0] * document.pages
            if index == self.active:
                if self.active_document is not None and self.active_document is not document:
                    self.worker.submit(self.active_document.close)
                self.active_document = document
                self._build_pages()
                self._show_findings()
                self._request_preview()
            self._scan_next(index, 0)

        def failed(exc):
            review.phase = "Ошибка"
            review.reason = str(exc) if isinstance(exc, OpenError) else "Не удалось прочитать файл."
            self.processing = None
            self._update_row(index)
            if index == self.active:
                self._show_findings()
                self._draw()
                self._status()
            self._next_import()

        self._task(review.source.open, loaded, failed)

    def _scan_next(self, index, page):
        review = self.reviews[index]
        if self.scan_cancel:
            review.phase, review.detail = "В очереди", "Обработка отменена. Можно продолжить."
            self.pending.insert(0, index)
            self._release_scan()
            self.scanning = False
            self._update_row(index)
            self._controls()
            return
        if self.scan_pause:
            self.scan_next_page = (index, page)
            self._controls()
            return
        document = self.scan_document

        def done(result):
            found, warning = result
            review.marks[page][0:0] = found
            review.warnings[page] = warning
            review.auto_counts[page] = len(found)
            review.detail = f"{page + 1} из {review.pages}"
            self._update_row(index, summary=False)
            if index == self.active:
                self._update_page(page)
                if page == self.page:
                    if self.selection is not None:
                        self.selection += len(found)
                    self._show_findings()
                    self._overlay()
                self._status()
            if page + 1 < review.pages:
                self._scan_next(index, page + 1)
            else:
                review.phase = "Требует внимания"
                if review.incomplete:
                    review.detail = "Есть необработанные участки."
                else:
                    review.detail = ("Доступны автоматические отметки." if review.auto_candidate
                                     else "Подтвердите ручную проверку.")
                self._release_scan()
                self._update_row(index)
                self._controls()
                self._next_import()

        self._task(lambda: document.scan(page), done,
                   lambda _: done(([], "Поиск на странице не завершён. Проверьте её вручную.")))

    def _release_scan(self):
        if self.scan_document is not None and self.scan_document is not self.active_document:
            self.worker.submit(self.scan_document.close)
        self.scan_document = None
        self.processing = None

    def _ensure_active_document(self):
        row = self.current
        if not row or not row.pages or row.reason or self.active_document is not None or self.loading_preview:
            return
        if self.active == self.processing:
            self.active_document = self.scan_document
            self._request_preview()
            return
        index = self.active
        self.loading_preview = True

        def loaded(document):
            self.loading_preview = False
            if self.active != index or self.active_document is not None:
                self.worker.submit(document.close)
                self._ensure_active_document()
                return
            if row.signature != document.signature:
                self.worker.submit(document.close)
                failed(OpenError("Исходник изменился. Импортируйте его снова."))
                return
            self.active_document = document
            self._show_findings()
            self._request_preview()

        def failed(exc):
            self.loading_preview = False
            if self.active == index:
                row.reason = str(exc) if isinstance(exc, OpenError) else "Не удалось заново открыть документ."
                row.ready = False
                row.phase = "Ошибка"
                self._update_row(index)
                self._show_findings()
                self._draw()
                self._status()
            else:
                self._ensure_active_document()

        self._task(row.source.open, loaded, failed)

    def _update_row(self, index, summary=True):
        review = self.reviews[index]
        name = review.source.name.rsplit("/", 1)[-1].rsplit(" › ", 1)[-1]
        self.files.item(str(index), values=(name, review.state))
        self._batch_row(index)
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
        if self.active_document is not None and self.active_document is not self.scan_document:
            self.worker.submit(self.active_document.close)
        self.active_document = self.scan_document if index == self.processing else None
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
        self._ensure_active_document()

    def _file_selected(self, _):
        selected = self.files.selection()
        if selected and int(selected[0]) != self.active:
            self._activate(int(selected[0]))

    def _build_pages(self):
        self.pages.delete(*self.pages.get_children())
        self.page_section_title.configure(text="Листы и области" if self.current and self.current.labels else "Страницы")
        if self.current and self.current.pages and not self.current.reason:
            for index in range(self.current.pages):
                title = self.current.labels[index] if self.current.labels else f"  {index + 1}"
                self.pages.insert("", "end", iid=str(index), text=title)
                self._update_page(index)
            self.pages.selection_set(str(self.page))
            self.pages.see(str(self.page))

    def _update_page(self, page):
        if not self.current or not self.current.pages:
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
        if not review or not review.scanned or review.incomplete or self.exporting or self.confirming or self.preview_image is None:
            return

        def commit():
            review.ready = not review.ready
            review.saved = False
            review.phase = "Готово" if review.ready else "Требует внимания"
            review.detail = "Ручная проверка подтверждена." if review.ready else "Проверка не подтверждена."
            if self.current is review:
                for index in range(review.pages):
                    self._update_page(index)
            self._update_row(self.reviews.index(review))
            self._controls()
            self._status()

        if not review.ready and self.document and self.document.is_sheet:
            document = self.document
            snapshot = [row.copy() for row in review.marks]
            self.confirming = True
            self._controls()

            def checked(affected):
                self.confirming = False
                if review.marks != snapshot:
                    self._controls()
                    return
                if affected and not messagebox.askyesno(
                    TITLE, "Замены могут изменить расчёт в ячейках:\n"
                    + ", ".join(affected[:12])
                    + (f" и ещё {len(affected)-12}" if len(affected) > 12 else "")
                    + "\n\nПродолжить после ручной проверки?", parent=self,
                ):
                    self._controls()
                    return
                commit()

            def failed(_):
                self.confirming = False
                self._controls()
                messagebox.showerror(TITLE, "Не удалось проверить зависимости формул.", parent=self)

            self._task(lambda: document.impact(snapshot), checked, failed)
        else:
            commit()

    def _edited(self):
        review = self.current
        if review.ready:
            review.ready = review.saved = False
            for index in range(review.pages):
                self._update_page(index)
        else:
            self._update_page(self.page)
        review.saved = False
        review.dirty = True
        review.phase = "Требует внимания"
        review.detail = "Подтвердите правки."
        self._update_row(self.active)

    def choose_export(self):
        if not self.current or not self.current.ready or self.current.incomplete or self.exporting:
            return
        format = FORMATS[self.current.format]
        source_name = self.current.source.name.rsplit(" › ", 1)[-1].replace("\\", "/")
        target = filedialog.asksaveasfilename(
            parent=self, title="Экспорт очищенной копии", defaultextension=f".{format}",
            filetypes=[("Очищенная копия", f"*.{format}")],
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

        self._run_export(lambda progress: export_job(job, target, progress),
                         done, "Сохранение копии")

    def choose_batch(self):
        if not self.reviews or self.exporting:
            return
        if not any((row.ready and not row.incomplete) or row.auto_candidate for row in self.reviews):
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
        ttk.Label(panel, text="Для каждого файла используется его формат. Копии перепроверяются перед сохранением.",
                  wraplength=385, justify="left").pack(anchor="w", pady=(6, 8))
        candidates = sum(row.auto_candidate for row in self.reviews)
        automatic = tk.BooleanVar(value=bool(candidates))
        if candidates:
            ttk.Checkbutton(panel, text=f"Применить автоматические отметки ещё к {candidates} файлам",
                            variable=automatic).pack(anchor="w", pady=(0, 8))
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
                    self.batch_path(Path(target), as_zip, automatic.get())

        ttk.Button(row, text="В папку…", command=lambda: select(False)).pack(side="left")
        ttk.Button(row, text="В новый ZIP…", command=lambda: select(True)).pack(side="left", padx=6)
        ttk.Button(row, text="Отмена", command=dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self._place_dialog(dialog)
        dialog.grab_set()
        dialog.focus_set()

    def batch_path(self, target, zip_output, automatic=False):
        selected = self.retry_indices.copy()
        jobs = [review.job(automatic) if not selected or index in selected
                else replace(review.job(), reason="Этот файл не выбран для повтора.")
                for index, review in enumerate(self.reviews)]

        def done(prepared):
            self.prepared = prepared
            if zip_output and any(result.saved for result in prepared.results):
                self._confirm_package(prepared)
            else:
                self._publish_prepared(prepared)

        self._run_export(lambda _: prepare_batch(target, jobs, zip_output,
                                                   self.run_control.checkpoint, self._batch_event),
                         done, "Подготовка и перепроверка")

    def _confirm_package(self, prepared):
        dialog = tk.Toplevel(self)
        dialog.title("Результат перепроверки")
        dialog.transient(self)
        dialog.geometry("660x390")
        good = sum(row.saved for row in prepared.results)
        ttk.Label(dialog, text=f"В ZIP войдут: {good}   Исключены: {len(prepared.results) - good}",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        ttk.Label(dialog, text="Проверки пройдены для включённых копий. Поиск может пропустить данные.",
                  wraplength=620).pack(anchor="w", padx=12, pady=(0, 8))
        panel = ttk.Frame(dialog)
        panel.pack(fill="both", expand=True, padx=12)
        grid = ttk.Treeview(panel, columns=("file", "detail"), show="headings", height=5)
        grid.heading("file", text="Номер в очереди")
        grid.heading("detail", text="Будет сохранён или причина исключения")
        grid.column("file", width=120, stretch=False)
        grid.column("detail", width=465)
        grid.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(panel, orient="vertical", command=grid.yview)
        scroll.pack(side="right", fill="y")
        grid.configure(yscrollcommand=scroll.set)
        for row in prepared.results:
            grid.insert("", "end", values=(row.name, row.detail))

        def cancel():
            dialog.destroy()
            prepared.close()
            self.prepared = None
            self.status.configure(text="Архив не создан.")

        def save():
            dialog.destroy()
            self._publish_prepared(prepared)

        row = ttk.Frame(dialog)
        row.pack(fill="x", padx=12, pady=9)
        ttk.Button(row, text="Отмена", command=cancel).pack(side="left")
        ttk.Button(row, text="Сохранить ZIP", style="Primary.TButton", command=save).pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Escape>", lambda _: cancel())
        self._place_dialog(dialog)
        dialog.grab_set()

    def _publish_prepared(self, prepared):
        reviews = list(self.reviews)

        def publish(_):
            try:
                return prepared.pack(self.run_control.checkpoint)
            finally:
                prepared.close()

        def done(results):
            self.prepared = None
            for index, (review, result) in enumerate(zip(reviews, results)):
                if result.saved:
                    review.saved = True
                    review.dirty = False
                    review.phase = "Готово"
                    review.detail = "Очищенная копия сохранена."
                    self._update_row(index, summary=False)
            self.retry_indices.clear()
            self._update_summary()
            self._controls()
            self._status()
            self._show_results(prepared.target, results)

        self._run_export(publish, done, "Сохранение проверенных копий")

    def _show_results(self, target, results):
        dialog = tk.Toplevel(self)
        dialog.title("Результат пакетного экспорта")
        dialog.transient(self)
        dialog.geometry("760x400")
        saved = sum(result.saved for result in results)
        ttk.Label(dialog, text=f"Сохранено: {saved}    Пропущено: {len(results) - saved}",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        ttk.Label(dialog, text="Номера соответствуют строкам очереди.").pack(anchor="w", padx=12, pady=(0, 8))
        panel = ttk.Frame(dialog)
        panel.pack(fill="both", expand=True, padx=12)
        grid = ttk.Treeview(panel, columns=("file", "state", "result"), show="headings", height=5)
        for column, title, size in (("file", "Номер в очереди", 150), ("state", "Статус", 90),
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
        self.run_control = RunControl()
        self.drag_start = None
        self.canvas.delete("drawing")
        self._controls()
        updates = SimpleQueue()
        next_poll = None

        def poll_progress():
            nonlocal next_poll
            if not self.exporting:
                return
            self._read_batch_events()
            self._batch_controls()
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
            self._read_batch_events()
            self.run_control = None
            self.exporting = False
            self._controls()
            on_done(result)

        def failed(exc):
            self.after_cancel(next_poll)
            self._read_batch_events()
            self.run_control = None
            self.exporting = False
            self._controls()
            self._status()
            if self.prepared is not None:
                self.prepared.close()
                self.prepared = None
            if isinstance(exc, Stopped):
                for index, row in enumerate(self.reviews):
                    if row.phase in ("Обработка", "Перепроверка") and row.scanned:
                        row.phase, row.detail = "Готово" if row.ready else "Требует внимания", "Пакет отменён."
                        self._update_row(index)
                self.status.configure(text="Пакетная операция отменена.")
                return
            info = (str(exc) if isinstance(exc, OpenError) else "Файл с таким именем уже существует. Выберите новое имя." if isinstance(exc, FileExistsError)
                    else "Не удалось сохранить копию. Проверьте доступ к папке и свободное место.")
            messagebox.showerror(TITLE, info, parent=self)

        self.progress.configure(value=0)
        self.status.configure(text=f"{title}…")
        control = self.run_control

        def progress(step, total):
            control.checkpoint()
            updates.put((step, total))

        self._task(lambda: operation(progress), done, failed)
        next_poll = self.after(80, poll_progress)

    def attempt_close(self):
        if self.opening or self.exporting:
            return
        if any(row.dirty for row in self.reviews) and not messagebox.askyesno(
            TITLE, "Закрыть приложение с несохранёнными изменениями отметок?", parent=self,
        ):
            return
        if self.prepared is not None:
            self.prepared.close()
        for document in {self.active_document, self.scan_document} - {None}:
            self.worker.submit(document.close)
        self.worker.shutdown(wait=False)
        self.destroy()
