import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk
from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD

from .batch_view import BatchView
from .detect import Mark
from .editor_tools import EditorTools
from .review import ReviewQueue, TITLE, FORMATS
from .geometry import Box

INK = "#162a35"
MUTED = "#4d6570"
TEAL = "#00665c"
BORDER = "#d6e0e2"
PAPER = "#ffffff"
BACK = "#eef3f3"
DESK = "#dfe8e9"


class App(ReviewQueue, EditorTools, BatchView, TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title(TITLE)
        width = min(1320, self.winfo_screenwidth() - 34)
        height = min(790, self.winfo_screenheight() - 93)
        self.geometry(f"{width}x{height}")
        self.minsize(930, 565)
        self.configure(background=BACK)
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="document")
        self._init_queue()
        self.mode_is_batch = False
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
        style.configure("Treeview", background=PAPER, fieldbackground=PAPER, rowheight=max(23, round(18 * float(self.tk.call("tk", "scaling")))), borderwidth=0)
        style.map("Treeview", background=[("selected", "#d0eeea")], foreground=[("selected", INK)])
        style.configure("Treeview.Heading", padding=(7, 7), background=BACK, bordercolor=BORDER)
        style.configure("TProgressbar", background=TEAL, troughcolor=BACK, bordercolor=BORDER)

    @staticmethod
    def _label(parent, text="", *, bg=PAPER, fg=INK, size=10, bold=False, **kwargs):
        weight = "bold" if bold else "normal"
        return tk.Label(parent, text=text, bg=bg, fg=fg, font=("Segoe UI", size, weight), **kwargs)

    def _layout(self):
        header = tk.Frame(self, bg=PAPER, padx=14, pady=8)
        header.pack(fill="x")
        top = tk.Frame(header, bg=PAPER)
        top.pack(fill="x")
        self._label(top, TITLE, size=17, bold=True).pack(side="left")
        self.batch_button = ttk.Button(top, text="Пакетный экспорт…", command=self.choose_batch)
        self.batch_button.pack(side="right")
        ttk.Button(top, text="Добавить папку…", command=self.choose_directory).pack(side="right", padx=(0, 6))
        self.open_button = ttk.Button(top, text="Добавить файлы…", command=self.choose_file)
        self.open_button.pack(side="right", padx=(0, 6))

        actions = tk.Frame(header, bg=PAPER)
        actions.pack(fill="x", pady=(6, 0))
        self.individual_actions = ttk.Frame(actions)
        self.individual_actions.pack(side="right")
        self.action_bar = actions
        self.export_button = ttk.Button(self.individual_actions, text="Экспорт очищенной копии",
                                        style="Primary.TButton", command=self.choose_export)
        self.export_button.pack(side="right")
        self.format_box = ttk.Combobox(self.individual_actions, values=tuple(FORMATS), textvariable=self.format_var,
                                       state="readonly", width=13, exportselection=False)
        self.format_box.pack(side="right", padx=(6, 8))
        self.format_box.bind("<<ComboboxSelected>>", self._format_changed)
        self._label(self.individual_actions, "Формат", fg=MUTED).pack(side="right")
        self.editor_mode_button = ttk.Button(actions, text="Редактор", command=lambda: self._mode(False), state="disabled")
        self.editor_mode_button.pack(side="left")
        self.batch_mode_button = ttk.Button(actions, text="Пакетная обработка", command=lambda: self._mode(True))
        self.batch_mode_button.pack(side="left", padx=(6, 8))
        self.filename = self._label(actions, "Документы не добавлены", fg=MUTED, anchor="w", width=1)
        self.filename.pack(side="left", fill="x", expand=True, padx=(0, 8))

        body = self.editor = tk.Frame(self, bg=BACK, padx=10, pady=8)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=PAPER, width=260, highlightbackground=BORDER, highlightthickness=1)
        left.grid(row=0, column=0, sticky="ns")
        left.pack_propagate(False)
        self._label(left, "Документы", size=11, bold=True, padx=9, pady=6).pack(anchor="w")
        self.review_count = self._label(left, "Файлы появятся здесь.", fg=MUTED, padx=9,
                                        justify="left", anchor="w", wraplength=236)
        self.review_count.pack(fill="x")
        files_panel = tk.Frame(left, bg=PAPER)
        files_panel.pack(fill="both", expand=True, padx=(6, 4), pady=(4, 0))
        self.files = ttk.Treeview(files_panel, columns=("name", "state"), show="headings", selectmode="browse", height=5)
        self.files.heading("name", text="Файл", anchor="w")
        self.files.heading("state", text="Статус", anchor="w")
        self.files.column("name", width=143, minwidth=70, stretch=True)
        self.files.column("state", width=93, minwidth=92, stretch=False)
        self.files.pack(side="left", fill="both", expand=True)
        file_scroll = ttk.Scrollbar(files_panel, orient="vertical", command=self.files.yview)
        file_scroll.pack(side="right", fill="y")
        self.files.configure(yscrollcommand=file_scroll.set)
        self.files.bind("<<TreeviewSelect>>", self._file_selected)
        self.page_section_title = self._label(left, "Страницы", size=11, bold=True, padx=9, pady=6)
        self.page_section_title.pack(anchor="w")
        page_panel = tk.Frame(left, bg=PAPER)
        page_panel.pack(fill="both", expand=True, padx=(6, 4), pady=(0, 6))
        self.pages = ttk.Treeview(page_panel, columns=("state",), show="tree", selectmode="browse", height=4)
        self.pages.column("#0", width=132, minwidth=76, stretch=True)
        self.pages.column("state", width=96, minwidth=92, stretch=False)
        self.pages.pack(side="left", fill="both", expand=True)
        scroll_pages = ttk.Scrollbar(page_panel, orient="vertical", command=self.pages.yview)
        scroll_pages.pack(side="right", fill="y")
        self.pages.configure(yscrollcommand=scroll_pages.set)
        self.pages.bind("<<TreeviewSelect>>", self._page_selected)

        center = tk.Frame(body, bg=PAPER, highlightbackground=BORDER, highlightthickness=1)
        center.grid(row=0, column=1, padx=8, sticky="nsew")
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
        for widget in (self, self.canvas, self.files, self.pages):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._drop)

        right = tk.Frame(body, width=296, bg=PAPER, highlightbackground=BORDER, highlightthickness=1)
        right.grid(row=0, column=2, sticky="ns")
        right.pack_propagate(False)
        self._label(right, "Найденные данные", size=11, bold=True, padx=9, pady=6).pack(anchor="w")
        self.findings_info = self._label(right, "Откройте документ для поиска.", fg=MUTED,
                                         anchor="w", justify="left", wraplength=273, padx=9)
        self.findings_info.pack(fill="x", pady=(0, 5))
        findings_panel = tk.Frame(right, bg=PAPER)
        findings_panel.pack(fill="both", expand=True, padx=(8, 4))
        self.findings = ttk.Treeview(findings_panel, columns=("kind", "value"), show="headings", selectmode="browse", height=3)
        self.findings.heading("kind", text="Тип", anchor="w")
        self.findings.heading("value", text="Значение", anchor="w")
        self.findings.column("kind", width=96, minwidth=84, stretch=False)
        self.findings.column("value", width=174, minwidth=100, stretch=True)
        self.findings.pack(side="left", fill="both", expand=True)
        scroll_findings = ttk.Scrollbar(findings_panel, orient="vertical", command=self.findings.yview)
        scroll_findings.pack(side="right", fill="y")
        self.findings.configure(yscrollcommand=scroll_findings.set)
        self.findings.bind("<<TreeviewSelect>>", self._mark_selected)
        self.findings.bind("<Double-1>", lambda _: self._show_mark())
        self.findings.bind("<Delete>", lambda _: self.remove_selected())
        buttons = tk.Frame(right, bg=PAPER)
        buttons.pack(fill="x", padx=8, pady=(6, 5))
        self.goto_button = ttk.Button(buttons, text="К месту", command=self._show_mark)
        self.goto_button.pack(side="left")
        self.remove_button = ttk.Button(buttons, text="Снять отметку", command=self.remove_selected)
        self.remove_button.pack(side="left", padx=(5, 0))
        tools = tk.Frame(right, bg=PAPER)
        tools.pack(fill="x", padx=8, pady=(0, 4))
        self.undo_button = ttk.Button(tools, text="Отменить правку", command=self.undo_mark)
        self.undo_button.pack(side="left")
        self.profile_button = ttk.Button(tools, text="Профиль замены…", command=self.choose_profile)
        self.profile_button.pack(side="right")
        self.change_panel = tk.Frame(right, bg=PAPER)
        self.change_note = self._label(self.change_panel, "", fg=MUTED, justify="left", anchor="w", wraplength=265)
        self.change_note.pack(fill="x")
        self.change_button = ttk.Button(self.change_panel, text="Изменить замену…", command=self.change_mark)
        self.change_button.pack(fill="x", pady=(3, 0))
        self._label(right, "Выделите область мышью, чтобы добавить отметку.",
                    fg=MUTED, anchor="w", justify="left", wraplength=270, padx=9).pack(fill="x", pady=(0, 5))
        self.review_button = ttk.Button(right, text="Подтвердить проверку", command=self.confirm_review)
        self.review_button.pack(fill="x", padx=8, pady=(0, 8))
        self._build_batch(self)
        self.batch_view.drop_target_register(DND_FILES)
        self.batch_view.dnd_bind("<<Drop>>", self._drop)
        footer = self.footer = tk.Frame(self, bg=PAPER, padx=12, pady=5)
        footer.pack(fill="x")
        status_bar = tk.Frame(footer, bg=PAPER)
        status_bar.pack(fill="x")
        self.status = self._label(status_bar, "Перетащите файлы или ZIP в окно.", anchor="w", width=1)
        self.status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(status_bar, length=110)
        self.progress.pack(side="right")
        self.format_note = self._label(footer, "", fg=MUTED, anchor="w", justify="left", width=1, wraplength=890)
        self.format_note.pack(fill="x")
        self.format_note.bind("<Configure>", lambda e: self.format_note.configure(wraplength=max(1, e.width - 6)))
        self.bind("<Control-o>", lambda _: self.choose_file())
        self.bind("<Control-z>", lambda _: self.undo_mark())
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

    def _drop(self, event):
        try:
            files = self.tk.splitlist(event.data)
        except tk.TclError:
            return REFUSE_DROP
        if not files or self.opening or self.exporting:
            return REFUSE_DROP
        self.after_idle(self.import_paths, tuple(map(Path, files)))
        return COPY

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
        if self.document is None or self.rendering or self.preview_image is not None:
            return
        self.rendering = True
        index = self.page
        document = self.document

        def done(image):
            self.rendering = False
            if document != self.document or index != self.page:
                if image is not None:
                    image.close()
                self._request_preview()
                return
            self.preview_image = image
            self.preview_page = index
            self._draw()
            if image is None:
                self.current.bad_preview.add(index)
                self.current.ready = self.current.saved = False
                self.canvas.itemconfigure("placeholder", text="Предпросмотр этой страницы недоступен.")
                self._update_page(index)
                self._update_row(self.active)
                self._status()
            self._controls()

        self._task(lambda: document.preview(index), done, lambda _: done(None))

    def _show_findings(self):
        self.findings.delete(*self.findings.get_children())
        if self.document is None:
            self.findings_info.configure(text=(self.current.reason or "Чтение документа…") if self.current
                                         else "Добавьте документ для поиска.")
            self._controls()
            return
        warning = self.scan_warnings[self.page]
        marks = self.marks[self.page]
        if warning is None:
            info = "Ожидает автоматического поиска."
        elif warning:
            info = warning
        elif self.current.phase == "Требует внимания" and self.current.detail.startswith(("В копии", "Повторный", "В PDF", "В книге")):
            info = self.current.detail
        elif self.current.auto_counts[self.page] == 0:
            info = "Автоматически ничего не найдено. Проверь документ вручную."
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
        self.page_label.configure(text=(self.current.labels[self.page] if self.current.labels
                                       else f"Страница {self.page + 1} из {self.document.pages}")
                                  if self.document else "Предпросмотр")
        if self.preview_image is None:
            self.canvas.configure(scrollregion=(0, 0, width, height))
            if self.current:
                title = "Документ пропущен" if self.current.reason else "Загрузка страницы…"
            else:
                title = "Перетащи файлы или ZIP"
                if width > 100 and height > 100:
                    self.canvas.create_rectangle(24, 24, width-24, height-24, dash=(5, 5),
                                                 outline="#729590", width=2, fill="#edf6f4")
            self.canvas.create_text(width / 2, height / 2 - 12, text=title, fill=INK,
                                    font=("Segoe UI", 16, "bold"), tags="placeholder")
            if self.current is None:
                self.canvas.create_text(width / 2, height / 2 + 22, text="PDF, DOCX, XLSX, PNG, JPEG",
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
            if self.current.editable and hasattr(self.document, "manual_marks"):
                additions = self.document.manual_marks(self.page, box)
            else:
                additions = [Mark("Вручную", "Область на странице", box)]
            if not additions:
                self.status.configure(text="Выделение не захватывает редактируемое содержимое.")
                return
            self._remember()
            for item in additions:
                if item.target is not None:
                    key = item.target[:-2]
                    left, right = item.target[-2:]
                    self.marks[self.page][:] = [mark for mark in self.marks[self.page]
                        if mark.target is None or mark.target[:-2] != key
                        or mark.target[-1] <= left or mark.target[-2] >= right]
            self.marks[self.page].extend(additions)
            self.selection = len(self.marks[self.page]) - 1
            self._edited()
            self._show_findings()
            self.findings.see(str(self.selection))
            self._overlay()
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
        self._remember()
        del self.marks[self.page][self.selection]
        self.selection = None
        self._edited()
        self._show_findings()
        self._overlay()
        self._status()

    def _show_mark(self):
        if self.selection is None or self.page_bounds is None:
            return
        box = self.marks[self.page][self.selection].box
        left, top, width, height = self.page_bounds
        region_w = max(self.canvas.winfo_width(), left + width + 20)
        region_h = max(self.canvas.winfo_height(), top + height + 20)
        self.canvas.xview_moveto((left + width * (box.left + box.right) / 2 - self.canvas.winfo_width() / 2) / region_w)
        self.canvas.yview_moveto((top + height * (box.top + box.bottom) / 2 - self.canvas.winfo_height() / 2) / region_h)
