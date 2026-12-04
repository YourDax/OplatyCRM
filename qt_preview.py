"""Standalone Qt preview of the Oplati payment browser."""
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QDate, QModelIndex, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHeaderView, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QSplitter, QTabWidget, QTableView,
    QPlainTextEdit,
    QTreeView, QVBoxLayout, QWidget,
)

from appearance import Appearance, HOLIDAY_EMOJI, SCHEMES, load_appearance, save_appearance
from class_progress import ClassProgress
from crm_browser import BrowserCrm
from excel_report import save_report
from payment_mode import PaymentMode
from payments import ClassPayments, DailyReport, Payment, SchoolPayments, key as payment_key, read_payments
from reconciliation import class_reconciliation, load_mappings, load_school_aliases, reconcile


class PaymentsTable(QAbstractTableModel):
    columns = ("Имя в выгрузке", "Оплата", "Поз.", "Сверка")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()
        self.statuses = {}

    def set_rows(self, rows, statuses=None):
        self.beginResetModel()
        self.rows = rows
        self.statuses = statuses or {}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        row = self.rows[index.row()]
        return (row.name, money(row.amount), row.quantity, self.statuses.get(row.order_id, ""))[index.column()]


def money(amount):
    return f"{amount:,}".replace(",", " ") + " ₽"


def demo_report(day: date, mode: PaymentMode) -> DailyReport:
    schools = []
    for school in range(1, 31):
        name = f"Школа {school}"
        classes = []
        for grade in range(1, 11):
            rows = tuple(
                Payment(name, str(grade), "А", f"Ученик {number:02}", mode.tariffs[number % 4],
                        1, f"{school:02}{grade:02}{number:02}")
                for number in range(1, 26)
            )
            classes.append(ClassPayments(f"{grade} А", rows))
        schools.append(SchoolPayments(name, tuple(classes)))
    return DailyReport(day, tuple(schools), (), mode)


