from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from workspace_ui import payment_status
from payment_mode import PaymentMode
from reconciliation import HALF_PAYMENT_REASON, GROUP_PAYMENT_STATUS, deal_branch


class PaymentsTable(QAbstractTableModel):
    columns = ("Ученик", "Оплата", "Шт.", "Сверка", "Дата")
    date_column = len(columns) - 1

    def __init__(self, parent):
        super().__init__(parent)
        self.new_orders = set()
        self.rows = ()
        self.statuses = {}
        self.branches = {}
        self.reviews = {}
        self.tariffs = PaymentMode.NEW_YEAR.tariffs
        self.warning = self.warning_text = None
        self.tariff_color = self.tariff_text = None
        self.date_format = None

    def set_rows(self, rows, statuses=None, reviews=None, branches=None):
        self.beginResetModel()
        self.rows = rows
        self.statuses = statuses or {}
        self.branches = branches or {}
        self.reviews = reviews or {}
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
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        review = self.reviews.get(row.order_id)
        tariff_review = row.needs_tariff_review(self.tariffs)
        if role in (Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ForegroundRole):
            if review or tariff_review:
                if row.is_half_or_multiple(self.tariffs) and (
                    not review or review == HALF_PAYMENT_REASON or review.startswith(GROUP_PAYMENT_STATUS)
                ):
                    return self.tariff_color if role == Qt.ItemDataRole.BackgroundRole else self.tariff_text
                return self.warning if role == Qt.ItemDataRole.BackgroundRole else self.warning_text
            return None
        status = self.statuses.get(row.order_id, "")
        if index.column() == self.date_column:
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignCenter
            if row.day is not None and self.date_format:
                if role == Qt.ItemDataRole.ToolTipRole:
                    return row.day.strftime("%d.%m.%Y")
                if role == Qt.ItemDataRole.DisplayRole:
                    return row.day.strftime(self.date_format)
            return None
        deal = self.branches.get(row.order_id)
        if role == Qt.ItemDataRole.ToolTipRole:
            if index.column() == 0:
                return f"{row.name}\n{deal.title} · {deal.deal_id}" if deal else row.name
            return review or ("Сумма или состав заказа требуют проверки" if tariff_review else status)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        quantity = "" if row.quantity is None else str(row.quantity).replace(".", ",")
        status = payment_status(row, status, review, self.tariffs)
        if row.order_id in self.new_orders:
            status = "Новая оплата" if status == "Ожидает сверки" else "Новая · " + status
        if deal and index.column() == 3:
            branch = deal_branch(deal.title).upper() or f"№{deal.deal_id}"
            return f"{branch} · {status}"
        return (row.name, money(row.amount), quantity, status)[index.column()]


class ComparisonTable(QAbstractTableModel):
    def __init__(self, parent, date_format):
        super().__init__(parent)
        self.date_format = date_format
        columns = ("Ученик", "Школа", "Оплата", "Карточка", "Сверка")
        self.columns = (*columns, "Дата") if date_format else columns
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
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columns[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        payment = row.payment
        column = index.column()
        if column == 5:
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignCenter
            if role == Qt.ItemDataRole.ToolTipRole and payment.day:
                return payment.day.strftime("%d.%m.%Y")
        if role == Qt.ItemDataRole.DisplayRole:
            if column == 5:
                return payment.day.strftime(self.date_format) if payment.day else ""
            return (payment.name, payment.school, money(payment.amount),
                    row.deal.title if row.deal else "", row.status)[column]
        return None


def money(amount):
    return f"{amount:,}".replace(",", " ") + " ₽"
