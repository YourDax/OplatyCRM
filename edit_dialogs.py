import re
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk


class PaymentDialog(simpledialog.Dialog):
    def __init__(self, parent, payment=None):
        self.payment = payment
        super().__init__(parent, "Изменить оплату" if payment else "Добавить оплату")

    def body(self, frame):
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


class SchoolAliasDialog(simpledialog.Dialog):
    def __init__(self, parent, school, alias, save):
        self.school = school
        self.alias = alias
        self.save = save
        super().__init__(parent, "Редактировать сокращение" if school else "Добавить сокращение")

    def body(self, frame):
        self.entries = []
        for row, (label, value) in enumerate((("Название школы", self.school), ("Сокращение", self.alias))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=5)
            entry = ttk.Entry(frame, width=48)
            entry.grid(row=row, column=1, padx=8, pady=5)
            entry.insert(0, value)
            self.entries.append(entry)
        return self.entries[1 if self.school else 0]

    def buttonbox(self):
        bar = ttk.Frame(self, padding=8)
        ttk.Button(bar, text="Сохранить", command=self.ok).pack(side="left")
        ttk.Button(bar, text="Отмена", command=self.cancel).pack(side="right")
        bar.pack(fill="x")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        school, alias = (" ".join(entry.get().split()) for entry in self.entries)
        if not school or not alias:
            messagebox.showerror("Сокращения школ", "Заполните название школы и сокращение.", parent=self)
            return False
        if not self.save(school, alias, self):
            return False
        self.result = school
        return True


class ListDialog(simpledialog.Dialog):
    def __init__(self, parent, title, text, *, raw=False, can_reset=False):
        self.text = text
        self.raw = raw
        self.can_reset = can_reset
        super().__init__(parent, title)

    def body(self, frame):
        if not self.raw:
            ttk.Label(frame, text="Один участник на строку. Можно вставить весь список.").pack(anchor="w", pady=(0, 5))
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        self.editor = tk.Text(frame, width=55, height=15, wrap="word", undo=True, yscrollcommand=scroll.set)
        self.editor.pack(side="left", fill="both", expand=True)
        self.editor.insert("1.0", self.text)
        scroll.configure(command=self.editor.yview)
        return self.editor

    def buttonbox(self):
        bar = ttk.Frame(self, padding=8)
        ttk.Button(bar, text="Применить", command=self.ok).pack(side="left")
        if self.can_reset:
            ttk.Button(bar, text="Восстановить исходное", command=self.reset).pack(side="left", padx=6)
        ttk.Button(bar, text="Отмена", command=self.cancel).pack(side="right")
        bar.pack(fill="x")
        self.bind("<Escape>", self.cancel)

    def reset(self):
        self.result = (False, "")
        self.cancel()

    def apply(self):
        self.result = (True, self.editor.get("1.0", "end-1c").strip())
