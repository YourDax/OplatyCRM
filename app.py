from __future__ import annotations

import ctypes
import os
import sqlite3
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from tkinter import filedialog, font, messagebox, ttk
from uuid import uuid4

from playwright.sync_api import Error as BrowserError

import updater
from appearance import HOLIDAY_EMOJI, AppearanceDialog, HolidayPattern, Theme, load_appearance, save_appearance
from class_progress import ClassProgress
from crm_browser import BrowserCrm, CrmError, CrmSnapshot, card_id
from crm_order import parse_pasted_people, parse_pasted_rosters
from edit_dialogs import DealLinkDialog, ListDialog, PaymentDialog, SchoolAliasDialog
from excel_report import save_report
from payment_mode import PaymentMode, load_payment_mode, save_payment_mode
from payments import DailyReport, ImportErrorXlsx, key as payment_key, read_payments
from reconciliation import (
    CONFIRMED_MATCHES, RETAINED_ROWS, SCHOOL_NAMES_KEY, ClassReconciliation, Deal,
    class_key, class_reconciliation, deal_key, load_mappings, load_school_aliases,
    mapping_key, match_payment, normalize, payment_school_code, reconcile,
    roster_key, save_mappings, save_school_aliases,
)



def money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " ₽"


def add_tree(parent, *, horizontal=False, **options):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    tree = ttk.Treeview(frame, **options)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    if horizontal:
        across = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        across.grid(row=1, column=0, sticky="ew")

        def update_scrollbar(first, last):
            across.set(first, last)
            if float(first) == 0 and float(last) == 1:
                across.grid_remove()
            elif not across.winfo_manager():
                across.grid()

        tree.configure(xscrollcommand=update_scrollbar)
    return tree


