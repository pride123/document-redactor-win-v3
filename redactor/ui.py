import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD

from .detect import Mark
from .document import Document, OpenError
from .geometry import Box

TITLE = "Обезличивание документов"
INK = "#162a35"
MUTED = "#4d6570"
TEAL = "#00665c"
BORDER = "#d6e0e2"
PAPER = "#ffffff"
BACK = "#eef3f3"
DESK = "#dfe8e9"


class App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title(TITLE)
        self.geometry("1320x820")
        self.minsize(1000, 660)
        self.configure(background=BACK)
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="document")
        self.document = None
        self.opening = self.scanning = self.exporting = self.dirty = False
        self.marks = []
        self.scan_warnings = []
        self.scanned = 0
        self.page = 0
        self.preview_page = None
        self.preview_image = self.photo = None
        self.rendering = False
        self.zoom = None
        self.selection = None
        self.drag_start = None
        self.page_bounds = None
        self._style()
        self._layout()
        self._controls()
        self.protocol("WM_DELETE_WINDOW", self.attempt_close)

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), foreground=INK)
        style.configure("TButton", padding=(12, 7), background=PAPER, bordercolor=BORDER)
        style.map("TButton", background=[("active", BACK)], foreground=[("disabled", MUTED)])
        style.configure("Primary.TButton", background=TEAL, foreground=PAPER, bordercolor=TEAL)
        style.map("Primary.TButton", background=[("disabled", "#547772"), ("active", "#005249")],
                  foreground=[("disabled", PAPER)])
        style.configure("Treeview", background=PAPER, fieldbackground=PAPER, rowheight=32, borderwidth=0)
        style.map("Treeview", background=[("selected", "#d0eeea")], foreground=[("selected", INK)])
        style.configure("Treeview.Heading", padding=(7, 7), background=BACK, bordercolor=BORDER)
        style.configure("TProgressbar", background=TEAL, troughcolor=BACK, bordercolor=BORDER)

    @staticmethod
    def _label(parent, text="", *, bg=PAPER, fg=INK, size=10, bold=False, **kwargs):
        weight = "bold" if bold else "normal"
        return tk.Label(parent, text=text, bg=bg, fg=fg, font=("Segoe UI", size, weight), **kwargs)

    def _layout(self):
        header = tk.Frame(self, bg=PAPER, padx=20, pady=14)
        header.pack(fill="x")
        self._label(header, TITLE, size=19, bold=True).pack(anchor="w")
        actions = tk.Frame(header, bg=PAPER)
        actions.pack(fill="x", pady=(10, 0))
        self.open_button = ttk.Button(actions, text="Открыть файл", command=self.choose_file)
        self.open_button.pack(side="left")
        self.export_button = ttk.Button(actions, text="Сохранить копию PDF", style="Primary.TButton",
                                        command=self.choose_export)
        self.export_button.pack(side="left", padx=(8, 14))
        self.filename = self._label(actions, "PDF, PNG или JPEG", fg=MUTED, anchor="w")
        self.filename.pack(side="left", fill="x", expand=True)

        body = tk.Frame(self, bg=BACK, padx=14, pady=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=PAPER, highlightbackground=BORDER, highlightthickness=1)
        left.grid(row=0, column=0, sticky="ns")
        self._label(left, "Страницы", size=12, bold=True, padx=12, pady=10).pack(anchor="w")
        page_panel = tk.Frame(left, bg=PAPER)
        page_panel.pack(fill="both", expand=True)
        self.pages = ttk.Treeview(page_panel, show="tree", selectmode="browse", height=5)
        self.pages.column("#0", width=132, stretch=False)
        self.pages.pack(side="left", fill="both", expand=True)
        scroll_pages = ttk.Scrollbar(page_panel, orient="vertical", command=self.pages.yview)
        scroll_pages.pack(side="right", fill="y")
        self.pages.configure(yscrollcommand=scroll_pages.set)
        self.pages.bind("<<TreeviewSelect>>", self._page_selected)

        center = tk.Frame(body, bg=PAPER, highlightbackground=BORDER, highlightthickness=1)
        center.grid(row=0, column=1, padx=10, sticky="nsew")
        bar = tk.Frame(center, bg=PAPER, padx=8, pady=6)
        bar.pack(fill="x")
        self.page_label = self._label(bar, "Предпросмотр", bold=True)
        self.page_label.pack(side="left", padx=(4, 0))
        self.fit_button = ttk.Button(bar, text="Вписать", command=lambda: self._set_zoom(None))
        self.fit_button.pack(side="right")
        self.plus_button = ttk.Button(bar, text="+", width=3, command=lambda: self._step_zoom(1.25))
        self.plus_button.pack(side="right", padx=4)
        self.minus_button = ttk.Button(bar, text="−", width=3, command=lambda: self._step_zoom(0.8))
        self.minus_button.pack(side="right")
        self.zoom_label = self._label(bar, "", fg=MUTED, padx=6)
        self.zoom_label.pack(side="right")
        view = tk.Frame(center, bg=DESK)
        view.pack(fill="both", expand=True)
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(view, background=DESK, highlightthickness=0, cursor="crosshair")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        ybar = ttk.Scrollbar(view, orient="vertical", command=self.canvas.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        xbar = ttk.Scrollbar(view, orient="horizontal", command=self.canvas.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        self.canvas.bind("<Configure>", lambda _: self._draw())
        self.canvas.bind("<ButtonPress-1>", self._start_box)
        self.canvas.bind("<B1-Motion>", self._drag_box)
        self.canvas.bind("<ButtonRelease-1>", self._finish_box)
        self.canvas.bind("<Button-3>", self._remove_at)
        self.canvas.bind("<MouseWheel>", lambda e: self._wheel(e, "y"))
        self.canvas.bind("<Shift-MouseWheel>", lambda e: self._wheel(e, "x"))
        self.canvas.bind("<Control-MouseWheel>", lambda e: self._wheel(e, "zoom"))
        for widget in (self, self.canvas, self.pages):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._drop)

        right = tk.Frame(body, width=312, bg=PAPER, highlightbackground=BORDER, highlightthickness=1)
        right.grid(row=0, column=2, sticky="ns")
        right.pack_propagate(False)
        self._label(right, "Найденные данные", size=12, bold=True, padx=12, pady=10).pack(anchor="w")
        self.findings_info = self._label(right, "Откройте документ для поиска.", fg=MUTED,
                                         anchor="w", justify="left", wraplength=278, padx=12)
        self.findings_info.pack(fill="x", pady=(0, 10))
        findings_panel = tk.Frame(right, bg=PAPER)
        findings_panel.pack(fill="both", expand=True, padx=(8, 4))
        self.findings = ttk.Treeview(findings_panel, columns=("kind", "value"), show="headings", selectmode="browse")
        self.findings.heading("kind", text="Тип", anchor="w")
        self.findings.heading("value", text="Значение", anchor="w")
        self.findings.column("kind", width=96, minwidth=84, stretch=False)
        self.findings.column("value", width=174, minwidth=100, stretch=True)
        self.findings.pack(side="left", fill="both", expand=True)
        scroll_findings = ttk.Scrollbar(findings_panel, orient="vertical", command=self.findings.yview)
        scroll_findings.pack(side="right", fill="y")
        self.findings.configure(yscrollcommand=scroll_findings.set)
        self.findings.bind("<<TreeviewSelect>>", self._mark_selected)
        self.findings.bind("<Delete>", lambda _: self.remove_selected())
        self.remove_button = ttk.Button(right, text="Убрать выделение", command=self.remove_selected)
        self.remove_button.pack(fill="x", padx=12, pady=(8, 6))
        self._label(right, "Протяните мышью, чтобы добавить область. Правый щелчок по области убирает её.",
                    fg=MUTED, anchor="w", justify="left", wraplength=278, padx=12).pack(fill="x", pady=(0, 12))
        footer = tk.Frame(self, bg=PAPER, padx=18, pady=8)
        footer.pack(fill="x")
        self._label(footer, "В копии текст не выделяется, исходная электронная подпись не сохраняется.",
                    fg=MUTED).pack(anchor="w")
        status_bar = tk.Frame(footer, bg=PAPER)
        status_bar.pack(fill="x", pady=(5, 0))
        self.status = self._label(status_bar, "Перетащите файл в окно или откройте его кнопкой.", anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(status_bar, length=150)
        self.progress.pack(side="right")
        self.bind("<Control-o>", lambda _: self.choose_file())
        self.bind("<Control-s>", lambda _: self.choose_export())

    def _task(self, call, on_success, on_error):
        future = self.worker.submit(call)

        def poll():
            if not future.done():
                self.after(35, poll)
                return
            try:
                result = future.result()
            except Exception as exc:
                on_error(exc)
            else:
                on_success(result)

        self.after(35, poll)

    def _controls(self):
        blocked = self.opening or self.scanning or self.exporting
        self.open_button.configure(state="disabled" if blocked else "normal")
        self.export_button.configure(state="normal" if self.document and not blocked else "disabled")
        for button in (self.fit_button, self.plus_button, self.minus_button):
            button.configure(state="normal" if self.preview_image is not None else "disabled")
        self.remove_button.configure(state="normal" if self.selection is not None and not self.exporting else "disabled")

    def _drop(self, event):
        try:
            files = self.tk.splitlist(event.data)
        except tk.TclError:
            return REFUSE_DROP
        if len(files) != 1:
            self.status.configure(text="Перетащите один файл.")
            return REFUSE_DROP
        if self.opening or self.scanning or self.exporting:
            return REFUSE_DROP
        self.after_idle(self.open_path, Path(files[0]))
        return COPY

    def choose_file(self):
        if self.opening or self.scanning or self.exporting:
            return
        path = filedialog.askopenfilename(parent=self, title="Открыть документ",
                                          filetypes=[("PDF, PNG и JPEG", "*.pdf *.png *.jpg *.jpeg")])
        if path:
            self.open_path(Path(path))

    def open_path(self, path):
        if self.opening or self.scanning or self.exporting:
            return
        if self.dirty and not messagebox.askyesno(TITLE, "Открыть другой файл и сбросить текущие выделения?", parent=self):
            return
        self.opening = True
        self.status.configure(text="Открытие документа…")
        self._controls()

        def opened(document):
            previous = self.document
            if previous:
                self.worker.submit(previous.close)
            self.document = document
            self.opening = self.dirty = False
            self.scanning = True
            self.filename.configure(text=document.path.name)
            self.marks = [[] for _ in range(document.pages)]
            self.scan_warnings = [None] * document.pages
            self.scanned = 0
            self.page = 0
            self.preview_page = None
            self.preview_image = None
            self.zoom = self.selection = None
            self.pages.delete(*self.pages.get_children())
            for index in range(document.pages):
                self.pages.insert("", "end", iid=str(index), text=f"  {index + 1}")
            self.pages.selection_set("0")
            self.progress.configure(maximum=document.pages, value=0)
            self._show_findings()
            self._draw()
            self._request_preview()
            self._scan_next()

        def failed(exc):
            self.opening = False
            self._controls()
            self._status()
            info = str(exc) if isinstance(exc, OpenError) else "Не удалось прочитать файл. Проверьте его формат и доступность."
            messagebox.showerror(TITLE, info, parent=self)

        self._task(lambda: Document(path), opened, failed)

    def _scan_next(self):
        index = self.scanned
        self.status.configure(text=f"Поиск данных · страница {index + 1} из {self.document.pages}")
        self._controls()

        def done(result):
            found, warning = result
            self.marks[index][0:0] = found
            if index == self.page and self.selection is not None:
                self.selection += len(found)
            self.scan_warnings[index] = warning
            self.scanned += 1
            self.progress.configure(value=self.scanned)
            if index == self.page:
                self._show_findings()
                self._overlay()
            if self.scanned < self.document.pages:
                self._scan_next()
            else:
                self.scanning = False
                self._controls()
                self._status()

        document = self.document
        self._task(lambda: document.scan(index), done,
                   lambda _: done(([], "Поиск на странице не завершён. Проверьте её вручную.")))

    def _status(self):
        if self.document:
            count = sum(map(len, self.marks))
            warnings = sum(bool(warning) for warning in self.scan_warnings)
            if warnings:
                text = f"Выделений во всём документе: {count}. Страниц с ошибкой поиска: {warnings}."
            else:
                text = f"Выделений во всём документе: {count}. Проверьте все страницы перед экспортом."
            self.status.configure(text=text)
        else:
            self.status.configure(text="Перетащите файл в окно или откройте его кнопкой.")

    def _page_selected(self, _):
        selected = self.pages.selection()
        if not selected or int(selected[0]) == self.page:
            return
        self.page = int(selected[0])
        self.selection = self.preview_image = self.drag_start = None
        self.zoom = None
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self._draw()
        self._show_findings()
        self._request_preview()

    def _request_preview(self):
        if self.rendering or self.preview_image is not None:
            return
        self.rendering = True
        index = self.page
        document = self.document

        def done(image):
            self.rendering = False
            if document != self.document or index != self.page:
                self._request_preview()
                return
            self.preview_image = image
            self.preview_page = index
            self._draw()
            if image is None:
                self.canvas.itemconfigure("placeholder", text="Предпросмотр этой страницы недоступен.")
            self._controls()

        self._task(lambda: document.preview(index), done, lambda _: done(None))

    def _show_findings(self):
        self.findings.delete(*self.findings.get_children())
        if self.document is None:
            return
        warning = self.scan_warnings[self.page]
        marks = self.marks[self.page]
        if warning is None:
            info = "Ожидает автоматического поиска."
        elif warning:
            info = warning
        elif not marks:
            info = "Выделений нет. На странице могут остаться персональные данные."
        else:
            info = "Проверьте выделения и добавьте пропущенные участки."
        self.findings_info.configure(text=info)
        for index, mark in enumerate(marks):
            kind, _, note = mark.kind.partition(" · ")
            flags = {"проверьте цифры": "Цифры требуют проверки", "старый формат": "Старый формат"}
            value = f"{mark.value}  •" if note else mark.value
            self.findings.insert("", "end", iid=str(index), values=(kind, value))
            if index == self.selection and note:
                self.findings_info.configure(text=flags.get(note, info))
        if self.selection is not None:
            self.findings.selection_set(str(self.selection))
        self._controls()

    def _mark_selected(self, _):
        selected = self.findings.selection()
        if not selected:
            return
        self.selection = int(selected[0])
        mark = self.marks[self.page][self.selection]
        if " · " in mark.kind:
            self.findings_info.configure(text=mark.kind.split(" · ", 1)[1].capitalize() + ".")
        else:
            self.findings_info.configure(text=self.scan_warnings[self.page] or
                                         "Проверьте выделения и добавьте пропущенные участки.")
        self._overlay()
        self._controls()

    def _fit(self):
        if self.preview_image is None:
            return 1
        width, height = self.preview_image.size
        return min(max(1, self.canvas.winfo_width() - 42) / width,
                   max(1, self.canvas.winfo_height() - 42) / height, 1)

    def _draw(self):
        self.canvas.delete("all")
        self.page_bounds = self.photo = None
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if self.document:
            self.page_label.configure(text=f"Страница {self.page + 1} из {self.document.pages}")
        if self.preview_image is None:
            self.canvas.configure(scrollregion=(0, 0, width, height))
            title = "Загрузка страницы…" if self.document else "Перетащите документ сюда"
            self.canvas.create_text(width / 2, height / 2 - 12, text=title, fill=INK,
                                    font=("Segoe UI", 16, "bold"), tags="placeholder")
            if self.document is None:
                self.canvas.create_text(width / 2, height / 2 + 22, text="PDF, PNG или JPEG",
                                        fill=MUTED, font=("Segoe UI", 11))
            self.zoom_label.configure(text="")
            return
        scale = self.zoom if self.zoom is not None else self._fit()
        page_w, page_h = (max(1, round(dimension * scale)) for dimension in self.preview_image.size)
        left = max(20, (width - page_w) // 2)
        top = max(20, (height - page_h) // 2)
        self.page_bounds = left, top, page_w, page_h
        self.canvas.configure(scrollregion=(0, 0, max(width, left + page_w + 20), max(height, top + page_h + 20)))
        self.zoom_label.configure(text=f"{round(scale / self._fit() * 100)}%")
        self.photo = ImageTk.PhotoImage(self.preview_image.resize((page_w, page_h), Image.Resampling.LANCZOS))
        self.canvas.create_image(left, top, image=self.photo, anchor="nw")
        self.canvas.create_rectangle(left - 1, top - 1, left + page_w, top + page_h, outline="#a9babe")
        self._overlay()

    def _overlay(self):
        self.canvas.delete("mark")
        if self.page_bounds is None:
            return
        left, top, width, height = self.page_bounds
        indexed_marks = list(enumerate(self.marks[self.page]))
        for index, mark in sorted(indexed_marks, key=lambda pair: pair[0] == self.selection):
            box = mark.box
            selected = index == self.selection
            self.canvas.create_rectangle(left + width * box.left, top + height * box.top,
                                         left + width * box.right, top + height * box.bottom,
                                         outline="#971b30" if selected else "#bf4a1f",
                                         width=3 if selected else 2, fill="#cf785a",
                                         stipple="gray25", tags="mark")

    def _set_zoom(self, scale):
        if self.preview_image is None:
            return
        self.drag_start = None
        self.zoom = scale
        if scale is None:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)
        self._draw()

    def _step_zoom(self, factor):
        if self.preview_image is not None:
            current = self.zoom if self.zoom is not None else self._fit()
            max_zoom = max(self._fit(),
                           min(3, 3800 / max(self.preview_image.size)))
            self._set_zoom(min(max_zoom, max(self._fit() * 0.6, current * factor)))

    def _wheel(self, event, axis):
        notches = max(1, abs(event.delta) // 120)
        direction = -1 if event.delta > 0 else 1
        if axis == "zoom":
            self._step_zoom(1.25 if direction < 0 else 0.8)
        elif axis == "y":
            self.canvas.yview_scroll(direction * notches * 3, "units")
        else:
            self.canvas.xview_scroll(direction * notches * 3, "units")
        return "break"

    def _canvas_xy(self, event):
        return self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

    def _point_on_page(self, x, y):
        left, top, width, height = self.page_bounds
        return (x - left) / width, (y - top) / height

    def _hit(self, x, y):
        px, py = self._point_on_page(x, y)
        hits = [(mark.box.area, index) for index, mark in enumerate(self.marks[self.page])
                if mark.box.contains(px, py)]
        return min(hits)[1] if hits else None

    def _start_box(self, event):
        if self.page_bounds is None or self.exporting:
            return
        x, y = self._canvas_xy(event)
        px, py = self._point_on_page(x, y)
        if 0 <= px <= 1 and 0 <= py <= 1:
            self.drag_start = x, y

    def _drag_box(self, event):
        if self.drag_start is None:
            return
        left, top, width, height = self.page_bounds
        x, y = self._canvas_xy(event)
        self.canvas.delete("drawing")
        self.canvas.create_rectangle(*self.drag_start, max(left, min(left + width, x)),
                                     max(top, min(top + height, y)), outline="#971b30",
                                     width=2, dash=(5, 3), tags="drawing")

    def _finish_box(self, event):
        if self.drag_start is None or self.page_bounds is None:
            return
        x0, y0 = self.drag_start
        self.drag_start = None
        self.canvas.delete("drawing")
        x1, y1 = self._canvas_xy(event)
        if abs(x0 - x1) < 3 or abs(y0 - y1) < 3:
            index = self._hit(x1, y1)
            if index is not None:
                self.findings.selection_set(str(index))
                self.findings.see(str(index))
            return
        left, top, width, height = self.page_bounds
        rect = min(x0, x1) - left, min(y0, y1) - top, max(x0, x1) - left, max(y0, y1) - top
        box = Box.from_pixels(rect, (width, height))
        if box.area:
            self.marks[self.page].append(Mark("Вручную", "Область на странице", box))
            self.selection = len(self.marks[self.page]) - 1
            self.dirty = True
            self._show_findings()
            self.findings.see(str(self.selection))
            self._overlay()
            if not self.scanning:
                self._status()

    def _remove_at(self, event):
        if self.page_bounds is not None and not self.exporting:
            index = self._hit(*self._canvas_xy(event))
            if index is not None:
                self.selection = index
                self.remove_selected()

    def remove_selected(self):
        if self.selection is None or self.exporting:
            return
        del self.marks[self.page][self.selection]
        self.selection = None
        self.dirty = True
        self._show_findings()
        self._overlay()
        if not self.scanning:
            self._status()

    def choose_export(self):
        if self.document is None or self.opening or self.scanning or self.exporting:
            return
        if not any(self.marks) and not messagebox.askyesno(
            TITLE, "На страницах нет выделений. Создать копию без замазывания областей?", parent=self,
        ):
            return
        target = filedialog.asksaveasfilename(
            parent=self, title="Сохранить отдельную копию", defaultextension=".pdf",
            filetypes=[("Документ PDF", "*.pdf")], confirmoverwrite=False,
            initialdir=str(self.document.path.parent), initialfile=f"{self.document.path.stem} — копия.pdf",
        )
        if target:
            self.export_path(Path(target))

    def export_path(self, target):
        self.exporting = True
        self.drag_start = None
        self.canvas.delete("drawing")
        self._controls()
        document = self.document
        areas = [[mark.box for mark in page] for page in self.marks]
        updates = SimpleQueue()

        def poll_progress():
            if not self.exporting:
                return
            while True:
                try:
                    page, total = updates.get_nowait()
                except Empty:
                    break
                self.progress.configure(maximum=total, value=page)
                self.status.configure(text=f"Сохранение копии · страница {page} из {total}")
            if self.exporting:
                self.after(80, poll_progress)

        def done(_):
            self.exporting = self.dirty = False
            self._controls()
            self.status.configure(text="Копия PDF сохранена.")
            messagebox.showinfo(TITLE, f"Копия сохранена.\n\n{target.name}", parent=self)

        def failed(exc):
            self.exporting = False
            self._controls()
            self._status()
            info = ("Файл с таким именем уже существует. Выберите новое имя." if isinstance(exc, FileExistsError)
                    else "Не удалось сохранить копию. Проверьте доступ к папке и свободное место.")
            messagebox.showerror(TITLE, info, parent=self)

        self.progress.configure(value=0)
        self.status.configure(text="Подготовка копии…")
        self._task(lambda: document.export(target, areas, lambda i, n: updates.put((i, n))), done, failed)
        self.after(80, poll_progress)

    def attempt_close(self):
        if self.opening or self.exporting:
            return
        if self.dirty and not messagebox.askyesno(TITLE, "Закрыть документ с несохранёнными выделениями?", parent=self):
            return
        if self.document is not None:
            self.worker.submit(self.document.close)
        self.worker.shutdown(wait=False)
        self.destroy()
