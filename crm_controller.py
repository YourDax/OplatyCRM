from dataclasses import replace
from threading import Event
from PySide6.QtCore import QModelIndex
from crm_browser import BrowserError, CrmRefreshCancelled
from payment_mode import PaymentMode
from reconciliation import load_mappings, load_school_aliases, reconcile, save_mappings


class CrmController:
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
                return None, shared, {}
            self.crm_startup_status.emit("Ищем сделки по школам…")
            with self.browser.background_search(cancel, self.service_deal_request):
                snapshot = self.browser.search(report, mappings, shared.aliases, cached_deals=cached,
                                               refresh=full_search, progress=self.crm_startup_status.emit)
            if cancel.is_set():
                raise CrmRefreshCancelled()
            cache = {}
            reconcile(report, snapshot.as_crm(), mappings, require_saved_mapping=True,
                      school_aliases=shared.aliases, previous=cache)
            return snapshot, shared, cache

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
            snapshot, shared, cache = future.result()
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
                self.match_cache = cache
                self.snapshot = self.reconciliation_snapshot = snapshot
                self.alias_cache = shared.aliases
                self.crm_excluded = excluded & self.marked
                self.recompute_crm()
                message = f"Воронка (ФМ) · карточек: {len(snapshot.cards)} · проверить: {len(snapshot.issues)}"
                if shared.conflicts:
                    message += f" · конфликтов сокращений: {len(shared.conflicts)}"
                if shared.offline:
                    message += " · сокращения из локальной копии"
                self.select_group(self.schools.currentIndex(), QModelIndex())
        self.rebuild_flags()
        self.apply_filters()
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