class PaymentsApp:
    def __init__(self, root: tk.Tk, initial_file: Path | None = None):
        self.root = root
        self.root.geometry("1290x755")
        self.root.minsize(980, 590)
        self.source: Path | None = None
        self.crm = None
        self.crm_snapshot = CrmSnapshot(())
        self.crm_report = None
        self.crm_connected = False
        self.crm_busy = False
        self.school_search_pending = False
        self.payment_edits = {}
        self.list_edits = {}
        self.mode_edits = {}
        self.base_report = None
        self.current_class = None
        self.current_key = None
        local_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Oplati"
        self.mode_path = local_dir / "payment-mode.txt"
        self.mode = load_payment_mode(self.mode_path)
        self.appearance_path = local_dir / "appearance.json"
        self.theme = Theme(root, load_appearance(self.appearance_path))
        self.theme.paint(root, bg="canvas")
        self.progress_keys = {}
        self.school_progress_nodes = set()
        self.marked_classes = set()
        self.crm_dir = local_dir / "amoCRM" / "fmaniaamo.amocrm.ru"
        self.load_mode_data()
        self.school_alias_path = self.crm_dir / "school-aliases.json"
        self.school_aliases, self.alias_school_names = load_school_aliases(self.school_alias_path)
        self.alias_school = None
        self.confirmed = {}
        self.saved: Path | None = None
        self.data = None
        self.report: DailyReport | None = None
        self.groups = {}
        self.crm_classes = {}
        self.rows_by_order = {}
        self.rows_by_deal = {}
        self.class_view: ClassReconciliation | None = None
        self.import_warnings = ()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.crm_pool = ThreadPoolExecutor(max_workers=1)
        self.browser_crm = BrowserCrm(self.crm_dir / "browser-profile")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.day = tk.StringVar(value=self.yesterday().strftime("%d.%m.%Y"))
        self.file_label = tk.StringVar(value="Файл Excel не выбран")
        self.crm_label = tk.StringVar(value="Подключите amoCRM для сверки с должниками")
        self.status = tk.StringVar(value="Откройте выгрузку Excel, чтобы начать сверку.")
        self.class_warnings = ()
        self.appearance_reflow = None
        self.heading = tk.StringVar(value="Оплатившие")
        self.subheading = tk.StringVar(value="Выберите файл Excel и дату.")
        self.warning_label = tk.StringVar()
        self.stats = [tk.StringVar(value="—") for _ in range(4)]
        self.build()
        self.layout_appearance()
        self.update_mode_controls()
        self.day.trace_add("write", self.date_changed)
        self.root.bind("<Control-o>", lambda _: self.choose_file())
        self.root.bind("<Control-s>", lambda _: self.export())
        if initial_file:
            self.root.after_idle(lambda: self.load(initial_file))

    @staticmethod
    def yesterday() -> date:
        return date.today() - timedelta(days=1)

    def load_mode_data(self):
        self.class_progress = ClassProgress(self.mode.data_path(self.mode_path.with_name("class-progress.sqlite3")))
        self.mapping_path = self.mode.data_path(self.crm_dir / "crm-mappings.json")
        self.deal_cache_path = self.mode.data_path(self.crm_dir / "crm-deal-cache.json")
        self.mappings = load_mappings(self.mapping_path)

    def update_mode_controls(self):
        self.root.title(f"Оплаты по школам — {self.mode.label} — {updater.VERSION}")
        self.mode_caption.configure(text=f"Режим: {self.mode.label}  ·  {self.mode.tariff_label}")
        self.update_mode_availability()
        for mode, button in self.mode_buttons.items():
            button.configure(style="ModeActive.Accent.TButton" if mode is self.mode else "Mode.Header.TButton")

    def update_mode_availability(self):
        locked = self.crm_busy or self.choose_button.instate(["disabled"])
        for button in self.mode_buttons.values():
            button.state(["disabled"] if locked else ["!disabled"])

    def switch_mode(self, mode):
        if mode is self.mode or self.crm_busy or self.choose_button.instate(["disabled"]):
            return

        def apply_mode(_result=None):
            self.choose_button.state(["!disabled"])
            if not self.save_school_alias(restart=False):
                self.crm_label.set("Режим не изменён.")
                return
            try:
                save_payment_mode(self.mode_path, mode)
            except OSError:
                self.update_mode_availability()
                self.crm_label.set("Режим не изменён.")
                messagebox.showerror("Режим сверки", "Не удалось сохранить выбранный режим.", parent=self.root)
                return
            self.mode_edits[self.mode] = (self.payment_edits, self.list_edits, self.confirmed)
            self.mode = mode
            self.payment_edits, self.list_edits, self.confirmed = self.mode_edits.pop(mode, ({}, {}, {}))
            self.load_mode_data()
            self.crm_report = None
            self.crm = None
            self.crm_snapshot = CrmSnapshot(())
            self.update_mode_controls()
            self.date_changed(keep_confirmed=True)
            if self.crm_connected and self.report is None:
                self.crm_label.set(f"Воронка (ФМ) · {mode.label} · выберите выгрузку и дату.")

        def blocked():
            self.choose_button.state(["!disabled"])

        if self.crm_connected:
            self.choose_button.state(["disabled"])
            self.crm_job("Проверяем, закрыт ли черновик в amoCRM…", self.browser_crm.ensure_no_draft,
                         apply_mode, on_error=blocked)
        else:
            apply_mode()

    def show_settings(self):
        AppearanceDialog(self.root, self.theme, self.apply_appearance)

    def apply_appearance(self, appearance):
        save_appearance(self.appearance_path, appearance)
        if appearance == self.theme.appearance:
            return
        self.theme.apply(appearance)
        self.layout_appearance()

    def frame(self, parent, background="surface", **options):
        return self.theme.paint(tk.Frame(parent, **options), bg=background)

    def label(self, parent, *, background="surface", foreground="text", **options):
        return self.theme.paint(tk.Label(parent, **options), bg=background, fg=foreground)

    def window(self, parent):
        return self.theme.paint(tk.Toplevel(parent), bg="surface")

    def build(self):
        hero = self.hero = self.frame(self.root, "header")
        hero.pack(fill="x")
        self.hero_pattern = HolidayPattern(hero, header=True)
        self.hero_settings = ttk.Button(hero, text="Настройки", style="Header.TButton", command=self.show_settings)
        self.hero_settings.pack(side="right", padx=18, pady=8)
        mode_controls = self.mode_controls = self.frame(hero, "header")
        mode_controls.pack(side="right", padx=(8, 0), pady=4)
        mode_controls.bind("<Configure>", self.fit_hero_title)
        self.mode_caption = self.label(mode_controls, background="header", foreground="header_text",
                                       font=("Segoe UI Semibold", 10))
        self.mode_caption.pack(side="left", padx=(0, 10))
        self.mode_buttons = {}
        for mode in PaymentMode:
            button = ttk.Button(mode_controls, text=mode.label, command=lambda mode=mode: self.switch_mode(mode))
            button.pack(side="left", padx=(0, 4))
            self.mode_buttons[mode] = button
        self.hero_title_font = font.Font(root=hero, family="Segoe UI Semibold", size=18)
        self.title_label = self.label(hero, text="Оплаты по школам", background="header", foreground="header_text",
                                      font=self.hero_title_font)
        hero.bind("<Configure>", self.fit_hero_title)
        self.subtitle = self.label(hero, text="Ежедневная сверка и списки по классам",
                                   font=("Segoe UI", 11), background="header", foreground="header_muted")

        self.holiday_trim = self.frame(self.root, "header")
        for column, color in enumerate(("accent", "header_muted", "accent")):
            self.holiday_trim.columnconfigure(column, weight=1, uniform="trim")
            self.frame(self.holiday_trim, color, height=3).grid(row=0, column=column, sticky="ew")

        body = self.body = self.frame(self.root, "canvas")
        body.pack(fill="both", expand=True)
        toolbar = self.toolbar = self.frame(body, padx=12, pady=8)
        toolbar.pack(fill="x")
        self.choose_button = ttk.Button(toolbar, text="Загрузить оплаты…", command=self.choose_file)
        self.history_button = ttk.Button(toolbar, text="История…", command=self.show_history)
        toolbar.columnconfigure(1, weight=1)
        self.filename_widget = self.label(toolbar, textvariable=self.file_label, anchor="w", width=1,
                                          font=("Segoe UI", 10))
        self.date_label = self.label(toolbar, text="Дата оплат", foreground="muted")
        self.date_entry = ttk.Entry(toolbar, textvariable=self.day, width=12)
        self.yesterday_button = ttk.Button(toolbar, text="Вчера", command=self.set_yesterday)
        self.export_button = ttk.Button(toolbar, text="Сохранить Excel…", style="Accent.TButton",
                                        command=self.export, state="disabled")
        self.open_button = ttk.Button(toolbar, text="Открыть отчёт", command=self.open_report,
                                      state="disabled")
        self.crm_button = ttk.Button(toolbar, text="Подключить amoCRM…", command=self.connect_crm)
        self.crm_status = self.label(toolbar, textvariable=self.crm_label, foreground="muted", anchor="w",
                                     width=1, font=("Segoe UI", 10))
        self.crm_actions = self.frame(toolbar)
        ttk.Button(self.crm_actions, text="Сокращения школ…", command=self.show_school_aliases).pack(
            side="left", padx=(0, 8))
        self.compare_button = ttk.Button(self.crm_actions, text="Сверка с должниками", command=self.show_comparison,
                                         state="disabled")
        self.compare_button.pack(side="left")

        metrics = self.metrics = self.frame(body, "canvas")
        metrics.pack(fill="x")
        self.metric_cards = []
        for index, label in enumerate(("Школы", "Классы и группы", "Оплаты", "Сумма за день")):
            metrics.columnconfigure(index, weight=1, uniform="stats")
            card = self.frame(metrics, padx=12, pady=7)
            label = self.label(card, text=label, foreground="muted")
            value = self.label(card, textvariable=self.stats[index], foreground="title")
            self.metric_cards.append((card, label, value))

        content = self.content = ttk.Panedwindow(body, orient="horizontal")
        content.pack(fill="both", expand=True)
        left = self.school_panel = self.frame(content, width=340, padx=10, pady=10)
        right = self.workspace = self.frame(content, width=640, padx=10, pady=10)
        content.add(left, weight=1)
        content.add(right, weight=2)
        content.bind("<Configure>", self.resize_school_panel)
        self.label(left, text="Школы и классы", foreground="title",
                 font=("Segoe UI Semibold", 14)).pack(anchor="w", pady=(1, 8))
        self.schools = add_tree(left, columns=("count", "processed"), selectmode="browse")
        self.schools.heading("#0", text="Школа / класс", anchor="w")
        self.schools.column("#0", width=245, minwidth=100)
        self.schools.heading("count", text="Оплат", anchor="center")
        self.schools.column("count", width=70, minwidth=54, stretch=False, anchor="center")
        self.schools.heading("processed", text="Готово", anchor="center")
        self.schools.column("processed", width=66, minwidth=66, stretch=False, anchor="center")
        self.theme.tag(self.schools, "school", background="group")
        self.theme.tag(self.schools, "processed_school", background="done_group", foreground="done_text")
        self.theme.tag(self.schools, "processed_class", background="done", foreground="done_text")
        for tag in ("school", "processed_school"):
            self.schools.tag_configure(tag, font=("Segoe UI Semibold", 10))
        self.schools.bind("<<TreeviewSelect>>", self.show_selection)
        self.schools.bind("<Button-1>", self.click_class_progress)
        self.schools.bind("<space>", lambda _event: self.toggle_class_progress(self.schools.focus()))
        self.empty_school_pattern = HolidayPattern(self.schools)

        heading = self.class_heading = self.label(right, textvariable=self.heading, foreground="title", justify="left",
                             font=("Segoe UI Semibold", 14))
        heading.pack(fill="x", anchor="w")
        heading.configure(anchor="w")
        heading.bind("<Configure>", lambda event: self.wrap_class_heading(event.width))
        self.details_bar = self.frame(right)
        self.details_bar.pack(fill="x", pady=(0, 5))
        self.details_label = self.label(self.details_bar, textvariable=self.subheading, foreground="muted",
                                        font=("Segoe UI", 10), anchor="w")
        self.alias_frame = self.frame(self.details_bar)
        self.alias_label = self.label(self.alias_frame, text="Сокращение в amoCRM", foreground="title")
        self.alias_label.pack(side="left", padx=(0, 8))
        self.school_alias = tk.StringVar()
        alias_entry = self.alias_entry = ttk.Entry(self.alias_frame, textvariable=self.school_alias, width=20)
        alias_entry.pack(side="left", padx=(0, 8))
        alias_entry.bind("<Return>", lambda _event: self.save_school_alias())
        self.alias_button = ttk.Button(self.alias_frame, text="Сохранить", command=self.save_school_alias)
        self.alias_button.pack(side="left")
        self.alias_status = self.label(self.alias_frame, foreground="muted", font=("Segoe UI Semibold", 10))
        self.alias_status.pack(side="left", padx=(8, 0))
        self.school_alias.trace_add("write", self.update_alias_status)
        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill="both", expand=True)
        self.tabs.enable_traversal()
        comparison_tab = ttk.Frame(self.tabs, padding=4)
        order_tab = ttk.Frame(self.tabs, padding=4)
        crm_debt_tab = ttk.Frame(self.tabs, padding=4)
        self.tabs.add(comparison_tab, text="Сверка класса")
        self.tabs.add(order_tab, text="Список на заказ")
        self.tabs.add(crm_debt_tab, text="Долг из amoCRM")
        comparison_panes = ttk.Panedwindow(comparison_tab, orient="horizontal")
        comparison_panes.pack(fill="both", expand=True)
        paid_tab = ttk.Frame(comparison_panes, padding=(0, 0, 4, 0))
        debt_tab = ttk.Frame(comparison_panes, padding=(4, 0, 0, 0))
        comparison_panes.add(paid_tab, weight=3)
        comparison_panes.add(debt_tab, weight=2)
        ttk.Label(paid_tab, text="Оплаты из выгрузки", font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(0, 2))
        self.debt_heading = ttk.Label(debt_tab, font=("Segoe UI Semibold", 11))
        self.debt_heading.pack(anchor="w", pady=(0, 2))
        payment_actions = self.payment_actions = ttk.Frame(paid_tab)
        payment_actions.pack(side="bottom", fill="x", pady=(5, 0))
        self.add_payment_button = ttk.Button(payment_actions, text="Добавить", command=lambda: self.edit_payment(add=True))
        self.edit_payment_button = ttk.Button(payment_actions, text="Изменить", command=self.edit_payment)
        self.delete_payment_button = ttk.Button(payment_actions, text="Удалить", command=self.delete_payment)
        self.reset_payments_button = ttk.Button(payment_actions, text="Восстановить", command=self.reset_payments)
        self.names = add_tree(paid_tab, horizontal=True, columns=("name", "amount", "quantity", "comparison"),
                              show="headings", selectmode="browse")
        for column, title, width, minimum, anchor, stretch in (
            ("name", "Имя в выгрузке", 142, 85, "w", True),
            ("amount", "Оплата", 78, 70, "e", False),
            ("quantity", "Поз.", 42, 42, "center", False),
            ("comparison", "Сверка", 92, 82, "w", False),
        ):
            self.names.heading(column, text=title, anchor=anchor)
            self.names.column(column, width=width, minwidth=minimum, anchor=anchor, stretch=stretch)
        self.theme.tag(self.names, "stripe", background="stripe")
        self.theme.tag(self.names, "class", background="group")
        self.names.tag_configure("class", font=("Segoe UI Semibold", 10))
        self.theme.tag(self.names, "review", background="warning", foreground="warning_text")
        self.names.bind("<<TreeviewSelect>>", lambda _event: self.update_edit_buttons())
        self.names.bind("<Double-1>", lambda _event: self.edit_payment())
        self.order_caption = ttk.Label(order_tab)
        self.order_caption.pack(anchor="w", pady=(3, 5))
        self.crm_debt_caption = ttk.Label(crm_debt_tab)
        self.crm_debt_caption.pack(anchor="w", pady=(3, 5))
        self.list_buttons = {}
        debt_actions = self.debt_actions = ttk.Frame(debt_tab)
        debt_actions.pack(side="bottom", fill="x", pady=(5, 0))
        self.remove_debtors_button = ttk.Button(debt_actions, text="Убрать выбранных", command=self.remove_debtors)
        for section, tab in (("order", order_tab), ("raw", crm_debt_tab), ("result", debt_actions)):
            actions = tab
            if section != "result":
                actions = ttk.Frame(tab)
                actions.pack(side="bottom", fill="x", pady=(5, 0))
            button = ttk.Button(actions, text="Редактировать…", command=lambda key=section: self.edit_list(key))
            if section != "result":
                button.pack(side="left")
            self.list_buttons[section] = button
        self.crm_debt_text = self.build_readonly_text(crm_debt_tab)
        self.debt_caption = ttk.Label(debt_tab)
        self.debt_caption.bind("<Configure>", lambda event: self.debt_caption.configure(
            wraplength=max(1, event.width)))
        self.order_names = self.build_roster(order_tab)
        self.debt_names = self.build_roster(debt_tab, selectmode="extended")
        self.debt_names.bind("<<TreeviewSelect>>", lambda _event: self.update_edit_buttons())
        self.debt_names.bind("<Delete>", self.remove_debtors)
        class_actions = self.class_actions = self.frame(right)
        class_actions.pack(side="bottom", fill="x", before=self.tabs, pady=(8, 0))
        self.copy_button = ttk.Button(class_actions, text="Скопировать список должников",
                                        command=self.copy_debtors, state="disabled")
        self.write_debt_button = ttk.Button(class_actions, text="Обновить долг в amoCRM",
                                              command=self.write_debt, state="disabled")
        self.open_deal_button = ttk.Button(class_actions, text="Открыть в amoCRM",
                                           command=self.open_selected_deal, state="disabled")
        self.paste_rosters_button = ttk.Button(class_actions, text="Вставить заказ и долг…",
                                              command=self.paste_rosters)
        self.class_warning_button = ttk.Button(right, style="Warning.TButton",
                                               command=self.show_class_warning_details)
        self.class_warnings_frame = self.frame(right, "warning", padx=8, pady=4)
        self.class_warnings_title = self.label(self.class_warnings_frame, background="warning", foreground="warning_text",
                                             font=("Segoe UI Semibold", 10))
        self.class_warnings_title.pack(anchor="w")
        self.class_warnings_text = self.build_readonly_text(
            self.class_warnings_frame, height=3, background="warning", foreground="warning_text",
        )
        footer = self.frame(body, "canvas")
        footer.pack(side="bottom", fill="x", pady=(5, 0), before=content)
        self.label(footer, textvariable=self.status, background="canvas", foreground="muted", anchor="w", width=1,
                 font=("Segoe UI", 10)).pack(side="left", fill="x", expand=True)
        self.warning_button = ttk.Button(footer, textvariable=self.warning_label, command=self.show_warnings)
        self.warning_button.pack(side="right")
        self.warning_label.set("Предупреждения")
        self.warning_button.state(["disabled"])
        for panel in (self.class_actions, self.payment_actions, self.debt_actions):
            panel.bind("<Configure>", self.resize_actions)
        self.root.bind("<Configure>", self.resize_window, add="+")
        self.update_edit_buttons()

    def fit_hero_title(self, _event=None):
        modern = self.theme.appearance.modern
        size = 18 if modern or self.compact_classic else 24
        # Reserve the horizontal space used by the controls and their pack padding.
        padding = 44 + (36 if modern else 50)
        available = self.hero.winfo_width() - self.hero_settings.winfo_reqwidth() - self.mode_controls.winfo_reqwidth()
        available -= padding + 10
        title_font = self.hero_title_font
        text = self.title_label.cget("text")
        current = title_font.cget("size")
        if available > 0:
            size = max(11, min(size, current * available // max(1, title_font.measure(text))))
        if size != current:
            title_font.configure(size=size)
        while available > 0 and size > 11 and title_font.measure(text) > available:
            size -= 1
            title_font.configure(size=size)

    def wrap_class_heading(self, width):
        self.class_heading.configure(wraplength=max(1, width) if self.theme.appearance.modern else 0)

    def resize_window(self, event):
        if event.widget is self.root:
            self.adjust_density()

    def adjust_density(self):
        modern = self.theme.appearance.modern
        compact = not modern and 1 < self.root.winfo_height() < 790
        if getattr(self, "compact_classic", None) == compact:
            return
        self.compact_classic = compact
        self.theme.configure_density(compact)
        if not modern:
            self.title_label.pack_configure(pady=(4, 0) if compact else (13, 0))
            self.subtitle.configure(font=("Segoe UI", 9 if compact else 11))
            self.subtitle.pack_configure(pady=(0, 4) if compact else (0, 15))
            self.hero_settings.pack_configure(pady=4 if compact else 8)
            self.toolbar.configure(pady=4 if compact else 10)
            self.body.pack_configure(pady=(6, 5) if compact else (14, 10))
            self.metrics.pack_configure(pady=5 if compact else 12)
            for card, _, value in self.metric_cards:
                card.configure(pady=1 if compact else 7)
                value.configure(font=("Segoe UI Semibold", 12 if compact else 17))
            self.workspace.configure(pady=5 if compact else 10)
        concise = modern or compact
        self.copy_button.configure(text="Скопировать должников" if concise else "Скопировать список должников",
                                   style="Accent.TButton" if modern else "TButton")
        self.paste_rosters_button.configure(text="Вставить списки…" if concise else "Вставить заказ и долг…")
        self.open_deal_button.configure(text="Открыть сделку" if concise else "Открыть в amoCRM")
        self.write_debt_button.configure(text="Обновить долг" if concise else "Обновить долг в amoCRM")
        self.reset_payments_button.configure(text="Сбросить" if concise else "Восстановить")
        self.remove_debtors_button.configure(text="Исключить" if concise else "Убрать выбранных")
        self.layout_class_details()
        self.layout_debt_caption()
        self.layout_class_warnings()
        self.reflow_actions()
        self.fit_hero_title()

    def layout_appearance(self):
        appearance = self.theme.appearance
        modern = appearance.modern
        self.title_label.configure(text=appearance.window_heading)
        if appearance.scheme in HOLIDAY_EMOJI:
            self.hero_pattern.set_appearance(appearance)
            self.hero_pattern.place(relwidth=1, relheight=1)
            self.hero_pattern.tk.call("lower", self.hero_pattern._w)
            self.holiday_trim.pack(fill="x", before=self.body)
        else:
            self.hero_pattern.place_forget()
            self.holiday_trim.pack_forget()
        self.update_empty_school_pattern()
        self.title_label.pack_forget()
        self.subtitle.pack_forget()
        self.hero_settings.pack_configure(pady=8)
        self.title_label.pack(anchor="w", padx=18 if modern else 25, pady=(6, 6) if modern else (13, 0))
        if not modern:
            self.subtitle.pack(anchor="w", padx=27, pady=(0, 15))
        self.body.pack_configure(padx=14 if modern else 22, pady=(10, 8) if modern else (14, 10))
        self.metrics.pack_configure(pady=6 if modern else 12)
        for panel in (self.school_panel, self.workspace):
            panel.configure(padx=8 if modern else 10, pady=6 if modern else 10)
        self.alias_label.configure(text="Сокращение amoCRM" if modern else "Сокращение в amoCRM")
        self.alias_entry.configure(width=13 if modern else 20)
        self.toolbar.configure(pady=5 if modern else 10)

        for widget in self.toolbar.grid_slaves():
            widget.grid_forget()
        if modern:
            self.choose_button.configure(text="Загрузить Excel…", style="Accent.TButton")
            self.export_button.configure(style="TButton")
            self.choose_button.grid(row=0, column=0, sticky="w", padx=(0, 8))
            self.filename_widget.grid(row=0, column=1, sticky="ew", padx=(0, 8))
            for column, widget in enumerate((self.date_label, self.date_entry, self.yesterday_button,
                                             self.history_button, self.export_button, self.open_button), start=2):
                widget.grid(row=0, column=column, sticky="w", padx=(0, 6 if column < 7 else 0))
            crm_row, crm_span, crm_column, crm_actions_span = 1, 4, 5, 3
        else:
            self.choose_button.configure(text="Загрузить оплаты…", style="TButton")
            self.export_button.configure(style="Accent.TButton")
            self.choose_button.grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, 10))
            self.filename_widget.grid(row=0, column=1, rowspan=2, sticky="ew", padx=(0, 12))
            self.date_label.grid(row=0, column=2, sticky="w")
            self.date_entry.grid(row=1, column=2, sticky="ew")
            self.history_button.grid(row=0, column=3, sticky="ew", padx=(8, 14))
            self.yesterday_button.grid(row=1, column=3, padx=(8, 14))
            self.export_button.grid(row=0, column=4, rowspan=2, sticky="e")
            self.open_button.grid(row=0, column=5, rowspan=2, sticky="e", padx=(8, 0))
            crm_row, crm_span, crm_column, crm_actions_span = 2, 3, 4, 2
        gap = (4, 0) if modern else (8, 0)
        self.crm_button.grid(row=crm_row, column=0, sticky="w", padx=(0, 10), pady=gap)
        self.crm_status.grid(row=crm_row, column=1, columnspan=crm_span, sticky="ew", padx=(0, 8), pady=gap)
        self.crm_actions.grid(row=crm_row, column=crm_column, columnspan=crm_actions_span, sticky="e", pady=gap)

        for index, (card, label, value) in enumerate(self.metric_cards):
            card.grid(row=0, column=index, sticky="ew", padx=(0, 1 if modern else 8) if index < 3 else 0)
            card.configure(pady=3 if modern else 7)
            label.pack_forget()
            value.pack_forget()
            value.configure(font=("Segoe UI Semibold", 13 if modern else 17))
            if modern:
                label.pack(side="left")
                value.pack(side="left", padx=(8, 0))
            else:
                label.pack(anchor="w")
                value.pack(anchor="w")

        self.action_layouts = {}
        self.compact_classic = None
        self.wrap_class_heading(self.class_heading.winfo_width())
        self.adjust_density()
        if self.appearance_reflow is not None:
            self.root.after_cancel(self.appearance_reflow)
        self.appearance_reflow = self.root.after_idle(self.reflow_appearance)

    def layout_class_details(self):
        self.details_label.pack_forget()
        self.alias_frame.pack_forget()
        if self.theme.appearance.modern or self.compact_classic:
            if self.alias_school:
                self.alias_frame.pack(side="right", padx=(6, 0))
            self.details_label.pack(side="left", fill="x", expand=True)
        else:
            self.details_label.pack(anchor="w", pady=(0, 3))
            if self.alias_school:
                self.alias_frame.pack(fill="x")

    def reflow_appearance(self):
        self.appearance_reflow = None
        self.fit_hero_title()
        self.resize_school_panel()
        self.reflow_actions()

    def reflow_actions(self):
        for panel in (self.class_actions, self.payment_actions, self.debt_actions):
            self.layout_actions(panel)

    def resize_school_panel(self, _event=None):
        if self.theme.appearance.modern and self.content.winfo_width() > 1:
            upper = round(self.content.winfo_width() * 0.30)
            if self.content.sashpos(0) > upper:
                self.content.sashpos(0, upper)

    def resize_actions(self, event):
        self.layout_actions(event.widget)

    def layout_actions(self, panel):
        modern = self.theme.appearance.modern
        class_panel = panel is self.class_actions
        if class_panel:
            buttons = (self.paste_rosters_button, self.open_deal_button, self.write_debt_button, self.copy_button)
        elif panel is self.payment_actions:
            buttons = (self.add_payment_button, self.edit_payment_button,
                       self.delete_payment_button, self.reset_payments_button)
        else:
            buttons = (self.remove_debtors_button, self.list_buttons["result"])
        width = panel.winfo_width()
        narrow = width > 1 and sum(button.winfo_reqwidth() + 5 for button in buttons) > width
        if self.action_layouts.get(panel) == (modern, narrow):
            return
        self.action_layouts[panel] = (modern, narrow)
        for button in buttons:
            button.pack_forget()
            button.grid_forget()
        if not modern and not narrow:
            if class_panel:
                self.copy_button.pack(side="right")
                self.write_debt_button.pack(side="left")
                self.open_deal_button.pack(side="left", padx=5)
                self.paste_rosters_button.pack(side="left")
            else:
                for button in buttons:
                    button.pack(side="left", padx=(0, 4))
            return

        if narrow and class_panel:
            buttons = (self.paste_rosters_button, self.copy_button, self.open_deal_button, self.write_debt_button)
        columns = (1 if len(buttons) == 2 else 2) if narrow else len(buttons)
        for index, button in enumerate(buttons):
            button.grid(row=index // columns, column=index % columns, sticky="w", padx=(0, 5), pady=(0, 3))

    @staticmethod
    def build_roster(parent, *, selectmode="browse"):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = add_tree(frame, columns=("name",), show="headings", selectmode=selectmode)
        tree.heading("name", text="Участник", anchor="w")
        tree.column("name", width=210, minwidth=110)
        return tree

    def build_readonly_text(self, parent, *, height=5, background="surface", foreground="text"):
        frame = self.frame(parent, background)
        frame.pack(fill="both", expand=True)
        notes = tk.Text(frame, height=height, width=1, wrap="word", borderwidth=0, highlightthickness=0,
                        font=("Segoe UI", 10), state="disabled")
        self.theme.paint(notes, bg=background, fg=foreground, selectbackground="selection", selectforeground="title")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=notes.yview)
        notes.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        notes.pack(side="left", fill="both", expand=True)
        return notes

    @staticmethod
    def set_readonly_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")
        widget.yview_moveto(0)

    def set_yesterday(self):
        self.day.set(self.yesterday().strftime("%d.%m.%Y"))

    def date_changed(self, *_, keep_confirmed=False):
        self.saved = None
        self.open_button.state(["disabled"])
        if self.data is None:
            return
        try:
            day = datetime.strptime(self.day.get().strip(), "%d.%m.%Y").date()
        except ValueError:
            self.render(None)
            self.status.set("Введите дату в формате ДД.ММ.ГГГГ.")
            return
        self.base_report = self.data.report(day, self.mode)
        self.render(self.report_with_payment_edits(), keep_confirmed=keep_confirmed)
        try:
            self.class_progress.remember_report(self.source, day)
        except (OSError, sqlite3.Error):
            self.status.set(f"{self.status.get()}  ·  Не удалось обновить историю.")

    def choose_file(self):
        if self.choose_button.instate(["disabled"]):
            return
        path = filedialog.askopenfilename(parent=self.root, title="Выберите выгрузку оплат",
                                          filetypes=[("Книга Excel", "*.xlsx")])
        if path:
            self.load(Path(path))

    def show_history(self):
        try:
            reports = self.class_progress.recent_reports()
        except (OSError, sqlite3.Error):
            messagebox.showerror("История", "Не удалось прочитать историю отчётов.", parent=self.root)
            return
        if not reports:
            messagebox.showinfo("История", "История появится после загрузки выгрузки оплат.", parent=self.root)
            return
        dialog = self.window(self.root)
        dialog.title(f"История отчётов — {self.mode.label}")
        dialog.geometry("900x380")
        dialog.transient(self.root)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill="both", expand=True)
        list_frame = ttk.Frame(content)
        list_frame.pack(fill="both", expand=True)
        tree = add_tree(list_frame, columns=("day", "path", "opened"), show="headings", selectmode="browse")
        for column, heading, width in (
            ("day", "Дата оплат", 100), ("path", "Файл выгрузки", 580), ("opened", "Открыт", 150),
        ):
            tree.heading(column, text=heading, anchor="w")
            tree.column(column, width=width, stretch=column == "path")
        for index, (path, day, opened_at) in enumerate(reports):
            tree.insert("", "end", iid=str(index), values=(
                f"{date.fromisoformat(day):%d.%m.%Y}", path,
                f"{datetime.fromisoformat(opened_at):%d.%m.%Y %H:%M}",
            ))

        def reopen(_event=None):
            selection = tree.selection()
            if not selection or self.choose_button.instate(["disabled"]):
                return
            source, day, _ = reports[int(selection[0])]
            path = Path(source)
            if not path.is_file():
                messagebox.showerror("История", f"Файл выгрузки недоступен.\n{path}", parent=dialog)
                return
            dialog.destroy()
            self.load(path, day=date.fromisoformat(day))

        tree.bind("<Double-1>", reopen)
        tree.bind("<Return>", reopen)
        tree.selection_set("0")
        tree.focus("0")
        tree.focus_set()
        ttk.Button(content, text="Открыть отчёт", command=reopen).pack(anchor="e", pady=(8, 0))

    def load(self, path: Path, *, day: date | None = None):
        self.source = path.absolute()
        self.confirmed.clear()
        self.payment_edits.clear()
        self.list_edits.clear()
        self.mode_edits.clear()
        self.base_report = None
        self.data = None
        if day is not None:
            self.day.set(day.strftime("%d.%m.%Y"))
        self.saved = None
        self.open_button.state(["disabled"])
        self.render(None)
        self.choose_button.state(["disabled"])
        self.update_mode_availability()
        self.file_label.set(path.name)
        self.status.set("Читаем выгрузку Excel…")
        future = self.pool.submit(read_payments, self.source)
        self.root.after(70, lambda: self.finish_load(future))

    def finish_load(self, future):
        if not future.done():
            self.root.after(70, lambda: self.finish_load(future))
            return
        self.choose_button.state(["!disabled"])
        self.update_mode_availability()
        try:
            self.data = future.result()
        except ImportErrorXlsx as error:
            self.status.set(str(error))
            messagebox.showerror("Не удалось загрузить выгрузку", str(error), parent=self.root)
        except Exception:
            message = "Ошибка при чтении выгрузки. Попробуйте открыть и пересохранить её в Excel."
            self.status.set(message)
            messagebox.showerror("Не удалось загрузить выгрузку", message, parent=self.root)
        else:
            self.date_changed()

    def connect_crm(self):
        if self.crm_busy:
            return
        if not self.save_school_alias(restart=False):
            return
        if self.crm_connected:
            self.search_crm(reopen=True)
            return

        def opened(_result):
            self.crm_connected = True
            self.crm_button.configure(text="Обновить amoCRM")
            self.crm_label.set("Войдите в открытом браузере, затем нажмите «Обновить amoCRM».")
            if self.report and self.report.count:
                # The profile may already have a valid session from a previous launch.
                self.search_crm()

        self.crm_job("Открываем окно amoCRM…", self.browser_crm.open, opened)

    def crm_job(self, status, work, on_success, *, on_error=None, quiet=False):
        self.crm_busy = True
        self.crm_button.state(["disabled"])
        self.update_mode_availability()
        self.crm_label.set(status)
        self.update_comparison_button()
        self.update_write_button()
        self.update_edit_buttons()
        future = self.crm_pool.submit(work)

        def finish():
            if not future.done():
                self.root.after(70, finish)
                return
            self.crm_busy = False
            self.crm_button.state(["!disabled"])
            try:
                result = future.result()
            except Exception as error:
                if isinstance(error, CrmError):
                    message = str(error)
                elif isinstance(error, BrowserError):
                    message = "Браузер прервал работу с amoCRM. Проверьте окно и обновите сверку."
                else:
                    message = "Не удалось обработать данные amoCRM. Обновите сверку."
                self.crm_label.set(message)
                if on_error:
                    on_error()
                if not quiet:
                    messagebox.showerror("amoCRM", message, parent=self.root)
            else:
                on_success(result)
            self.update_mode_availability()
            self.update_comparison_button()
            self.update_write_button()
            self.update_edit_buttons()
            if self.school_search_pending and not self.crm_busy:
                self.search_crm()

        self.root.after(70, finish)

    def search_crm(self, *, reopen=False, keep_confirmed=False):
        if self.crm_busy:
            return
        self.school_search_pending = False
        report = self.report
        mode = self.mode
        cache_path = self.deal_cache_path
        mappings = self.mappings.copy()
        aliases = self.school_aliases.copy()

        def search():
            if reopen:
                self.browser_crm.open()
            if report and report.count:
                cached_deals = load_mappings(cache_path)
                return self.browser_crm.search(report, mappings, aliases, cached_deals=cached_deals, refresh=reopen)
            self.browser_crm.open_pipeline()
            return CrmSnapshot(())

        def loaded(snapshot):
            if self.mode is not mode or self.report is not report or self.school_aliases != aliases:
                self.search_crm()
                return
            self.accept_snapshot(snapshot, report, keep_confirmed=keep_confirmed)
            status = f"Воронка (ФМ) · {mode.label} · карточек: {len(snapshot.cards)} · проверить: {len(snapshot.issues)}"
            if snapshot.cache_updates:
                cached_deals = load_mappings(cache_path)
                updated_deals = cached_deals.copy()
                for key, id_ in snapshot.cache_updates:
                    if id_ is None:
                        updated_deals.pop(key, None)
                    else:
                        updated_deals[key] = id_
                if updated_deals != cached_deals:
                    try:
                        save_mappings(cache_path, updated_deals)
                    except OSError:
                        status += " · не удалось сохранить найденные сделки"
            self.crm_label.set(status)

        def failed():
            stale = self.mode is not mode or self.report is not report or self.school_aliases != aliases
            if stale and self.report and self.report.count:
                self.root.after_idle(self.search_crm)

        self.crm_job(f"Ищем сделки в Воронке (ФМ) · {mode.label}…", search, loaded, on_error=failed, quiet=True)

    def accept_snapshot(self, snapshot, report, *, keep_confirmed=False):
        self.crm_snapshot = snapshot
        self.crm_report = report
        self.crm = snapshot.as_crm()
        self.associate_list_edits()
        if not keep_confirmed:
            self.confirmed.clear()
        self.saved = None
        self.open_button.state(["disabled"])
        self.refresh_class_browser()

    def update_comparison_button(self):
        enabled = self.report is not None and self.crm is not None and not self.crm_button.instate(["disabled"])
        self.compare_button.state(["!disabled"] if enabled else ["disabled"])
        export_ready = self.report is not None and not self.crm_button.instate(["disabled"])
        self.export_button.state(["!disabled"] if export_ready else ["disabled"])

    def comparison(self):
        if self.report is None or self.crm is None or self.crm_report is not self.report:
            return None
        crm = replace(self.crm, deals=tuple(self.edited_deal(deal) for deal in self.crm.deals))
        result = reconcile(self.report, crm, self.mappings, require_saved_mapping=True,
                           school_aliases=self.school_aliases)
        rows = []
        for item in result.rows:
            person = self.confirmed.get(self.row_identity(item))
            if person and item.deal and person in item.deal.people:
                status = "Групповой заказ — проверить" if (item.payment.quantity or 0) > 1 else "Подтверждено менеджером"
                item = replace(item, matched_name=person, status=status, detail="Участника выбрал менеджер")
            rows.append(item)
        return replace(result, rows=tuple(rows))

    @staticmethod
    def row_identity(item):
        return item.payment.order_id, item.deal.deal_id if item.deal else ""

    def show_comparison(self):
        comparison = self.comparison()
        if comparison is None:
            return
        window = self.window(self.root)
        window.title(f"Сверка с должниками — {self.mode.label}")
        window.geometry("1070x520")
        window.minsize(890, 360)
        window.configure(padx=14, pady=12)
        window.transient(self.root)
        window.grab_set()
        heading = ttk.Label(window)
        heading.pack(anchor="w", pady=(0, 10))
        actions = ttk.Frame(window)
        actions.pack(side="bottom", fill="x", pady=(9, 0))
        frame = ttk.Frame(window)
        frame.pack(fill="both", expand=True)
        columns = (
            ("class", "Школа / класс", 235), ("name", "Имя в оплате", 165), ("amount", "Оплачено", 92),
            ("source", "Источник", 115), ("deal", "ID сделки", 88), ("status", "Результат сверки", 295),
        )
        tree = add_tree(frame, columns=tuple(column[0] for column in columns), show="headings", selectmode="browse")
        for column, label, width in columns:
            tree.heading(column, text=label, anchor="w")
            tree.column(column, width=width, minwidth=65, anchor="w")
        self.theme.tag(tree, "review", background="warning", foreground="warning_text")
        detail = ttk.Label(actions, wraplength=950)
        detail.pack(fill="x", pady=(0, 7))
        items = ()

        def selection():
            selected = tree.selection()
            return items[int(selected[0])] if selected else None

        def selection_changed(_event=None):
            item = selection()
            assign.state(["!disabled"] if item else ["disabled"])
            confirmable = item and item.deal and item.deal.people
            confirm.state(["!disabled"] if confirmable else ["disabled"])
            details = [item.deal.title if item.deal else "", item.matched_name, item.detail] if item else []
            detail.configure(text=" · ".join(value for value in details if value))

        def refresh():
            nonlocal items
            previous = tree.selection()
            comparison = self.comparison()
            items = comparison.rows
            heading.configure(text=f"{self.mode.label}   ·   {self.report.day:%d.%m.%Y}   ·   Оплат: {len(items)}"
                                   f"   ·   Сделок: {comparison.deal_count}"
                                   f"   ·   Проверить сделки: {len(comparison.issues)}")
            tree.delete(*tree.get_children())
            for index, item in enumerate(items):
                payment = item.payment
                label = " ".join(part for part in (payment.school, "·", payment.grade, payment.letter) if part)
                needs_review = payment.amount not in self.mode.tariffs or item.status not in CONFIRMED_MATCHES
                tree.insert("", "end", iid=str(index), values=(
                    label, payment.name, money(payment.amount), item.deal.source if item.deal else "",
                    item.deal.deal_id if item.deal else "", item.status,
                ), tags=("review",) if needs_review else ())
            if previous and tree.exists(previous[0]):
                tree.selection_set(previous[0])
                tree.see(previous[0])
            selection_changed()

        def confirm_name():
            item = selection()
            if not (item and item.deal and item.deal.people):
                return

            def apply_person(person):
                identity = self.row_identity(item)
                if person:
                    self.confirmed[identity] = person
                else:
                    self.confirmed.pop(identity, None)
                self.saved = None
                self.open_button.state(["disabled"])
                self.refresh_class_browser()
                refresh()

            self.choose_person(window, item, apply_person)

        def assign_deal():
            item = selection()
            if item:
                self.choose_deal(window, item, refresh)

        assign = ttk.Button(actions, text="Выбрать карточку…", command=assign_deal, state="disabled")
        assign.pack(side="left")
        confirm = ttk.Button(actions, text="Указать участника…", command=confirm_name, state="disabled")
        confirm.pack(side="left", padx=8)
        ttk.Button(actions, text="Готово", command=window.destroy).pack(side="right")
        tree.bind("<<TreeviewSelect>>", selection_changed)
        refresh()

    def choose_person(self, parent, item, apply_person):
        picker = self.window(parent)
        picker.title("Участник по оплате")
        picker.geometry("580x360")
        picker.configure(padx=12, pady=12)
        picker.transient(parent)
        picker.grab_set()
        ttk.Label(picker, text=f"Оплата: {item.payment.name} · {money(item.payment.amount)}",
                  wraplength=540).pack(anchor="w", pady=(0, 8))
        actions = ttk.Frame(picker)
        actions.pack(side="bottom", fill="x", pady=(8, 0))
        choices = self.build_roster(picker)
        ranked = sorted(enumerate(item.deal.people), key=lambda entry: (entry[1] not in item.name_choices,
                                                                          normalize(entry[1])))
        for index, person in ranked:
            choices.insert("", "end", iid=str(index), values=(person,))

        def finish(person=None, save=False):
            picker.destroy()
            parent.grab_set()
            if save:
                apply_person(person)

        def select_person(_event=None):
            if choices.selection():
                finish(item.deal.people[int(choices.selection()[0])], save=True)

        ttk.Button(actions, text="Подтвердить участника", command=select_person).pack(side="left")
        if self.row_identity(item) in self.confirmed:
            ttk.Button(actions, text="Сбросить выбор", command=lambda: finish(save=True)).pack(side="left", padx=8)
        ttk.Button(actions, text="Отмена", command=finish).pack(side="right")
        picker.protocol("WM_DELETE_WINDOW", finish)
        choices.bind("<Double-1>", select_person)

    def choose_deal(self, parent, item, refresh):
        picker = self.window(parent)
        picker.title("Сопоставить класс с карточкой amoCRM")
        picker.geometry("790x380")
        picker.configure(padx=12, pady=12)
        picker.transient(parent)
        picker.grab_set()
        identity = mapping_key(item.payment)
        ttk.Label(picker, text=f"{item.payment.school} · {item.payment.grade} {item.payment.letter}").pack(anchor="w")
        ttk.Label(picker, text="Поиск по названию или ID сделки").pack(anchor="w", pady=(7, 0))
        query = tk.StringVar()
        search = ttk.Entry(picker, textvariable=query)
        search.pack(fill="x", pady=(0, 7))
        controls = ttk.Frame(picker)
        controls.pack(side="bottom", fill="x", pady=(8, 0))
        frame = ttk.Frame(picker)
        frame.pack(fill="both", expand=True)
        deals = add_tree(frame, columns=("title", "id"), show="headings", selectmode="browse")
        deals.heading("title", text=f"Сделка · {self.mode.label}", anchor="w")
        deals.heading("id", text="ID", anchor="w")
        deals.column("id", width=105, stretch=False)

        def close_picker():
            picker.destroy()
            parent.grab_set()

        def filter_deals(*_):
            needle = normalize(query.get())
            deals.delete(*deals.get_children())
            preferred = {deal.deal_id for deal in item.candidates}
            ordered = sorted(self.crm.deals, key=lambda deal: (deal.deal_id not in preferred, normalize(deal.title)))
            for deal in ordered:
                if needle in normalize(f"{deal.title} {deal.deal_id}"):
                    deals.insert("", "end", iid=deal.deal_id, values=(deal.title, deal.deal_id))

        def save_choice(deal_id):
            mappings = self.mappings.copy()
            if deal_id:
                mappings[identity] = deal_id
            else:
                mappings.pop(identity, None)
            try:
                save_mappings(self.mapping_path, mappings)
            except OSError:
                messagebox.showerror("Не удалось сохранить", "Не удалось записать соответствие класса.",
                                     parent=picker)
                return
            self.mappings = mappings
            self.associate_list_edits()
            self.saved = None
            self.open_button.state(["disabled"])
            self.refresh_class_browser()
            close_picker()
            refresh()

        def use_selected(_event=None):
            if deals.selection():
                save_choice(deals.selection()[0])

        def open_selected():
            if deals.selection() and not self.crm_busy:
                id_, mode = deals.selection()[0], self.mode
                self.crm_job("Открываем карточку…", lambda: self.browser_crm.open_matching_card(id_, mode),
                             lambda _tab: self.crm_label.set("Карточка открыта в браузере."))

        def add_by_link():
            if self.crm_busy:
                return
            value = DealLinkDialog(picker, "Сделка amoCRM", theme=self.theme).result
            if value is None:
                return
            id_ = card_id(value)
            if not id_:
                messagebox.showerror("Сделка amoCRM", "Нужна ссылка на карточку рабочего аккаунта или её ID.",
                                     parent=picker)
                return
            report = self.report

            def loaded(card):
                if self.report is report and picker.winfo_exists():
                    self.accept_snapshot(self.crm_snapshot.with_card(card), report, keep_confirmed=True)
                    self.crm_label.set("Карточка прочитана из amoCRM.")
                    save_choice(card.id)

            self.crm_job("Открываем выбранную карточку…",
                         lambda: self.browser_crm.read_card(id_, mode=report.mode), loaded)

        ttk.Button(controls, text="Запомнить карточку", command=use_selected).pack(side="left")
        ttk.Button(controls, text="Открыть в браузере", command=open_selected).pack(side="left", padx=5)
        ttk.Button(controls, text="Ввести ссылку или ID…", command=add_by_link).pack(side="left")
        if identity in self.mappings:
            ttk.Button(controls, text="Сбросить выбор", command=lambda: save_choice(None)).pack(side="left", padx=8)
        ttk.Button(controls, text="Отмена", command=close_picker).pack(side="right")
        picker.protocol("WM_DELETE_WINDOW", close_picker)
        query.trace_add("write", filter_deals)
        deals.bind("<Double-1>", use_selected)
        filter_deals()
        search.focus_set()

    def render(self, report: DailyReport | None, *, sync=True, keep_confirmed=False):
        self.report = report
        if self.crm_report is not report:
            self.crm = None
            self.crm_snapshot = CrmSnapshot(())
            if not keep_confirmed:
                self.confirmed.clear()
        self.refresh_class_browser()
        self.update_comparison_button()
        if report is None:
            self.subheading.set("Выберите файл Excel и дату.")
            for variable in self.stats:
                variable.set("—")
            return

        values = (len(report.schools), sum(len(school.classes) for school in report.schools),
                  report.count, money(report.total))
        for variable, value in zip(self.stats, values):
            variable.set(value)
        message = f"Оплаты за {report.day:%d.%m.%Y}"
        if report.count:
            message += "  ·  Выберите нужный класс слева."
        if report.review:
            message += f"  ·  Строк для проверки в Excel: {len(report.review)}"
        self.status.set(message)
        if sync and self.crm_connected and not self.crm_busy:
            if report.count:
                self.search_crm(keep_confirmed=keep_confirmed)
            else:
                self.crm_label.set(f"{self.mode.label} · за выбранную дату нет оплат для сверки.")

    def refresh_class_browser(self):
        def branch_states(parent="", path=()):
            for node in self.schools.get_children(parent):
                if self.schools.get_children(node):
                    branch = (*path, self.schools.item(node, "text"))
                    yield branch, node, self.schools.item(node, "open")
                    yield from branch_states(node, branch)

        old_selection = self.schools.selection()
        saved = self.selection_key(old_selection[0]) if old_selection else None
        open_branches = {path: is_open for path, _, is_open in branch_states()}
        scroll_position = self.schools.yview()[0]
        self.groups.clear()
        self.progress_keys.clear()
        self.school_progress_nodes.clear()
        self.marked_classes = set()
        if self.report:
            try:
                self.marked_classes = self.class_progress.marked(self.report.day)
            except (OSError, sqlite3.Error):
                self.marked_classes = None
        self.current_class = self.current_key = None
        self.crm_classes.clear()
        self.schools.delete(*self.schools.get_children())
        self.names.delete(*self.names.get_children())
        self.rows_by_order.clear()
        self.rows_by_deal.clear()
        comparison = self.comparison()
        if comparison:
            self.rows_by_order.update((row.payment.order_id, row) for row in comparison.rows)
            for row in comparison.rows:
                if row.deal:
                    self.rows_by_deal.setdefault(row.deal.deal_id, []).append(row)
        self.collect_warnings(comparison)
        self.render_rosters(None)
        self.heading.set("Оплаты из выгрузки")
        self.subheading.set("За эту дату подходящих оплат нет." if self.report else "Выберите файл Excel и дату.")
        first_class = None
        for school in self.report.schools if self.report else ():
            node = self.schools.insert("", "end", text=school.name, values=(school.count,),
                                       open=first_class is None, tags=("school",))
            self.groups[node] = (school.name, school.classes)
            for group in school.classes:
                child = self.schools.insert(node, "end", text=group.label, values=(len(group.payments),))
                self.groups[child] = (f"{school.name} · {group.label}", (group,))
                self.register_class_progress(child, ("class", payment_key(school.name), payment_key(group.label)))
                if first_class is None:
                    first_class = child
            self.school_progress_nodes.add(node)
            self.render_progress(node)
        if self.crm and self.report:
            self.add_crm_only_classes()
        for path, node, _ in branch_states():
            if path in open_branches:
                self.schools.item(node, open=open_branches[path])
        selected = next((node for node in (*self.groups, *self.crm_classes) if self.selection_key(node) == saved), None)
        fallback = first_class
        if first_class and not self.schools.item(self.schools.parent(first_class), "open"):
            fallback = self.schools.parent(first_class)
        if node_to_show := selected or fallback:
            self.schools.selection_set(node_to_show)
            self.schools.focus(node_to_show)
            if selected is not None:
                self.schools.yview_moveto(scroll_position)
            else:
                self.schools.see(node_to_show)
            self.show_selection()
        else:
            self.show_school_alias(None)
        self.update_empty_school_pattern()

    def update_empty_school_pattern(self):
        appearance = self.theme.appearance
        if appearance.scheme in HOLIDAY_EMOJI and not self.schools.get_children():
            self.empty_school_pattern.set_appearance(appearance)
            self.empty_school_pattern.place(relx=0.1, rely=0.30, relwidth=0.80, relheight=0.55)
        else:
            self.empty_school_pattern.place_forget()

    def selection_key(self, node):
        if node in self.groups:
            return self.groups[node][0]
        if node in self.crm_classes:
            return self.crm_classes[node].deal_id
        return None

    def register_class_progress(self, node, key):
        self.progress_keys[node] = key
        self.render_progress(node)

    def progress_rows(self, node):
        if node in self.school_progress_nodes:
            return self.schools.get_children(node)
        return (node,) if node in self.progress_keys else ()

    def render_progress(self, node):
        rows = self.progress_rows(node)
        if not rows:
            return
        is_school = node in self.school_progress_nodes
        count = sum(self.progress_keys[row] in self.marked_classes for row in rows) if self.marked_classes else 0
        marked = count == len(rows)
        symbol = "—" if self.marked_classes is None else ("☑" if marked else "◩" if count else "☐")
        tag = ("processed_school" if marked else "school") if is_school else ("processed_class" if marked else "")
        self.schools.set(node, "processed", symbol)
        self.schools.item(node, tags=(tag,) if tag else ())

    def click_class_progress(self, event):
        if self.schools.identify_region(event.x, event.y) != "cell":
            return None
        column = self.schools.identify_column(event.x)
        if self.schools.column(column, "id") == "processed":
            return self.toggle_class_progress(self.schools.identify_row(event.y))
        return None

    def toggle_class_progress(self, node):
        rows = self.progress_rows(node)
        if not rows or not self.report:
            return None
        keys = {self.progress_keys[row] for row in rows}
        recover = self.marked_classes is None
        try:
            if recover:
                self.marked_classes = self.class_progress.marked(self.report.day)
            marked = not keys <= self.marked_classes
            self.class_progress.set_marked(self.report.day, keys, marked)
        except (OSError, sqlite3.Error):
            messagebox.showerror("Отметки школ и классов", "Не удалось сохранить отметки.", parent=self.root)
            return "break"
        if marked:
            self.marked_classes.update(keys)
        else:
            self.marked_classes.difference_update(keys)
        if recover:
            for item in (*self.progress_keys, *self.school_progress_nodes):
                self.render_progress(item)
        else:
            for item in {*rows, node, self.schools.parent(node)}:
                self.render_progress(item)
        return "break"

    def add_crm_only_classes(self):
        associated = {row.deal.deal_id for row in self.rows_by_order.values() if row.deal}
        associated.update(deal.deal_id for row in self.rows_by_order.values() for deal in row.candidates)
        available = [deal for deal in self.crm.deals if deal.deal_id not in associated]
        if not available:
            return
        root = self.schools.insert("", "end", text="Карточки без привязанных оплат", tags=("school",))
        buildings = {}
        for deal in sorted(available, key=lambda deal: (deal.school_code, normalize(deal.title))):
            school = deal.school_code or "Другие карточки"
            if school not in buildings:
                buildings[school] = self.schools.insert(root, "end", text=school, tags=("school",))
            label = deal.title.partition(":")[2].strip() or deal.title
            node = self.schools.insert(buildings[school], "end", text=label, values=(0,))
            self.crm_classes[node] = deal
            self.register_class_progress(node, ("deal", "", deal.deal_id))
        for school, node in buildings.items():
            if school != "Другие карточки":
                self.school_progress_nodes.add(node)
                self.render_progress(node)

    def show_school_aliases(self):
        dialog = self.window(self.root)
        dialog.title("Сокращения школ")
        dialog.geometry("800x400")
        dialog.minsize(475, 240)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill="both", expand=True)
        list_frame = ttk.Frame(content)
        list_frame.pack(fill="both", expand=True)
        tree = add_tree(list_frame, columns=("school", "alias"), show="headings", selectmode="browse")
        tree.heading("school", text="Школа", anchor="w")
        tree.heading("alias", text="Сокращение", anchor="w")
        tree.column("school", width=580, minwidth=280)
        tree.column("alias", width=175, minwidth=125, stretch=False)

        def update_actions(_event=None):
            state = ["!disabled"] if tree.selection() else ["disabled"]
            edit_button.state(state)
            delete_button.state(state)

        def refresh(selected=None):
            tree.delete(*tree.get_children())
            current_names = ({normalize(school.name): school.name for school in self.report.schools}
                             if self.report else {})
            for key, alias in sorted(self.school_aliases.items()):
                tree.insert("", "end", iid=key, values=(
                    self.alias_school_names.get(key, current_names.get(key, key)), alias,
                ))
            rows = tree.get_children()
            if rows:
                row = selected if selected in rows else rows[0]
                tree.selection_set(row)
                tree.focus(row)
                tree.see(row)
                tree.focus_set()
            else:
                add_button.focus_set()
            empty_status.configure(text="" if rows else "Сокращений пока нет.")
            update_actions()

        def open_editor(key=None):
            school, alias = tree.item(key, "values") if key is not None else ("", "")
            editor = SchoolAliasDialog(
                dialog, school, alias,
                lambda name, code, parent: self.change_school_alias(name, code, key, parent=parent),
                theme=self.theme,
            )
            dialog.grab_set()
            if editor.result is not None:
                refresh(normalize(editor.result))

        def edit_selected(_event=None):
            if selection := tree.selection():
                open_editor(selection[0])

        def delete_selected(_event=None):
            selection = tree.selection()
            if not selection:
                return
            key = selection[0]
            school, alias = tree.item(key, "values")
            if messagebox.askyesno("Удалить сокращение", f"Удалить «{alias}» для школы «{school}»?", parent=dialog):
                if self.change_school_alias(school, "", key, parent=dialog):
                    refresh()

        actions = ttk.Frame(content, padding=(0, 8, 0, 0))
        actions.pack(fill="x")
        add_button = ttk.Button(actions, text="Добавить…", command=open_editor)
        edit_button = ttk.Button(actions, text="Редактировать…", command=edit_selected)
        delete_button = ttk.Button(actions, text="Удалить", command=delete_selected)
        for button in (add_button, edit_button, delete_button):
            button.pack(side="left", padx=(0, 6))
        empty_status = ttk.Label(actions)
        empty_status.pack(side="left")
        ttk.Button(actions, text="Закрыть", command=dialog.destroy).pack(side="right")
        tree.bind("<<TreeviewSelect>>", update_actions)
        tree.bind("<Return>", edit_selected)
        tree.bind("<Double-1>", lambda event: open_editor(row) if (row := tree.identify_row(event.y)) else None)
        tree.bind("<Delete>", delete_selected)
        refresh()

    def show_school_alias(self, school):
        if school == self.alias_school:
            return
        self.alias_school = school
        if school:
            self.school_alias.set(self.school_aliases.get(normalize(school), ""))
        self.layout_class_details()

    def update_alias_status(self, *_):
        if not self.alias_school:
            return
        saved = self.school_aliases.get(normalize(self.alias_school), "")
        current = " ".join(self.school_alias.get().split())
        if current != saved:
            self.alias_status.configure(text="Не сохранено")
            self.theme.paint(self.alias_status, fg="warning_text")
        elif saved:
            self.alias_status.configure(text="✓ Сохранено")
            self.theme.paint(self.alias_status, fg="accent")
        else:
            self.alias_status.configure(text="")
            self.theme.paint(self.alias_status, fg="muted")

    def save_school_alias(self, *, restart=True):
        if not self.alias_school:
            return True
        key = normalize(self.alias_school)
        alias = " ".join(self.school_alias.get().split())
        self.school_alias.set(alias)
        school = self.alias_school_names.get(key, self.alias_school)
        return self.change_school_alias(school, alias, key, parent=self.root, restart=restart)

    def change_school_alias(self, school, alias, original_key, *, parent, restart=True):
        key = normalize(school)
        if not key or key == SCHOOL_NAMES_KEY or (alias and not normalize(alias)):
            messagebox.showerror("Сокращения школ", "Проверьте название школы и сокращение.", parent=parent)
            return False
        if alias and key != original_key and key in self.school_aliases:
            messagebox.showerror("Сокращения школ", "У этой школы уже есть сокращение.", parent=parent)
            return False
        aliases = self.school_aliases.copy()
        names = self.alias_school_names.copy()
        if original_key is not None:
            aliases.pop(original_key, None)
            names.pop(original_key, None)
        if alias:
            aliases[key] = alias
            names[key] = school
        if aliases == self.school_aliases and names == self.alias_school_names:
            return True
        try:
            save_school_aliases(self.school_alias_path, aliases, names)
        except OSError:
            messagebox.showerror("Сокращения школ", "Не удалось сохранить изменения.", parent=parent)
            return False
        changed_keys = {item for item in (key, original_key) if self.school_aliases.get(item) != aliases.get(item)}
        self.school_aliases = aliases
        self.alias_school_names = names
        active_key = normalize(self.alias_school)
        if active_key in changed_keys:
            self.school_alias.set(aliases.get(active_key, ""))
            if active_key not in aliases:
                self.alias_status.configure(text="✓ Сброшено")
                self.theme.paint(self.alias_status, fg="accent")
        self.status.set(f"Сокращение в amoCRM сохранено: {alias}" if alias else "Сокращение школы удалено.")
        if self.report is None or not any(normalize(item.name) in changed_keys for item in self.report.schools):
            return True
        self.crm = None
        self.crm_snapshot = CrmSnapshot(())
        self.confirmed.clear()
        self.saved = None
        self.open_button.state(["disabled"])
        self.refresh_class_browser()
        self.update_comparison_button()
        if restart and self.crm_connected:
            if self.crm_busy:
                self.school_search_pending = True
            else:
                self.search_crm()
        return True

    def collect_warnings(self, comparison):
        warnings = []
        if self.report:
            warnings.extend((f"{item.sheet}, строка {item.row}", str(item.reason)) for item in self.report.review)
        if comparison:
            warnings.extend((f"amoCRM {item.deal_id} · {item.title}", item.reason) for item in comparison.issues)
            by_class = {}
            for row in comparison.rows:
                p = row.payment
                key = ("deal", row.deal.deal_id) if row.deal else ("class", mapping_key(p))
                by_class.setdefault(key, []).append(row)
            for rows in by_class.values():
                p = rows[0].payment
                view = class_reconciliation(tuple(rows), mode=self.mode)
                warnings.extend((f"{p.school} · {p.grade} {p.letter}", warning) for warning in view.warnings)
        self.import_warnings = tuple(warnings)
        self.warning_label.set(f"Предупреждения: {len(warnings)}" if warnings else "Предупреждения")
        self.warning_button.state(["!disabled"] if warnings else ["disabled"])

    def show_selection(self, _event=None):
        selection = self.schools.selection()
        self.current_class = self.current_key = None
        school_node = selection[0] if selection else ""
        if school_node in self.groups:
            school_node = self.schools.parent(school_node) or school_node
        self.show_school_alias(self.groups[school_node][0] if school_node in self.groups else None)
        if not selection:
            self.render_rosters(None)
            return
        selected = selection[0]
        if selected in self.crm_classes:
            deal = self.edited_deal(self.crm_classes[selected])
            self.current_key = self.list_key(deal.deal_id)
            self.heading.set(deal.title.partition(":")[2].strip() or deal.title)
            self.subheading.set("По карточке нет привязанных оплат за выбранный день.")
            self.names.delete(*self.names.get_children())
            self.render_rosters(class_reconciliation((), deal, mode=self.mode), unlinked=True)
            return
        if selected not in self.groups:
            self.heading.set("Карточки amoCRM")
            self.subheading.set("Выберите класс или карточку слева.")
            self.names.delete(*self.names.get_children())
            self.render_rosters(None)
            return
        title, groups = self.groups[selected]
        count = sum(len(group.payments) for group in groups)
        total = sum(group.total for group in groups)
        self.heading.set(title)
        self.subheading.set(f"Оплат: {count}  ·  {money(total)}")
        self.names.delete(*self.names.get_children())
        is_school = not self.schools.parent(selection[0])
        if not is_school:
            school_name = self.groups[self.schools.parent(selected)][0]
            self.current_class = (school_name, groups[0])
        for group in groups:
            if is_school:
                self.names.insert("", "end", values=(group.label, money(group.total), "", ""), tags=("class",))
            for index, payment in enumerate(group.payments):
                quantity = payment.quantity if payment.quantity is not None else ""
                tags = ("stripe",) if index % 2 == 0 else ()
                if payment.amount not in self.mode.tariffs:
                    tags = ("review",)
                self.names.insert("", "end", iid=payment.order_id, values=(payment.name, money(payment.amount), quantity),
                                  tags=tags)
        if is_school:
            self.render_rosters(None)
        else:
            rows = tuple(self.rows_by_order[payment.order_id] for payment in groups[0].payments
                         if payment.order_id in self.rows_by_order)
            deal = next((row.deal for row in rows if row.deal), None)
            if not rows and self.crm:
                preferred = self.mappings.get(roster_key(school_name, groups[0].label))
                school_code = payment_school_code(school_name, self.school_aliases)
                grade = class_key(groups[0].label)
                candidates = [candidate for candidate in self.crm.deals if
                              (candidate.deal_id == preferred if preferred else
                               (school_code, grade) == deal_key(candidate.title, school_code)
                               and school_code and grade)]
                if len(candidates) == 1:
                    deal = self.edited_deal(candidates[0])
            self.current_key = (self.list_key(deal.deal_id) if deal else
                                (self.report.day, "class", roster_key(school_name, groups[0].label)))
            if deal:
                rows = tuple(self.rows_by_deal.get(deal.deal_id, ()))
            elif any((self.current_key, section) in self.list_edits for section in ("order", "raw")):
                deal = self.apply_roster_edits(
                    Deal("", title, "", class_key(groups[0].label), "", ()), self.current_key,
                )
                rows = tuple(match_payment(payment, (deal,)) for payment in groups[0].payments)
            view = class_reconciliation(rows, deal, mode=self.mode)
            self.render_rosters(view)
            selected_rows = {row.payment.order_id: row for row in rows}
            for payment in groups[0].payments:
                row = selected_rows.get(payment.order_id)
                if row is None:
                    continue
                credited = (view.can_copy and row.status in CONFIRMED_MATCHES and row.matched_name in view.credited
                            and payment.is_single_tariff(self.mode))
                self.names.set(payment.order_id, "comparison", "Зачтена" if credited else "Проверить")
                if not credited:
                    self.names.item(payment.order_id, tags=("review",))

    def render_rosters(self, view, *, unlinked=False):
        manual_result = self.list_edits.get((self.current_key, "result"))
        if view and manual_result is not None:
            people, previous_credits = manual_result
            new_credits = {normalize(person) for person in view.credited} - previous_credits
            debtors = tuple(person for person in people if normalize(person) not in new_credits)
            view = replace(view, debtors=debtors, can_copy=True)
        self.class_view = view
        self.update_edit_buttons()
        self.update_write_button()
        self.copy_button.state(["!disabled"] if view and view.can_copy else ["disabled"])
        self.order_names.delete(*self.order_names.get_children())
        self.debt_names.delete(*self.debt_names.get_children())
        self.set_readonly_text(self.crm_debt_text, "")
        if not view:
            if self.report is None:
                caption = "Сначала загрузите Excel."
            elif self.crm:
                caption = "Выберите класс слева."
            else:
                caption = "Подключите amoCRM или вставьте списки вручную."
            self.order_caption.configure(text=caption)
            self.crm_debt_caption.configure(text=caption)
            self.debt_caption.configure(text=caption)
            self.layout_debt_caption()
            self.show_class_warnings(())
            return
        people_on_order = view.order_people
        if (self.current_key, "order") in self.list_edits:
            order = f"Список изменён вручную · участников: {len(people_on_order)}"
        elif people_on_order:
            order = f"В сделке · участников: {len(people_on_order)}"
        elif view.deal:
            order = view.deal.order_issue or "Список на заказ пуст"
        else:
            order = "Нужно сопоставить карточку класса."
        self.order_caption.configure(text=order)
        if view.deal and view.deal.deal_id:
            notes = view.deal.debt_notes
            caption = (f"Исходный долг · сделка {view.deal.deal_id}" if notes else
                       f"Список «Долг» отсутствует в карточке · сделка {view.deal.deal_id}")
            self.crm_debt_caption.configure(text=caption)
        else:
            self.crm_debt_caption.configure(text="Нужно сопоставить карточку класса.")
        manual_raw = self.list_edits.get((self.current_key, "raw"))
        if manual_raw is not None:
            self.crm_debt_caption.configure(text="Локальный текст для сверки")
        self.set_readonly_text(self.crm_debt_text,
                               manual_raw if manual_raw is not None else "\n\n".join(view.deal.debt_notes) if view.deal else "")
        if manual_result is not None:
            debt = f"Список изменён вручную · должников: {len(view.debtors)}"
        elif view.can_copy:
            debt = f"Должников: {len(view.debtors)}   ·   Зачтено оплат: {len(view.credited)}"
        elif view.deal:
            debt = view.deal.list_issue or "Оплаты видны в таблице слева. Для сверки нужен список должников."
        else:
            debt = "Нужно сопоставить карточку класса."
        self.debt_caption.configure(text=debt)
        self.layout_debt_caption()
        for tree, people in ((self.order_names, people_on_order), (self.debt_names, view.debtors)):
            for index, person in enumerate(people):
                tree.insert("", "end", iid=str(index), values=(person,))
        self.update_edit_buttons()
        warnings = view.warnings
        if unlinked:
            warnings = ("Проверьте несопоставленные оплаты перед копированием.", *warnings)
        self.show_class_warnings(warnings)

    def layout_debt_caption(self):
        view = self.class_view
        compact_details = self.theme.appearance.modern or self.compact_classic
        counts_in_heading = compact_details and view is not None and view.can_copy
        if counts_in_heading:
            self.debt_heading.configure(text=f"Должники · {len(view.debtors)}   /   Зачтено · {len(view.credited)}")
        else:
            self.debt_heading.configure(text="Должники после сверки")
        has_manual_result = (self.current_key, "result") in self.list_edits
        self.debt_caption.pack_forget()
        if not counts_in_heading or has_manual_result:
            self.debt_caption.pack(fill="x", anchor="w", before=self.debt_names.master, pady=(0, 4))

    def update_write_button(self):
        view = self.class_view
        card = self.selected_crm_card()
        enabled = not self.crm_busy and card and not card.read_error and len(card.debts) <= 1 and view.can_copy
        self.write_debt_button.state(["!disabled"] if enabled else ["disabled"])
        self.open_deal_button.state(["!disabled"] if not self.crm_busy and view and view.deal and view.deal.deal_id
                                    else ["disabled"])

    def selected_crm_card(self):
        view = self.class_view
        if view and view.deal:
            return next((card for card in self.crm_snapshot.cards if card.id == view.deal.deal_id), None)
        return None

    def open_selected_deal(self):
        if self.open_deal_button.instate(["disabled"]):
            return
        id_ = self.class_view.deal.deal_id
        mode = self.mode
        self.crm_job("Открываем карточку…", lambda: self.browser_crm.open_matching_card(id_, mode),
                     lambda _tab: self.crm_label.set("Карточка открыта в браузере."))

    def write_debt(self):
        if self.write_debt_button.instate(["disabled"]):
            return
        original = self.selected_crm_card()
        text = self.class_view.clipboard_text
        report = self.report

        def saved(result):
            if self.report is not report:
                self.search_crm()
                return
            if result.card != original:
                self.accept_snapshot(self.crm_snapshot.with_card(result.card), report, keep_confirmed=True)
            if not result.saved:
                messagebox.showwarning("Проверьте список должников", result.message, parent=self.root)
            self.crm_label.set(result.message)

        self.crm_job("Сохраняем долг в amoCRM…",
                     lambda: self.browser_crm.update_debt(original, text, mode=report.mode), saved)

    def payment_key(self):
        school, group = self.current_class
        return self.report.day, school, group.label

    def report_with_payment_edits(self):
        report = self.base_report
        schools = tuple(replace(school, classes=tuple(
            replace(group, payments=self.payment_edits.get((report.day, school.name, group.label), group.payments))
            for group in school.classes
        )) for school in report.schools)
        return replace(report, schools=schools)

    def apply_payment_edits(self):
        report = self.report_with_payment_edits()
        if self.crm is not None:
            self.crm_report = report
        self.saved = None
        self.open_button.state(["disabled"])
        self.render(report, sync=False)
        self.status.set("Оплаты изменены для текущего отчёта. Сверка пересчитана.")

    def edit_payment(self, *, add=False):
        if not self.current_class or self.crm_busy:
            return
        school, group = self.current_class
        selected = self.names.selection()
        payment = next((p for p in group.payments if selected and p.order_id == selected[0]), None)
        if not add and payment is None:
            return
        values = PaymentDialog(self.root, None if add else payment, theme=self.theme).result
        if values is None:
            return
        name, amount, quantity = values
        if add:
            source_school = next(item for item in self.base_report.schools if item.name == school)
            template = next(item for item in source_school.classes if item.label == group.label).payments[0]
            updated = replace(template, order_id=f"manual-{uuid4().hex}", name=name, amount=amount,
                              quantity=quantity, payment_date_export=False)
            payments = (*group.payments, updated)
        else:
            updated = replace(payment, name=name, amount=amount, quantity=quantity)
            payments = tuple(updated if p.order_id == payment.order_id else p for p in group.payments)
            self.confirmed = {key: value for key, value in self.confirmed.items() if key[0] != payment.order_id}
        self.payment_edits[self.payment_key()] = payments
        self.apply_payment_edits()

    def delete_payment(self):
        if self.delete_payment_button.instate(["disabled"]):
            return
        id_ = self.names.selection()[0]
        _, group = self.current_class
        self.payment_edits[self.payment_key()] = tuple(p for p in group.payments if p.order_id != id_)
        self.confirmed = {key: value for key, value in self.confirmed.items() if key[0] != id_}
        self.apply_payment_edits()

    def reset_payments(self):
        if self.reset_payments_button.instate(["disabled"]):
            return
        self.payment_edits.pop(self.payment_key(), None)
        self.apply_payment_edits()

    def list_key(self, deal_id):
        return self.report.day, "deal", deal_id

    def associate_list_edits(self):
        if self.report is None or self.crm is None or not self.list_edits:
            return
        comparison = reconcile(self.report, self.crm, self.mappings, require_saved_mapping=True,
                               school_aliases=self.school_aliases)
        for row in comparison.rows:
            if not row.deal:
                continue
            source = (self.report.day, "class", mapping_key(row.payment))
            target = self.list_key(row.deal.deal_id)
            for section in ("order", "raw", "result"):
                if (source, section) in self.list_edits:
                    self.list_edits.setdefault((target, section), self.list_edits.pop((source, section)))

    def edited_deal(self, deal):
        return self.apply_roster_edits(deal, self.list_key(deal.deal_id))

    def apply_roster_edits(self, deal, key):
        order = self.list_edits.get((key, "order"))
        raw = self.list_edits.get((key, "raw"))
        if order is not None:
            issue = f"{RETAINED_ROWS} — {order.unrecognized} (Список на заказ)" if order.unrecognized else ""
            deal = replace(deal, order_people=order.people, order_issue=issue)
            if deal.source != "Долг" and not deal.debt_notes:
                deal = replace(deal, source="Список на заказ", people=order.people, list_issue=issue)
        if raw is not None:
            people = parse_pasted_people(raw)
            issue = f"{RETAINED_ROWS} — {people.unrecognized} (Долг)" if people.unrecognized else ""
            deal = replace(deal, source="Долг", people=people.people, list_issue=issue)
        return deal

    def paste_rosters(self):
        if self.paste_rosters_button.instate(["disabled"]):
            return
        key = self.current_key
        edited = ListDialog(
            self.root, "Вставить заказ и долг", "", theme=self.theme, parser=parse_pasted_rosters,
            hint="Вставьте участников заказа, затем строку «Долг:» и список должников. "
                 "Если должников нет, напишите «Долг: нет».",
        ).result
        if edited is not None:
            _, (order, raw) = edited
            self.list_edits[(key, "order")] = order
            self.list_edits[(key, "raw")] = raw
            self.list_edits.pop((key, "result"), None)
            self.apply_list_edits()

    def edit_list(self, section):
        if self.list_buttons[section].instate(["disabled"]):
            return
        key = self.current_key, section
        titles = {"order": "Список на заказ", "raw": "Долг из amoCRM", "result": "Должники после сверки"}
        if section == "raw":
            initial = self.crm_debt_text.get("1.0", "end-1c")
        else:
            tree = self.order_names if section == "order" else self.debt_names
            initial = "\n".join(str(tree.set(row, "name")) for row in tree.get_children())
        edited = ListDialog(self.root, titles[section], initial, theme=self.theme,
                            can_reset=key in self.list_edits).result
        if edited is None:
            return
        applied, text = edited
        if applied:
            if section == "result":
                self.store_manual_debtors(parse_pasted_people(text).people)
            else:
                self.list_edits[key] = text if section == "raw" else parse_pasted_people(text)
        else:
            self.list_edits.pop(key, None)
        self.apply_list_edits()

    def apply_list_edits(self):
        self.saved = None
        self.open_button.state(["disabled"])
        self.refresh_class_browser()
        self.status.set("Изменения списка применены в «Оплати».")

    def store_manual_debtors(self, people):
        credited = frozenset(normalize(person) for person in self.class_view.credited)
        self.list_edits[(self.current_key, "result")] = people, credited

    def update_edit_buttons(self):
        active = self.current_class is not None and not self.crm_busy
        has_row = active and bool(self.names.selection())
        can_reset = active and self.payment_key() in self.payment_edits
        for button, enabled in ((self.add_payment_button, active), (self.edit_payment_button, has_row),
                                (self.delete_payment_button, has_row), (self.reset_payments_button, can_reset)):
            button.state(["!disabled"] if enabled else ["disabled"])
        for button in (*self.list_buttons.values(), self.paste_rosters_button):
            button.state(["!disabled"] if self.current_key and not self.crm_busy else ["disabled"])
        can_remove = (self.current_key and not self.crm_busy and self.class_view and self.class_view.can_copy
                      and bool(self.debt_names.selection()))
        self.remove_debtors_button.state(["!disabled"] if can_remove else ["disabled"])

    def remove_debtors(self, _event=None):
        if self.remove_debtors_button.instate(["disabled"]) or self.class_view is None:
            return "break"
        selected = {int(row) for row in self.debt_names.selection()}
        remaining = tuple(name for index, name in enumerate(self.class_view.debtors) if index not in selected)
        self.store_manual_debtors(remaining)
        self.render_rosters(self.class_view)
        if remaining:
            row = str(min(min(selected), len(remaining) - 1))
            self.debt_names.selection_set(row)
            self.debt_names.focus(row)
            self.debt_names.see(row)
        self.status.set(f"Исключено из итогового списка: {len(selected)}.")
        return "break"

    def show_class_warnings(self, warnings):
        self.class_warnings = tuple(warnings)
        self.set_readonly_text(self.class_warnings_text, "\n".join(f"• {reason}" for reason in warnings))
        self.layout_class_warnings()

    def layout_class_warnings(self):
        warnings = self.class_warnings
        self.class_warning_button.pack_forget()
        if not warnings:
            self.class_warnings_frame.pack_forget()
            return
        if self.theme.appearance.modern or self.compact_classic:
            self.class_warnings_frame.pack_forget()
            self.class_warning_button.configure(text=f"Предупреждения по классу · {len(warnings)} — Подробнее…")
            self.class_warning_button.pack(side="bottom", fill="x", before=self.tabs, pady=(5, 0))
            return
        self.class_warnings_title.configure(text=f"Предупреждения по классу · {len(warnings)}")
        self.class_warnings_text.configure(height=min(4, max(2, len(warnings))))
        self.class_warnings_frame.pack(side="bottom", fill="x", before=self.tabs, pady=(8, 0))

    def show_class_warning_details(self):
        window = self.window(self.root)
        window.title("Предупреждения по классу")
        window.geometry("620x250")
        window.transient(self.root)
        content = ttk.Frame(window, padding=12)
        content.pack(fill="both", expand=True)
        ttk.Button(content, text="Закрыть", command=window.destroy).pack(side="bottom", anchor="e", pady=(8, 0))
        notes = self.build_readonly_text(content, height=8)
        self.set_readonly_text(notes, "\n".join(f"• {reason}" for reason in self.class_warnings))
        window.bind("<Escape>", lambda _event: window.destroy())

    def copy_debtors(self):
        if not self.class_view or not self.class_view.can_copy:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.class_view.clipboard_text)
        self.root.update_idletasks()
        self.status.set(f"Список должников скопирован · участников: {len(self.class_view.debtors)}")

    def show_warnings(self):
        if not self.import_warnings:
            return
        window = self.window(self.root)
        window.title("Предупреждения по оплатам и сделкам")
        window.geometry("1060x460")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=10)
        frame.pack(fill="both", expand=True)
        tree = add_tree(frame, columns=("location", "reason"), show="headings")
        tree.heading("location", text="Где проверить", anchor="w")
        tree.heading("reason", text="Что произошло", anchor="w")
        tree.column("location", width=430)
        tree.column("reason", width=575)
        for location, reason in self.import_warnings:
            tree.insert("", "end", values=(location, reason))

    def export(self):
        if self.report is None or self.crm_button.instate(["disabled"]):
            return
        filename = filedialog.asksaveasfilename(
            parent=self.root, title="Сохранить отчёт Excel", defaultextension=".xlsx",
            filetypes=[("Книга Excel", "*.xlsx")],
            initialfile=f"Оплаты — {self.report.mode.label} — {self.report.day:%Y-%m-%d}.xlsx",
        )
        if not filename:
            return
        path = Path(filename)
        try:
            source = self.source
            if source and (path.resolve() == source.resolve() or
                           (path.exists() and source.exists() and path.samefile(source))):
                messagebox.showerror("Выберите другой файл", "Сохраните отчёт отдельно от выгрузки оплат.",
                                     parent=self.root)
                return
            save_report(self.report, path, self.comparison())
        except PermissionError:
            messagebox.showerror("Не удалось сохранить", "Закройте отчёт в Excel или выберите другую папку.",
                                 parent=self.root)
        except (OSError, ValueError):
            messagebox.showerror("Не удалось сохранить", "Проверьте имя файла и доступ к папке.",
                                 parent=self.root)
        else:
            self.saved = path
            self.open_button.state(["!disabled"])
            self.status.set(f"Отчёт сохранён: {path.name}")

    def open_report(self):
        if self.saved is not None:
            try:
                os.startfile(self.saved)
            except OSError:
                messagebox.showerror("Не удалось открыть", "Проверьте, что файл доступен и Excel установлен.",
                                     parent=self.root)

    def close(self):
        if self.appearance_reflow is not None:
            self.root.after_cancel(self.appearance_reflow)
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.browser_crm.stop.set()
        self.crm_pool.submit(self.browser_crm.close)
        self.crm_pool.shutdown(wait=False)
        self.root.destroy()


