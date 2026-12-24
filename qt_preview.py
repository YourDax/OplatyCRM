"""Qt desktop application for Oplati."""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from http.client import HTTPException
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Lock, Thread
from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPalette, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QTabWidget,
    QTableView,
    QPlainTextEdit,
    QProgressBar,
    QInputDialog,
    QLineEdit,
    QSizePolicy,
    QTreeView,
    QVBoxLayout,
    QWidget,
)
from appearance import Appearance, ILLUSTRATED_THEMES, SCHEMES, load_appearance, save_appearance
from crm_browser import BrowserCrm
from workspace_ui import WorkspaceUI
from alias_cloud_store import DEFAULT_ALIAS_ENDPOINT, CloudAliasStore
from payment_mode import PaymentMode, load_payment_mode, load_tariffs, save_payment_mode
import updater
from payments import PaymentPeriod
from qt_appearance import (
    FESTIVE_COLORS,
    WORKSPACE_THEMES,
    HolidayHeader,
    SchoolsTree,
    StartupSplash,
    ThemeWorkspace,
    UploadBanner,
)
from qt_editing import QtEditing
from school_alias_sync import SchoolAliasSync
from reconciliation import load_school_aliases
from qt_models import PaymentsTable
from payment_controller import PaymentController
from crm_controller import CrmController
from reconciliation_controller import ReconciliationController
from alias_dialog import AliasDialogActions
from settings_dialog import SettingsDialogActions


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


class Preview(QMainWindow, QtEditing, WorkspaceUI, PaymentController, CrmController,
              ReconciliationController, AliasDialogActions, SettingsDialogActions):
    calculated = Signal(object)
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
        self.calculated.connect(self.finish_calculation, Qt.ConnectionType.QueuedConnection)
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
        self.match_cache = {}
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
        self.file_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        yesterday = date.today() - timedelta(days=1)
        self.period = PaymentPeriod(yesterday, yesterday)
        self.period_label = QLabel("Период оплат", self.toolbar)
        self.period_button = self.button(self.period.label(), self.choose_period)
        self.period_button.setToolTip("Выбрать период оплат")
        self.period_button.setAccessibleName(f"Период оплат: {self.period.label()}")
        self.yesterday = self.button("Вчера", self.select_yesterday)
        self.crm_button = self.button("Подключить amoCRM…", lambda: self.connect_crm())
        self.crm_label = QLabel("Подключите amoCRM для сверки с должниками.")
        self.crm_label.setObjectName("muted")
        self.crm_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.crm_label.setWordWrap(False)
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
        for code in ("all", "all", "credited", "review", "done"):
            button = self.button("", lambda checked=False, value=code: self.set_filter(value))
            button.setCheckable(False)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            metrics.addWidget(button, 1)
            self.metric_values.append(button)
        self.metric_values[2].setToolTip("Оплаты, зачтённые в текущей сверке")
        self.metric_values[3].setToolTip("Показать спорные оплаты")
        self.metric_values[4].setToolTip("Показать готовые классы")

        self.workspace = split = QSplitter()
        self.body_layout.addWidget(split, 1)
        school_panel = QFrame()
        school_panel.setObjectName("panel")
        school_layout = QVBoxLayout(school_panel)
        self.schools = SchoolsTree()
        self.schools.setObjectName("schools")
        school_layout.addWidget(self.schools, 1)
        self.schools.setUniformRowHeights(True)
        self.groups = QStandardItemModel(self.schools)
        self.groups.setHorizontalHeaderLabels(("Школа / класс", "Оплат", "Готово"))
        self.schools.setModel(self.groups)
        self.schools.header().setStretchLastSection(False)
        self.schools.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.schools.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.schools.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.schools.setColumnWidth(1, 58)
        self.schools.setColumnWidth(2, 74)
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
        self.class_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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
        self.choose_card_button = self.button("Выбрать карточку…", self.choose_payment_card)
        self.choose_card_button.hide()
        paid.addWidget(self.choose_card_button)
        table = QTableView()
        self.payment_table = table
        self.payments = PaymentsTable(table)
        table.setModel(self.payments)
        table.activated.connect(self.select_payment_branch)
        table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(PaymentsTable.date_column, QHeaderView.ResizeMode.ResizeToContents)
        table.setColumnHidden(PaymentsTable.date_column, True)
        table.horizontalHeader().setMinimumSectionSize(30)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)
        for column, width in enumerate((68, 40, 106), 1):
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
        table.doubleClicked.connect(self.payment_double_clicked)
        table.selectionModel().currentChanged.connect(lambda *_: self.update_actions())
        comparison.addWidget(paid_panel)
        debt_panel = QWidget()
        debt = QVBoxLayout(debt_panel)
        debt.setContentsMargins(4, 4, 4, 4)
        self.debt_title = QLabel("Должники после сверки")
        debt.addWidget(self.debt_title)
        self.debt_summary = QLabel()
        self.debt_summary.setWordWrap(True)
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
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.footer_bar = QWidget()
        footer = QHBoxLayout(self.footer_bar)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(self.footer, 1)
        self.warnings_button = self.button("Предупреждения", self.show_warnings)
        footer.addWidget(self.warnings_button)
        self.body_layout.addWidget(self.footer_bar)
        self.welcome_space = QWidget()
        self.body_layout.addWidget(self.welcome_space, 1)
        self.setup_workspace(school_layout, comparison, profile)
        self.alias_cache = load_school_aliases(self.alias_sync.path)[0]
        self.report_cache = None
        self.apply_appearance()
        QApplication.styleHints().colorSchemeChanged.connect(self.system_theme_changed)
        self.refresh()
        self.alias_retry_timer = QTimer(self)
        if cloud is not None:
            self.refresh_cloud_aliases()
            self.alias_retry_timer.timeout.connect(self.refresh_cloud_aliases)
            self.alias_retry_timer.start(180_000)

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
        self.request_refresh(reconnect=True)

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
        dark_surface = QColor(palette.surface).lightness() < 128
        self.payments.tariff_color = QColor("#244666" if dark_surface else "#D9ECFF")
        self.payments.tariff_text = QColor("#DCEEFF" if dark_surface else "#173D65")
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
        self.open_file.setObjectName("accent")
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
                        self.history)
            for column, widget in enumerate(controls):
                self.toolbar_grid.addWidget(widget, 0, column)
            self.toolbar_grid.addWidget(self.crm_controls, 1, 0)
            self.toolbar_grid.addWidget(self.crm_label, 1, 1, 1, 3)
            self.toolbar_grid.addWidget(self.alias_button, 1, 4, 1, 2)
            self.toolbar_grid.addWidget(self.compare_button, 1, 6, 1, 2)
            self.toolbar_grid.addWidget(self.crm_loading, 2, 0, 1, 8)
        else:
            for column, widget in ((0, self.open_file), (1, self.file_label)):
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

    def update_actions(self):
        active = self.current_class is not None
        self.class_actions.setVisible(active)
        refreshing = self.crm_refresh is not None
        self.choose_card_button.setEnabled(not refreshing and not self.crm_writing_debt)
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

    def shutdown(self):
        self.save_session(False)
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

    def make_item(self, text, entry=None):
        item = QStandardItem(text)
        item.setEditable(False)
        if entry is not None:
            item.setData(entry, self.entry_role)
            item.setToolTip(text)
        return item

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
