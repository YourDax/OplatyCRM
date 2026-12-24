"""Navigation, filters and keyboard commands for the Qt workspace."""
from collections import defaultdict

from PySide6.QtCore import QModelIndex, QSettings, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton

from class_progress import changes
from payments import PaymentPeriod
from reconciliation import CONFIRMED_MATCHES, class_reconciliation, normalize, roster_key


FILTERS = {
    "all": "Все оплаты", "pending": "Необработанные классы", "review": "Нужно проверить",
    "new": "Новые и изменённые", "missing": "Без карточки CRM", "credited": "Зачтено",
    "done": "Готовые классы",
}


def payment_status(payment, status, review, tariffs):
    if status == "Обработано":
        return status
    if review and "Несколько строк списка" in review:
        return "Дубликат"
    if (payment.quantity or 0) > 1:
        return "Групповая"
    if payment.amount * 2 in tariffs:
        return "Половина"
    if payment.amount not in tariffs:
        return "Сумма"
    if status in CONFIRMED_MATCHES:
        if review:
            return "Состав заказа"
        return "Вручную" if status == "Подтверждено менеджером" else "Зачтено"
    return {"Человек отсутствует в списке": "Не найден",
            "Нужно сопоставить карточку": "Нет карточки",
            "Несколько карточек класса": "Несколько карточек"}.get(status, status)