class Preview(QMainWindow):
    imported = Signal(object)
    crm_finished = Signal(object)
    entry_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Oplati — прототип Qt")
        self.resize(1290, 755)
        self.setMinimumSize(980, 590)
        self.source = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.imported.connect(self.finish_import, Qt.ConnectionType.QueuedConnection)

        local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        self.crm_dir = local / "Oplati" / "amoCRM" / "fmaniaamo.amocrm.ru"
        self.browser = BrowserCrm(local / "OplatiQtPreview" / "browser-profile")
        self.crm_pool = ThreadPoolExecutor(max_workers=1)
        self.crm_finished.connect(self.finish_crm, Qt.ConnectionType.QueuedConnection)
        self.comparison = None
        self.class_view = None
        self.own_appearance_path = local / "OplatiQtPreview" / "appearance.json"
        appearance_path = self.own_appearance_path
        if not appearance_path.is_file():
            appearance_path = local / "Oplati" / "appearance.json"
        self.appearance = load_appearance(appearance_path)
        self.source_path = None
        self.marked = set()
        self.saved = None

        center = QWidget()
        center.setObjectName("canvas")
        self.setCentralWidget(center)
        outer = QVBoxLayout(center)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.hero = QFrame()
        self.hero.setObjectName("hero")
        outer.addWidget(self.hero)
        self.hero_layout = QHBoxLayout(self.hero)
        heading = QVBoxLayout()
        heading.setSpacing(0)
        self.title = QLabel()
        self.title.setObjectName("heroTitle")
        self.subtitle = QLabel("Ежедневная сверка и списки по классам")
        self.subtitle.setObjectName("heroSubtitle")
        heading.addWidget(self.title)
        heading.addWidget(self.subtitle)
        self.hero_layout.addLayout(heading, 1)
        self.mode_buttons = {}
        for mode in PaymentMode:
            button = QPushButton(mode.label)
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, value=mode: self.switch_mode(value))
            self.mode_buttons[mode] = button
            self.hero_layout.addWidget(button)
        self.current_mode = PaymentMode.NEW_YEAR
        self.hero_layout.addWidget(self.button("Настройки", self.show_settings))
        self.trim = QFrame()
        self.trim.setObjectName("trim")
        self.trim.setFixedHeight(3)
        outer.addWidget(self.trim)

        body = QWidget()
        outer.addWidget(body, 1)
        self.body_layout = QVBoxLayout(body)
        self.toolbar = QFrame()
        self.toolbar.setObjectName("panel")
        self.body_layout.addWidget(self.toolbar)
        self.toolbar_grid = QGridLayout(self.toolbar)
        self.open_file = self.button("Загрузить Excel…", self.choose_file)
        self.demo = self.button("Демо", self.show_demo)
        self.history = self.button("История…", self.show_history)
        self.file_label = QLabel()
        self.file_label.setObjectName("muted")
        self.file_label.setMinimumWidth(0)
        self.date_label = QLabel("Дата оплат")
        self.date = QDateEdit(QDate.currentDate().addDays(-1))
        self.date.setDisplayFormat("dd.MM.yyyy")
        self.date.setCalendarPopup(True)
        self.date.dateChanged.connect(self.refresh)
        self.yesterday = self.button("Вчера", lambda: self.date.setDate(QDate.currentDate().addDays(-1)))
        self.export = self.button("Сохранить Excel…", self.export_file)
        self.open_report_button = self.button("Открыть отчёт", self.open_saved_report)
        self.crm_button = self.button("Подключить amoCRM…", self.connect_crm)
        self.crm_label = QLabel("Подключите amoCRM для сверки с должниками.")
        self.crm_label.setObjectName("muted")

        metrics = QHBoxLayout()
        self.body_layout.addLayout(metrics)
        self.metric_values = []
        self.metric_layouts = []
        for caption in ("Школы", "Классы и группы", "Оплаты", "Сумма за день"):
            card = QFrame()
            card.setObjectName("panel")
            metric_layout = QHBoxLayout(card)
            label = QLabel(caption)
            label.setObjectName("muted")
            value = QLabel()
            value.setObjectName("value")
            metric_layout.addWidget(label)
            metric_layout.addWidget(value, 1)
            metrics.addWidget(card, 1)
            self.metric_values.append(value)
            self.metric_layouts.append(metric_layout)

        split = QSplitter()
        self.body_layout.addWidget(split, 1)
        school_panel = QFrame()
        school_panel.setObjectName("panel")
        school_layout = QVBoxLayout(school_panel)
        school_title = QLabel("Школы и классы")
        school_title.setObjectName("sectionTitle")
        school_layout.addWidget(school_title)
        self.schools = QTreeView()
        school_layout.addWidget(self.schools, 1)
        self.schools.setUniformRowHeights(True)
        self.groups = QStandardItemModel(self.schools)
        self.groups.setHorizontalHeaderLabels(("Школа / класс", "Оплат", "Готово"))
        self.schools.setModel(self.groups)
        self.schools.header().setStretchLastSection(False)
        self.schools.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.schools.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.schools.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.schools.setColumnWidth(1, 70)
        self.schools.setColumnWidth(2, 66)
        self.schools.selectionModel().currentChanged.connect(self.select_group)
        self.schools.clicked.connect(self.toggle_progress)
        split.addWidget(school_panel)

        workspace = QFrame()
        workspace.setObjectName("panel")
        workspace_layout = QVBoxLayout(workspace)
        self.class_title = QLabel("Выберите школу или класс")
        self.class_title.setObjectName("sectionTitle")
        self.class_info = QLabel()
        self.class_info.setObjectName("muted")
        workspace_layout.addWidget(self.class_title)
        workspace_layout.addWidget(self.class_info)
        tabs = QTabWidget()
        workspace_layout.addWidget(tabs, 1)
        comparison = QSplitter()
        tabs.addTab(comparison, "Сверка класса")
        paid_panel = QWidget()
        paid = QVBoxLayout(paid_panel)
        paid.setContentsMargins(4, 4, 4, 4)
        paid.addWidget(QLabel("Оплаты из выгрузки"))
        table = QTableView()
        self.payments = PaymentsTable(table)
        table.setModel(self.payments)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((78, 42, 92), 1):
            table.setColumnWidth(column, width)
        table.setAlternatingRowColors(True)
        paid.addWidget(table, 1)
        comparison.addWidget(paid_panel)
        debt_panel = QWidget()
        debt = QVBoxLayout(debt_panel)
        debt.setContentsMargins(4, 4, 4, 4)
        debt.addWidget(QLabel("Должники после сверки"))
        debt_table = QTreeView()
        debt_model = self.debt_model = QStandardItemModel(debt_table)
        debt_model.setHorizontalHeaderLabels(("Имя",))
        debt_table.setModel(debt_model)
        debt.addWidget(debt_table, 1)
        comparison.addWidget(debt_panel)
        comparison.setStretchFactor(0, 3)
        comparison.setStretchFactor(1, 2)
        self.rosters = []
        for caption in ("Список на заказ", "Долг из amoCRM"):
            text = QPlainTextEdit()
            text.setReadOnly(True)
            tabs.addTab(text, caption)
            self.rosters.append(text)
        self.copy_debt = self.button("Скопировать должников", self.copy_debtors)
        workspace_layout.addWidget(self.copy_debt, alignment=Qt.AlignmentFlag.AlignRight)
        split.addWidget(workspace)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(1, 1)
        split.setSizes([320, 960])
        self.footer = QLabel()
        self.footer.setObjectName("muted")
        self.body_layout.addWidget(self.footer)
        self.apply_appearance()
        self.refresh()

    @staticmethod
    def button(text, action):
        button = QPushButton(text)
        button.clicked.connect(action)
        return button

    def switch_mode(self, mode):
        self.current_mode = mode
        self.refresh()

    def apply_appearance(self):
        palette = self.appearance.palette
        modern = self.appearance.modern
        self.subtitle.setVisible(not modern)
        self.title.setText(self.appearance.window_heading)
        self.trim.setVisible(self.appearance.scheme in HOLIDAY_EMOJI)
        self.hero_layout.setContentsMargins(18 if modern else 25, 6 if modern else 12, 18, 6 if modern else 12)
        self.body_layout.setContentsMargins(14 if modern else 22, 8, 14 if modern else 22, 6)
        self.toolbar_grid.setContentsMargins(12, 5 if modern else 8, 12, 5 if modern else 8)
        self.open_file.setText("Загрузить Excel…" if modern else "Загрузить оплаты…")
        while self.toolbar_grid.count():
            self.toolbar_grid.takeAt(0)
        for column in range(10):
            self.toolbar_grid.setColumnStretch(column, int(column == 1))
        if modern:
            controls = (self.open_file, self.file_label, self.date_label, self.date, self.yesterday,
                        self.history, self.demo, self.export, self.open_report_button)
            for column, widget in enumerate(controls):
                self.toolbar_grid.addWidget(widget, 0, column)
            self.toolbar_grid.addWidget(self.crm_button, 1, 0)
            self.toolbar_grid.addWidget(self.crm_label, 1, 1, 1, len(controls) - 1)
        else:
            for column, widget in ((0, self.open_file), (1, self.file_label), (4, self.export),
                                   (5, self.open_report_button)):
                self.toolbar_grid.addWidget(widget, 0, column, 2, 1)
            for column, top, bottom in ((2, self.date_label, self.date), (3, self.history, self.yesterday)):
                self.toolbar_grid.addWidget(top, 0, column)
                self.toolbar_grid.addWidget(bottom, 1, column)
            self.toolbar_grid.addWidget(self.crm_button, 2, 0)
            self.toolbar_grid.addWidget(self.crm_label, 2, 1, 1, 4)
            self.toolbar_grid.addWidget(self.demo, 2, 5)
        for layout in self.metric_layouts:
            layout.setDirection(QHBoxLayout.Direction.LeftToRight if modern else QHBoxLayout.Direction.TopToBottom)
            layout.setContentsMargins(12, 4 if modern else 7, 12, 4 if modern else 7)
        accent = self.open_file if modern else self.export
        self.open_file.setObjectName("")
        self.export.setObjectName("")
        accent.setObjectName("accent")
        self.setStyleSheet(f"""
            QWidget {{ font: 10pt "Segoe UI"; color: {palette.text}; }}
            #canvas {{ background: {palette.canvas}; }}
            #panel, QTabWidget::pane {{ background: {palette.surface}; }}
            #hero {{ background: {palette.header}; }}
            #heroTitle {{ color: {palette.header_text}; font: 600 {18 if modern else 22}pt "Segoe UI"; }}
            #heroSubtitle {{ color: {palette.header_muted}; }}
            #trim {{ background: {palette.accent}; }}
            #muted {{ color: {palette.muted}; }}
            #sectionTitle {{ color: {palette.title}; font: 600 14pt "Segoe UI"; }}
            #value {{ color: {palette.title}; font: 600 {13 if modern else 17}pt "Segoe UI"; }}
            QTreeView, QTableView, QPlainTextEdit, QDateEdit {{
                background: {palette.surface}; alternate-background-color: {palette.stripe};
                border: 1px solid {palette.border}; selection-background-color: {palette.selection};
                selection-color: {palette.text};
            }}
            QHeaderView::section, QTabBar::tab, QPushButton {{
                background: {palette.stripe}; border: 1px solid {palette.border}; padding: 4px 8px;
            }}
            QTabBar::tab:selected, QPushButton:hover {{ background: {palette.hover}; }}
            QPushButton:disabled {{ background: {palette.disabled}; color: {palette.disabled_text}; }}
            QPushButton#accent:enabled, QFrame#hero QPushButton:checked {{
                background: {palette.accent}; color: {palette.on_accent};
            }}
            QSplitter::handle {{ background: {palette.canvas}; }}
        """)

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Оформление")
        layout = QFormLayout(dialog)
        design = QComboBox()
        design.addItem("Современный", "modern")
        design.addItem("Классический", "classic")
        design.setCurrentIndex(design.findData(self.appearance.design))
        schemes = QComboBox()
        for key, (title, _) in SCHEMES.items():
            schemes.addItem(title, key)
        schemes.setCurrentIndex(schemes.findData(self.appearance.scheme))
        layout.addRow("Дизайн", design)
        layout.addRow("Цветовая схема", schemes)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec():
            selected = Appearance(design.currentData(), schemes.currentData())
            try:
                save_appearance(self.own_appearance_path, selected)
            except OSError as error:
                QMessageBox.warning(self, "Настройки", str(error))
                return
            self.appearance = selected
            self.apply_appearance()

    def export_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить Excel", "Оплаты.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        try:
            save_report(self.report, Path(path), self.comparison)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Не удалось сохранить Excel", str(error))
            return
        self.saved = path
        self.open_report_button.setEnabled(True)
        self.footer.setText(f"Отчёт сохранён: {Path(path).name}")

    def open_saved_report(self):
        if self.saved is not None:
            try:
                os.startfile(self.saved)
            except OSError as error:
                QMessageBox.warning(self, "Не удалось открыть отчёт", str(error))

    def connect_crm(self):
        self.crm_button.setEnabled(False)
        self.crm_label.setText("Открываем окно amoCRM…")
        report = self.report if self.source is not None else None
        mode = self.current_mode
        mappings = load_mappings(mode.data_path(self.crm_dir / "crm-mappings.json"))
        aliases, _ = load_school_aliases(self.crm_dir / "school-aliases.json")

        def load():
            self.browser.open()
            if report is None or not report.count:
                return None
            snapshot = self.browser.search(report, mappings, aliases, refresh=True)
            return reconcile(report, snapshot.as_crm(), mappings, school_aliases=aliases)

        future = self.crm_pool.submit(load)
        future.add_done_callback(lambda completed: self.crm_finished.emit((report, completed)))

    def finish_crm(self, result):
        report, future = result
        self.crm_button.setEnabled(True)
        self.crm_button.setText("Обновить amoCRM")
        try:
            comparison = future.result()
        except Exception as error:
            self.crm_label.setText(str(error))
            return
        if report is not None and report is not self.report:
            self.crm_label.setText("Отчёт изменился. Обновите amoCRM.")
            return
        if comparison is None:
            self.crm_label.setText("Войдите в открытом браузере, загрузите Excel и обновите amoCRM.")
            return
        self.comparison = comparison
        self.crm_label.setText(f"Воронка (ФМ) · карточек: {comparison.deal_count} · проверить: {len(comparison.issues)}")
        self.select_group(self.schools.currentIndex(), QModelIndex())

    def copy_debtors(self):
        if self.class_view is not None and self.class_view.can_copy:
            QApplication.clipboard().setText(self.class_view.clipboard_text)

    def shutdown(self):
        self.browser.stop.set()
        self.crm_pool.submit(self.browser.close)
        self.crm_pool.shutdown(wait=True)
        self.executor.shutdown(wait=True, cancel_futures=True)

    def progress(self):
        path = self.own_appearance_path.with_name("class-progress.sqlite3")
        return ClassProgress(self.current_mode.data_path(path))

    def show_history(self):
        try:
            reports = self.progress().recent_reports()
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "История", str(error))
            return
        if not reports:
            QMessageBox.information(self, "История", "История появится после загрузки выгрузки оплат.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"История отчётов — {self.current_mode.label}")
        dialog.resize(900, 380)
        layout = QVBoxLayout(dialog)
        view = QTreeView()
        model = QStandardItemModel(view)
        model.setHorizontalHeaderLabels(("Дата оплат", "Файл выгрузки", "Открыт"))
        for path, day, opened in reports:
            model.appendRow([self.make_item(value) for value in (
                f"{date.fromisoformat(day):%d.%m.%Y}", path,
                f"{datetime.fromisoformat(opened):%d.%m.%Y %H:%M}",
            )])
        view.setModel(model)
        view.setRootIsDecorated(False)
        view.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        view.setCurrentIndex(model.index(0, 0))
        layout.addWidget(view)

        def reopen():
            index = view.currentIndex()
            if index.isValid():
                source, day, _ = reports[index.row()]
                path = Path(source)
                if not path.is_file():
                    QMessageBox.warning(dialog, "История", f"Файл выгрузки недоступен.\n{path}")
                    return
                dialog.accept()
                day = date.fromisoformat(day)
                self.date.setDate(QDate(day.year, day.month, day.day))
                self.load_file(path)

        view.activated.connect(lambda _index: reopen())
        layout.addWidget(self.button("Открыть отчёт", reopen), alignment=Qt.AlignmentFlag.AlignRight)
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
            self.progress().set_marked(self.report.day, keys, mark)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Отметки школ и классов", str(error))
            return
        self.marked = self.marked | keys if mark else self.marked - keys
        self.update_progress(self.groups.itemFromIndex(school_index), school)

    def update_progress(self, node, school):
        total = 0
        for row, group in enumerate(school.classes):
            marked = self.progress_key(school, group) in self.marked
            node.child(row, 2).setText("✓" if marked else "")
            total += int(marked)
        self.groups.item(node.row(), 2).setText(f"{total}/{len(school.classes)}" if total else "")

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите выгрузку оплат", "", "Excel (*.xlsx)")
        if path:
            self.load_file(Path(path))

    def load_file(self, path):
        self.open_file.setEnabled(False)
        self.history.setEnabled(False)
        self.statusBar().showMessage("Читаю Excel…")
        future = self.executor.submit(read_payments, path)
        future.add_done_callback(lambda completed: self.imported.emit((path, completed)))

    def finish_import(self, result):
        path, future = result
        self.open_file.setEnabled(True)
        self.history.setEnabled(True)
        self.statusBar().clearMessage()
        try:
            self.source = future.result()
        except Exception as error:
            QMessageBox.warning(self, "Ошибка импорта", str(error))
            return
        self.source_path = path
        self.refresh()

    def show_demo(self):
        self.source = self.source_path = None
        self.refresh()

    def refresh(self):
        day = self.date.date().toPython()
        mode = self.current_mode
        for item, button in self.mode_buttons.items():
            button.setChecked(item is mode)
        self.setWindowTitle(f"Оплаты по школам — {mode.label} — Qt")
        report = demo_report(day, mode) if self.source is None else self.source.report(day, mode)
        self.report = report
        self.comparison = None
        self.saved = None
        self.crm_label.setText("Подключите или обновите amoCRM для сверки с должниками.")
        self.file_label.setText(self.source_path.name if self.source_path else "Демонстрационные данные")
        self.footer.setText(f"Оплат: {report.count}  ·  {money(report.total)}")
        self.export.setEnabled(self.source is not None)
        self.open_report_button.setEnabled(False)
        self.marked = set()
        if self.source_path is not None:
            try:
                progress = self.progress()
                progress.remember_report(self.source_path, day)
                self.marked = progress.marked(day)
            except (OSError, sqlite3.Error):
                self.statusBar().showMessage("История и отметки недоступны.")
        for widget, value in zip(self.metric_values, (
            len(report.schools), sum(len(school.classes) for school in report.schools),
            report.count, money(report.total),
        )):
            widget.setText(str(value))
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
            self.schools.setCurrentIndex(first)
        else:
            self.select_group(QModelIndex(), QModelIndex())

    def make_item(self, text, entry=None):
        item = QStandardItem(text)
        item.setEditable(False)
        if entry is not None:
            item.setData(entry, self.entry_role)
        return item

    def select_group(self, index, _previous):
        group = index.siblingAtColumn(0).data(self.entry_role)
        if isinstance(group, SchoolPayments):
            rows = tuple(payment for item in group.classes for payment in item.payments)
        else:
            rows = group.payments if isinstance(group, ClassPayments) else ()
        matches = {}
        if self.comparison is not None:
            matches = {row.payment.order_id: row for row in self.comparison.rows}
        self.payments.set_rows(rows, {payment.order_id: matches[payment.order_id].status
                                      for payment in rows if payment.order_id in matches})
        self.class_view = None
        if isinstance(group, ClassPayments) and self.comparison is not None:
            matched_rows = tuple(matches[payment.order_id] for payment in rows if payment.order_id in matches)
            deals = {row.deal.deal_id for row in matched_rows if row.deal is not None}
            if len(deals) == 1:
                self.class_view = class_reconciliation(matched_rows, mode=self.current_mode)
        self.debt_model.removeRows(0, self.debt_model.rowCount())
        self.copy_debt.setEnabled(self.class_view is not None and self.class_view.can_copy)
        if self.class_view:
            for person in self.class_view.debtors:
                self.debt_model.appendRow(self.make_item(person))
            self.rosters[0].setPlainText("\n".join(self.class_view.order_people))
            self.rosters[1].setPlainText("\n\n".join(self.class_view.deal.debt_notes) if self.class_view.deal else "")
        else:
            for roster in self.rosters:
                roster.clear()
        if group is None:
            self.class_title.setText("Выберите школу или класс")
            self.class_info.clear()
        else:
            self.class_title.setText(group.name if isinstance(group, SchoolPayments) else group.label)
            self.class_info.setText(f"Оплат: {len(rows)}  ·  {money(group.total)}")


def main():
    app = QApplication(sys.argv)
    window = Preview()
    app.aboutToQuit.connect(window.shutdown)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
