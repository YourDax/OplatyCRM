"""Standalone Qt preview of the Oplati payment browser."""
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QDate, QModelIndex, Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDateEdit, QFileDialog, QHeaderView, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QSplitter, QTableView,
    QTreeView, QVBoxLayout, QWidget,
)

from payment_mode import PaymentMode
from payments import ClassPayments, DailyReport, Payment, SchoolPayments, read_payments


class PaymentsTable(QAbstractTableModel):
    columns = ("Участник", "Класс", "Сумма, ₽", "Кол-во", "Заказ")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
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
        return (row.name, f"{row.grade} {row.letter}".strip(), row.amount, row.quantity, row.order_id)[index.column()]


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
    entry_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Oplati — прототип Qt")
        self.resize(1290, 755)
        self.setMinimumSize(980, 590)
        self.source = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.imported.connect(self.finish_import, Qt.ConnectionType.QueuedConnection)

        center = QWidget()
        self.setCentralWidget(center)
        layout = QVBoxLayout(center)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.open_file = QPushButton("Открыть Excel…")
        self.open_file.clicked.connect(self.choose_file)
        self.demo = QPushButton("Демо")
        self.demo.clicked.connect(self.show_demo)
        self.date = QDateEdit(QDate.currentDate().addDays(-1))
        self.date.setCalendarPopup(True)
        self.date.dateChanged.connect(self.refresh)
        self.mode = QComboBox()
        for mode in PaymentMode:
            self.mode.addItem(mode.label, mode)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.summary = QLabel()
        for widget in (self.open_file, self.demo, self.date, self.mode, self.summary):
            toolbar.addWidget(widget)
        toolbar.addStretch()

        split = QSplitter()
        layout.addWidget(split, 1)
        self.schools = QTreeView()
        self.schools.setUniformRowHeights(True)
        self.groups = QStandardItemModel(self.schools)
        self.groups.setHorizontalHeaderLabels(("Школа / класс", "Оплат"))
        self.schools.setModel(self.groups)
        self.schools.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.schools.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.schools.setColumnWidth(1, 70)
        self.schools.selectionModel().currentChanged.connect(self.select_group)
        split.addWidget(self.schools)

        table = QTableView()
        self.payments = PaymentsTable(table)
        table.setModel(self.payments)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(0, 340)
        table.setAlternatingRowColors(True)
        split.addWidget(table)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(1, 1)
        split.setSizes([320, 960])
        self.refresh()

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите выгрузку оплат", "", "Excel (*.xlsx)")
        if path:
            self.open_file.setEnabled(False)
            self.statusBar().showMessage("Читаю Excel…")
            future = self.executor.submit(read_payments, Path(path))
            future.add_done_callback(lambda completed: self.imported.emit(completed))

    def finish_import(self, future):
        self.open_file.setEnabled(True)
        self.statusBar().clearMessage()
        try:
            self.source = future.result()
        except Exception as error:
            QMessageBox.warning(self, "Ошибка импорта", str(error))
            return
        self.refresh()

    def show_demo(self):
        self.source = None
        self.refresh()

    def refresh(self):
        day = self.date.date().toPython()
        mode = self.mode.currentData()
        report = demo_report(day, mode) if self.source is None else self.source.report(day, mode)
        label = "Демо" if self.source is None else "Excel"
        self.summary.setText(f"{label} · {report.count:,} оплат · {report.total:,} ₽".replace(",", " "))
        self.groups.removeRows(0, self.groups.rowCount())
        self.payments.set_rows(())
        for school in report.schools:
            school_item = self.make_item(school.name, school)
            self.groups.appendRow((school_item, self.make_item(str(school.count))))
            for group in school.classes:
                school_item.appendRow((self.make_item(group.label, group), self.make_item(str(len(group.payments)))))
        first = self.groups.index(0, 0)
        if first.isValid():
            self.schools.expand(first)
            self.schools.setCurrentIndex(first)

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
        self.payments.set_rows(rows)


def main():
    app = QApplication(sys.argv)
    window = Preview()
    app.aboutToQuit.connect(lambda: window.executor.shutdown(wait=True, cancel_futures=True))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
