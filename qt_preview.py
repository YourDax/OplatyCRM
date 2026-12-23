"""Qt desktop application for Oplati."""
import os
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread

from PySide6.QtCore import QAbstractTableModel, QDate, QModelIndex, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHeaderView, QHBoxLayout,
    QLabel, QMainWindow, QMessageBox, QPushButton, QSplitter, QStyle, QTabWidget, QTableView, QToolButton,
    QPlainTextEdit, QProgressBar, QInputDialog, QLineEdit,
    QSizePolicy, QTreeView, QVBoxLayout, QWidget,
)

from appearance import Appearance, ILLUSTRATED_THEMES, SCHEMES, load_appearance, save_appearance
from class_progress import ClassProgress
from crm_browser import BrowserCrm, BrowserError, CrmRefreshCancelled
from excel_report import save_report
from alias_cloud_store import DEFAULT_ALIAS_ENDPOINT, CloudAliasStore
from payment_mode import (
    PaymentMode, load_payment_mode, load_tariffs, save_payment_mode, save_tariffs, validate_tariffs,
)
import updater
from payments import ClassPayments, DailyReport, PaymentPeriod, SchoolPayments, key as payment_key, read_payments
from qt_appearance import (
    FESTIVE_COLORS, THEME_PREVIEW_SIZE, WORKSPACE_THEMES,
    HolidayHeader, SchoolsTree, StartupSplash, ThemeWorkspace, UploadBanner,
    theme_preview_icon,
)
from qt_editing import QtEditing
from school_alias_sync import SchoolAliasSync
from reconciliation import (
    SCHOOL_NAMES_KEY, load_mappings, load_school_aliases, mapping_key, normalize, reconcile,
    save_mappings,
)


ICON_PATH = Path(__file__).with_name("oplati.ico")


def load_qt_appearance(profile, local):
    settings = profile / "appearance.json"
    if not settings.is_file():
        settings = local / "Oplati" / "appearance.json"
    return load_appearance(settings, default=Appearance(scheme="fir_dark"))


def resolve_qt_appearance(appearance):
    if appearance.scheme == "system":
        dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        return replace(appearance, scheme="dark" if dark else "light")
    return appearance


class ActionRow(QWidget):
    def __init__(self, *buttons):
        super().__init__()
        self.buttons = buttons
        self.actions = QHBoxLayout(self)
        self.actions.setContentsMargins(0, 0, 0, 0)
        for button in buttons:
            self.actions.addWidget(button)
        self.actions.addStretch()

    def minimumSizeHint(self):
        return QSize(max(button.minimumSizeHint().width() for button in self.buttons),
                     self.actions.minimumSize().height())

    def resizeEvent(self, event):
        spacing = self.actions.spacing() * (len(self.buttons) - 1)
        needed = spacing + sum(button.sizeHint().width() for button in self.buttons)
        direction = QBoxLayout.Direction.LeftToRight if event.size().width() >= needed else QBoxLayout.Direction.TopToBottom
        self.actions.setDirection(direction)
        super().resizeEvent(event)


class PaymentsTable(QAbstractTableModel):
    columns = ("Имя в выгрузке", "Оплата", "Поз.", "Сверка", "Дата")
    date_column = len(columns) - 1

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()
        self.statuses = {}
        self.reviews = {}
        self.tariffs = PaymentMode.NEW_YEAR.tariffs
        self.warning = self.warning_text = None
        self.date_format = None

    def set_rows(self, rows, statuses=None, reviews=None):
        self.beginResetModel()
        self.rows = rows
        self.statuses = statuses or {}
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
        if role == Qt.ItemDataRole.ToolTipRole:
            return review or ("Сумма или состав заказа требуют проверки" if tariff_review else status)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        quantity = "" if row.quantity is None else str(row.quantity).replace(".", ",")
        if status != "Обработано" and (review or tariff_review):
            status = "Проверить"
        return (row.name, money(row.amount), quantity, status)[index.column()]


class ComparisonTable(QAbstractTableModel):
    def __init__(self, parent, date_format):
        super().__init__(parent)
        self.date_format = date_format
        columns = ("Имя в выгрузке", "Школа", "Оплата", "Карточка", "Сверка")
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


