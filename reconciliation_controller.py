from dataclasses import replace
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHeaderView,
    QHBoxLayout,
    QMessageBox,
    QInputDialog,
    QLabel,
    QPlainTextEdit,
    QTreeView,
    QVBoxLayout,
)
from payments import ClassPayments, SchoolPayments
from reconciliation import (
    deal_branch,
    load_mappings,
    load_school_aliases,
    mapping_key,
    normalize,
    reconcile,
    save_mappings,
    scoped_keys,
)
from qt_models import ComparisonTable, money


class ReconciliationController:
    def recompute_crm(self):
        self.comparison = None
        if self.reconciliation_snapshot is None:
            return
        crm = self.reconciliation_snapshot.as_crm()
        report = self.report_for_crm(self.crm_excluded)
        aliases, _ = load_school_aliases(self.crm_dir / "school-aliases.json")
        mappings = load_mappings(self.mapping_path())
        if any(key[2] == "class" for key, _section in self.roster_edits):
            original = reconcile(report, crm, mappings, require_saved_mapping=True, school_aliases=aliases)
            by_class = {}
            for row in original.rows:
                if row.deal is not None:
                    by_class.setdefault(mapping_key(row.payment), set()).add(row.deal.deal_id)
            for key, ids in by_class.items():
                if len(ids) != 1:
                    continue
                source = (self.current_mode, self.period, "class", key)
                target = (self.current_mode, self.period, "deal", next(iter(ids)))
                for section in ("order", "raw", "result"):
                    if (source, section) in self.roster_edits:
                        self.roster_edits.setdefault((target, section), self.roster_edits.pop((source, section)))
        crm = replace(crm, deals=tuple(self.apply_roster_edits(deal, self.list_key(deal)) for deal in crm.deals))
        result = reconcile(report, crm, mappings, require_saved_mapping=True, school_aliases=aliases,
                           previous=self.match_cache)
        rows = []
        for row in result.rows:
            person = self.confirmed.get((row.payment.order_id, row.deal.deal_id)) if row.deal else None
            if person and person in row.deal.people:
                status = "Групповой заказ — проверить" if (row.payment.quantity or 0) > 1 else "Подтверждено менеджером"
                row = replace(row, matched_name=person, status=status, detail="Участника выбрал менеджер")
            rows.append(row)
        self.comparison = replace(result, rows=tuple(rows))

    def show_comparison(self):
        if self.comparison is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Сверка с должниками")
        dialog.resize(1070, 520)
        layout = QVBoxLayout(dialog)
        view = QTreeView()
        view.setRootIsDecorated(False)
        date_format = self.period.payment_date_format
        model = ComparisonTable(view, date_format)
        view.setModel(model)
        for column, width in enumerate((220, 180, 90, 230 if date_format else 260, 230)):
            view.setColumnWidth(column, width)
        if date_format:
            view.header().setStretchLastSection(False)
            view.header().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(view)

        def refresh(row=0):
            model.set_rows(self.comparison.rows)
            view.setCurrentIndex(model.index(row, 0))

        scope = QComboBox()
        scope.addItems(("Только эта оплата", "Этот ученик в классе", "Весь класс"))
        scope.setAccessibleName("Область привязки карточки")
        scope.setToolTip("Привязка оплаты имеет приоритет над учеником, а ученика — над классом.")
        self.enable_copy(view)

        def choose_deal(reset=False):
            selected = view.currentIndex()
            if not selected.isValid():
                return
            row = model.rows[selected.row()]
            path = self.mapping_path()
            mappings = load_mappings(path)
            key = scoped_keys(row.payment)[scope.currentIndex()]
            if reset:
                mappings.pop(key, None)
            else:
                deals = self.reconciliation_snapshot.as_crm().deals
                labels = [f"{deal.title} · {deal.deal_id}" for deal in deals]
                if not labels:
                    return
                choice, ok = QInputDialog.getItem(dialog, "Выберите карточку", scope.currentText(), labels, editable=False)
                if not ok:
                    return
                mappings[key] = deals[labels.index(choice)].deal_id
            try:
                save_mappings(path, mappings)
            except OSError as error:
                QMessageBox.warning(dialog, "Сверка", str(error))
                return
            self.recompute_crm()
            refresh(selected.row())

        def choose_person():
            selected = view.currentIndex()
            if not selected.isValid():
                return
            row = model.rows[selected.row()]
            if row.deal is None or not row.deal.people:
                return
            person, ok = QInputDialog.getItem(dialog, "Подтвердить участника", "Участник",
                                              list(dict.fromkeys(row.deal.people)), editable=False)
            if ok:
                self.checkpoint()
                self.confirmed[row.payment.order_id, row.deal.deal_id] = person
                self.recompute_crm()
                refresh(selected.row())

        controls = QHBoxLayout()
        controls.addWidget(scope)
        controls.addWidget(self.button("Выбрать карточку…", lambda: choose_deal()))
        controls.addWidget(self.button("Сбросить привязку", lambda: choose_deal(True)))
        controls.addWidget(self.button("Подтвердить имя…", choose_person))
        layout.addLayout(controls)
        refresh()
        dialog.exec()
        self.rebuild_flags()
        self.apply_filters()

    def payment_double_clicked(self, index):
        payment = self.payments.rows[index.row()]
        if any(row.payment == payment for row in self.unresolved_cards):
            self.choose_card_button.click()
        else:
            self.edit_payment()

    def choose_payment_card(self):
        rows = self.unresolved_cards
        if not rows:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Выберите карточку amoCRM для оплаты")
        dialog.resize(540, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Оплата"))
        payments = QComboBox()
        selected = self.selected_payment()
        for i, row in enumerate(rows):
            p = row.payment
            payments.addItem(f"{p.name} · {p.amount} ₽ · № {p.order_id}")
            if p == selected:
                payments.setCurrentIndex(i)
        layout.addWidget(payments)
        layout.addWidget(QLabel("Карточка класса"))
        cards = QComboBox()
        layout.addWidget(cards)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        layout.addWidget(preview)
        controls = QHBoxLayout()
        confirm = self.button("Привязать только эту оплату", dialog.accept)
        controls.addWidget(confirm)
        controls.addWidget(self.button("Отмена", dialog.reject))
        layout.addLayout(controls)

        def show_card():
            index = cards.currentIndex()
            confirm.setEnabled(index > 0)
            if index <= 0:
                preview.clear()
                return
            deal = rows[payments.currentIndex()].candidates[index - 1]
            debt = "\n".join(deal.debt_notes) or "Нет примечания «Долг»"
            order = "\n".join(deal.order_people) or deal.order_issue or "Нет списка"
            preview.setPlainText("\n\n".join(filter(None, (deal.list_issue, debt, "Список на заказ\n" + order))))

        def show_choices():
            cards.clear()
            cards.addItem("Выберите карточку…")
            for deal in rows[payments.currentIndex()].candidates:
                cards.addItem(f"{deal.title} · № {deal.deal_id}", deal.deal_id)

        payments.currentIndexChanged.connect(show_choices)
        cards.currentIndexChanged.connect(show_card)
        show_choices()
        if not dialog.exec() or not cards.currentData():
            return
        path = self.mapping_path()
        mappings = load_mappings(path)
        mappings[scoped_keys(rows[payments.currentIndex()].payment)[0]] = cards.currentData()
        try:
            save_mappings(path, mappings)
        except OSError as error:
            QMessageBox.warning(self, "Сверка", str(error))
            return
        self.recompute_crm()
        self.rebuild_flags()
        self.apply_filters()

    def copy_debtors(self):
        if self.class_view is not None and self.class_view.can_copy:
            QApplication.clipboard().setText(self.class_view.clipboard_text)
            self.statusBar().showMessage("Список должников скопирован.", 3000)

    def change_group(self, index, previous):
        if index.siblingAtColumn(0) != previous.siblingAtColumn(0):
            self.select_group(index, previous)

    def select_payment_branch(self, index):
        if self.branch_picker.isHidden() or self.branch_picker.currentData() is not None:
            return
        deal = self.payments.branches.get(self.payments.rows[index.row()].order_id)
        if deal:
            self.branch_picker.setCurrentIndex(self.branch_picker.findData(deal.deal_id))

    def select_group(self, index, _previous):
        group = index.siblingAtColumn(0).data(self.entry_role)
        school = group if isinstance(group, SchoolPayments) else index.parent().data(self.entry_role)
        self.quick_alias_school = school.name if isinstance(school, SchoolPayments) else None
        self.quick_alias_row.setVisible(self.quick_alias_school is not None)
        if self.quick_alias_school:
            alias = self.alias_cache.get(normalize(self.quick_alias_school), "")
            self.quick_alias.setText(alias)
            self.quick_alias_status.setText("✓ Сохранено" if alias else "")
        if isinstance(group, SchoolPayments):
            rows = tuple(payment for item in group.classes for payment in item.payments)
        else:
            rows = group.payments if isinstance(group, ClassPayments) else ()
        matches = self.comparison.rows_by_order if self.comparison is not None else {}
        self.current_class = (index.parent().data(self.entry_role), group) if isinstance(group, ClassPayments) else None
        self.class_view = None
        matched_rows = tuple(matches[payment.order_id] for payment in rows if payment.order_id in matches)
        deals = {row.deal.deal_id: row.deal for row in matched_rows if row.deal} if self.current_class else {}
        picker = self.branch_picker
        selected = picker.currentData()
        picker.blockSignals(True)
        picker.clear()
        if len(deals) > 1:
            picker.addItem(f"Все оплаты · найдено сделок: {len(deals)} · выберите корпус")
            for deal in deals.values():
                branch = deal_branch(deal.title).upper() or f"№{deal.deal_id}"
                names = ", ".join(row.payment.name for row in matched_rows
                                  if row.deal and row.deal.deal_id == deal.deal_id)
                picker.addItem(f"{branch} · {names} · {deal.title} · {deal.deal_id}", deal.deal_id)
            # A filter may have hidden the entire previously selected branch.
            if selected in deals and any(row.deal and row.deal.deal_id == selected
                                         and self.visible_payment(row.payment, school, group) for row in matched_rows):
                picker.setCurrentIndex(picker.findData(selected))
                matched_rows = tuple(row for row in matched_rows if row.deal and row.deal.deal_id == selected)
                rows = tuple(row.payment for row in matched_rows)
        picker.blockSignals(False)
        picker.setVisible(len(deals) > 1)
        combined = len(deals) > 1 and picker.currentData() is None
        reviews = {p.order_id: self.review_reasons[p.order_id] for p in rows if p.order_id in self.review_reasons}
        if self.current_class is not None:
            if not combined:
                self.class_view, matched_rows = self.class_result(group, matched_rows)
            reviews = (dict(self.class_view.payment_reviews) if self.class_view else
                       {**reviews, **{row.payment.order_id: row.status for row in matched_rows if not row.deal}})
        statuses = dict.fromkeys((payment.order_id for payment in rows), "Ожидает сверки")
        statuses.update((row.payment.order_id, row.status) for row in matched_rows)
        if isinstance(group, SchoolPayments):
            for p in rows:
                match = self.display_matches.get(p.order_id)
                if match:
                    statuses[p.order_id] = match.status
                    if not match.deal:
                        reviews[p.order_id] = match.status
        if isinstance(school, SchoolPayments):
            groups = school.classes if isinstance(group, SchoolPayments) else (group,)
            for item in groups:
                if self.progress_key(school, item) in self.marked:
                    for payment in item.payments:
                        statuses[payment.order_id] = "Обработано"
                        reviews.pop(payment.order_id, None)
        if self.search.text() or self.filter_box.currentIndex():
            visible = {p.order_id for item in groups for p in item.payments
                       if self.visible_payment(p, school, item)} if isinstance(school, SchoolPayments) else set()
            rows = tuple(p for p in rows if p.order_id in visible)
        self.payments.new_orders = self.new_orders
        branches = {row.payment.order_id: row.deal for row in matched_rows if row.deal} if combined else {}
        self.payments.set_rows(rows, statuses, reviews, branches)
        self.unresolved_cards = tuple(matches[p.order_id] for p in rows
                                      if self.current_class and p.order_id in matches
                                      and len(matches[p.order_id].candidates) > 1)
        self.choose_card_button.setVisible(bool(self.unresolved_cards))
        self.choose_card_button.setText(f"Выбрать карточку… · оплат без привязки: {len(self.unresolved_cards)}")
        self.debt_model.removeRows(0, self.debt_model.rowCount())
        if self.class_view and (self.class_view.can_copy or self.class_view.debtors):
            self.debt_title.setText(f"Должники после сверки · {len(self.class_view.debtors)}")
            self.debt_summary.setText("" if self.class_view.can_copy else "Список неполный")
        else:
            self.debt_title.setText("Должники после сверки")
            self.debt_summary.setText("Выберите корпус выше или дважды нажмите на оплату" if combined else
                                      "Выберите карточку для оплаты" if self.unresolved_cards else
                                      "Список не найден" if self.current_class else "Выберите класс")
        self.debt_summary.setVisible(bool(self.debt_summary.text()))
        if self.class_view:
            for person in self.class_view.debtors:
                self.debt_model.appendRow(self.make_item(person))
            self.rosters[0].setPlainText("\n".join(self.class_view.order_people))
            deal = self.class_view.deal
            raw = self.roster_edits.get((self.list_key(deal), "raw"))
            if raw is not None:
                self.rosters[1].setPlainText("\n".join(raw.people) or "Долг: нет")
            else:
                self.rosters[1].setPlainText("\n\n".join(deal.debt_notes) if deal else "")
        else:
            for roster in self.rosters:
                roster.clear()
        self.update_actions()
        if group is None:
            self.class_title.setText("Выберите школу или класс")
            self.class_info.clear()
        else:
            self.class_title.setText(group.name if isinstance(group, SchoolPayments) else group.label)
            self.class_info.setText(f"Оплат: {len(rows)}  ·  {money(sum(row.amount for row in rows))}")