class WorkspaceUI:
    def setup_workspace(self, layout, comparison, profile):
        self.settings = QSettings(str(profile / "workspace.ini"), QSettings.Format.IniFormat)
        self.panes = comparison
        self.undo_stack = []
        self.new_orders = set()
        self.changed_classes = set()
        self.flags = {}
        self.review_cache = {}
        self.search = QLineEdit()
        self.search.setPlaceholderText("Школа, класс, фамилия · Ctrl+F")
        self.search.setAccessibleName("Поиск по школе, классу и фамилии")
        self.search.setClearButtonEnabled(True)
        self.filter_box = QComboBox()
        for code, text in FILTERS.items():
            self.filter_box.addItem(text, code)
        layout.insertWidget(0, self.search)
        layout.insertWidget(1, self.filter_box)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(140)
        self.search_timer.timeout.connect(self.apply_filters)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        self.filter_box.currentIndexChanged.connect(self.apply_filters)
        self.undo_button = self.button("Отменить", self.undo_edit)
        self.undo_button.setToolTip("Отменить локальную правку · Ctrl+Z")
        self.undo_button.setEnabled(False)
        self.footer_bar.layout().insertWidget(1, self.undo_button)
        self.resume = self.button("Продолжить работу", self.resume_session)
        self.resume.setVisible(bool(self.settings.value("file")))
        self.body_layout.insertWidget(1, self.resume, alignment=Qt.AlignmentFlag.AlignHCenter)
        for key, action in (
            ("Ctrl+F", self.focus_search), ("Ctrl+O", self.open_file.click),
            ("Ctrl+S", self.save_session), ("F5", self.crm_button.click),
            ("Ctrl+Z", self.undo_edit), ("Ctrl+Down", self.next_pending),
            ("F2", self.payment_buttons[1].click), ("Ctrl+Return", self.confirm_class),
            ("Ctrl+Enter", self.confirm_class),
        ):
            QShortcut(QKeySequence(key), self, activated=action)
        for table in (self.payment_table, self.debt_table):
            self.enable_copy(table)
        QShortcut(QKeySequence("Delete"), self.debt_table, activated=self.remove_debt.click,
                  context=Qt.ShortcutContext.WidgetShortcut)
        for key, widget in self.layout_widgets():
            state = self.settings.value(key)
            if state is not None:
                widget.restoreState(state)
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    def layout_widgets(self):
        return (("split", self.workspace), ("panes", self.panes),
                ("columns", self.payment_table.horizontalHeader()), ("tree", self.schools.header()))

    def save_session(self, notify=True):
        self.settings.setValue("geometry", self.saveGeometry())
        for key, widget in self.layout_widgets():
            self.settings.setValue(key, widget.saveState())
        if self.source_path:
            self.settings.setValue("file", str(self.source_path))
            self.settings.setValue("mode", self.current_mode.key)
            self.settings.setValue("period", self.period.isoformat())
            self.settings.setValue("class", list(self.progress_key(*self.current_class)) if self.current_class else [])
            self.settings.setValue("school", self.quick_alias_school or "")
        self.settings.sync()
        if notify:
            ok = self.settings.status() == QSettings.Status.NoError
            self.statusBar().showMessage("Сохранены период, выбор и вид окна. Правки временные."
                                         if ok else "Не удалось сохранить вид окна", 5000)

    def resume_session(self):
        from pathlib import Path
        from payment_mode import PaymentMode
        try:
            path = Path(self.settings.value("file"))
            period = PaymentPeriod.fromisoformat(self.settings.value("period"))
            mode = next(m for m in PaymentMode if m.key == self.settings.value("mode"))
        except (TypeError, ValueError, StopIteration):
            self.statusBar().showMessage("Не удалось восстановить сеанс", 5000)
            return
        if mode != self.current_mode:
            self.switch_mode(mode)
        self.resume_key = tuple(self.settings.value("class") or ())
        self.resume_school = self.settings.value("school")
        self.load_file(path, period=period)

    def focus_search(self):
        if self.source:
            self.search.setFocus()
            self.search.selectAll()

    @staticmethod
    def enable_copy(table):
        def copy():
            model = table.model()
            rows = sorted({index.row() for index in table.selectionModel().selectedIndexes()})
            if rows:
                QApplication.clipboard().setText("\n".join("\t".join(
                    str(model.index(row, col).data() or "") for col in range(model.columnCount())
                    if not table.isColumnHidden(col)) for row in rows))
        QShortcut(QKeySequence("Ctrl+C"), table, activated=copy, context=Qt.ShortcutContext.WidgetShortcut)

    def checkpoint(self):
        self.undo_stack.append((self.current_mode, self.period, self.payment_edits.copy(),
                                self.roster_edits.copy(), self.confirmed.copy()))
        del self.undo_stack[:-30]
        self.undo_button.setEnabled(True)

    def undo_edit(self):
        if not self.centralWidget().isEnabled() or not self.undo_stack or self.crm_writing_debt:
            return
        mode, period, payments, rosters, confirmed = self.undo_stack[-1]
        if (mode, period) != (self.current_mode, self.period):
            self.statusBar().showMessage(f"Последняя правка в режиме {mode.label} за {period.label()}", 5000)
            return
        self.undo_stack.pop()
        self.undo_button.setEnabled(bool(self.undo_stack))
        self.payment_edits, self.roster_edits, self.confirmed = payments, rosters, confirmed
        self.refresh(preserve_crm=True)
        self.statusBar().showMessage("Локальная правка отменена", 4000)

    def load_progress(self, progress):
        self.marked = set()
        self.new_orders = set()
        self.changed_classes = set()
        groups = {self.progress_key(s, g): g for s in self.report.schools for g in s.classes}
        snapshots = progress.snapshots(self.period)
        for key in progress.marked(self.period) & groups.keys():
            if key not in snapshots:
                self.changed_classes.add(key)
                continue
            added, changed = changes(groups[key].payments, snapshots[key])
            if changed:
                self.new_orders.update(added)
                self.changed_classes.add(key)
            else:
                self.marked.add(key)
        self.crm_excluded = self.crm_excluded & self.marked

    def rebuild_flags(self):
        self.flags = {}
        self.review_reasons = {}
        self.new_classes = set()
        matches = dict(self.comparison.rows_by_order) if self.comparison else {}
        cache = {}
        for school in self.report.schools:
            for group in school.classes:
                key = self.progress_key(school, group)
                if self.roster_edits:
                    local = self.current_mode, self.period, "class", roster_key(school.name, group.label)
                    if any((local, section) in self.roster_edits for section in ("order", "raw")) and not any(
                            matches.get(p.order_id) and matches[p.order_id].deal for p in group.payments):
                        _, local_rows = self.class_result(group, (), local_key=local)
                        matches.update((row.payment.order_id, row) for row in local_rows)
                by_deal = defaultdict(list)
                for payment in group.payments:
                    row = matches.get(payment.order_id)
                    if row and row.deal:
                        by_deal[row.deal.deal_id].append(row)
                reviews = {}
                for deal_id, rows in by_deal.items():
                    if deal_id and self.comparison:
                        rows = self.comparison.rows_by_deal[deal_id]
                    cache_key = key, deal_id
                    inputs = self.current_mode, self.report.tariffs, tuple(rows)
                    previous = self.review_cache.get(cache_key)
                    if previous is not None and previous[0] == inputs:
                        reasons = previous[1]
                    else:
                        view = class_reconciliation(tuple(rows), rows[0].deal, mode=self.current_mode,
                                                    tariffs=self.report.tariffs)
                        reasons = view.payment_reviews
                    cache[cache_key] = inputs, reasons
                    reviews.update(reasons)
                self.review_reasons.update(reviews)
                for payment in group.payments:
                    oid = payment.order_id
                    row = matches.get(oid)
                    flags = self.flags[oid] = set()
                    if key in self.marked:
                        continue
                    if oid in self.new_orders:
                        self.new_classes.add(key)
                        flags.add("new")
                    if row and (not row.deal or not row.deal.deal_id):
                        flags.add("missing")
                    if payment.needs_tariff_review(self.report.tariffs) or oid in reviews or (
                            row and (not row.deal or row.status not in CONFIRMED_MATCHES)):
                        flags.add("review")
                    elif row:
                        flags.add("credited")
        self.review_cache = cache
        self.display_matches = matches
        self.update_metrics()

    def update_metrics(self):
        count = sum(len(s.classes) for s in self.report.schools)
        remaining = count - len(self.marked)
        values = (self.report.count, f"{self.report.total:,} ₽".replace(",", " "),
                  sum("credited" in f for f in self.flags.values()),
                  sum("review" in f for f in self.flags.values()), f"{len(self.marked)} / {count}")
        for button, label, value in zip(self.metric_values, ("Оплаты", "Сумма", "Зачтено", "Проверить", "Готово"), values):
            button.setText(f"{label}  {value}")
        note = f"Осталось классов: {remaining}"
        if self.changed_classes:
            note += f"  ·  Перепроверить: {len(self.changed_classes)}  ·  Новых оплат: {len(self.new_orders)}"
        self.footer.setText(note)
        self.footer.setToolTip(note)

    def set_filter(self, code):
        self.search.clear()
        self.filter_box.setCurrentIndex(self.filter_box.findData(code))
        self.apply_filters()

    def visible_payment(self, payment, school, group):
        key = self.progress_key(school, group)
        query = normalize(self.search.text())
        if query and query not in normalize(f"{school.name} {group.label} {payment.name}") and (
                query.replace(" ", "") not in normalize(group.label).replace(" ", "")):
            return False
        code = self.filter_box.currentData()
        if code == "new" and key in self.changed_classes and key not in self.new_classes:
            return True
        if code in ("pending", "done"):
            return (key in self.marked) == (code == "done")
        return code == "all" or code in self.flags.get(payment.order_id, ())

    def apply_filters(self, *_, keep_selection=False):
        if not hasattr(self, "report") or not self.centralWidget().isEnabled():
            return
        self.search_timer.stop()
        active = bool(self.search.text() or self.filter_box.currentIndex())
        current = self.schools.currentIndex().siblingAtColumn(0)
        target = None
        keep = False
        for i, school in enumerate(self.report.schools):
            parent = self.groups.index(i, 0)
            found = False
            for j, group in enumerate(school.classes):
                child = self.groups.index(j, 0, parent)
                visible = not active or any(self.visible_payment(p, school, group) for p in group.payments)
                if keep_selection and current in (child, parent) and not self.schools.isRowHidden(j, parent):
                    visible = True
                self.schools.setRowHidden(j, parent, not visible)
                if visible:
                    found = True
                    if target is None:
                        target = child
                    keep |= current == child
            self.schools.setRowHidden(i, QModelIndex(), not found)
            if found and active:
                self.schools.expand(parent)
            keep |= found and current == parent
        if not keep:
            self.schools.setCurrentIndex(target if target is not None else QModelIndex())
        self.select_group(self.schools.currentIndex(), None)
        if active and target is None:
            self.class_title.setText("Нет совпадений")

    def confirm_class(self):
        if isinstance(QApplication.focusWidget(), QLineEdit):
            return
        if self.current_class and self.progress_key(*self.current_class) not in self.marked:
            self.toggle_progress(self.schools.currentIndex().siblingAtColumn(2))

    def next_pending(self):
        indices = []
        current = self.schools.currentIndex()
        start = 0
        for i, school in enumerate(self.report.schools):
            parent = self.groups.index(i, 0)
            for j, group in enumerate(school.classes):
                child = self.groups.index(j, 0, parent)
                if not self.schools.isRowHidden(i, QModelIndex()) and not self.schools.isRowHidden(j, parent):
                    if self.progress_key(school, group) not in self.marked:
                        indices.append(child)
                if current.siblingAtColumn(0) == child:
                    start = len(indices)
        if indices:
            index = indices[start % len(indices)]
            self.schools.expand(index.parent())
            self.schools.setCurrentIndex(index)
            self.schools.scrollTo(index)
