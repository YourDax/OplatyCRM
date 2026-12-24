import re
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QVBoxLayout,
)

from crm_order import DEBT_HEADING, parse_pasted_people
from reconciliation import (
    EMPTY_DEBT, RETAINED_ROWS, Deal, class_key, class_reconciliation, match_payment, normalize, roster_key,
)


class QtEditing:
    def dialog_buttons(self, dialog, layout):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return buttons

    def payment_key(self):
        school, group = self.current_class
        return self.current_mode, self.period, school.name, group.label

    def selected_payment(self):
        index = self.payment_table.currentIndex()
        return self.payments.rows[index.row()] if index.isValid() else None

    def edit_payment(self, *, add=False):
        if self.current_class is None:
            return
        original = None if add else self.selected_payment()
        if original is None and not add:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Добавить оплату" if add else "Изменить оплату")
        layout = QFormLayout(dialog)
        name = QLineEdit(original.name if original else "")
        amount = QLineEdit(str(original.amount) if original else "")
        quantity = QLineEdit(str(original.quantity) if original and original.quantity is not None else "")
        for label, field in (("Имя участника", name), ("Оплата, ₽", amount), ("Позиций", quantity)):
            layout.addRow(label, field)
        payment_date = None
        if self.period.payment_date_format and (add or original.order_id.startswith("manual-")):
            day = original.day if original and original.day else self.period.end
            payment_date = QDateEdit(QDate(day))
            payment_date.setDisplayFormat("dd.MM.yyyy")
            payment_date.setCalendarPopup(True)
            payment_date.setDateRange(QDate(self.period.start), QDate(self.period.end))
            layout.addRow("Дата оплаты", payment_date)

        def save():
            person = name.text().strip()
            rubles = re.sub(r"[\s₽]", "", amount.text())
            items = quantity.text().strip()
            if not person or not re.fullmatch(r"[0-9]{1,10}", rubles) or int(rubles) < 1:
                QMessageBox.warning(dialog, "Проверьте оплату", "Укажите имя и положительную сумму в целых рублях.")
                return
            positions = None
            if items:
                if not re.fullmatch(r"[0-9]{1,8}(?:[.,][0-9]{1,8})?", items):
                    QMessageBox.warning(dialog, "Проверьте оплату", "Укажите положительное число позиций или оставьте поле пустым.")
                    return
                count = Decimal(items.replace(",", "."))
                if count <= 0:
                    QMessageBox.warning(dialog, "Проверьте оплату", "Число позиций должно быть больше нуля.")
                    return
                positions = int(count) if count == count.to_integral_value() else count
            school, group = self.current_class
            values = dict(name=person, amount=int(rubles), quantity=positions)
            if payment_date is not None:
                values["day"] = payment_date.date().toPython()
            self.checkpoint()
            if add:
                values.setdefault("day", self.period.start)
                base_school = next(item for item in self.base_report.schools if item.name == school.name)
                template = next(item for item in base_school.classes if item.label == group.label).payments[0]
                payments = (*group.payments, replace(template, **values, order_id=f"manual-{uuid4().hex}",
                                                       payment_date_export=False))
            else:
                payments = tuple(replace(row, **values) if row.order_id == original.order_id else row
                                 for row in group.payments)
                self.forget_confirmation(original.order_id)
            self.payment_edits[self.payment_key()] = payments
            dialog.accept()

        self.dialog_buttons(dialog, layout).accepted.connect(save)
        if dialog.exec():
            self.refresh(preserve_crm=True)

    def delete_payment(self):
        payment = self.selected_payment()
        if self.current_class is None or payment is None:
            return
        _, group = self.current_class
        self.checkpoint()
        self.payment_edits[self.payment_key()] = tuple(p for p in group.payments if p.order_id != payment.order_id)
        self.forget_confirmation(payment.order_id)
        self.refresh(preserve_crm=True)

    def reset_payments(self):
        if self.current_class is not None:
            self.checkpoint()
            self.payment_edits.pop(self.payment_key(), None)
            self.refresh(preserve_crm=True)

    def forget_confirmation(self, order_id):
        self.confirmed = {key: value for key, value in self.confirmed.items() if key[0] != order_id}

    def list_key(self, deal=None):
        if deal and deal.deal_id:
            return self.current_mode, self.period, "deal", deal.deal_id
        school, group = self.current_class
        return self.current_mode, self.period, "class", roster_key(school.name, group.label)

    def edit_roster(self, section):
        if self.current_class is None:
            return
        deal = self.class_view.deal if self.class_view else None
        key = self.list_key(deal)
        grade = class_key(self.current_class[1].label)
        titles = {"paste_order": "Вставить список на заказ", "debt": "Вставить должников", "order": "Список на заказ",
                  "raw": "Долг из amoCRM", "result": "Должники после сверки"}
        edit_section = {"paste_order": "order", "debt": "raw"}.get(section, section)
        edit_key = key, edit_section
        text = self.rosters[0].toPlainText() if section == "order" else ""
        if section == "raw":
            text = self.rosters[1].toPlainText()
        elif section == "result" and self.class_view:
            text = "\n".join(self.class_view.debtors)
        dialog = QDialog(self)
        dialog.setWindowTitle(titles[section])
        dialog.resize(640, 430)
        layout = QVBoxLayout(dialog)
        if section == "paste_order":
            layout.addWidget(QLabel("Вставьте участников заказа, по одному на строку."))
        elif section in ("debt", "raw"):
            layout.addWidget(QLabel("Вставьте по одному должнику на строку или напишите «Долг: нет»."))
        editor = QPlainTextEdit(text)
        layout.addWidget(editor)

        def clear_result():
            if edit_section == "raw" or (edit_section == "order" and (deal is None or deal.source != "Долг")):
                self.roster_edits.pop((key, "result"), None)

        def save():
            raw = editor.toPlainText().strip()
            parsed = parse_pasted_people(raw, grade=grade)
            if edit_section == "order":
                if not parsed.people:
                    QMessageBox.warning(dialog, "Список на заказ", "Вставьте имена участников заказа.")
                    return
                self.checkpoint()
                self.roster_edits[edit_key] = parsed
            elif edit_section == "raw":
                if not parsed.people and normalize(DEBT_HEADING.sub("", raw, count=1)).strip(" .") not in EMPTY_DEBT:
                    QMessageBox.warning(dialog, "Должники", "Вставьте имена должников или напишите «Долг: нет».")
                    return
                self.checkpoint()
                self.roster_edits[edit_key] = parsed
            else:
                credited = frozenset(normalize(person) for person in self.class_view.credited) if self.class_view else frozenset()
                self.checkpoint()
                self.roster_edits[edit_key] = parsed.people, credited
            clear_result()
            dialog.accept()

        def restore():
            self.checkpoint()
            self.roster_edits.pop(edit_key, None)
            clear_result()
            dialog.accept()

        buttons = self.dialog_buttons(dialog, layout)
        buttons.accepted.connect(save)
        if edit_key in self.roster_edits:
            reset = buttons.addButton("Восстановить", QDialogButtonBox.ButtonRole.ResetRole)
            reset.clicked.connect(restore)
        if dialog.exec():
            self.refresh_roster_view()

    def refresh_roster_view(self):
        self.recompute_crm()
        self.rebuild_flags()
        self.apply_filters()

    def apply_roster_edits(self, deal, key):
        order = self.roster_edits.get((key, "order"))
        raw = self.roster_edits.get((key, "raw"))
        if order is not None:
            issue = f"{RETAINED_ROWS} — {order.unrecognized} (Список на заказ)" if order.unrecognized else ""
            deal = replace(deal, order_people=order.people, order_issue=issue)
            if deal.source != "Долг":
                deal = replace(deal, source="Список на заказ", people=order.people, list_issue=issue)
        if raw is not None:
            issue = f"{RETAINED_ROWS} — {raw.unrecognized} (Долг)" if raw.unrecognized else ""
            deal = replace(deal, source="Долг", people=raw.people, list_issue=issue)
        return deal

    def class_result(self, group, matched_rows, *, local_key=None):
        deals = {row.deal.deal_id for row in matched_rows if row.deal is not None}
        deal = next((row.deal for row in matched_rows if row.deal is not None), None) if len(deals) == 1 else None
        key = local_key or self.list_key(deal)
        if deal is None and any((key, section) in self.roster_edits for section in ("order", "raw")):
            deal = self.apply_roster_edits(Deal("", group.label, "", class_key(group.label), "", ()), key)
            matched_rows = tuple(match_payment(payment, (deal,)) for payment in group.payments)
        if deal is None:
            return None, matched_rows
        # A single CRM debt note may cover both 3б and 3б/2 in the export.
        debt_rows = matched_rows
        if deal.deal_id and self.comparison:
            debt_rows = self.comparison.rows_by_deal[deal.deal_id] + tuple(
                row for row in matched_rows if not row.deal)
        view = class_reconciliation(debt_rows, deal, mode=self.current_mode, tariffs=self.report.tariffs)
        manual = self.roster_edits.get((key, "result"))
        if manual is not None:
            names, previous_credits = manual
            new_credits = {normalize(person) for person in view.credited} - previous_credits
            view = replace(view, debtors=tuple(person for person in names if normalize(person) not in new_credits),
                           can_copy=True)
        return view, matched_rows

    def remove_debtors(self):
        if self.class_view is None:
            return
        deleted = {index.row() for index in self.debt_table.selectionModel().selectedRows()}
        if deleted:
            names = tuple(person for index, person in enumerate(self.class_view.debtors) if index not in deleted)
            credited = frozenset(normalize(person) for person in self.class_view.credited)
            self.checkpoint()
            self.roster_edits[self.list_key(self.class_view.deal), "result"] = names, credited
            self.refresh_roster_view()