class Preview(QMainWindow, QtEditing):
    imported = Signal(object)
    crm_finished = Signal(object)
    crm_action_finished = Signal(object)
    crm_startup_status = Signal(str)
    quick_alias_saved = Signal(object)
    alias_refresh_finished = Signal(object)
    update_notice = Signal(str)
    entry_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self.resize(1290, 755)
        self.setMinimumSize(980, 590)
        self.setAcceptDrops(True)
        self.source = None
        self.browser_connected = False
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.alias_pool = ThreadPoolExecutor(max_workers=1)
        self.alias_refresh_future = None
        self.alias_dialog = None
        self.shown_alias_conflicts = set()
        self.imported.connect(self.finish_import, Qt.ConnectionType.QueuedConnection)
        self.update_notice.connect(self.show_update_notice, Qt.ConnectionType.QueuedConnection)

        local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        profile = local / ("Oplati" if self.release_build() else "OplatiQtPreview")
        self.crm_dir = local / "Oplati" / "amoCRM" / "fmaniaamo.amocrm.ru"
        cloud = CloudAliasStore(DEFAULT_ALIAS_ENDPOINT) if self.release_build() else None
        self.alias_sync = SchoolAliasSync(self.crm_dir / "school-aliases.json", cloud=cloud)
        browser_profile = self.crm_dir / "browser-profile" if self.release_build() else profile / "browser-profile"
        self.browser = BrowserCrm(browser_profile, startup_status=self.crm_startup_status.emit)
        self.crm_pool = ThreadPoolExecutor(max_workers=1)
        self.crm_refresh = None
        self.crm_refresh_scope = None
        self.crm_writing_debt = False
        self.deal_request_lock = Lock()
        self.pending_deal = None
        self.deal_open_generation = 0
        self.opening_deal = None
        self.crm_finished.connect(self.finish_crm, Qt.ConnectionType.QueuedConnection)
        self.crm_action_finished.connect(self.finish_crm_action, Qt.ConnectionType.QueuedConnection)
        self.crm_startup_status.connect(self.show_crm_startup_status, Qt.ConnectionType.QueuedConnection)
        self.quick_alias_saved.connect(self.finish_quick_alias, Qt.ConnectionType.QueuedConnection)
        self.alias_refresh_finished.connect(self.finish_alias_refresh, Qt.ConnectionType.QueuedConnection)
        self.snapshot = self.reconciliation_snapshot = None
        self.crm_excluded = frozenset()
        self.comparison = None
        self.class_view = None
        self.current_class = None
        self.payment_edits = {}
        self.roster_edits = {}
        self.confirmed = {}
        self.own_appearance_path = profile / "appearance.json"
        self.mode_path = profile / "payment-mode.txt"
        self.tariff_path = profile / "payment-tariffs.json"
        self.tariff_settings = load_tariffs(self.tariff_path)
        self.appearance = load_qt_appearance(profile, local)
        self.source_path = None
        self.marked = set()
        self.saved = None

        center = QWidget()
        center.setObjectName("canvas")
        self.setCentralWidget(center)
        outer = QVBoxLayout(center)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.hero = HolidayHeader()
        self.hero.setObjectName("hero")
        outer.addWidget(self.hero)
        self.hero_layout = QHBoxLayout(self.hero)
        brand = QLabel()
        brand.setPixmap(QIcon(str(ICON_PATH)).pixmap(32, 32))
        self.hero_layout.addWidget(brand)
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
        self.current_mode = load_payment_mode(self.mode_path)
        theme_label = QLabel("Тема")
        theme_label.setObjectName("heroSubtitle")
        self.theme_picker = QComboBox()
        self.theme_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.theme_picker.setMinimumContentsLength(16)
        self.theme_picker.setAccessibleName("Тема оформления")
        for key in ("fir_dark", "fir", "new_year_night", "frost"):
            self.theme_picker.addItem(SCHEMES[key][0], key)
        self.theme_picker.insertSeparator(self.theme_picker.count())
        for key in ("system", "light", "dark"):
            self.theme_picker.addItem(SCHEMES[key][0], key)
        self.theme_picker.insertSeparator(self.theme_picker.count())
        for key, (title, _) in SCHEMES.items():
            if self.theme_picker.findData(key) == -1:
                self.theme_picker.addItem(title, key)
        self.theme_picker.activated.connect(self.select_theme)
        theme_label.setBuddy(self.theme_picker)
        self.hero_layout.addWidget(theme_label)
        self.hero_layout.addWidget(self.theme_picker)
        self.version_button = self.button(f"v{updater.VERSION}", self.check_updates)
        self.version_button.setObjectName("appVersion")
        self.version_button.setAccessibleName(f"Версия v{updater.VERSION}. Проверить обновления")
        self.version_button.setToolTip("Проверить обновления")
        self.hero_layout.addWidget(self.version_button)
        self.hero_layout.addWidget(self.button("Настройки", self.show_settings))
        self.trim = QFrame()
        self.trim.setObjectName("trim")
        self.trim.setFixedHeight(3)
        outer.addWidget(self.trim)

        self.body = ThemeWorkspace()
        outer.addWidget(self.body, 1)
        self.body_layout = QVBoxLayout(self.body)
        self.upload_banner = UploadBanner()
        self.upload_banner.clicked.connect(self.choose_file)
        self.body_layout.addWidget(self.upload_banner)
        self.toolbar = QFrame()
        self.toolbar.setObjectName("panel")
        self.body_layout.addWidget(self.toolbar)
        self.toolbar_grid = QGridLayout(self.toolbar)
        self.open_file = self.button("Загрузить Excel…", self.choose_file)
        self.history = self.button("История…", self.show_history)
        self.file_label = QLabel()
        self.file_label.setObjectName("muted")
        self.file_label.setMinimumWidth(0)
        yesterday = date.today() - timedelta(days=1)
        self.period = PaymentPeriod(yesterday, yesterday)
        self.period_label = QLabel("Период оплат", self.toolbar)
        self.period_button = self.button(self.period.label(), self.choose_period)
        self.period_button.setToolTip("Выбрать период оплат")
        self.period_button.setAccessibleName(f"Период оплат: {self.period.label()}")
        self.yesterday = self.button("Вчера", self.select_yesterday)
        self.export = self.button("Сохранить Excel…", self.export_file)
        self.open_report_button = self.button("Открыть отчёт", self.open_saved_report)
        self.crm_button = self.button("Подключить amoCRM…", lambda: self.connect_crm())
        self.crm_label = QLabel("Подключите amoCRM для сверки с должниками.")
        self.crm_label.setObjectName("muted")
        self.crm_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.crm_label.setWordWrap(True)
        self.crm_loading = QFrame(self.toolbar)
        self.crm_loading.setObjectName("crmLoading")
        crm_loading_layout = QHBoxLayout(self.crm_loading)
        crm_loading_layout.setContentsMargins(10, 5, 10, 5)
        caption = QLabel("Загрузка amoCRM")
        caption.setObjectName("crmLoadingTitle")
        self.crm_progress = QProgressBar()
        self.crm_progress.setObjectName("crmProgress")
        self.crm_progress.setAccessibleName("Идёт загрузка данных amoCRM")
        self.crm_progress.setRange(0, 0)
        self.crm_progress.setTextVisible(False)
        self.crm_progress.setFixedSize(72, 10)
        self.crm_stage = QLabel()
        self.crm_stage.setWordWrap(True)
        crm_loading_layout.addWidget(caption)
        crm_loading_layout.addWidget(self.crm_progress)
        crm_loading_layout.addWidget(self.crm_stage, 1)
        self.crm_loading.hide()
        self.cancel_crm_button = self.button("Отменить", self.cancel_crm)
        self.cancel_crm_button.setToolTip("Отменить обновление amoCRM")
        self.cancel_crm_button.setAccessibleName("Отменить обновление amoCRM")
        self.cancel_crm_button.hide()
        self.crm_controls = QWidget()
        crm_controls = QHBoxLayout(self.crm_controls)
        crm_controls.setContentsMargins(0, 0, 0, 0)
        crm_controls.addWidget(self.crm_button)
        crm_controls.addWidget(self.cancel_crm_button)
        self.alias_button = self.button("Сокращения школ…", lambda: self.edit_aliases())
        self.compare_button = self.button("Сверка с должниками", self.show_comparison)

        self.metrics = QWidget()
        metrics = QHBoxLayout(self.metrics)
        metrics.setContentsMargins(0, 0, 0, 0)
        self.body_layout.addWidget(self.metrics)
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

        self.workspace = split = QSplitter()
        self.body_layout.addWidget(split, 1)
        school_panel = QFrame()
        school_panel.setObjectName("panel")
        school_layout = QVBoxLayout(school_panel)
        school_title = QLabel("Школы и классы")
        school_title.setObjectName("sectionTitle")
        school_layout.addWidget(school_title)
        self.schools = SchoolsTree()
        self.schools.setObjectName("schools")
        school_layout.addWidget(self.schools, 1)
        self.schools.setUniformRowHeights(True)
        self.groups = QStandardItemModel(self.schools)
        self.groups.setHorizontalHeaderLabels(("Школа / класс", "Оплат", "Готово"))
        self.schools.setModel(self.groups)
        self.schools.header().setStretchLastSection(False)
        self.schools.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.schools.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.schools.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.schools.setColumnWidth(1, 56)
        self.schools.setColumnWidth(2, 90)
        progress_header = self.groups.horizontalHeaderItem(2)
        progress_header.setToolTip("Нажмите в колонке «Готово» или нажмите Пробел на строке.")
        self.schools.selectionModel().currentChanged.connect(self.change_group)
        self.schools.clicked.connect(self.toggle_progress)
        self.schools.progress_requested.connect(self.toggle_progress)
        split.addWidget(school_panel)

        workspace = QFrame()
        workspace.setObjectName("panel")
        workspace_layout = QVBoxLayout(workspace)
        self.class_title = QLabel("Выберите школу или класс")
        self.class_title.setObjectName("sectionTitle")
        self.class_info = QLabel()
        self.class_info.setObjectName("muted")
        class_header = QHBoxLayout()
        class_heading = QVBoxLayout()
        class_heading.setSpacing(2)
        class_heading.addWidget(self.class_title)
        class_heading.addWidget(self.class_info)
        class_header.addLayout(class_heading, 1)
        self.open_deal = self.button("Открыть в amoCRM", self.open_selected_deal, primary=True)
        self.write_debt_button = self.button("Обновить долг в amoCRM", self.update_debt)
        self.class_actions = ActionRow(self.open_deal, self.write_debt_button)
        class_header.addWidget(self.class_actions)
        workspace_layout.addLayout(class_header)
        self.branch_picker = QComboBox()
        self.branch_picker.hide()
        self.branch_picker.currentIndexChanged.connect(
            lambda: self.select_group(self.schools.currentIndex(), None))
        workspace_layout.addWidget(self.branch_picker)
        self.quick_alias_row = QWidget()
        quick_alias_layout = QHBoxLayout(self.quick_alias_row)
        quick_alias_layout.setContentsMargins(0, 0, 0, 4)
        quick_alias_layout.addWidget(QLabel("Сокращение в amoCRM"))
        self.quick_alias = QLineEdit()
        self.quick_alias.setPlaceholderText("Например, Щ_24")
        self.quick_alias.textChanged.connect(self.update_quick_alias_status)
        self.quick_alias.returnPressed.connect(self.save_quick_alias)
        quick_alias_layout.addWidget(self.quick_alias)
        self.quick_alias_save = self.button("Сохранить", self.save_quick_alias)
        quick_alias_layout.addWidget(self.quick_alias_save)
        self.quick_alias_status = QLabel()
        self.quick_alias_status.setObjectName("muted")
        quick_alias_layout.addWidget(self.quick_alias_status)
        workspace_layout.addWidget(self.quick_alias_row)
        self.quick_alias_row.hide()
        self.quick_alias_school = None
        tabs = QTabWidget()
        workspace_layout.addWidget(tabs, 1)
        comparison = QSplitter()
        tabs.addTab(comparison, "Сверка класса")
        paid_panel = QWidget()
        paid = QVBoxLayout(paid_panel)
        paid.setContentsMargins(4, 4, 4, 4)
        paid.addWidget(QLabel("Оплаты из выгрузки"))
        table = QTableView()
        self.payment_table = table
        self.payments = PaymentsTable(table)
        table.setModel(self.payments)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(PaymentsTable.date_column, QHeaderView.ResizeMode.ResizeToContents)
        table.setColumnHidden(PaymentsTable.date_column, True)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)
        for column, width in enumerate((76, 40, 90), 1):
            table.setColumnWidth(column, width)
        table.setAlternatingRowColors(True)
        paid.addWidget(table, 1)
        payment_actions = QGridLayout()
        self.payment_buttons = [
            self.button("Добавить", lambda: self.edit_payment(add=True)),
            self.button("Изменить", self.edit_payment),
            self.button("Удалить", self.delete_payment),
            self.button("Восстановить", self.reset_payments),
        ]
        for index, button in enumerate(self.payment_buttons):
            payment_actions.addWidget(button, index // 2, index % 2)
        paid.addLayout(payment_actions)
        table.doubleClicked.connect(lambda _index: self.edit_payment())
        table.selectionModel().currentChanged.connect(lambda *_: self.update_actions())
        comparison.addWidget(paid_panel)
        debt_panel = QWidget()
        debt = QVBoxLayout(debt_panel)
        debt.setContentsMargins(4, 4, 4, 4)
        self.debt_title = QLabel("Должники после сверки")
        debt.addWidget(self.debt_title)
        self.debt_summary = QLabel()
        self.debt_summary.setObjectName("muted")
        debt.addWidget(self.debt_summary)
        self.copy_debt = self.button("Копировать", self.copy_debtors, primary=True)
        self.copy_debt.setAccessibleName("Скопировать должников")
        self.paste_debt = self.button("Вставить должников…", lambda: self.edit_roster("debt"))
        self.remove_debt = self.button("", self.remove_debtors)
        self.remove_debt.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TrashIcon))
        self.remove_debt.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.remove_debt.setToolTip("Убрать выбранных должников")
        self.remove_debt.setAccessibleName(self.remove_debt.toolTip())
        debt.addWidget(ActionRow(self.copy_debt, self.paste_debt, self.remove_debt))
        debt_table = self.debt_table = QTreeView()
        debt_table.setRootIsDecorated(False)
        debt_table.setAlternatingRowColors(True)
        debt_table.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        debt_model = self.debt_model = QStandardItemModel(debt_table)
        debt_model.setHorizontalHeaderLabels(("Имя",))
        debt_table.setModel(debt_model)
        debt.addWidget(debt_table, 1)
        self.edit_debt = self.button("Изменить…", lambda: self.edit_roster("result"))
        debt.addWidget(self.edit_debt, alignment=Qt.AlignmentFlag.AlignLeft)
        debt_table.selectionModel().selectionChanged.connect(lambda *_: self.update_actions())
        comparison.addWidget(debt_panel)
        comparison.setStretchFactor(0, 1)
        comparison.setStretchFactor(1, 1)
        comparison.setSizes([460, 440])
        self.rosters = []
        self.roster_buttons = []
        self.paste_order = self.button("Вставить список на заказ…", lambda: self.edit_roster("paste_order"))
        for section, caption in (("order", "Список на заказ"), ("raw", "Долг из amoCRM")):
            page = QWidget()
            roster_layout = QVBoxLayout(page)
            text = QPlainTextEdit()
            text.setReadOnly(True)
            roster_layout.addWidget(text)
            edit = self.button("Редактировать…", lambda _checked=False, key=section: self.edit_roster(key))
            if section == "order":
                roster_layout.addWidget(ActionRow(edit, self.paste_order))
            else:
                roster_layout.addWidget(edit, alignment=Qt.AlignmentFlag.AlignLeft)
            tabs.addTab(page, caption)
            self.rosters.append(text)
            self.roster_buttons.append(edit)
        split.addWidget(workspace)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 1020])
        self.footer = QLabel()
        self.footer.setObjectName("muted")
        self.footer_bar = QWidget()
        footer = QHBoxLayout(self.footer_bar)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(self.footer, 1)
        self.warnings_button = self.button("Предупреждения", self.show_warnings)
        footer.addWidget(self.warnings_button)
        self.body_layout.addWidget(self.footer_bar)
        self.welcome_space = QWidget()
        self.body_layout.addWidget(self.welcome_space, 1)
        self.apply_appearance()
        QApplication.styleHints().colorSchemeChanged.connect(self.system_theme_changed)
        self.refresh()
        self.alias_retry_timer = QTimer(self)
        if cloud is not None:
            self.refresh_cloud_aliases()
            self.alias_retry_timer.timeout.connect(self.refresh_cloud_aliases)
            self.alias_retry_timer.start(180_000)

    def refresh_cloud_aliases(self):
        if self.crm_refresh is None:
            self.queue_alias_refresh().add_done_callback(self.alias_refresh_finished.emit)

    def queue_alias_refresh(self):
        if self.alias_refresh_future is None or self.alias_refresh_future.done():
            self.alias_refresh_future = self.alias_pool.submit(self.alias_sync.refresh)
        return self.alias_refresh_future

    def finish_alias_refresh(self, future):
        if future.cancelled():
            return
        try:
            shared = future.result()
        except (OSError, ValueError):
            return
        self.show_alias_conflicts(shared)

    def show_alias_conflicts(self, shared):
        conflicts = {(key, options) for key, options in shared.conflicts.items()}
        self.shown_alias_conflicts.intersection_update(conflicts)
        if not (conflicts - self.shown_alias_conflicts) or self.alias_dialog is not None:
            return
        if QApplication.activeModalWidget() is None:
            self.edit_aliases(shared)

    @staticmethod
    def release_build():
        return sys.platform == "win32" and getattr(sys, "frozen", False)

    @staticmethod
    def button(text, action, *, primary=False):
        button = QPushButton(text)
        button.setMinimumHeight(36 if primary else 32)
        if primary:
            button.setObjectName("primaryAction")
        button.clicked.connect(action)
        return button

    def switch_mode(self, mode):
        try:
            save_payment_mode(self.mode_path, mode)
        except OSError as error:
            QMessageBox.warning(self, "Режим сверки", str(error))
            self.mode_buttons[mode].setChecked(False)
            self.mode_buttons[self.current_mode].setChecked(True)
            return
        self.current_mode = mode
        self.refresh()
        if self.browser_connected and self.crm_button.isEnabled() and self.source is not None:
            self.connect_crm(manual=False)

    def apply_appearance(self):
        resolved = resolve_qt_appearance(self.appearance)
        palette = resolved.palette
        modern = self.appearance.modern
        festive = FESTIVE_COLORS.get(self.appearance.scheme)
        illustrated = ILLUSTRATED_THEMES.get(self.appearance.scheme)
        if illustrated:
            festive = (palette.header, palette.accent, illustrated.wash)
        colors = QPalette()
        for role, color in {
            QPalette.ColorRole.Window: palette.canvas,
            QPalette.ColorRole.WindowText: palette.text,
            QPalette.ColorRole.Base: palette.surface,
            QPalette.ColorRole.AlternateBase: palette.stripe,
            QPalette.ColorRole.Text: palette.text,
            QPalette.ColorRole.Button: palette.stripe,
            QPalette.ColorRole.ButtonText: palette.text,
            QPalette.ColorRole.Highlight: palette.selection,
            QPalette.ColorRole.HighlightedText: palette.text,
            QPalette.ColorRole.PlaceholderText: palette.muted,
            QPalette.ColorRole.ToolTipBase: palette.surface,
            QPalette.ColorRole.ToolTipText: palette.text,
            QPalette.ColorRole.Link: palette.accent,
            QPalette.ColorRole.BrightText: palette.on_accent,
        }.items():
            colors.setColor(role, QColor(color))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
            colors.setColor(QPalette.ColorGroup.Disabled, role, QColor(palette.disabled_text))
        QApplication.setPalette(colors)
        self.payments.warning = QColor(palette.warning)
        self.payments.warning_text = QColor(palette.warning_text)
        self.payment_table.viewport().update()
        self.title.setText("Оплаты по школам")
        self.theme_picker.setCurrentIndex(self.theme_picker.findData(self.appearance.scheme))
        banana = resolved.scheme == "banana"
        self.trim.setVisible(festive is not None or banana)
        has_background = resolved.scheme in WORKSPACE_THEMES
        self.body.set_scheme(resolved.scheme if has_background else None)
        self.upload_banner.set_appearance(resolved)
        self.hero.set_appearance(self.appearance)
        self.schools.set_appearance(self.appearance)
        self.apply_window_layout()
        accent = self.open_file if modern else self.export
        self.open_file.setObjectName("")
        self.export.setObjectName("")
        accent.setObjectName("accent")
        trim = (f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 transparent, "
                f"stop:0.35 {festive[1]}, stop:0.67 {festive[2]}, stop:1 transparent)"
                if festive else palette.accent)
        surface = QColor(palette.surface)
        panel_opacity = 174 if banana else 195
        panel_background = (f"rgba({surface.red()}, {surface.green()}, {surface.blue()}, {panel_opacity})"
                            if has_background else palette.surface)
        splitter_background = "transparent" if has_background else palette.canvas
        themed_tables = """
            #themeWorkspace QTreeView, #themeWorkspace QTableView { background: transparent; }
        """ if banana else ""
        self.setStyleSheet(f"""
            QWidget {{ font: 10pt "Segoe UI"; color: {palette.text}; }}
            #canvas, QDialog, QMessageBox, QMenu {{ background: {palette.canvas}; }}
            #panel {{ background: {panel_background}; border-radius: {8 if festive or banana else 0}px; }}
            QTabWidget::pane {{ background: {"transparent" if banana else palette.surface};
                border-radius: {8 if festive or banana else 0}px; }}
            #hero {{ background: {palette.header}; }}
            #heroTitle {{ color: {palette.header_text}; font: 600 {18 if modern else 22}pt "Segoe UI"; }}
            #heroSubtitle {{ color: {palette.header_muted}; }}
            #appVersion {{ color: {palette.on_accent}; background: {palette.accent};
                border: 1px solid {palette.accent}; border-radius: 6px; font-weight: 600; padding: 3px 9px; }}
            #appVersion:hover, #appVersion:focus {{ background: {palette.accent_hover}; border-color: {palette.on_accent}; }}
            #trim {{ background: {trim}; }}
            #muted {{ color: {palette.muted}; }}
            QFrame#crmLoading {{
                background: {palette.surface}; border: 1px solid {palette.accent}; border-radius: 6px;
            }}
            QLabel#crmLoadingTitle {{ font-weight: 600; }}
            QProgressBar#crmProgress {{ background: {palette.stripe}; border: 1px solid {palette.border}; }}
            QProgressBar#crmProgress::chunk {{ background: {palette.accent}; }}
            #sectionTitle {{ color: {palette.title}; font: 600 14pt "Segoe UI"; }}
            #value {{ color: {palette.title}; font: 600 {13 if modern else 17}pt "Segoe UI"; }}
            QTreeView, QTableView, QPlainTextEdit, QInputDialog, QLineEdit, QDateEdit {{
                background: {palette.surface}; alternate-background-color: {palette.stripe};
                border: 1px solid {palette.border}; selection-background-color: {palette.selection};
                selection-color: {palette.text};
            }}
            QHeaderView::section, QTabBar::tab {{
                background: {palette.stripe}; border: 1px solid {palette.border}; padding: 4px 8px;
            }}
            QComboBox {{
                background: {palette.surface}; border: 1px solid {palette.border};
                border-radius: 5px; padding: 4px 20px 4px 8px; min-height: 22px;
            }}
            QComboBox:focus {{ border-color: {palette.accent}; }}
            QPushButton {{
                background: {palette.stripe}; border: 1px solid {palette.border};
                border-radius: 5px; padding: 4px 9px; min-height: 22px;
            }}
            QToolButton#themeCard {{
                background: {palette.surface}; border: 2px solid {palette.border};
                border-radius: 7px; padding: 5px;
            }}
            QToolButton#themeCard:hover {{ background: {palette.hover}; }}
            QToolButton#themeCard:checked {{
                background: {palette.selection}; border-color: {palette.accent}; font-weight: 600;
            }}
            QToolButton#themeCard:focus {{ border: 2px dashed {palette.accent}; }}
            QPushButton#primaryAction {{
                font-weight: 600; min-height: 26px;
            }}
            QPushButton#uploadBanner {{ min-height: 132px; max-height: 132px; padding: 0; border: 0; }}
            QPushButton#uploadBanner:focus {{ padding: 0; border: 0; }}
            QAbstractItemView::item:selected, QMenu::item:selected {{
                background: {palette.selection}; color: {palette.text};
            }}
            QCalendarWidget QWidget#qt_calendar_navigationbar {{ background: {palette.header}; }}
            QCalendarWidget QToolButton {{ color: {palette.header_text}; background: {palette.header}; }}
            QCalendarWidget QToolButton:hover {{ background: {palette.accent}; color: {palette.on_accent}; }}
            QTabBar::tab:selected, QPushButton:hover {{ background: {palette.hover}; }}
            QPushButton:disabled {{ background: {palette.disabled}; color: {palette.disabled_text}; }}
            QPushButton#accent:enabled, QPushButton#primaryAction:enabled, QFrame#hero QPushButton:checked {{
                background: {palette.accent}; color: {palette.on_accent};
            }}
            QPushButton#accent:hover, QPushButton#primaryAction:hover {{
                border-color: {palette.on_accent};
            }}
            QPushButton:focus {{
                border: 2px solid {palette.accent}; padding: 3px 8px;
            }}
            QPushButton#accent:focus, QPushButton#primaryAction:focus, QFrame#hero QPushButton:checked:focus {{
                border-color: {palette.on_accent};
            }}
            QTreeView#schools::item {{ min-height: 22px; }}
            QTreeView#schools::indicator {{ width: 16px; height: 16px; }}
            QTreeView#schools::indicator:unchecked {{
                border: 1px solid {palette.muted}; border-radius: 3px; background: {palette.surface};
            }}
            QSplitter::handle {{ background: {splitter_background}; }}
            {themed_tables}
        """)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "compact_layout") and self.compact_layout != (self.appearance.modern or self.height() < 690):
            self.apply_window_layout()

    def apply_window_layout(self):
        modern = self.appearance.modern
        compact = self.compact_layout = modern or self.height() < 690
        self.subtitle.setVisible(not compact)
        hero_side, hero_vertical = (18, 5) if compact else (25, 12)
        self.hero_layout.setContentsMargins(hero_side, hero_vertical, hero_side, hero_vertical)
        body_side = 14 if compact else 22
        has_background = self.appearance.scheme in WORKSPACE_THEMES
        roomy_background = has_background and not (compact and self.appearance.scheme == "banana")
        if roomy_background:
            body_side += 13
        self.body_layout.setContentsMargins(body_side, 14 if roomy_background else 8, body_side, 6)
        self.body_layout.setSpacing(10 if roomy_background else -1)
        toolbar_vertical = 5 if compact else 8
        self.toolbar_grid.setContentsMargins(12, toolbar_vertical, 12, toolbar_vertical)
        self.open_file.setText("Загрузить Excel…" if modern else "Загрузить оплаты…")
        self.period_label.setVisible(not compact)
        while self.toolbar_grid.count():
            self.toolbar_grid.takeAt(0)
        for column in range(10):
            self.toolbar_grid.setColumnStretch(column, int(column == 1))
        if compact:
            controls = (self.open_file, self.file_label, self.period_button, self.yesterday,
                        self.history, self.export, self.open_report_button)
            for column, widget in enumerate(controls):
                self.toolbar_grid.addWidget(widget, 0, column)
            self.toolbar_grid.addWidget(self.crm_controls, 1, 0)
            self.toolbar_grid.addWidget(self.crm_label, 1, 1, 1, 3)
            self.toolbar_grid.addWidget(self.alias_button, 1, 4, 1, 2)
            self.toolbar_grid.addWidget(self.compare_button, 1, 6, 1, 2)
            self.toolbar_grid.addWidget(self.crm_loading, 2, 0, 1, 8)
        else:
            for column, widget in ((0, self.open_file), (1, self.file_label), (4, self.export),
                                   (5, self.open_report_button)):
                self.toolbar_grid.addWidget(widget, 0, column, 2, 1)
            for column, top, bottom in ((2, self.period_label, self.period_button),
                                        (3, self.history, self.yesterday)):
                self.toolbar_grid.addWidget(top, 0, column)
                self.toolbar_grid.addWidget(bottom, 1, column)
            self.toolbar_grid.addWidget(self.crm_controls, 2, 0)
            self.toolbar_grid.addWidget(self.crm_label, 2, 1, 1, 2)
            self.toolbar_grid.addWidget(self.alias_button, 2, 3)
            self.toolbar_grid.addWidget(self.compare_button, 2, 4)
            self.toolbar_grid.addWidget(self.crm_loading, 3, 0, 1, 6)
        for layout in self.metric_layouts:
            layout.setDirection(QHBoxLayout.Direction.LeftToRight if compact else QHBoxLayout.Direction.TopToBottom)
            layout.setContentsMargins(12, 4 if compact else 7, 12, 4 if compact else 7)

    def show_update_notice(self, message):
        self.statusBar().showMessage(message, 15000)

    def select_theme(self, index):
        scheme = self.theme_picker.itemData(index)
        if scheme not in SCHEMES:
            return
        selected = replace(self.appearance, scheme=scheme)
        try:
            save_appearance(self.own_appearance_path, selected)
        except OSError as error:
            QMessageBox.warning(self, "Настройки", str(error))
        else:
            self.appearance = selected
        self.apply_appearance()

    def system_theme_changed(self):
        if self.appearance.scheme == "system":
            self.apply_appearance()

    def check_updates(self):
        self.version_button.setEnabled(False)
        self.show_update_notice("Проверяю обновления…")
        pool = ThreadPoolExecutor(max_workers=1)
        result = pool.submit(updater.retry_network, lambda: updater.latest_release(updater.VERSION))
        pool.shutdown(wait=False)

        def finish():
            if not result.done():
                return
            timer.stop()
            timer.deleteLater()
            self.statusBar().clearMessage()
            self.version_button.setEnabled(True)
            box = QMessageBox(self)
            box.setWindowTitle("Обновления Oplati")
            box.addButton("Закрыть", QMessageBox.ButtonRole.RejectRole)
            link = updater.RELEASES_PAGE
            try:
                release = result.result()
            except (OSError, ValueError, HTTPException):
                box.setText("Не удалось проверить обновления. Попробуйте позже или откройте страницу выпуска.")
                download = box.addButton("Открыть страницу выпуска", QMessageBox.ButtonRole.ActionRole)
            else:
                if release is None:
                    box.setText(f"Установлена актуальная версия v{updater.VERSION}.")
                    box.exec()
                    return
                version, asset = release
                link = asset["browser_download_url"]
                box.setText(f"Доступна версия v{version}. Перезапустите программу для автообновления "
                            "или скачайте EXE вручную.")
                download = box.addButton("Скачать EXE", QMessageBox.ButtonRole.ActionRole)
            box.exec()
            if box.clickedButton() is download:
                QDesktopServices.openUrl(QUrl(link))

        timer = QTimer(self)
        timer.timeout.connect(finish)
        timer.start(100)

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Оформление")
        layout = QFormLayout(dialog)
        design = QComboBox()
        design.addItem("Современный", "modern")
        design.addItem("Классический", "classic")
        design.setCurrentIndex(design.findData(self.appearance.design))
        layout.addRow("Дизайн", design)
        standard = QComboBox()
        standard.setPlaceholderText("Выбрана тема из каталога")
        standard.setAccessibleName("Стандартные темы")
        for key in ("system", "light", "dark"):
            standard.addItem(SCHEMES[key][0], key)
        standard.insertSeparator(standard.count())
        for key, (title, _) in SCHEMES.items():
            if key not in ILLUSTRATED_THEMES and standard.findData(key) == -1:
                standard.addItem(title, key)
        standard.setCurrentIndex(standard.findData(self.appearance.scheme))
        layout.addRow("Стандартные темы", standard)

        layout.addRow(QLabel("Темы с иллюстрациями"))
        gallery = QGridLayout()
        group = QButtonGroup(dialog)
        cards = {}
        for index, (key, theme) in enumerate(ILLUSTRATED_THEMES.items()):
            card = QToolButton()
            card.setObjectName("themeCard")
            card.setAccessibleName(theme.title)
            card.setText(theme.title)
            card.setIcon(theme_preview_icon(key, dialog.devicePixelRatioF()))
            card.setIconSize(THEME_PREVIEW_SIZE)
            card.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            card.setCheckable(True)
            group.addButton(card)
            cards[key] = card
            card.setChecked(key == self.appearance.scheme)
            gallery.addWidget(card, index // 4, index % 4)
            card.clicked.connect(lambda _checked, scheme=key: preview(scheme))
        layout.addRow(gallery)
        layout.addRow(self.button("Тарифы НГ и Виньеток…", lambda: self.show_tariffs(dialog)))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        previous = self.appearance

        def preview(scheme):
            standard.setCurrentIndex(standard.findData(scheme))
            if scheme in cards:
                cards[scheme].setChecked(True)
            elif group.checkedButton() is not None:
                group.setExclusive(False)
                group.checkedButton().setChecked(False)
                group.setExclusive(True)
            self.appearance = Appearance(design.currentData(), scheme)
            self.apply_appearance()

        design.currentIndexChanged.connect(lambda: preview(self.appearance.scheme))
        standard.activated.connect(lambda index: preview(standard.itemData(index)))
        if dialog.exec():
            try:
                save_appearance(self.own_appearance_path, self.appearance)
            except OSError as error:
                QMessageBox.warning(self, "Настройки", str(error))
                self.appearance = previous
        else:
            self.appearance = previous
        self.apply_appearance()

    def show_tariffs(self, parent=None):
        dialog = QDialog(parent or self)
        dialog.setWindowTitle("Тарифы НГ и Виньеток")
        dialog.setMinimumWidth(530)
        form = QFormLayout(dialog)
        fields = {}
        for mode in PaymentMode:
            field = QLineEdit(", ".join(map(str, self.tariff_settings[mode])))
            label = QLabel("Учитываются " + mode.amount_rule + ".")
            label.setWordWrap(True)
            fields[mode] = field
            form.addRow(mode.label + " (₽)", field)
            form.addRow("", label)
        help_text = QLabel("Перечислите базовые цены через запятую. Половины и кратные рассчитываются автоматически.")
        help_text.setWordWrap(True)
        form.addRow(help_text)

        def save():
            updated = {}
            for mode, field in fields.items():
                try:
                    parts = re.split(r"[,;\s]+", field.text().strip())
                    updated[mode] = validate_tariffs(int(part) for part in parts)
                except ValueError:
                    QMessageBox.warning(dialog, "Проверьте тарифы",
                                        f"{mode.label}: укажите разные положительные чётные суммы в рублях.")
                    field.setFocus()
                    return
            try:
                save_tariffs(self.tariff_path, updated)
            except OSError as error:
                QMessageBox.warning(dialog, "Тарифы", str(error))
                return
            tariffs_changed = updated != self.tariff_settings
            self.rebase_payment_edits(updated)
            self.tariff_settings = updated
            if tariffs_changed:
                self.refresh(preserve_crm=True)
                if self.browser_connected and self.crm_button.isEnabled() and self.source is not None:
                    self.connect_crm(manual=False)
            dialog.accept()

        buttons = self.dialog_buttons(dialog, form)
        buttons.accepted.connect(save)
        reset = buttons.addButton("Вернуть стандартные", QDialogButtonBox.ButtonRole.ResetRole)

        def use_defaults():
            for mode, field in fields.items():
                field.setText(", ".join(map(str, mode.tariffs)))

        reset.clicked.connect(use_defaults)
        dialog.exec()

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
                self.refresh()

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

    def source_report(self, period, mode, settings):
        other_mode = PaymentMode.VIGNETTES if mode is PaymentMode.NEW_YEAR else PaymentMode.NEW_YEAR
        return self.source.report(period.start, mode, tariffs=settings[mode], other_tariffs=settings[other_mode],
                                  end_day=period.end)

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

    def crm_scope(self):
        tariffs = tuple(self.tariff_settings[mode] for mode in PaymentMode)
        return id(self.source), self.current_mode, self.period, tariffs

    def set_crm_status(self, text):
        self.crm_label.setText(text)
        self.crm_label.setToolTip(text)

    def set_crm_stage(self, text):
        self.crm_stage.setText(text)
        self.crm_stage.setToolTip(text)

    def show_crm_startup_status(self, text):
        if self.crm_refresh is not None and not self.crm_refresh.is_set():
            self.set_crm_stage(text)

    def report_for_crm(self, excluded):
        schools = []
        for school in self.report.schools:
            groups = tuple(group for group in school.classes if self.progress_key(school, group) not in excluded)
            if groups:
                schools.append(replace(school, classes=groups))
        return replace(self.report, schools=tuple(schools))

    def connect_crm(self, *, manual=True):
        if self.crm_refresh is not None or self.crm_writing_debt:
            return
        excluded = frozenset(self.marked)
        report = self.report_for_crm(excluded) if self.source is not None else None
        if report is not None and self.report.schools and not report.schools:
            self.snapshot = self.reconciliation_snapshot = None
            self.recompute_crm()
            self.set_crm_status("Все школы и классы обработаны.")
            self.select_group(self.schools.currentIndex(), QModelIndex())
            return
        cancel = self.crm_refresh = Event()
        scope = self.crm_refresh_scope = self.crm_scope()
        full_search = manual and self.snapshot is not None
        mode = self.current_mode
        mappings = load_mappings(mode.data_path(self.crm_dir / "crm-mappings.json"))
        cache_path = mode.data_path(self.crm_dir / "crm-deal-cache.json")
        cached = load_mappings(cache_path)
        self.set_crm_stage("Подключаемся к amoCRM…")
        self.update_actions()
        alias_refresh = self.queue_alias_refresh()

        def load():
            if cancel.is_set():
                raise CrmRefreshCancelled()
            has_payments = bool(report and report.count)
            self.browser.open(keep_view=has_payments, startup_cancel=cancel)
            if not alias_refresh.done():
                self.crm_startup_status.emit("Синхронизируем сокращения школ…")
            shared = alias_refresh.result()
            if cancel.is_set():
                raise CrmRefreshCancelled()
            if not has_payments:
                return None, shared
            self.crm_startup_status.emit("Ищем сделки по школам…")
            with self.browser.background_search(cancel, self.service_deal_request):
                snapshot = self.browser.search(report, mappings, shared.aliases, cached_deals=cached,
                                               refresh=full_search, progress=self.crm_startup_status.emit)
            if cancel.is_set():
                raise CrmRefreshCancelled()
            snapshot.as_crm()
            return snapshot, shared

        future = self.crm_pool.submit(load)
        future.add_done_callback(lambda completed: self.crm_finished.emit((
            scope, cancel, mappings, excluded, completed,
        )))

    def cancel_crm(self):
        if self.crm_refresh is not None:
            self.crm_refresh.set()
            self.set_crm_stage("Завершаем текущий запрос amoCRM…")
            self.update_actions()

    def finish_crm(self, result):
        scope, cancel, mappings, excluded, future = result
        self.crm_refresh = self.crm_refresh_scope = None
        self.crm_button.setText("Обновить amoCRM")
        shared = None
        try:
            snapshot, shared = future.result()
        except CrmRefreshCancelled:
            message = "Обновление amoCRM отменено."
        except Exception as error:
            message = "Обновление amoCRM отменено." if cancel.is_set() else self.crm_error(error)
        else:
            self.browser_connected = True
            if (scope != self.crm_scope()
                    or mappings != load_mappings(self.mapping_path())
                    or shared.aliases != load_school_aliases(self.alias_sync.path)[0]):
                message = "Данные для поиска изменились. Обновите amoCRM."
            elif cancel.is_set():
                message = "Обновление amoCRM отменено."
            elif snapshot is None:
                message = "Войдите в открытом браузере, загрузите Excel и обновите amoCRM."
            else:
                if snapshot.cache_updates and self.release_build():
                    cache_path = self.current_mode.data_path(self.crm_dir / "crm-deal-cache.json")
                    cached = load_mappings(cache_path)
                    for key, value in snapshot.cache_updates:
                        if value is None:
                            cached.pop(key, None)
                        else:
                            cached[key] = value
                    try:
                        save_mappings(cache_path, cached)
                    except OSError:
                        pass
                self.snapshot = self.reconciliation_snapshot = snapshot
                self.crm_excluded = excluded
                self.recompute_crm()
                message = f"Воронка (ФМ) · карточек: {len(snapshot.cards)} · проверить: {len(snapshot.issues)}"
                if shared.conflicts:
                    message += f" · конфликтов сокращений: {len(shared.conflicts)}"
                if shared.offline:
                    message += " · сокращения из локальной копии"
                self.select_group(self.schools.currentIndex(), QModelIndex())
        self.set_crm_status(message)
        self.update_actions()
        if shared is not None:
            self.show_alias_conflicts(shared)

    @staticmethod
    def crm_error(error):
        if isinstance(error, BrowserError):
            return "amoCRM не ответила или окно браузера закрыто. Повторите действие."
        return str(error)

    def mapping_path(self):
        return self.current_mode.data_path(self.crm_dir / "crm-mappings.json")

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
        result = reconcile(report, crm, mappings, require_saved_mapping=True, school_aliases=aliases)
        rows = []
        for row in result.rows:
            person = self.confirmed.get((row.payment.order_id, row.deal.deal_id)) if row.deal else None
            if person and person in row.deal.people:
                status = "Групповой заказ — проверить" if (row.payment.quantity or 0) > 1 else "Подтверждено менеджером"
                row = replace(row, matched_name=person, status=status, detail="Участника выбрал менеджер")
            rows.append(row)
        self.comparison = replace(result, rows=tuple(rows))

    def update_actions(self):
        active = self.current_class is not None
        self.class_actions.setVisible(active)
        refreshing = self.crm_refresh is not None
        self.crm_loading.setVisible(refreshing)
        self.crm_label.setVisible(not refreshing)
        self.crm_button.setEnabled(not refreshing and not self.crm_writing_debt)
        self.cancel_crm_button.setVisible(refreshing)
        self.cancel_crm_button.setEnabled(refreshing and not self.crm_refresh.is_set())
        selected = self.selected_payment() is not None
        self.payment_buttons[0].setEnabled(active)
        for button in self.payment_buttons[1:3]:
            button.setEnabled(active and selected)
        self.payment_buttons[3].setEnabled(active and self.payment_key() in self.payment_edits)
        for button in (*self.roster_buttons, self.paste_order, self.paste_debt):
            button.setEnabled(active and (self.branch_picker.isHidden() or self.class_view is not None))
        can_copy = bool(self.class_view and self.class_view.can_copy)
        self.copy_debt.setEnabled(can_copy)
        self.copy_debt.setToolTip("Скопировать должников" if can_copy else "Вставьте или загрузите список должников выбранного класса.")
        self.edit_debt.setEnabled(active and self.class_view is not None)
        self.remove_debt.setEnabled(active and bool(self.debt_table.selectionModel().selectedRows()))
        card = self.selected_crm_card()
        is_opening = card is not None and self.opening_deal == card.id
        self.open_deal.setText("Открываем сделку…" if is_opening else "Открыть в amoCRM")
        self.open_deal.setEnabled(card is not None and not self.crm_writing_debt and not is_opening)
        self.open_deal.setToolTip(
            "Сохраняется примечание в amoCRM." if self.crm_writing_debt else
            "Для класса нужна однозначно найденная сделка." if card is None else ""
        )
        self.write_debt_button.setText("Сохраняем долг…" if self.crm_writing_debt else "Обновить долг в amoCRM")
        self.write_debt_button.setEnabled(not refreshing and not self.crm_writing_debt and self.opening_deal is None
                                          and card is not None and not card.read_error and len(card.debts) <= 1
                                          and can_copy)
        self.write_debt_button.setToolTip(
            "Дождитесь обновления amoCRM." if refreshing else
            "Сохраняется примечание в amoCRM." if self.crm_writing_debt else
            "Дождитесь открытия сделки." if self.opening_deal is not None else
            "Для сохранения нужна проверенная сделка и список должников." if not card or not can_copy else
            "Проверьте примечания «Долг» в открытой сделке." if card.read_error or len(card.debts) > 1 else ""
        )
        self.compare_button.setEnabled(self.comparison is not None and not refreshing and not self.crm_writing_debt)
        self.warnings_button.setEnabled(bool(self.warning_lines()))

    def selected_crm_card(self):
        if self.snapshot and self.class_view and self.class_view.deal:
            return next((card for card in self.snapshot.cards if card.id == self.class_view.deal.deal_id), None)
        return None

    def open_selected_deal(self):
        card = self.selected_crm_card()
        if card is None or not self.open_deal.isEnabled():
            return
        self.opening_deal = card.id
        self.deal_open_generation += 1
        with self.deal_request_lock:
            self.pending_deal = self.deal_open_generation, card.id
        self.statusBar().showMessage("Открываем сделку в amoCRM…")
        self.update_actions()
        self.crm_pool.submit(self.service_deal_request)

    def service_deal_request(self):
        with self.deal_request_lock:
            request, self.pending_deal = self.pending_deal, None
        if request is None:
            return
        generation, deal_id = request
        try:
            self.browser.show_known_card(deal_id)
        except Exception as error:
            message = self.crm_error(error)
        else:
            message = "Карточка открыта в браузере."
        self.crm_action_finished.emit(("open", generation, message))

    def update_debt(self):
        card = self.selected_crm_card()
        if card is None or not self.write_debt_button.isEnabled():
            return
        scope = self.crm_scope()
        mode = self.current_mode
        snapshot = self.snapshot
        text = self.class_view.clipboard_text
        self.crm_writing_debt = True
        self.set_crm_status("Сохраняем долг в amoCRM…")
        self.update_actions()
        future = self.crm_pool.submit(lambda: self.browser.update_debt(card, text, mode=mode))
        future.add_done_callback(lambda completed: self.crm_action_finished.emit(("debt", (scope, snapshot), completed)))

    def finish_crm_action(self, result):
        kind, context, value = result
        if kind == "open":
            if context == self.deal_open_generation:
                self.opening_deal = None
                self.statusBar().showMessage(value, 8000)
                self.update_actions()
            return
        self.crm_writing_debt = False
        scope, snapshot = context
        try:
            update = value.result()
        except Exception as error:
            message = self.crm_error(error)
        else:
            if update.saved and scope == self.crm_scope() and snapshot is self.snapshot and update.card not in snapshot.cards:
                # The saved debt is the result of this reconciliation, not its input.
                self.snapshot = snapshot.with_card(update.card)
            message = update.message
        self.set_crm_status(message)
        self.statusBar().showMessage(message, 15000)
        self.update_actions()

    def warning_lines(self):
        lines = [issue.reason for issue in self.report.review] if hasattr(self, "report") else []
        if self.comparison:
            lines.extend(f"{issue.title}: {issue.reason}" for issue in self.comparison.issues)
        if self.class_view:
            lines.extend(self.class_view.warnings)
        return tuple(dict.fromkeys(lines))

    def show_warnings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Предупреждения")
        dialog.resize(780, 400)
        layout = QVBoxLayout(dialog)
        display = QPlainTextEdit("\n".join(self.warning_lines()))
        display.setReadOnly(True)
        layout.addWidget(display)
        layout.addWidget(self.button("Закрыть", dialog.accept))
        dialog.exec()

    def edit_aliases(self, shared=None):
        if self.alias_dialog is not None:
            return
        shared = shared if shared is not None else self.alias_sync.view()
        dialog = QDialog(self)
        self.alias_dialog = dialog
        dialog.setWindowTitle("Сокращения школ")
        layout = QVBoxLayout(dialog)
        view = QTreeView()
        view.setRootIsDecorated(False)
        model = QStandardItemModel(view)
        model.setHorizontalHeaderLabels(("Школа", "Сокращение в amoCRM"))
        view.setModel(model)
        view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(view)
        dialog.resize(710, 380)
        sync_label = QLabel()
        sync_label.setWordWrap(True)
        layout.addWidget(sync_label)

        def refresh():
            self.shown_alias_conflicts.update(shared.conflicts.items())
            model.removeRows(0, model.rowCount())
            for key in sorted(shared.aliases.keys() | shared.conflicts.keys()):
                alias = shared.aliases.get(key, "")
                if key in shared.conflicts:
                    alias = f"{alias} · требуется выбор" if alias else "Требуется выбор кода"
                model.appendRow((self.make_item(shared.names.get(key, key), key), self.make_item(alias)))
                if key in shared.conflicts and not view.currentIndex().isValid():
                    view.setCurrentIndex(model.index(model.rowCount() - 1, 0))
            label = ("Общий справочник школ" if self.alias_sync.cloud is not None
                     else "Сокращения сохранены на этом компьютере.")
            if shared.conflicts:
                label += "\nВыберите школу с расхождением и нажмите «Выбрать код». До выбора действует локальное сокращение."
            if shared.offline:
                label += "\n" + shared.error
            sync_label.setText(label)

        def finish(updated):
            nonlocal shared
            changed = updated.aliases != shared.aliases
            shared = updated
            refresh()
            if changed:
                self.snapshot = self.reconciliation_snapshot = None
                self.comparison = None
                self.saved = None
                self.open_report_button.setEnabled(False)
                self.set_crm_status("Сокращения обновлены. Обновите amoCRM.")
                self.select_group(self.schools.currentIndex(), QModelIndex())

        def run(work):
            future = self.alias_pool.submit(work)
            for button in buttons:
                button.setEnabled(False)
            sync_label.setText("Проверяем общий справочник…")
            timer = QTimer(dialog)

            def poll():
                if not future.done():
                    return
                timer.stop()
                timer.deleteLater()
                for button in buttons:
                    button.setEnabled(True)
                try:
                    updated = future.result()
                except (OSError, ValueError) as error:
                    refresh()
                    QMessageBox.warning(dialog, "Сокращения школ", str(error))
                else:
                    finish(updated)

            timer.timeout.connect(poll)
            timer.start(50)

        def save(updates):
            if self.alias_sync.cloud is not None:
                revisions = shared.revisions
                run(lambda: self.alias_sync.update(updates, based_on=revisions))
            else:
                try:
                    finish(self.alias_sync.update(updates))
                except OSError as error:
                    QMessageBox.warning(dialog, "Сокращения школ", str(error))

        def modify(action):
            selected = view.currentIndex()
            old = selected.siblingAtColumn(0).data(self.entry_role) if selected.isValid() and action != "add" else None
            if action != "add" and not old:
                return
            if action == "choose" or (action == "edit" and old in shared.conflicts):
                if old not in shared.conflicts:
                    return
                local = shared.aliases.get(old)
                options = shared.conflicts[old]
                school = shared.names.get(old, old)
                labels = [("Локальное · " + code if code == local and local is not None
                           else "В облаке удалено" if code is None
                           else "Облачное · " + code) for code in options]
                chosen, ok = QInputDialog.getItem(dialog, "Выбор сокращения", school, labels, 0, False)
                if ok:
                    save([(old, school, options[labels.index(chosen)])])
                return
            updates = []
            if action != "remove":
                school, ok = QInputDialog.getText(dialog, "Сокращения школ", "Название школы",
                                                   text=shared.names.get(old, old or ""))
                if not ok:
                    return
                current = shared.aliases.get(old, "")
                alias, ok = QInputDialog.getText(dialog, "Сокращения школ", "Сокращение в amoCRM",
                                                  text=current)
                if not ok:
                    return
                key = normalize(school)
                existing = shared.aliases.keys() | shared.conflicts.keys()
                if not key or key == SCHOOL_NAMES_KEY or (key != old and key in existing) or not normalize(alias):
                    QMessageBox.warning(dialog, "Сокращения школ", "Проверьте название и сокращение. Название должно быть уникальным.")
                    return
                if old and old != key:
                    updates.append((old, shared.names.get(old, old), None))
                updates.append((key, school.strip(), alias.strip()))
            elif QMessageBox.question(dialog, "Сокращения школ", f"Удалить сокращение для «{shared.names.get(old, old)}»?") != QMessageBox.StandardButton.Yes:
                return
            else:
                updates.append((old, shared.names.get(old, old), None))
            save(updates)

        controls = QHBoxLayout()
        buttons = []
        for title, action in (("Добавить", "add"), ("Изменить", "edit"), ("Удалить", "remove")):
            buttons.append(self.button(title, lambda _checked=False, key=action: modify(key)))
        if self.alias_sync.cloud is not None:
            buttons.append(self.button("Выбрать код", lambda: modify("choose")))
            buttons.append(self.button("Синхронизировать", lambda: run(self.alias_sync.refresh)))
        for button in buttons:
            controls.addWidget(button)
        layout.addLayout(controls)
        refresh()
        if self.alias_sync.cloud is not None:
            run(self.alias_sync.refresh)
        try:
            dialog.exec()
        finally:
            self.alias_dialog = None
            dialog.deleteLater()

    def save_quick_alias(self):
        if not self.quick_alias_school or not self.quick_alias_save.isEnabled():
            return
        aliases, _ = load_school_aliases(self.alias_sync.path)
        key = normalize(self.quick_alias_school)
        alias = self.quick_alias.text().strip()
        if aliases.get(key, "") == alias:
            self.quick_alias_status.setText("✓ Сохранено" if alias else "")
            return
        updates = [(key, self.quick_alias_school, alias or None)]
        shared = self.alias_sync.view()
        if self.alias_sync.cloud is not None:
            self.quick_alias_save.setEnabled(False)
            self.quick_alias_status.setText("Сохраняем…")
            future = self.alias_pool.submit(self.alias_sync.update, updates, based_on=shared.revisions)
            future.add_done_callback(lambda completed: self.quick_alias_saved.emit((key, alias, completed)))
            return
        try:
            self.alias_sync.update(updates)
        except OSError as error:
            QMessageBox.warning(self, "Сокращение школы", str(error))
            return
        self.accept_quick_alias(key, alias)

    def finish_quick_alias(self, result):
        key, alias, future = result
        self.quick_alias_save.setEnabled(True)
        try:
            shared = future.result()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Сокращение школы", str(error))
            return
        self.accept_quick_alias(key, alias)
        if normalize(self.quick_alias_school) == key:
            if key in shared.conflicts:
                self.quick_alias_status.setText("Выберите код в «Сокращения школ»")
            elif shared.offline:
                self.quick_alias_status.setText("Сохранено локально")
        self.show_alias_conflicts(shared)

    def accept_quick_alias(self, key, alias):
        self.snapshot = self.reconciliation_snapshot = None
        self.comparison = None
        self.saved = None
        self.open_report_button.setEnabled(False)
        if normalize(self.quick_alias_school) == key:
            self.quick_alias_status.setText("✓ Сохранено" if alias else "Сокращение удалено")
        self.crm_label.setText("Сокращение сохранено. Обновите amoCRM.")
        self.update_actions()

    def update_quick_alias_status(self, *_):
        if not self.quick_alias_school:
            self.quick_alias_status.clear()
            return
        aliases, _ = load_school_aliases(self.crm_dir / "school-aliases.json")
        saved = aliases.get(normalize(self.quick_alias_school), "")
        current = self.quick_alias.text().strip()
        if current != saved:
            self.quick_alias_status.setText("Не сохранено")
        else:
            self.quick_alias_status.setText("✓ Сохранено" if saved else "")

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

        def choose_deal():
            selected = view.currentIndex()
            if not selected.isValid():
                return
            row = model.rows[selected.row()]
            deals = self.reconciliation_snapshot.as_crm().deals
            labels = [f"{deal.title} · {deal.deal_id}" for deal in deals]
            if not labels:
                return
            choice, ok = QInputDialog.getItem(dialog, "Выберите карточку", "Сделка", labels, editable=False)
            if not ok:
                return
            path = self.mapping_path()
            mappings = load_mappings(path)
            mappings[mapping_key(row.payment)] = deals[labels.index(choice)].deal_id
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
                self.confirmed[row.payment.order_id, row.deal.deal_id] = person
                self.recompute_crm()
                refresh(selected.row())

        controls = QHBoxLayout()
        controls.addWidget(self.button("Выбрать карточку…", choose_deal))
        controls.addWidget(self.button("Подтвердить имя…", choose_person))
        layout.addLayout(controls)
        refresh()
        dialog.exec()
        self.saved = None
        self.open_report_button.setEnabled(False)
        self.select_group(self.schools.currentIndex(), QModelIndex())

    def copy_debtors(self):
        if self.class_view is not None and self.class_view.can_copy:
            QApplication.clipboard().setText(self.class_view.clipboard_text)
            self.statusBar().showMessage("Список должников скопирован.", 3000)

    def shutdown(self):
        self.browser.stop.set()
        self.alias_retry_timer.stop()
        if self.crm_refresh is not None:
            self.crm_refresh.set()
        with self.deal_request_lock:
            self.pending_deal = None
        self.crm_pool.submit(self.browser.close)
        self.crm_pool.shutdown(wait=True)
        self.executor.shutdown(wait=True, cancel_futures=True)
        self.alias_pool.shutdown(wait=True, cancel_futures=True)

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
        dialog.setWindowTitle(f"История отчётов — {self.current_mode.label}")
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
            self.progress().set_marked(self.period, keys, mark)
        except (OSError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Отметки школ и классов", str(error))
            return
        self.marked = self.marked | keys if mark else self.marked - keys
        self.update_progress(self.groups.itemFromIndex(school_index), school)
        if not mark and self.snapshot is None and self.crm_refresh is None:
            self.set_crm_status("Есть необработанные классы. Запустите сверку amoCRM.")
        self.select_group(self.schools.currentIndex(), QModelIndex())

    def update_progress(self, node, school):
        total = 0
        for row, group in enumerate(school.classes):
            marked = self.progress_key(school, group) in self.marked
            state = Qt.CheckState.Checked if marked else Qt.CheckState.Unchecked
            self.set_progress_cell(node.child(row, 2), state)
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

    def dragEnterEvent(self, event):
        self.upload_banner.dragging = self.dropped_workbook(event.mimeData()) is not None
        self.upload_banner.update()
        if self.upload_banner.dragging:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.upload_banner.dragging = False
        self.upload_banner.update()
        event.accept()

    def dragMoveEvent(self, event):
        if self.upload_banner.dragging:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        self.upload_banner.dragging = False
        self.upload_banner.update()
        if path := self.dropped_workbook(event.mimeData()):
            event.acceptProposedAction()
            self.load_file(path)
        else:
            event.ignore()

    def load_file(self, path, *, period=None):
        if not self.open_file.isEnabled():
            return
        controls = (self.open_file, self.upload_banner, self.history, self.period_button, self.yesterday)
        for control in controls:
            control.setEnabled(False)
        self.statusBar().showMessage("Читаю Excel…")
        future = self.executor.submit(read_payments, path)
        future.add_done_callback(lambda completed: self.imported.emit((path, period, completed)))

    def finish_import(self, result):
        path, period, future = result
        for control in (self.open_file, self.upload_banner, self.history, self.period_button, self.yesterday):
            control.setEnabled(True)
        self.statusBar().clearMessage()
        try:
            self.source = future.result()
        except Exception as error:
            QMessageBox.warning(self, "Ошибка импорта", str(error))
            return
        self.source_path = path
        if period is not None:
            self.set_period(period.start, period.end, refresh=False)
        self.payment_edits.clear()
        self.roster_edits.clear()
        self.confirmed.clear()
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
        else:
            report = DailyReport(period.start, (), (), mode, self.tariff_settings[mode], end_day=period.end)
        self.payments.tariffs = report.tariffs
        self.payments.date_format = period.payment_date_format
        self.payment_table.setColumnHidden(PaymentsTable.date_column, self.payments.date_format is None)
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
        self.recompute_crm()
        self.saved = None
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
        self.footer.setText(f"Оплат: {report.count}  ·  {money(report.total)}")
        self.export.setEnabled(self.source is not None)
        self.open_report_button.setEnabled(False)
        self.marked = set()
        if self.source_path is not None:
            try:
                progress = self.progress()
                progress.remember_report(self.source_path, period)
                self.marked = progress.marked(period)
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
            if selection is not None:
                parent, row = selection
                index = self.groups.index(row, 0, self.groups.index(parent, 0)) if parent >= 0 else self.groups.index(row, 0)
                if index.isValid():
                    first = index
                    if index.parent().isValid():
                        self.schools.expand(index.parent())
            self.schools.setCurrentIndex(first)
            self.select_group(first, QModelIndex())
        else:
            self.select_group(QModelIndex(), QModelIndex())

    def make_item(self, text, entry=None):
        item = QStandardItem(text)
        item.setEditable(False)
        if entry is not None:
            item.setData(entry, self.entry_role)
            item.setToolTip(text)
        return item

    def change_group(self, index, previous):
        if index.siblingAtColumn(0) != previous.siblingAtColumn(0):
            self.select_group(index, previous)

    def select_group(self, index, _previous):
        group = index.siblingAtColumn(0).data(self.entry_role)
        school = group if isinstance(group, SchoolPayments) else index.parent().data(self.entry_role)
        self.quick_alias_school = school.name if isinstance(school, SchoolPayments) else None
        self.quick_alias_row.setVisible(self.quick_alias_school is not None)
        if self.quick_alias_school:
            aliases, _ = load_school_aliases(self.crm_dir / "school-aliases.json")
            alias = aliases.get(normalize(self.quick_alias_school), "")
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
            picker.addItem("Все оплаты · выберите корпус для сверки долгов")
            for deal in deals.values():
                picker.addItem(f"{deal.title} · {deal.deal_id}", deal.deal_id)
            if selected in deals:
                picker.setCurrentIndex(picker.findData(selected))
                matched_rows = tuple(row for row in matched_rows if row.deal and row.deal.deal_id == selected)
                rows = tuple(row.payment for row in matched_rows)
        picker.blockSignals(False)
        picker.setVisible(len(deals) > 1)
        combined = len(deals) > 1 and picker.currentData() is None
        reviews = {}
        if self.current_class is not None:
            if not combined:
                self.class_view, matched_rows = self.class_result(group, matched_rows)
            reviews = (dict(self.class_view.payment_reviews) if self.class_view else
                       {row.payment.order_id: row.status for row in matched_rows})
        statuses = dict.fromkeys((payment.order_id for payment in rows), "Ожидает сверки")
        statuses.update((row.payment.order_id, row.status) for row in matched_rows)
        if isinstance(school, SchoolPayments):
            groups = school.classes if isinstance(group, SchoolPayments) else (group,)
            for item in groups:
                if self.progress_key(school, item) in self.marked:
                    for payment in item.payments:
                        statuses[payment.order_id] = "Обработано"
                        reviews.pop(payment.order_id, None)
        self.payments.set_rows(rows, statuses, reviews)
        self.debt_model.removeRows(0, self.debt_model.rowCount())
        if self.class_view and (self.class_view.can_copy or self.class_view.debtors):
            self.debt_title.setText(f"Должники после сверки · {len(self.class_view.debtors)}")
            self.debt_summary.setText("" if self.class_view.can_copy else "Список неполный")
        else:
            self.debt_title.setText("Должники после сверки")
            self.debt_summary.setText("Выберите корпус" if combined else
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


def main():
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    release = Preview.release_build()
    launch = os.environ.pop(updater.LAUNCH_ENV, None) if release else None
    replacement = os.environ.pop(updater.REPLACE_ENV, None) if release else None
    if launch and not Path(launch).is_dir():
        return 1
    window = None
    initial = Path(sys.argv[1]) if len(sys.argv) > 1 else None

    def open_window():
        nonlocal window
        window = Preview()
        app.aboutToQuit.connect(window.shutdown)
        if launch:
            if not updater.confirm_start(Path(launch)):
                QTimer.singleShot(0, app.quit)
                return
            if replacement:
                def replace_portable():
                    if not updater.replace_launcher(Path(sys.executable), replacement):
                        window.update_notice.emit(
                            "Новая версия запустилась, но исходный EXE не заменён. "
                            "Проверьте доступ к файлу или скачайте EXE вручную."
                        )

                Thread(target=replace_portable).start()
        window.show()
        if initial is not None:
            window.load_file(initial)

    if release and not launch:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        appearance = resolve_qt_appearance(load_qt_appearance(local / "Oplati", local))
        status = StartupSplash(appearance, app.windowIcon())
        messages = SimpleQueue()
        errors = []
        pool = ThreadPoolExecutor(max_workers=1)
        control = updater.UpdateControl()
        result = pool.submit(updater.select_version, local / "Oplati" / "updates" / "portable", sys.argv[1:],
                             messages.put, Path(sys.executable), report_error=errors.append, control=control)
        pool.shutdown(wait=False)

        def skip_update():
            if control.skip():
                open_window()
                status.close()

        status.skip_update.clicked.connect(skip_update)

        def poll():
            if control.cancelled.is_set():
                return
            try:
                while True:
                    message = messages.get_nowait()
                    status.status.setText(message)
                    if message.startswith("Запускаю"):
                        status.skip_update.setEnabled(False)
            except Empty:
                pass
            if not result.done():
                QTimer.singleShot(100, poll)
                return
            try:
                started = result.result()
            except OSError:
                errors.append("Не удалось сохранить обновление. Нажмите номер версии, чтобы проверить выпуск.")
                started = False
            if started:
                app.quit()
            else:
                open_window()
                status.close()
                if errors:
                    window.show_update_notice(errors[-1])

        status.show()
        QTimer.singleShot(100, poll)
    else:
        open_window()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
