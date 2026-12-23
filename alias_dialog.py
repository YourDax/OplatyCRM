from PySide6.QtCore import QModelIndex, QTimer
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QInputDialog,
    QTreeView,
    QVBoxLayout,
)
from reconciliation import SCHOOL_NAMES_KEY, load_school_aliases, normalize


class AliasDialogActions:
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
        self.alias_cache = shared.aliases
        self.show_alias_conflicts(shared)

    def show_alias_conflicts(self, shared):
        conflicts = {(key, options) for key, options in shared.conflicts.items()}
        self.shown_alias_conflicts.intersection_update(conflicts)
        if not (conflicts - self.shown_alias_conflicts) or self.alias_dialog is not None:
            return
        if QApplication.activeModalWidget() is None:
            self.edit_aliases(shared)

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
                self.alias_cache = load_school_aliases(self.alias_sync.path)[0]
                self.snapshot = self.reconciliation_snapshot = None
                self.comparison = None
                self.set_crm_status("Сокращения обновлены. Обновите amoCRM.")
                self.rebuild_flags()
                self.apply_filters()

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
        self.alias_cache = load_school_aliases(self.alias_sync.path)[0]
        self.snapshot = self.reconciliation_snapshot = None
        self.comparison = None
        self.rebuild_flags()
        self.apply_filters()
        if normalize(self.quick_alias_school) == key:
            self.quick_alias_status.setText("✓ Сохранено" if alias else "Сокращение удалено")
        self.crm_label.setText("Сокращение сохранено. Обновите amoCRM.")
        self.update_actions()

    def update_quick_alias_status(self, *_):
        if not self.quick_alias_school:
            self.quick_alias_status.clear()
            return
        saved = self.alias_cache.get(normalize(self.quick_alias_school), "")
        current = self.quick_alias.text().strip()
        if current != saved:
            self.quick_alias_status.setText("Не сохранено")
        else:
            self.quick_alias_status.setText("✓ Сохранено" if saved else "")
