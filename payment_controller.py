import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from PySide6.QtCore import QDate, QModelIndex, Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTreeView,
    QVBoxLayout,
)
from class_progress import ClassProgress
from payment_mode import PaymentMode
import updater
from payments import (
    ClassPayments,
    DailyReport,
    PaymentPeriod,
    SchoolPayments,
    key as payment_key,
    read_payments,
)
from qt_models import PaymentsTable


def calculate_report(source, key):
    period, mode, tariffs, other_tariffs = key
    return source.report(period.start, mode, tariffs=tariffs, other_tariffs=other_tariffs, end_day=period.end)


class PaymentController:
    def select_yesterday(self):
        yesterday = date.today() - timedelta(days=1)
        self.set_period(yesterday, yesterday)

    def set_period(self, start, end, *, refresh=True):
        period = PaymentPeriod(start, end)
        if self.period != period:
            self.period = period
            self.period_button.setText(period.label())
            self.period_button.setMinimumWidth(self.period_button.sizeHint().width())
            self.period_button.setAccessibleName(f"Период оплат: {period.label()}")
            if refresh:
                self.request_refresh()

    def choose_period(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Период оплат")
        layout = QFormLayout(dialog)
        start = QDateEdit(QDate(self.period.start))
        end = QDateEdit(QDate(self.period.end))
        for field in (start, end):
            field.setDisplayFormat("dd.MM.yyyy")
            field.setCalendarPopup(True)
        layout.addRow("С", start)
        layout.addRow("По", end)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        apply = buttons.addButton("Показать оплаты", QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setDefault(True)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        hint = QLabel("Дата окончания должна быть не раньше даты начала.")

        def validate():
            valid = start.date() <= end.date()
            apply.setEnabled(valid)
            hint.setVisible(not valid)

        def last_two_days():
            today = QDate.currentDate()
            start.setDate(today.addDays(-2))
            end.setDate(today.addDays(-1))

        start.dateChanged.connect(validate)
        end.dateChanged.connect(validate)
        layout.addRow(self.button("Предыдущие 2 дня", last_two_days))
        layout.addRow(hint)
        layout.addRow(buttons)
        validate()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_period(start.date().toPython(), end.date().toPython())

    @staticmethod
    def report_key(period, mode, settings):
        other = PaymentMode.VIGNETTES if mode is PaymentMode.NEW_YEAR else PaymentMode.NEW_YEAR
        return period, mode, settings[mode], settings[other]

    def source_report(self, period, mode, settings):
        key = self.report_key(period, mode, settings)
        if self.report_cache is not None and self.report_cache[0] == key:
            return self.report_cache[1]
        return calculate_report(self.source, key)

    def request_refresh(self, *, preserve_crm=False, reconnect=False):
        key = self.report_key(self.period, self.current_mode, self.tariff_settings)
        if self.source is None or len(self.source.orders) < 500 or (self.report_cache and self.report_cache[0] == key):
            self.refresh(preserve_crm=preserve_crm)
            if reconnect and self.browser_connected and self.crm_button.isEnabled() and self.source is not None:
                self.connect_crm(manual=False)
            return
        self.centralWidget().setEnabled(False)
        self.statusBar().showMessage("Пересчитываем оплаты…")
        task = self.executor.submit(calculate_report, self.source, key)
        task.add_done_callback(lambda future: self.calculated.emit((future, key, preserve_crm, reconnect)))

    def finish_calculation(self, result):
        future, key, preserve, reconnect = result
        self.centralWidget().setEnabled(True)
        self.statusBar().clearMessage()
        try:
            self.report_cache = key, future.result()
        except Exception as error:
            self.source = self.source_path = self.report_cache = None
            self.refresh()
            QMessageBox.warning(self, "Ошибка пересчёта", str(error))
            return
        self.request_refresh(preserve_crm=preserve, reconnect=reconnect)

    def rebase_payment_edits(self, updated):
        if self.source is None:
            return
        reports = {}

        def base_groups(mode, period, settings):
            key = mode, period, tuple(settings[item] for item in PaymentMode)
            if key not in reports:
                report = self.source_report(period, mode, settings)
                reports[key] = {(school.name, group.label): group.payments
                                for school in report.schools for group in school.classes}
            return reports[key]

        for key, edited in tuple(self.payment_edits.items()):
            mode, period, school, label = key
            group_key = school, label
            old = base_groups(mode, period, self.tariff_settings).get(group_key, ())
            new = base_groups(mode, period, updated).get(group_key, ())
            old_rows = {row.order_id: row for row in old}
            edited_rows = {row.order_id: row for row in edited}
            rebased = tuple(edited_rows.get(row.order_id, row) for row in new
                            if row.order_id not in old_rows or row.order_id in edited_rows)
            new_ids = {row.order_id for row in new}
            rebased += tuple(row for row in edited if row.order_id not in new_ids
                             and old_rows.get(row.order_id) != row)
            if rebased == new:
                self.payment_edits.pop(key)
            else:
                self.payment_edits[key] = rebased

    def progress(self):
        path = self.own_appearance_path.with_name("class-progress.sqlite3")
        return ClassProgress(self.current_mode.data_path(path))

    def show_history(self):
        try:
            reports = self.progress().recent_reports(include_periods=True)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "История", str(error))
            return
        if not reports:
            QMessageBox.information(self, "История", "История появится после загрузки выгрузки оплат.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"История выгрузок — {self.current_mode.label}")
        dialog.resize(900, 380)
        layout = QVBoxLayout(dialog)
        view = QTreeView()
        model = QStandardItemModel(view)
        model.setHorizontalHeaderLabels(("Период оплат", "Файл выгрузки", "Открыт"))
        for path, period, opened in reports:
            model.appendRow([self.make_item(value) for value in (
                PaymentPeriod.fromisoformat(period).label(), path,
                f"{datetime.fromisoformat(opened):%d.%m.%Y %H:%M}",
            )])
        view.setModel(model)
        view.setRootIsDecorated(False)
        view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        view.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        view.setCurrentIndex(model.index(0, 0))
        layout.addWidget(view)

        def reopen():
            index = view.currentIndex()
            if index.isValid():
                source, value, _ = reports[index.row()]
                path = Path(source)
                if not path.is_file():
                    QMessageBox.warning(dialog, "История", f"Файл выгрузки недоступен.\n{path}")
                    return
                dialog.accept()
                self.load_file(path, period=PaymentPeriod.fromisoformat(value))

        view.activated.connect(lambda _index: reopen())
        layout.addWidget(self.button("Открыть выгрузку", reopen), alignment=Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    @staticmethod
    def progress_key(school, group):
        return "class", payment_key(school.name), payment_key(group.label)

    def toggle_progress(self, index):
        if index.column() != 2 or self.source is None:
            return
        entry = index.siblingAtColumn(0).data(self.entry_role)
        if isinstance(entry, SchoolPayments):
            school_index = index.siblingAtColumn(0)
            school = entry
            groups = school.classes
        elif isinstance(entry, ClassPayments):
            school_index = index.parent()
            school = school_index.data(self.entry_role)
            groups = (entry,)
        else:
            return
        keys = {self.progress_key(school, group) for group in groups}
        mark = not keys.issubset(self.marked)
        try:
            self.progress().set_marked(self.period, keys, mark, {self.progress_key(school, g): g for g in groups})
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Отметки школ и классов", str(error))
            return
        self.marked = self.marked | keys if mark else self.marked - keys
        self.changed_classes.difference_update(keys)
        self.new_orders.difference_update(p.order_id for g in groups for p in g.payments)
        self.update_progress(self.groups.itemFromIndex(school_index), school)
        if not mark and keys & self.crm_excluded:
            self.crm_excluded = self.crm_excluded - keys
            self.recompute_crm()
        self.rebuild_flags()
        if not mark and self.snapshot is None and self.crm_refresh is None:
            self.set_crm_status("Есть необработанные классы. Запустите сверку amoCRM.")
        if mark and isinstance(entry, ClassPayments):
            self.next_pending()
        self.apply_filters()

    def update_progress(self, node, school):
        total = 0
        for row, group in enumerate(school.classes):
            marked = self.progress_key(school, group) in self.marked
            state = Qt.CheckState.Checked if marked else Qt.CheckState.Unchecked
            self.set_progress_cell(node.child(row, 2), state)
            count_new = sum(p.order_id in self.new_orders for p in group.payments)
            extra = " · проверить" if self.progress_key(school, group) in self.changed_classes else ""
            node.child(row, 0).setText(group.label + (f" · +{count_new}" if count_new else extra))
            total += int(marked)
        count = len(school.classes)
        state = (Qt.CheckState.Checked if total == count else
                 Qt.CheckState.PartiallyChecked if total else Qt.CheckState.Unchecked)
        item = self.groups.item(node.row(), 2)
        item.setText(f"{total} из {count}")
        self.set_progress_cell(item, state)

    @staticmethod
    def set_progress_cell(item, state):
        item.setData(state.value, Qt.ItemDataRole.CheckStateRole)
        item.setData({
            Qt.CheckState.Checked: "Обработано",
            Qt.CheckState.PartiallyChecked: "Частично обработано",
            Qt.CheckState.Unchecked: "Ожидает обработки",
        }[state], Qt.ItemDataRole.AccessibleDescriptionRole)
        item.setToolTip("Нажмите здесь или нажмите Пробел, чтобы изменить отметку.")

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите выгрузку оплат", "", "Excel (*.xlsx)")
        if path:
            self.load_file(Path(path))

    def dropped_workbook(self, mime):
        urls = mime.urls()
        if self.open_file.isEnabled() and len(urls) == 1 and urls[0].isLocalFile():
            path = Path(urls[0].toLocalFile())
            if path.suffix.casefold() == ".xlsx" and path.is_file():
                return path
        return None

    def load_file(self, path, *, period=None):
        if not self.open_file.isEnabled():
            return
        controls = (self.resume, self.open_file, self.upload_banner, self.history, self.period_button, self.yesterday)
        for control in controls:
            control.setEnabled(False)
        self.statusBar().showMessage("Читаю Excel…")
        key = self.report_key(period or self.period, self.current_mode, self.tariff_settings)

        def prepare():
            source = read_payments(path)
            return source, (key, calculate_report(source, key))

        future = self.executor.submit(prepare)
        future.add_done_callback(lambda completed: self.imported.emit((path, period, completed)))

    def finish_import(self, result):
        path, period, future = result
        for control in (self.resume, self.open_file, self.upload_banner, self.history, self.period_button, self.yesterday):
            control.setEnabled(True)
        self.statusBar().clearMessage()
        try:
            self.source, self.report_cache = future.result()
        except Exception as error:
            self.resume_key = self.resume_school = None
            QMessageBox.warning(self, "Ошибка импорта", str(error))
            return
        self.source_path = path
        if period is not None:
            self.set_period(period.start, period.end, refresh=False)
        self.match_cache.clear()
        self.review_cache.clear()
        self.payment_edits.clear()
        self.roster_edits.clear()
        self.confirmed.clear()
        self.undo_stack.clear()
        self.undo_button.setEnabled(False)
        self.search.clear()
        self.search_timer.stop()
        self.filter_box.setCurrentIndex(0)
        self.resume.hide()
        self.refresh()
        if self.browser_connected and self.crm_button.isEnabled():
            self.connect_crm(manual=False)

    def refresh(self, *, preserve_crm=False):
        selected = self.schools.currentIndex()
        selection = (selected.parent().row(), selected.row()) if preserve_crm and selected.isValid() else None
        self.current_class = None
        period = self.period
        mode = self.current_mode
        for item, button in self.mode_buttons.items():
            button.setChecked(item is mode)
        self.setWindowTitle(f"Оплаты по школам — {mode.label} — {updater.VERSION}")
        if self.source is not None:
            report = self.source_report(period, mode, self.tariff_settings)
            self.report_cache = self.report_key(period, mode, self.tariff_settings), report
        else:
            report = DailyReport(period.start, (), (), mode, self.tariff_settings[mode], end_day=period.end)
        self.payments.tariffs = report.tariffs
        self.payments.date_format = period.payment_date_format
        self.payment_table.setColumnHidden(PaymentsTable.date_column, self.payments.date_format is None)
        # Reuse the tree and its expanded nodes while editing this import.
        reuse_tree = preserve_crm and self.base_report is report
        old_report = self.report if reuse_tree else None
        self.base_report = report
        self.report = report = replace(report, schools=tuple(
            replace(school, classes=tuple(
                replace(group, payments=self.payment_edits.get(
                    (mode, period, school.name, group.label), group.payments
                )) for group in school.classes
            )) for school in report.schools
        ))
        if not preserve_crm:
            self.snapshot = self.reconciliation_snapshot = None
        if self.crm_refresh is not None and self.crm_refresh_scope != self.crm_scope():
            self.cancel_crm()
        if not preserve_crm:
            with self.deal_request_lock:
                self.pending_deal = None
            if self.opening_deal is not None:
                self.deal_open_generation += 1
                self.opening_deal = None
                self.statusBar().clearMessage()
        if self.snapshot is None and self.crm_refresh is None and not self.crm_writing_debt:
            self.set_crm_status("Подключите или обновите amoCRM для сверки с должниками.")
        self.file_label.setText(self.source_path.name if self.source_path else "Файл Excel не выбран")
        has_report = self.source is not None
        self.upload_banner.setVisible(self.source_path is None)
        self.open_file.setVisible(has_report)
        self.file_label.setVisible(has_report)
        self.metrics.setVisible(has_report)
        self.workspace.setVisible(has_report)
        self.footer_bar.setVisible(has_report)
        self.welcome_space.setVisible(not has_report)
        self.marked = set()
        self.new_orders.clear()
        self.changed_classes.clear()
        if self.source_path is not None:
            try:
                progress = self.progress()
                if not preserve_crm:
                    progress.remember_report(self.source_path, period)
                self.load_progress(progress)
            except (OSError, sqlite3.Error):
                self.statusBar().showMessage("История и отметки недоступны.")
        self.recompute_crm()
        self.rebuild_flags()
        if reuse_tree:
            for i, (old, school) in enumerate(zip(old_report.schools, report.schools)):
                if old == school:
                    continue
                node = self.groups.item(i, 0)
                node.setData(school, self.entry_role)
                self.groups.item(i, 1).setText(str(school.count))
                for j, group in enumerate(school.classes):
                    if old.classes[j] != group:
                        node.child(j, 0).setData(group, self.entry_role)
                        node.child(j, 1).setText(str(len(group.payments)))
                self.update_progress(node, school)
            self.apply_filters()
            return
        self.groups.removeRows(0, self.groups.rowCount())
        self.payments.set_rows(())
        for school in report.schools:
            school_item = self.make_item(school.name, school)
            self.groups.appendRow((school_item, self.make_item(str(school.count)), self.make_item("")))
            for group in school.classes:
                school_item.appendRow((self.make_item(group.label, group),
                                      self.make_item(str(len(group.payments))), self.make_item("")))
            self.update_progress(school_item, school)
        first = self.groups.index(0, 0)
        if first.isValid():
            self.schools.expand(first)
            if selection is not None:
                parent, row = selection
                index = self.groups.index(row, 0, self.groups.index(parent, 0)) if parent >= 0 else self.groups.index(row, 0)
                if index.isValid():
                    first = index
                    if index.parent().isValid():
                        self.schools.expand(index.parent())
            if getattr(self, "resume_school", None):
                for i, school in enumerate(report.schools):
                    if school.name == self.resume_school:
                        first = self.groups.index(i, 0)
                        break
            if getattr(self, "resume_key", None):
                for i, school in enumerate(report.schools):
                    for j, group in enumerate(school.classes):
                        if self.progress_key(school, group) == self.resume_key:
                            first = self.groups.index(j, 0, self.groups.index(i, 0))
                            self.schools.expand(first.parent())
            self.schools.setCurrentIndex(first)
            self.apply_filters()
        else:
            self.select_group(QModelIndex(), QModelIndex())

        self.resume_key = self.resume_school = None
