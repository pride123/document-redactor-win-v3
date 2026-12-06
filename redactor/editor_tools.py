import tkinter as tk
from dataclasses import replace
from tkinter import simpledialog, ttk, messagebox

from .replacements import PROFILES, effective

TITLE = "Обезличивание документов"


class EditorTools:
    def _replacement_controls(self):
        native = bool(self.current and self.current.editable and
                      self.format_var.get() in ("Word (.docx)", "Excel (.xlsx)"))
        self.profile_button.configure(state="normal" if native and not self.exporting else "disabled")
        self.undo_button.configure(state="normal" if self.current and self.current.undo
                                   and not self.exporting else "disabled")
        editable = native and self.selection is not None and self.preview_image is not None
        if editable:
            mark = self.marks[self.page][self.selection]
            editable = mark.target is not None
        if editable:
            current = self.current
            value = effective(mark, current.profile, current.template)
            original = mark.value.replace("\n", " ")
            new = value.replace("\n", " ")
            self.change_note.configure(text=f"Было: {original[:74]}\nСтанет: {new[:74] or 'пусто'}")
            if not self.change_panel.winfo_manager():
                self.change_panel.pack(fill="x", padx=8, pady=(2, 4), before=self.review_button)
            self.change_button.configure(state="disabled" if self.exporting else "normal")
        else:
            self.change_panel.pack_forget()

    def _remember(self, pages=None):
        current = self.current
        current.undo.append((self.page, {page: self.marks[page].copy() for page in (pages or [self.page])},
                             current.profile, current.template))
        if len(current.undo) > 40:
            current.undo.pop(0)

    def undo_mark(self):
        if not self.current or not self.current.undo or self.exporting:
            return "break"
        page, old, profile, template = self.current.undo.pop()
        self.current.profile, self.current.template = profile, template
        for number, marks in old.items():
            self.marks[number][:] = marks
            self._update_page(number)
        self._edited()
        self._update_page(page)
        self.selection = None
        if self.page != page:
            self.pages.selection_set(str(page))
            self.pages.see(str(page))
            self._page_selected(None)
        self._show_findings()
        self._overlay()
        self._status()
        return "break"

    def change_mark(self):
        if self.selection is None or self.exporting:
            return
        mark = self.marks[self.page][self.selection]
        if mark.target is None:
            return
        current = self.current
        before = mark.value.replace("\n", " ")
        new = simpledialog.askstring("Было → станет", f"Было: {before[:220]}\nЧто записать вместо этого значения?",
                                     initialvalue=effective(mark, current.profile, current.template), parent=self)
        if new is None:
            return
        if len(new) > 1000 or any(ord(char) < 32 for char in new):
            messagebox.showerror(TITLE, "Введите до 1000 символов в одной строке.", parent=self)
            return
        related_pages = [index for index, marks in enumerate(self.marks)
                         if any(item.target == mark.target for item in marks)]
        self._remember(related_pages)
        self.marks[self.page][self.selection] = replace(mark, replacement=new)
        if mark.target:
            for items in self.marks:
                for position, related in enumerate(items):
                    if related.target == mark.target:
                        items[position] = replace(related, replacement=new)
        self._edited()
        self._show_findings()
        self._status()

    def choose_profile(self):
        current = self.current
        if not current or not current.editable or self.exporting:
            return
        dialog = tk.Toplevel(self)
        dialog.title("Профиль замены")
        dialog.transient(self)
        panel = ttk.Frame(dialog, padding=15)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Замены для открытого документа").pack(anchor="w")
        profile = tk.StringVar(value=current.profile)
        ttk.Combobox(panel, values=PROFILES, textvariable=profile, state="readonly").pack(fill="x", pady=8)
        ttk.Label(panel, text="Шаблон меток, например [{тип}]").pack(anchor="w")
        template = tk.StringVar(value=current.template)
        ttk.Entry(panel, textvariable=template, width=38).pack(fill="x", pady=(5, 3))
        ttk.Label(panel, text="Например, {тип} заменится на ИНН. Введённые вручную замены сохраняются.",
                  wraplength=350).pack(anchor="w")

        def apply():
            selected = template.get()
            if not selected or len(selected) > 150 or any(ord(char) < 32 for char in selected):
                messagebox.showerror(TITLE, "Введите шаблон длиной от 1 до 150 символов.", parent=dialog)
                return
            if current.profile != profile.get() or current.template != selected:
                self._remember()
                current.profile, current.template = profile.get(), selected
                self._edited()
                self._show_findings()
                self._status()
            dialog.destroy()

        ttk.Button(panel, text="Применить профиль", command=apply).pack(anchor="e", pady=(10, 0))
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self._place_dialog(dialog)
        dialog.grab_set()
