import tkinter as tk
from tkinter import ttk

from .jobs import Stopped


class BatchView:
    def _build_batch(self, parent):
        self.batch_view = ttk.Frame(parent, padding=(12, 10))
        panel = self.batch_view
        actions = ttk.Frame(panel)
        actions.pack(fill="x")
        self.batch_filter = tk.BooleanVar(value=False)
        ttk.Checkbutton(actions, text="Требует внимания", variable=self.batch_filter,
                        command=self._batch_refresh).pack(side="left", padx=(0, 12))
        self.pause_button = ttk.Button(actions, text="Приостановить", command=self._pause)
        self.pause_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="Отменить обработку", command=self._cancel)
        self.stop_button.pack(side="left", padx=5)
        self.retry_button = ttk.Button(actions, text="Повторить сбойные", command=self._retry)
        self.retry_button.pack(side="left")
        self.all_button = ttk.Button(actions, text="Вся очередь", command=self._all_jobs)
        self.all_button.pack(side="left", padx=5)
        self.pack_button = ttk.Button(actions, text="Экспорт пакета…", style="Primary.TButton",
                                     command=self.choose_batch)
        self.pack_button.pack(side="right")
        table = ttk.Frame(panel)
        table.pack(fill="both", expand=True, pady=9)
        self.batch_table = ttk.Treeview(table, show="headings", selectmode="browse",
                                        columns=("num", "file", "stage", "info"))
        headers = (("num", "№", 54), ("file", "Импортированный файл", 350),
                   ("stage", "Статус", 170), ("info", "Прогресс или причина", 450))
        for key, title, size in headers:
            self.batch_table.heading(key, text=title, anchor="w")
            self.batch_table.column(key, width=size, minwidth=40, stretch=key in ("file", "info"))
        self.batch_table.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(table, orient="vertical", command=self.batch_table.yview)
        bar.pack(side="right", fill="y")
        self.batch_table.configure(yscrollcommand=bar.set)
        self.batch_table.bind("<Double-1>", self._batch_open)
        self.batch_table.bind("<Return>", self._batch_open)
        bottom = ttk.Frame(panel)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Открыть в редакторе", command=self._batch_open).pack(side="right")
        self.batch_status = ttk.Label(bottom, text="")
        self.batch_status.pack(side="left")

    def _mode(self, batch):
        self.mode_is_batch = batch
        self.batch_mode_button.configure(state="disabled" if batch else "normal")
        self.editor_mode_button.configure(state="normal" if batch else "disabled")
        if batch:
            self.individual_actions.pack_forget()
            self.editor.pack_forget()
            self.batch_view.pack(fill="both", expand=True, before=self.footer)
            self._batch_refresh()
        else:
            self.individual_actions.pack(side="right", before=self.filename)
            self.batch_view.pack_forget()
            self.editor.pack(fill="both", expand=True, before=self.footer)
        self._controls()

    def _batch_status_for(self, row):
        if row.reason:
            return "Ошибка" if row.phase == "Ошибка" else "Требует внимания"
        return row.phase

    def _batch_row(self, index):
        row = self.reviews[index]
        status = self._batch_status_for(row)
        key = str(index)
        visible = not self.batch_filter.get() or status in ("Требует внимания", "Ошибка")
        if not visible:
            if self.batch_table.exists(key):
                self.batch_table.delete(key)
            return
        values = (index + 1, row.source.name, status, row.reason or row.detail)
        if self.batch_table.exists(key):
            self.batch_table.item(key, values=values)
        else:
            self.batch_table.insert("", "end", iid=key, values=values)

    def _batch_refresh(self):
        selected = self.batch_table.selection()
        self.batch_table.delete(*self.batch_table.get_children())
        for index in range(len(self.reviews)):
            self._batch_row(index)
        if selected and self.batch_table.exists(selected[0]):
            self.batch_table.selection_set(selected[0])

    def _batch_open(self, _=None):
        selected = self.batch_table.selection()
        if selected and not self.exporting:
            index = int(selected[0])
            if index != self.active:
                self._activate(index)
            self._mode(False)
        return "break"

    def _batch_controls(self):
        active = self.scanning or self.run_control is not None
        pending = self.scan_cancel and bool(self.pending)
        pause = self.scan_pause or pending or (self.run_control and self.run_control.paused)
        self.pause_button.configure(state="normal" if active or pending else "disabled",
                                    text="Продолжить" if pause else "Приостановить")
        self.stop_button.configure(state="normal" if active else "disabled")
        failed = any(row.phase == "Ошибка" for row in self.reviews)
        self.retry_button.configure(state="normal" if failed and not self.exporting else "disabled")
        self.all_button.configure(state="normal" if self.retry_indices and not self.exporting else "disabled")
        ready = sum(row.ready and not row.incomplete and not row.reason for row in self.reviews)
        self.pack_button.configure(state="normal" if (ready or any(row.auto_candidate for row in self.reviews)) and not self.exporting else "disabled")
        total = len(self.reviews)
        ready = sum(row.phase == "Готово" for row in self.reviews)
        processed = sum(row.scanned or bool(row.reason) for row in self.reviews)
        scope = f" Повтор экспорта: {len(self.retry_indices)}." if self.retry_indices else ""
        self.batch_status.configure(text=f"Разобрано файлов: {processed} из {total}. Готово к экспорту: {ready}." + scope)

    def _pause(self):
        if self.run_control:
            self.run_control.toggle()
        elif self.scan_cancel:
            self.scan_cancel = self.scan_pause = False
            if not self.scanning:
                self._next_import()
        elif self.scanning:
            self.scan_pause = not self.scan_pause
            if not self.scan_pause and self.scan_next_page:
                value, self.scan_next_page = self.scan_next_page, None
                self._scan_next(*value)
        self._controls()

    def _cancel(self):
        if self.run_control:
            self.run_control.cancel()
            self.status.configure(text="Отмена на ближайшей границе страницы или файла…")
        elif self.scanning:
            self.scan_cancel = True
            self.scan_pause = False
            if self.scan_next_page:
                value, self.scan_next_page = self.scan_next_page, None
                self._scan_next(*value)
        self._controls()

    def _all_jobs(self):
        self.retry_indices.clear()
        self._controls()

    def _retry(self):
        if self.exporting:
            return
        for index, row in enumerate(self.reviews):
            if row.phase == "Ошибка" and not row.source.reason:
                if row.failed_export:
                    self.retry_indices.add(index)
                    row.phase = "Готово"
                    row.detail = "Можно повторить экспорт."
                    self._update_row(index)
                    continue
                row.reason = row.detail = ""
                row.phase = "В очереди"
                row.ready = row.saved = False
                row.bad_preview.clear()
                self.pending.append(index)
                self._update_row(index)
        self.scan_cancel = self.scan_pause = False
        if not self.scanning:
            self._next_import()
        self._controls()

    def _batch_event(self, index, state, step, total, detail):
        self.batch_feedback.put((index, state, step, total, detail))

    def _read_batch_events(self):
        while not self.batch_feedback.empty():
            index, state, step, total, reason = self.batch_feedback.get_nowait()
            row = self.reviews[index - 1]
            row.phase = state
            row.failed_export = state == "Ошибка"
            self.progress.configure(maximum=max(1, len(self.reviews)), value=index-1)
            row.detail = reason or (f"Страница {step} из {total}" if total else "")
            if state == "Требует внимания":
                row.ready = False
                row.verification_failed = True
            self._update_row(index - 1, summary=False)
