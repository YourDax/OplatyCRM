import re
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk


class EditDialog(simpledialog.Dialog):
    def __init__(self, parent, title, *, theme):
        self.theme = theme
        super().__init__(parent, title)

    def paint_body(self, frame):
        self.theme.paint(self, bg="surface")
        self.theme.paint(frame, bg="surface")

    def buttons(self, label):
        bar = ttk.Frame(self, padding=8)
        ttk.Button(bar, text=label, style="Accent.TButton", command=self.ok).pack(side="left")
        ttk.Button(bar, text="Отмена", command=self.cancel).pack(side="right")
        bar.pack(fill="x")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)


class DealLinkDialog(EditDialog):
    def body(self, frame):
        self.paint_body(frame)
        ttk.Label(frame, text="Введите ссылку на сделку или её ID.").pack(anchor="w", pady=6)
        self.entry = ttk.Entry(frame, width=48)
        self.entry.pack(fill="x", pady=(0, 6))
        return self.entry

    def buttonbox(self):
        self.buttons("Применить")

    def apply(self):
        self.result = self.entry.get()


class PaymentDialog(EditDialog):
    def __init__(self, parent, payment=None, *, theme):
        self.payment = payment
        super().__init__(parent, "Изменить оплату" if payment else "Добавить оплату", theme=theme)

    def body(self, frame):
        self.paint_body(frame)
        payment = self.payment
        self.entries = []
        fields = (
            ("Имя", payment.name if payment else ""),
            ("Сумма, ₽", str(payment.amount) if payment else ""),
            ("Позиций в заказе", str(payment.quantity or "") if payment else "1"),
        )
        for index, (label, value) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=index, column=0, sticky="w", padx=8, pady=5)
            entry = ttk.Entry(frame, width=30)
            entry.grid(row=index, column=1, padx=8, pady=5)
            entry.insert(0, value)
            self.entries.append(entry)
        return self.entries[0]

    def buttonbox(self):
        self.buttons("Сохранить")

    def validate(self):
        name, amount, quantity = (entry.get().strip() for entry in self.entries)
        amount = re.sub(r"[\s₽]", "", amount)
        if not name or not re.fullmatch(r"[0-9]{1,10}", amount) or int(amount) < 1:
            messagebox.showerror("Проверьте оплату", "Укажите имя и положительную сумму в целых рублях.", parent=self)
            return False
        if quantity and (not re.fullmatch(r"[0-9]{1,8}", quantity) or int(quantity) < 1):
            messagebox.showerror("Проверьте оплату", "Укажите положительное число позиций или оставьте поле пустым.",
                                 parent=self)
            return False
        self.result = (name, int(amount), int(quantity) if quantity else None)
        return True


class SchoolAliasDialog(EditDialog):
    def __init__(self, parent, school, alias, save, *, theme):
        self.school = school
        self.alias = alias
        self.save = save
        super().__init__(parent, "Редактировать сокращение" if school else "Добавить сокращение", theme=theme)

    def body(self, frame):
        self.paint_body(frame)
        self.entries = []
        for row, (label, value) in enumerate((("Название школы", self.school), ("Сокращение", self.alias))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=5)
            entry = ttk.Entry(frame, width=48)
            entry.grid(row=row, column=1, padx=8, pady=5)
            entry.insert(0, value)
            self.entries.append(entry)
        return self.entries[1 if self.school else 0]

    def buttonbox(self):
        self.buttons("Сохранить")

    def validate(self):
        school, alias = (" ".join(entry.get().split()) for entry in self.entries)
        if not school or not alias:
            messagebox.showerror("Сокращения школ", "Заполните название школы и сокращение.", parent=self)
            return False
        if not self.save(school, alias, self):
            return False
        self.result = school
        return True


class ListDialog(EditDialog):
    def __init__(self, parent, title, text, *, theme, can_reset=False, parser=None, hint=None):
        self.text = text
        self.can_reset = can_reset
        self.parser = parser
        self.hint = hint or "Вставьте список целиком. Поддерживаются строки с нумерацией."
        super().__init__(parent, title, theme=theme)

    def body(self, frame):
        self.paint_body(frame)
        ttk.Label(frame, text=self.hint, wraplength=430).pack(anchor="w", pady=(0, 5))
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        self.editor = tk.Text(frame, width=55, height=15, wrap="word", undo=True, yscrollcommand=scroll.set)
        self.theme.paint(self.editor, bg="surface", fg="text", insertbackground="text",
                         selectbackground="selection", selectforeground="title",
                         highlightbackground="border", highlightcolor="accent")
        self.editor.pack(side="left", fill="both", expand=True)
        self.editor.insert("1.0", self.text)
        self.editor.bind("<Control-KeyPress-a>", self.select_all)
        scroll.configure(command=self.editor.yview)
        return self.editor

    def buttonbox(self):
        bar = ttk.Frame(self, padding=8)
        ttk.Button(bar, text="Применить", style="Accent.TButton", command=self.ok).pack(side="left")
        ttk.Button(bar, text="Вставить из буфера", command=self.paste_list).pack(side="left", padx=6)
        if self.can_reset:
            ttk.Button(bar, text="Восстановить исходное", command=self.reset).pack(side="left", padx=6)
        ttk.Button(bar, text="Отмена", command=self.cancel).pack(side="right")
        bar.pack(fill="x")
        self.bind("<Escape>", self.cancel)

    def select_all(self, _event=None):
        self.editor.tag_add("sel", "1.0", "end-1c")
        return "break"

    def paste_list(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            text = ""
        if not text.strip():
            messagebox.showwarning("Вставка списка", "В буфере обмена нет текста.", parent=self)
            return
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", text)
        self.editor.focus_set()

    def reset(self):
        self.result = (False, "")
        self.cancel()

    def validate(self):
        self.value = self.editor.get("1.0", "end-1c").strip()
        if self.parser is not None:
            try:
                self.value = self.parser(self.value)
            except ValueError as error:
                messagebox.showwarning("Вставка списков", str(error), parent=self)
                return False
        return True

    def apply(self):
        self.result = (True, self.value)