def start_with_updates(root, initial_file):
    root.title("Оплаты по школам")
    root.geometry("390x100")
    root.resizable(False, False)
    root.protocol("WM_DELETE_WINDOW", lambda: None)
    status = ttk.Label(root, text="Проверяю обновления…", anchor="center")
    status.pack(fill="both", expand=True)
    updates = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Oplati" / "updates"
    messages = SimpleQueue()
    pool = ThreadPoolExecutor(max_workers=1)
    result = pool.submit(updater.select_version, updates, sys.argv[1:], messages.put,
                         Path(sys.executable))
    pool.shutdown(wait=False)

    def finish_check():
        try:
            while True:
                status.configure(text=messages.get_nowait())
        except Empty:
            pass
        if not result.done():
            root.after(100, finish_check)
            return
        try:
            started = result.result()
        except OSError:
            started = False
        if started:
            root.destroy()
        else:
            status.destroy()
            root.resizable(True, True)
            PaymentsApp(root, initial_file)

    root.after(100, finish_check)


def main():
    frozen_windows = sys.platform == "win32" and getattr(sys, "frozen", False)
    launch = os.environ.pop(updater.LAUNCH_ENV, None) if frozen_windows else None
    replacement = os.environ.pop(updater.REPLACE_ENV, None) if frozen_windows else None
    if launch and not Path(launch).is_dir():
        return
    if sys.platform == "win32":
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    file_to_open = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if launch:
        root.withdraw()
        app = PaymentsApp(root, file_to_open)
        if not updater.confirm_start(Path(launch)):
            app.close()
            return
        if replacement:
            Thread(target=updater.replace_launcher, args=(Path(sys.executable), replacement)).start()
        root.deiconify()
    elif frozen_windows:
        start_with_updates(root, file_to_open)
    else:
        PaymentsApp(root, file_to_open)
    root.mainloop()


if __name__ == "__main__":
    main()
