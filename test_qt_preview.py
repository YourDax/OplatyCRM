import os
import unittest
from datetime import date, timedelta
from threading import Event
from unittest.mock import patch

try:
    from PySide6.QtCore import QDate, QMimeData, QPointF, Qt, QTimer, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QMovie, QPalette
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QDateEdit, QDialogButtonBox, QLineEdit, QPlainTextEdit, QPushButton, QToolButton, QTreeView
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    raise unittest.SkipTest("Qt tests require PySide6-Essentials") from error

from appearance import HOLIDAY_PATTERNS, Appearance, ILLUSTRATED_THEMES, SCHEMES, load_appearance
from crm_browser import Card, CrmSnapshot, DebtUpdate, Note
from qt_preview import PaymentsTable, Preview
from payment_mode import PaymentMode, load_tariffs
from excel_report import TARIFF_BLUE, create_workbook
import test_payments
import updater
from reconciliation import load_mappings, load_school_aliases, scoped_keys
from test_alias_cloud_store import SharedJournal
from test_payments import payment_row


class QtMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        fixture = test_payments.PaymentTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(fixture.folder)}))
        self.fixture = fixture
        self.path = fixture.source([
            payment_row("qt-test", **{"школа": "Школа 1002", "класс": "1", "Класс_буква": "Б"})
        ])
        self.window = Preview()
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.shutdown)
        self.window.show()
        self.window.set_period(test_payments.DAY, test_payments.DAY)
        self.window.load_file(self.path)
        self.wait_for(self.window.open_file)
        self.pick_class()

    def wait_for(self, button):
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: self.app.quit() if button.isEnabled() else None)
        timer.start()
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(self.app.quit)
        deadline.start(5000)
        self.app.exec()
        timer.stop()
        deadline.stop()
        self.assertTrue(button.isEnabled())

    def pick_class(self):
        school = self.window.groups.index(0, 0)
        self.window.schools.setCurrentIndex(self.window.groups.index(0, 0, school))

    def test_period_dialog_filters_payments_and_history_restores_both_dates(self):
        window = self.window
        path = self.fixture.source([
            payment_row("start", sent="2026-12-01"),
            payment_row("end", sent="2026-12-03"),
            payment_row("after", sent="2026-12-04"),
        ])
        window.load_file(path)
        self.wait_for(window.open_file)
        dialog_state = {}

        def pick_period():
            dialog = self.app.activeModalWidget()
            start, end = dialog.findChildren(QDateEdit)
            apply = next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                         if button.text() == "Показать оплаты")
            start.setDate(QDate(2026, 12, 1))
            dialog_state["invalid_enabled"] = apply.isEnabled()
            preset = next(button for button in dialog.findChildren(QPushButton)
                          if button.text() == "Предыдущие 2 дня")
            preset.click()
            dialog_state["preset"] = start.date(), end.date()
            start.setDate(QDate(2026, 12, 1))
            end.setDate(QDate(2026, 12, 3))
            if apply.isEnabled():
                apply.click()
            else:
                dialog.reject()

        QTimer.singleShot(0, pick_period)
        window.period_button.click()
        self.assertFalse(dialog_state["invalid_enabled"])
        self.assertEqual(dialog_state["preset"], (QDate.currentDate().addDays(-2), QDate.currentDate().addDays(-1)))
        self.assertEqual(window.report.count, 2)
        self.assertEqual(window.period_button.text(), "01.12.2026 — 03.12.2026")
        column = PaymentsTable.date_column
        self.assertFalse(window.payment_table.isColumnHidden(column))
        date_cells = [window.payments.index(row, column) for row in range(2)]
        self.assertCountEqual([cell.data() for cell in date_cells], ["01.12", "03.12"])
        self.assertCountEqual([cell.data(Qt.ItemDataRole.ToolTipRole) for cell in date_cells],
                              ["01.12.2026", "03.12.2026"])
        key = window.progress_key(window.report.schools[0], window.report.schools[0].classes[0])
        window.progress().set_marked(window.period, [key], True, {key: window.report.schools[0].classes[0]})

        window.yesterday.click()
        yesterday = date.today() - timedelta(days=1)
        self.assertEqual((window.period.start, window.period.end), (yesterday, yesterday))
        self.assertTrue(window.payment_table.isColumnHidden(column))
        self.assertNotIn(key, window.marked)

        def reopen_period():
            dialog = self.app.activeModalWidget()
            view = dialog.findChild(QTreeView)
            model = view.model()
            dates = [model.index(row, 0).data() for row in range(model.rowCount())]
            if "01.12.2026 — 03.12.2026" in dates:
                row = dates.index("01.12.2026 — 03.12.2026")
                view.setCurrentIndex(model.index(row, 0))
                dialog.findChild(QPushButton).click()
            else:
                dialog.reject()

        QTimer.singleShot(0, reopen_period)
        window.history.click()
        self.wait_for(window.open_file)
        self.assertEqual(window.report.count, 2)
        self.assertIn(key, window.marked)
        self.assertFalse(window.payment_table.isColumnHidden(column))

    def test_manual_payment_uses_the_selected_date_in_a_period_across_years(self):
        window = self.window
        window.set_period(date(2026, 11, 30), date(2027, 1, 1))
        self.pick_class()

        def add_payment():
            dialog = self.app.activeModalWidget()
            fields = [field for field in dialog.findChildren(QLineEdit) if field.parent() is dialog]
            for field, value in zip(fields, ("Петров Пётр", "1600", "1")):
                field.setText(value)
            dialog.findChild(QDateEdit).setDate(QDate(2026, 12, 31))
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()

        QTimer.singleShot(0, add_payment)
        window.payment_buttons[0].click()
        column = PaymentsTable.date_column
        self.assertEqual(window.payments.rowCount(), 2)
        self.assertEqual(window.payments.index(0, column).data(), "30.11.26")
        self.assertEqual(window.payments.index(1, column).data(), "31.12.26")
        window.set_period(test_payments.DAY, test_payments.DAY)
        self.assertEqual(window.payments.rowCount(), 1)
        self.assertTrue(window.payment_table.isColumnHidden(column))

    def test_version_is_visible_in_both_modes_and_themes(self):
        window = self.window
        window.show()
        window.resize(980, 590)
        for scheme in SCHEMES:
            window.appearance = Appearance("modern", scheme)
            window.apply_appearance()
            for mode in PaymentMode:
                window.switch_mode(mode)
                self.app.processEvents()
                self.assertTrue(window.version_button.isVisible())
                self.assertEqual(window.version_button.text(), f"v{updater.VERSION}")
                self.assertIn(updater.VERSION, window.windowTitle())
                self.assertLess(window.version_button.geometry().right(), window.hero.width())

    def test_welcome_import_and_saved_theme(self):
        window = Preview()
        self.addCleanup(window.close)
        self.addCleanup(window.shutdown)
        window.show()
        window.set_period(test_payments.DAY, test_payments.DAY)
        self.assertEqual(window.theme_picker.currentData(), "fir_dark")
        self.assertTrue(window.upload_banner.isVisible())
        with patch("qt_preview.QFileDialog.getOpenFileName", return_value=("", "")) as chooser:
            window.upload_banner.setFocus()
            QTest.keyClick(window.upload_banner, Qt.Key.Key_Space)
            chooser.assert_called_once()

        payload = QMimeData()
        pos = QPointF(window.upload_banner.mapTo(window, window.upload_banner.rect().center()))
        actions = Qt.DropAction.CopyAction
        buttons = Qt.MouseButton.LeftButton
        modifiers = Qt.KeyboardModifier.NoModifier
        payload.setUrls([QUrl("https://example.com/report.xlsx")])
        blocked = QDragEnterEvent(pos, actions, payload, buttons, modifiers)
        QApplication.sendEvent(window, blocked)
        self.assertFalse(blocked.isAccepted())
        payload.setUrls([QUrl.fromLocalFile(str(self.path))])
        enter = QDragEnterEvent(pos, actions, payload, buttons, modifiers)
        move = QDragMoveEvent(pos + QPointF(1, 0), actions, payload, buttons, modifiers)
        drop = QDropEvent(pos, actions, payload, buttons, modifiers)
        for event in (enter, move, drop):
            QApplication.sendEvent(window, event)
            self.assertTrue(event.isAccepted())
        self.wait_for(window.open_file)
        self.assertEqual(window.source_path, self.path)
        self.assertFalse(window.upload_banner.isVisible())

        target = window.theme_picker.findData("frost")
        window.theme_picker.activated.emit(target)
        reopened = Preview()
        self.addCleanup(reopened.close)
        self.addCleanup(reopened.shutdown)
        self.assertEqual(reopened.theme_picker.currentData(), "frost")

    def test_restored_light_fir_keeps_its_saved_key(self):
        window = self.window
        path = window.own_appearance_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"design":"modern","scheme":"fir"}', encoding="utf-8")
        reopened = Preview()
        self.addCleanup(reopened.close)
        self.addCleanup(reopened.shutdown)
        self.assertEqual(reopened.theme_picker.currentText(), "Ёлка")
        self.assertEqual(self.app.palette().color(QPalette.ColorRole.Window).name(), "#edf0e6")
        reopened.select_theme(reopened.theme_picker.findData("fir_dark"))
        self.assertEqual(reopened.theme_picker.currentText(), "Еловый праздник")
        self.assertEqual(self.app.palette().color(QPalette.ColorRole.Window).name(), "#0c211b")
        reopened_again = Preview()
        self.addCleanup(reopened_again.close)
        self.addCleanup(reopened_again.shutdown)
        self.assertEqual(reopened_again.theme_picker.currentData(), "fir_dark")

    def submit_editor(self, widget_type, values):
        dialog = self.app.activeModalWidget()
        self.assertIsNotNone(dialog)
        for field, value in zip(dialog.findChildren(widget_type), values, strict=True):
            if isinstance(field, QPlainTextEdit):
                field.setPlainText(value)
            else:
                field.setText(value)
        buttons = dialog.findChild(QDialogButtonBox)
        buttons.button(QDialogButtonBox.StandardButton.Save).click()

    def test_changed_payments_reopen_only_the_affected_class(self):
        w = self.window
        rows = [payment_row("a"), payment_row("b", класс="4")]
        def load(data):
            w.load_file(self.fixture.source(data))
            self.wait_for(w.open_file)
        load(rows)
        w.toggle_progress(w.groups.index(0, 2))
        load(rows[::-1])
        self.assertEqual(len(w.marked), 2)
        load(rows + [payment_row("c", Name="Петров Иван")])
        self.assertEqual(len(w.marked), 1)
        self.assertEqual(w.new_orders, {"c"})
        self.assertEqual(w.report_for_crm(w.marked).count, 2)
        w.set_filter("new")
        self.assertEqual([p.order_id for p in w.payments.rows], ["c"])
        self.assertEqual(w.payments.index(0, 3).data(), "Новая оплата")
        w.set_filter("all")
        load([payment_row("a", price=700), rows[1]])
        self.assertEqual(w.new_orders, {"a"})

    def test_reordered_export_without_order_numbers_and_duplicate(self):
        w = self.window
        headers = ("школа", "класс", "Класс_буква", "Name", "Сумма заказа", "Дата оплаты")
        rows = [("Школа 1", "3", "А", name, 1400, test_payments.DAY)
                for name in ("Иванов Иван", "Петров Пётр")]
        def load(data):
            w.load_file(self.fixture.source(data, headers=headers))
            self.wait_for(w.open_file)
        load(rows)
        w.toggle_progress(w.groups.index(0, 2))
        load(rows[::-1])
        self.assertEqual(len(w.marked), 1)
        load(rows + [rows[0]])
        self.assertFalse(w.marked)
        self.assertEqual(len(w.new_orders), 1)
        w.toggle_progress(w.groups.index(0, 2))
        load(rows)
        self.assertFalse(w.marked)
        self.assertEqual(len(w.changed_classes), 1)
        self.assertFalse(w.new_orders)

    def test_legacy_mark_requires_review_and_unknown_rows_are_not_skipped(self):
        w = self.window
        key = w.progress_key(*w.current_class)
        w.progress().set_marked(w.period, [key], True)
        w.refresh()
        self.assertFalse(w.marked)
        self.assertIn(key, w.changed_classes)
        self.assertEqual(w.report_for_crm(w.marked).count, 1)

    def test_filter_does_not_change_debt_and_undo_restores_removed_person(self):
        w = self.window
        w.load_file(self.fixture.source([payment_row("a"), payment_row("b", Name="Петров Пётр")]))
        self.wait_for(w.open_file)
        self.pick_class()
        card = Card("2", "НГ 3а 1-сп2", (Note("10", "Долг:\nИванов Иван\nПетров Пётр\nОрлов Олег", 1),))
        with patch.object(w.browser, "open"), patch.object(w.browser, "search", return_value=CrmSnapshot((card,))):
            w.connect_crm()
            self.wait_for(w.crm_button)
        w.search.setText("петров")
        w.apply_filters()
        self.assertEqual(len(w.payments.rows), 1)
        self.assertEqual(w.class_view.debtors, ("Орлов Олег",))
        w.debt_table.setCurrentIndex(w.debt_model.index(0, 0))
        w.remove_debtors()
        self.assertEqual(w.class_view.debtors, ())
        w.undo_button.click()
        self.assertEqual(w.class_view.debtors, ("Орлов Олег",))
        w.search.setText("zzz")
        w.apply_filters()
        self.assertFalse(w.write_debt_button.isEnabled())
        self.assertFalse(w.payments.rows)

    def test_session_and_manual_advance(self):
        w = self.window
        w.load_file(self.fixture.source([payment_row("a"), payment_row("b", класс="4")]))
        self.wait_for(w.open_file)
        self.pick_class()
        w.set_filter("pending")
        selected = w.schools.currentIndex()
        w.confirm_class()
        self.assertEqual(w.schools.currentIndex(), selected)
        self.assertFalse(w.schools.isRowHidden(selected.row(), selected.parent()))
        w.next_pending()
        self.assertEqual(w.current_class[1].label, "4 А")
        w.save_session()
        reopened = Preview()
        self.addCleanup(reopened.close)
        self.addCleanup(reopened.shutdown)
        reopened.resume_session()
        self.wait_for(reopened.open_file)
        self.assertEqual(reopened.current_class[1].label, "4 А")
        self.assertEqual(len(reopened.marked), 1)

    def test_mark_school_keeps_selection_with_pending_filter(self):
        w = self.window
        w.load_file(self.fixture.source([payment_row("a"), payment_row("b", школа="Школа 1002")]))
        self.wait_for(w.open_file)
        w.set_filter("pending")
        school = w.groups.index(0, 0)
        w.schools.setCurrentIndex(school)
        w.toggle_progress(school.siblingAtColumn(2))
        self.assertEqual(w.schools.currentIndex(), school)
        self.assertFalse(w.schools.isRowHidden(0, school.parent()))

    def test_large_period_switch_and_cached_local_edit(self):
        w = self.window
        w.load_file(self.fixture.source([payment_row(str(i)) for i in range(510)]))
        self.wait_for(w.open_file)
        w.set_period(test_payments.DAY, test_payments.DAY + timedelta(days=1))
        self.wait_for(w.open_file)
        self.assertEqual(w.report.count, 510)
        self.pick_class()
        w.payment_table.setCurrentIndex(w.payments.index(0, 0))
        with patch("payment_controller.calculate_report", side_effect=AssertionError):
            w.delete_payment()
            self.assertEqual(w.report.count, 509)
            w.undo_edit()
            self.assertEqual(w.report.count, 510)

    def test_edit_restore_and_mark_progress(self):
        window = self.window
        self.assertEqual(window.payments.rows[0].order_id, "qt-test")
        QTimer.singleShot(0, lambda: self.submit_editor(QLineEdit, ("Петров Пётр", "1600", "1")))
        window.payment_buttons[0].click()
        self.assertEqual(window.report.total, 3000)
        self.assertEqual(window.payments.rowCount(), 2)
        window.payment_table.setCurrentIndex(window.payments.index(1, 0))
        window.payment_buttons[2].click()
        self.assertEqual(window.report.total, 1400)
        QTimer.singleShot(0, lambda: self.submit_editor(QLineEdit, ("Иванов Иван", "1500", "1")))
        window.payment_table.setCurrentIndex(window.payments.index(0, 0))
        window.payment_buttons[1].click()
        self.assertEqual(window.report.total, 1500)
        window.payment_buttons[3].click()
        self.assertEqual(window.report.total, 1400)
        school = window.groups.index(0, 0)
        window.toggle_progress(window.groups.index(0, 2, school))
        self.assertTrue(window.progress().marked(window.report.day))
        self.assertEqual(len(window.progress().recent_reports()), 1)
        self.assertFalse(hasattr(window, "export_file"))

    def test_crm_skips_saved_progress_and_uses_cache_on_first_pass(self):
        window = self.window
        path = self.fixture.source([
            payment_row("processed-school", **{"школа": "Школа 1001", "класс": "1", "Класс_буква": "А"}),
            payment_row("processed-class", **{"школа": "Школа 1002", "класс": "1", "Класс_буква": "Б"}),
            payment_row("pending", **{"школа": "Школа 1002", "класс": "2", "Класс_буква": "А"}),
        ])
        window.load_file(path)
        self.wait_for(window.open_file)
        school, partial = window.report.schools
        marked = {window.progress_key(school, school.classes[0]), window.progress_key(partial, partial.classes[0])}
        window.progress().set_marked(window.report.day, marked, True, {window.progress_key(s, g): g for s in window.report.schools for g in s.classes})
        window.refresh()
        window.browser_connected = True
        orders = lambda report: [payment.order_id for school in report.schools
                                 for group in school.classes for payment in group.payments]
        with patch.object(window.browser, "open") as start, patch.object(
            window.browser, "search", return_value=CrmSnapshot(())
        ) as search:
            window.connect_crm()
            self.wait_for(window.crm_button)
            self.assertEqual(orders(search.call_args.args[0]), ["pending"])
            self.assertFalse(search.call_args.kwargs["refresh"])
            self.assertEqual([row.payment.order_id for row in window.comparison.rows], ["pending"])
            self.assertCountEqual(orders(window.report), ["processed-school", "processed-class", "pending"])
            self.assertEqual(window.payments.index(0, 3).data(), "Обработано")
            workbook = create_workbook(window.report, window.comparison)
            self.assertTrue(any("Школа 1001" in row for row in workbook.worksheets[0].values))

            second_school = window.groups.index(1, 0)
            window.toggle_progress(window.groups.index(1, 2, second_school))
            window.connect_crm()
            self.assertIn("Все школы и классы обработаны", window.crm_label.text())
            start.assert_called_once()
            search.assert_called_once()

            window.toggle_progress(window.groups.index(0, 2, second_school))
            self.assertIn("Есть необработанные классы", window.crm_label.text())
            window.connect_crm()
            self.wait_for(window.crm_button)
            self.assertEqual(orders(search.call_args.args[0]), ["processed-class"])
            window.crm_button.click()
            self.wait_for(window.crm_button)
            self.assertTrue(search.call_args.kwargs["refresh"])

    def test_crm_opens_browser_during_school_alias_refresh(self):
        window = self.window
        refresh_started = Event()
        browser_opened = Event()

        def refresh():
            refresh_started.set()
            self.assertTrue(browser_opened.wait(2))
            return window.alias_sync.view()

        def open_browser(**_kwargs):
            self.assertTrue(refresh_started.wait(2))
            browser_opened.set()

        with patch.object(window.alias_sync, "refresh", side_effect=refresh) as sync, patch.object(
            window.browser, "open", side_effect=open_browser
        ), patch.object(window.browser, "search", return_value=CrmSnapshot(())) as search:
            window.queue_alias_refresh()
            window.connect_crm()
            self.wait_for(window.crm_button)
            sync.assert_called_once()
            search.assert_called_once()

    def test_manual_roster_can_be_pasted_and_edited(self):
        window = self.window
        card = Card("1", "НГ 1б 1002", ())
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot((card,))):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertEqual(window.selected_crm_card(), card)
        self.assertFalse(window.class_view.order_people)

        text = "1 Б\n1 Ким\n2 Иванов Иван\n3. Сидорова Анна\n№4 — Петров Пётр"
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, (text,)))
        window.paste_order.click()
        names = ("Ким", "Иванов Иван", "Сидорова Анна", "Петров Пётр")
        unpaid = ("Ким", "Сидорова Анна", "Петров Пётр")
        self.assertEqual(window.class_view.order_people, names)
        self.assertEqual(window.rosters[0].toPlainText(), "\n".join(names))
        self.assertEqual(window.class_view.credited, ("Иванов Иван",))
        self.assertEqual(window.class_view.debtors, unpaid)
        self.assertTrue(window.copy_debt.isEnabled())

        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("(1) Петров Пётр",)))
        window.paste_debt.click()
        self.assertEqual(window.class_view.order_people, names)
        self.assertEqual(window.class_view.debtors, ("Петров Пётр",))
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Смирнова Мария",)))
        window.edit_debt.click()
        self.assertEqual(window.class_view.debtors, ("Смирнова Мария",))

        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Долг: нет",)))
        window.paste_debt.click()
        self.assertFalse(window.class_view.debtors)
        self.assertEqual(window.class_view.clipboard_text, "Долг: нет")

        def restore_debt():
            dialog = self.app.activeModalWidget()
            buttons = dialog.findChild(QDialogButtonBox)
            next(button for button in buttons.buttons() if button.text() == "Восстановить").click()

        QTimer.singleShot(0, restore_debt)
        window.paste_debt.click()
        self.assertEqual(window.class_view.debtors, unpaid)

    def test_pasting_order_preserves_debt_before_linking_a_card(self):
        window = self.window
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("1 Сидорова Анна",)))
        window.paste_debt.click()
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("1 Иванов Иван\n2 Сидорова Анна",)))
        window.paste_order.click()
        self.assertEqual(window.class_view.order_people, ("Иванов Иван", "Сидорова Анна"))
        self.assertEqual(window.class_view.debtors, ("Сидорова Анна",))
        self.assertFalse(window.class_view.credited)

    def test_debt_only_paste_counts_and_marks_uncredited_payments(self):
        window = self.window
        self.assertEqual(window.debt_summary.text(), "Список не найден")
        status = lambda: window.payments.index(0, 3).data()
        self.assertEqual(status(), "Ожидает сверки")

        text = "1. Петров Пётр\n2. Сидорова Анна"
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, (text,)))
        window.paste_debt.click()
        self.assertEqual(window.class_view.debtors, ("Петров Пётр", "Сидорова Анна"))
        self.assertEqual(window.debt_title.text(), "Должники после сверки · 2")
        self.assertEqual(status(), "Не найден")
        self.assertTrue(window.payments.index(0, 3).data(Qt.ItemDataRole.ToolTipRole))
        self.assertIsNotNone(window.payments.index(0, 0).data(Qt.ItemDataRole.BackgroundRole))
        self.assertIsNone(window.debt_model.index(0, 0).data(Qt.ItemDataRole.BackgroundRole))

        card = Card("1", "НГ 1б 1002", (Note("10", "Долг: нет", 1),))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot((card,))):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertEqual(window.selected_crm_card(), card)
        self.assertEqual(window.class_view.debtors, ("Петров Пётр", "Сидорова Анна"))

        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Иванов Иван",)))
        window.paste_debt.click()
        self.assertEqual(window.debt_title.text(), "Должники после сверки · 0")
        self.assertNotEqual(status(), "Проверить")
        self.assertIsNone(window.payments.index(0, 0).data(Qt.ItemDataRole.BackgroundRole))
        window.copy_debt.click()
        self.assertEqual(self.app.clipboard().text(), "Долг: нет")
        self.assertIn("скопирован", window.statusBar().currentMessage())

        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Долг: нет",)))
        window.paste_debt.click()
        self.assertEqual(window.debt_title.text(), "Должники после сверки · 0")
        self.assertTrue(window.copy_debt.isEnabled())

    def test_half_payment_is_removed_from_debt_but_highlighted(self):
        window = self.window
        school = {"школа": "Школа 1002", "класс": "1", "Класс_буква": "Б"}
        self.fixture.source([
            payment_row("half", price=700, **school),
            payment_row("full", Name="Сидорова Анна", **school),
        ])
        window.load_file(self.path)
        self.wait_for(window.open_file)
        self.pick_class()
        roster = "1. Иванов Иван\n2. Сидорова Анна\n3. Петров Пётр"
        card = Card("1", "НГ 1б 1002", (Note("1", "Долг:\n" + roster, 1),))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot((card,))):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertEqual(window.class_view.debtors, ("Петров Пётр",))
        self.assertEqual(window.debt_title.text(), "Должники после сверки · 1")
        for index, row in enumerate(window.payments.rows):
            color = window.payments.index(index, 0).data(Qt.ItemDataRole.BackgroundRole)
            status = window.payments.index(index, 3).data()
            self.assertEqual(color is not None, row.order_id == "half")
            if row.order_id == "half":
                self.assertEqual(color, window.payments.tariff_color)
                self.assertNotEqual(color, window.payments.warning)
            self.assertTrue(status.endswith("Половина" if row.order_id == "half" else "Зачтено"))
        window.copy_debt.click()
        self.assertEqual(self.app.clipboard().text(), "Долг:\n1. Петров Пётр")

    def test_copy_manual_debt_after_processing_with_no_deal(self):
        window = self.window
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot(())):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertIsNone(window.selected_crm_card())
        self.assertFalse(window.copy_debt.isEnabled())

        pasted = "1. Иванов Иван\n2. Сидорова Анна\n3. ?"
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, (pasted,)))
        window.paste_debt.click()
        school = window.groups.index(0, 0)
        window.toggle_progress(window.groups.index(0, 2, school))

        self.assertEqual(window.payments.index(0, 3).data(), "Обработано")
        self.assertEqual(window.class_view.credited, ("Иванов Иван",))
        self.assertTrue(window.copy_debt.isEnabled())
        self.assertFalse(window.write_debt_button.isEnabled())
        window.copy_debt.click()
        self.assertEqual(self.app.clipboard().text(), "Долг:\n1. Сидорова Анна\n2. ?")

    def test_progress_cells_show_outlines_and_toggle_by_mouse_and_keyboard(self):
        window = self.window
        school = window.groups.index(0, 0)
        index = window.groups.index(0, 2, school)
        role = Qt.ItemDataRole.CheckStateRole
        self.assertEqual(index.data(role), Qt.CheckState.Unchecked.value)
        QTest.mouseClick(window.schools.viewport(), Qt.MouseButton.LeftButton, pos=window.schools.visualRect(index).center())
        self.assertEqual(index.data(role), Qt.CheckState.Checked.value)
        self.assertEqual(school.siblingAtColumn(2).data(role), Qt.CheckState.Checked.value)
        QTest.keyClick(window.schools, Qt.Key.Key_Space)
        self.assertEqual(index.data(role), Qt.CheckState.Unchecked.value)
        self.assertFalse(window.progress().marked(window.report.day))

    def test_only_matching_branch_opens(self):
        window = self.window
        snapshot = CrmSnapshot((
            Card("1", "НГ 1б 1002-сп1", (Note("10", "Долг: Петров Иван", 1),)),
            Card("2", "НГ 1б 1002-сп2", (Note("20", "Долг: Иванов Иван", 1),)),
        ))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=snapshot):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertTrue(window.branch_picker.isHidden())
        self.assertEqual(window.class_view.credited, ("Иванов Иван",))
        with patch.object(window.browser, "show_known_card") as show:
            window.open_deal.click()
            self.wait_for(window.open_deal)
            show.assert_called_once_with("2")

    def test_choose_ambiguous_card_from_class(self):
        window = self.window
        snapshot = CrmSnapshot(tuple(
            Card(str(i), f"НГ 1б 1002-сп{i}", (Note(str(i), f"Долг:\n1. Иванов Иван\n2. {other}", 1),))
            for i, other in enumerate(("Петров Пётр", "Сидоров Олег"), 1)
        ))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=snapshot):
            window.connect_crm()
            self.wait_for(window.crm_button)
        window.show()
        self.assertTrue(window.choose_card_button.isVisible())
        self.assertIsNone(window.selected_crm_card())
        observed = []

        def choose():
            dialog = QApplication.activeModalWidget()
            try:
                payments, cards = dialog.findChildren(QComboBox)
                confirm = dialog.findChildren(QPushButton)[0]
                observed.append((payments.count(), cards.count(), confirm.isEnabled()))
                cards.setCurrentIndex(cards.findData("2"))
                observed.append(dialog.findChild(QPlainTextEdit).toPlainText())
                confirm.click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, choose)
        window.choose_card_button.click()
        self.assertEqual(observed[0], (1, 3, False))
        self.assertIn("Сидоров Олег", observed[1])
        self.assertTrue(window.choose_card_button.isHidden())
        self.assertEqual(window.selected_crm_card().id, "2")
        self.assertEqual(window.class_view.debtors, ("Сидоров Олег",))
        self.assertEqual(load_mappings(window.mapping_path()), {scoped_keys(window.payments.rows[0])[0]: "2"})

    def test_same_class_in_two_branches_keeps_debts_separate(self):
        window = self.window
        window.load_file(self.fixture.source([payment_row("a"), payment_row("b", Name="Петров Пётр"),
                                              payment_row("c", Name="Орлов Олег", Класс_буква="А/2")]))
        self.wait_for(window.open_file)
        self.pick_class()
        snapshot = CrmSnapshot((
            Card("1", "НГ 3а 1-сп1", (Note("10", "Долг:\n1. Иванов Иван\n2. Сидоров Илья", 1),)),
            Card("2", "НГ 3а 1-сп2", (Note("20", "Долг:\n1. Петров Пётр\n2. Смирнов Глеб\n3. Орлов Олег", 1),)),
        ))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=snapshot):
            window.connect_crm()
            self.wait_for(window.crm_button)
        picker = window.branch_picker
        self.assertEqual(picker.count(), 3)
        self.assertIn("Петров Пётр", picker.itemText(picker.findData("2")))
        self.assertIn("СП1", window.payments.index(0, 3).data())
        self.assertIn("СП2", window.payments.index(1, 3).data())
        window.payment_table.activated.emit(window.payments.index(1, 0))
        self.assertEqual(window.selected_crm_card().id, "2")
        self.assertEqual(window.class_view.debtors, ("Смирнов Глеб",))
        picker.setCurrentIndex(0)
        self.assertFalse(window.write_debt_button.isEnabled())
        for id_, debtor in (("2", "Смирнов Глеб"), ("1", "Сидоров Илья")):
            picker.setCurrentIndex(picker.findData(id_))
            self.assertEqual(window.selected_crm_card().id, id_)
            self.assertEqual(window.class_view.debtors, (debtor,))
            self.assertEqual(len(window.payments.rows), 1)
            self.assertTrue(window.open_deal.isEnabled())
        picker.setCurrentIndex(0)
        self.assertEqual(len(window.payments.rows), 2)
        self.assertIsNone(window.selected_crm_card())
        picker.setCurrentIndex(picker.findData("1"))
        window.search.setText("Петров")
        window.apply_filters()
        self.assertEqual([p.order_id for p in window.payments.rows], ["b"])
        self.assertIsNone(window.selected_crm_card())
        self.assertFalse(window.write_debt_button.isEnabled())

    def test_refresh_keeps_local_actions_and_opens_known_deal_before_completion(self):
        window = self.window
        previous = CrmSnapshot((Card("1", "НГ 1б 1002", (Note("10", "Долг: нет", 1),)),))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=previous):
            window.connect_crm()
            self.wait_for(window.crm_button)
        started = Event()
        checkpoint = Event()
        opened = Event()
        release = Event()

        def slow_search(*_args, progress, **_kwargs):
            progress("Читаем карточку amoCRM № 1…")
            started.set()
            if checkpoint.wait(3):
                window.service_deal_request()
            release.wait(3)
            return CrmSnapshot(())

        window.resize(980, 590)
        window.show()
        with (patch.object(window.browser, "open"), patch.object(window.browser, "search", side_effect=slow_search),
              patch.object(window.browser, "show_known_card", side_effect=lambda _id: opened.set()) as show):
            window.connect_crm()
            self.assertTrue(window.crm_loading.isVisible())
            self.assertEqual(window.crm_stage.text(), "Подключаемся к amoCRM…")
            try:
                self.assertTrue(started.wait(3))
                self.app.processEvents()
                self.assertEqual((window.width(), window.height()), (980, 590))
                self.assertEqual(window.crm_stage.text(), "Читаем карточку amoCRM № 1…")
                self.assertTrue(window.crm_progress.isVisible())
                self.assertEqual((window.crm_progress.minimum(), window.crm_progress.maximum()), (0, 0))
                self.assertTrue(window.payment_buttons[0].isEnabled())
                self.assertTrue(window.paste_debt.isEnabled())
                self.assertTrue(window.copy_debt.isEnabled())
                self.assertTrue(window.open_deal.isEnabled())
                self.assertFalse(window.write_debt_button.isEnabled())
                QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Петров Пётр",)))
                window.paste_debt.click()
                self.assertEqual(window.class_view.debtors, ("Петров Пётр",))
                window.open_deal.click()
                checkpoint.set()
                self.assertTrue(opened.wait(3))
                show.assert_called_once_with("1")
                window.cancel_crm_button.click()
                self.assertTrue(window.crm_loading.isVisible())
                self.assertEqual(window.crm_stage.text(), "Завершаем текущий запрос amoCRM…")
            finally:
                checkpoint.set()
                release.set()
            self.wait_for(window.crm_button)
        self.assertIs(window.snapshot, previous)
        window.show()
        self.assertFalse(window.crm_loading.isVisible())
        self.assertTrue(window.crm_label.isVisible())
        self.assertIn("отменено", window.crm_label.text())
        self.assertTrue(window.write_debt_button.isEnabled())

    def test_school_alias_and_manual_mapping_dialogs(self):
        window = self.window

        def press_and_close(text):
            dialog = self.app.activeModalWidget()
            next(button for button in dialog.findChildren(QPushButton) if button.text() == text).click()
            dialog.accept()

        path = window.crm_dir / "school-aliases.json"
        with patch("qt_preview.QInputDialog.getText", side_effect=[("Школа 1002", True), ("1002", True)]):
            QTimer.singleShot(0, lambda: press_and_close("Добавить"))
            window.alias_button.click()
        self.assertIn("1002", load_school_aliases(path)[0].values())

        cards = tuple(Card(str(i), "НГ 1б 1002", (
            Note(str(i + 10), "Долг:\n1. Иванов Иван\n2. Сидорова Анна", 1),
        )) for i in (1, 2))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot(cards)):
            window.connect_crm()
            self.wait_for(window.crm_button)
        with patch("qt_preview.QInputDialog.getItem", return_value=("НГ 1б 1002 · 2", True)):
            QTimer.singleShot(0, lambda: press_and_close("Выбрать карточку…"))
            window.compare_button.click()
        payment = window.comparison.rows[0].payment
        self.assertEqual(load_mappings(window.mapping_path())[scoped_keys(payment)[0]], "2")
        with patch("qt_preview.QInputDialog.getItem", return_value=("Сидорова Анна", True)):
            QTimer.singleShot(0, lambda: press_and_close("Подтвердить имя…"))
            window.compare_button.click()
        self.assertEqual(window.comparison.rows[0].status, "Подтверждено менеджером")
        self.assertEqual(window.class_view.debtors, ("Иванов Иван",))

    def test_quick_school_alias_can_be_saved_and_cleared_inline(self):
        window = self.window
        path = window.crm_dir / "school-aliases.json"
        self.assertFalse(window.quick_alias_row.isHidden())
        window.quick_alias.setText("Ш_10")
        self.assertEqual(window.quick_alias_status.text(), "Не сохранено")
        window.quick_alias_save.click()
        self.assertEqual(load_school_aliases(path)[0]["школа 1002"], "Ш_10")
        self.assertEqual(window.quick_alias_status.text(), "✓ Сохранено")
        window.quick_alias.clear()
        self.assertEqual(window.quick_alias_status.text(), "Не сохранено")
        window.quick_alias_save.click()
        self.assertNotIn("школа 1002", load_school_aliases(path)[0])
        self.assertEqual(window.quick_alias_status.text(), "Сокращение удалено")

    def test_alias_conflict_opens_dialog_and_applies_explicit_choice(self):
        window = self.window
        key = "школа 1002"
        window.alias_sync.update([(key, "Школа 1002", "LOCAL")])
        cloud = SharedJournal()
        cloud.batches["a" * 32] = [[key, "Школа 1002", "CLOUD", []]]
        window.alias_sync.cloud = cloud
        shared = window.alias_sync.refresh()
        self.assertEqual("LOCAL", shared.aliases[key])
        timer = QTimer()
        clicked = []

        def choose_when_ready():
            dialog = window.alias_dialog
            if dialog is None:
                return
            choose = next(button for button in dialog.findChildren(QPushButton) if button.text() == "Выбрать код")
            if choose.isEnabled() and not clicked:
                clicked.append(True)
                choose.click()
            elif clicked and choose.isEnabled():
                dialog.accept()

        timer.timeout.connect(choose_when_ready)
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(lambda: window.alias_dialog and window.alias_dialog.reject())
        timer.start(20)
        deadline.start(4000)
        try:
            with patch("qt_preview.QInputDialog.getItem", return_value=("Облачное · CLOUD", True)) as select:
                window.show_alias_conflicts(shared)
            self.assertEqual(["Локальное · LOCAL", "Облачное · CLOUD"], select.call_args.args[3])
        finally:
            deadline.stop()
            timer.stop()
        self.assertTrue(clicked)
        self.assertEqual({key: "CLOUD"}, load_school_aliases(window.alias_sync.path)[0])
        self.assertFalse(window.alias_sync.view().conflicts)

    def test_custom_tariffs_apply_to_import_hints_and_export(self):
        window = self.window
        self.fixture.source([
            payment_row("new-full", price=1700, products="Фото - 1x1700 = 1700"),
            payment_row("new-half", price=850),
            payment_row("new-one-and-half", price=2550),
            payment_row("new-many", price=3400, products="Фото - 2x1700 = 3400"),
            payment_row("vignette", price=1910),
        ])
        window.load_file(self.path)
        self.wait_for(window.open_file)
        self.assertEqual(window.report.count, 0)
        QTimer.singleShot(0, lambda: self.submit_editor(QLineEdit, ("1700", "1910")))
        window.show_tariffs()
        self.assertEqual(window.report.count, 4)
        self.assertEqual(load_tariffs(window.tariff_path)[PaymentMode.VIGNETTES], (1910,))
        expected = {"new-full": False, "new-half": True, "new-one-and-half": True, "new-many": True}
        for index, row in enumerate(window.payments.rows):
            color = window.payments.index(index, 0).data(Qt.ItemDataRole.BackgroundRole)
            self.assertEqual(color, window.payments.tariff_color if expected[row.order_id] else None)
        book = create_workbook(window.report)
        try:
            self.assertIn("1700 ₽", book.active["A3"].value)
            sheet = book.worksheets[1]
            colors = {value.value: value.fill.fgColor.rgb for row in sheet.iter_rows(min_col=2, max_col=2)
                      for value in row if isinstance(value.value, int)}
            self.assertEqual(colors[850], f"00{TARIFF_BLUE}")
            self.assertEqual(colors[2550], f"00{TARIFF_BLUE}")
            self.assertEqual(colors[3400], f"00{TARIFF_BLUE}")
            self.assertNotEqual(colors[1700], f"00{TARIFF_BLUE}")
        finally:
            book.close()
        window.switch_mode(PaymentMode.VIGNETTES)
        self.assertEqual(window.report.tariffs, (1910,))
        self.assertEqual([row.order_id for row in window.payments.rows], ["vignette"])

    def test_illustrated_theme_gallery_previews_cancels_and_saves(self):
        window = self.window
        previous = window.appearance
        selected_class = window.schools.currentIndex()
        self.assertTrue(selected_class.isValid())
        window_error = []

        def choose_theme(standard_button):
            dialog = self.app.activeModalWidget()
            box = dialog.findChild(QDialogButtonBox)
            try:
                cards = dialog.findChildren(QToolButton, "themeCard")
                self.assertEqual([card.text() for card in cards],
                                 [theme.title for theme in ILLUSTRATED_THEMES.values()])
                for card, scheme in zip(cards, ILLUSTRATED_THEMES):
                    self.assertFalse(card.icon().isNull())
                    card.click()
                    self.assertTrue(card.isChecked())
                    self.assertEqual(window.appearance.scheme, scheme)
                    self.assertEqual(window.theme_picker.currentData(), scheme)
                    self.assertEqual(window.upload_banner.appearance.scheme, scheme)
                standard = next(choice for choice in dialog.findChildren(QComboBox)
                                if choice.accessibleName() == "Стандартные темы")
                light = standard.findData("light")
                standard.setCurrentIndex(light)
                standard.activated.emit(light)
                self.assertEqual(window.appearance.scheme, "light")
                self.assertTrue(all(not card.isChecked() for card in cards))
                cards[1].click()
                self.assertEqual(window.appearance.scheme, "pick-me")
            except Exception as error:
                window_error.append(error)
            finally:
                box.button(standard_button).click()

        for button, expected in ((QDialogButtonBox.StandardButton.Cancel, previous),
                                 (QDialogButtonBox.StandardButton.Save, Appearance(previous.design, "pick-me"))):
            with self.subTest(button=button):
                QTimer.singleShot(0, lambda selected=button: choose_theme(selected))
                window.show_settings()
                if window_error:
                    raise window_error.pop()
                self.assertEqual(window.appearance, expected)
                self.assertEqual(load_appearance(window.own_appearance_path, default=previous), expected)
                self.assertEqual(window.schools.currentIndex(), selected_class)

    def test_theme_background_is_visible_after_opening_excel(self):
        window = self.window
        self.assertFalse(window.upload_banner.isVisible())
        self.assertTrue(window.payments.rows)

        def margin_colors(scheme):
            window.appearance = Appearance("modern", scheme)
            window.apply_appearance()
            self.app.processEvents()
            sample = window.body.grab().toImage()
            scale = sample.devicePixelRatio()
            return tuple(sample.pixelColor(round(x * scale), round(y * scale)).name()
                         for x, y in ((5, 20), (12, 150), (6, 250)))

        plain = margin_colors("light")
        self.assertEqual(len(set(plain)), 1)
        illustrated_schemes = (*ILLUSTRATED_THEMES, *HOLIDAY_PATTERNS)
        scenes = {margin_colors(scheme) for scheme in illustrated_schemes}
        self.assertEqual(len(scenes), len(illustrated_schemes))
        self.assertTrue(all(len(set(scene)) > 1 for scene in scenes))
        self.assertEqual(margin_colors("light"), plain)

    def test_dark_theme_palette_applies_to_dialog_inputs(self):
        for scheme in ("graphite", "new_year_night"):
            with self.subTest(scheme=scheme):
                window = self.window
                window.appearance = Appearance("modern", scheme)
                window.apply_appearance()
                field = QLineEdit(window)
                field.ensurePolished()
                colors = field.palette()
                palette = window.appearance.palette
                self.assertEqual(colors.color(QPalette.ColorRole.Base).name().upper(), palette.surface)
                self.assertEqual(colors.color(QPalette.ColorRole.Text).name().upper(), palette.text)
                self.assertEqual(colors.color(QPalette.ColorRole.HighlightedText).name().upper(), palette.text)

    def test_banana_background_loops_and_stops_when_switching_themes(self):
        window = self.window
        window.show()
        window.select_theme(window.theme_picker.findData("banana"))
        movie = window.body.banana_movie
        self.assertTrue(movie.isValid())
        self.assertEqual(movie.loopCount(), -1)
        self.assertEqual(movie.state(), QMovie.MovieState.Running)
        self.assertEqual(load_appearance(window.own_appearance_path).scheme, "banana")

        for width in (980, 1290):
            window.resize(width, 755)
            self.app.processEvents()
            margins = window.body_layout.contentsMargins()
            self.assertEqual(margins.left(), margins.right())
            sprites = list(window.body.banana_sprites())
            self.assertGreater(len(sprites), 6)
            self.assertGreater(len({delay for _, delay in sprites}), 1)
        window.hide()
        self.assertEqual(movie.state(), QMovie.MovieState.Paused)
        window.show()
        self.assertEqual(movie.state(), QMovie.MovieState.Running)
        window.select_theme(window.theme_picker.findData("light"))
        self.assertIsNone(window.body.banana_movie)

    def test_browser_actions_and_all_themes_keep_selected_class(self):
        window = self.window
        card = Card("1", "НГ 1б 1002", (Note("10", "Долг:\n1. Иванов Иван\n2. Сидорова Анна", 1),))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot((card,))):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertEqual(window.class_view.debtors, ("Сидорова Анна",))
        statuses = dict(window.payments.statuses)
        reviews = dict(window.payments.reviews)
        status_cell = window.payments.index(0, 3)
        self.assertEqual(status_cell.data(), "Зачтено")
        self.assertIsNone(status_cell.data(Qt.ItemDataRole.BackgroundRole))
        with patch.object(window.browser, "show_known_card") as open_card:
            window.open_deal.click()
            self.wait_for(window.write_debt_button)
            open_card.assert_called_once_with("1")
        remaining = "Долг:\n1. Сидорова Анна"
        updated = Card(card.id, card.title, (Note("10", remaining, 2),))
        with patch.object(window.browser, "update_debt", return_value=DebtUpdate(updated, "Примечание «Долг» обновлено.", True)) as save:
            window.write_debt_button.click()
            self.assertEqual("Сохраняем долг…", window.write_debt_button.text())
            self.wait_for(window.crm_button)
            save.assert_called_once_with(card, remaining, mode=window.current_mode)
            self.assertEqual((updated,), window.snapshot.cards)
            self.assertEqual("Примечание «Долг» обновлено.", window.statusBar().currentMessage())
        self.assertEqual(statuses, window.payments.statuses)
        self.assertEqual(reviews, window.payments.reviews)
        self.assertEqual(status_cell.data(), "Зачтено")
        self.assertIsNone(status_cell.data(Qt.ItemDataRole.BackgroundRole))

        # A local recalculation must still use the roster that produced the saved debt.
        window.recompute_crm()
        school = window.groups.index(0, 0)
        window.schools.setCurrentIndex(school)
        self.pick_class()
        self.assertEqual(statuses, window.payments.statuses)
        self.assertEqual(reviews, window.payments.reviews)
        with patch.object(window.browser, "update_debt", return_value=DebtUpdate(updated, "Примечание уже содержит этот список.", True)) as save:
            window.write_debt_button.click()
            self.wait_for(window.crm_button)
            save.assert_called_once_with(updated, remaining, mode=window.current_mode)
        for design in ("modern", "classic"):
            for scheme in SCHEMES:
                with self.subTest(design=design, scheme=scheme):
                    window.appearance = Appearance(design, scheme)
                    window.apply_appearance()
                    window.resize(980, 590)
                    self.app.processEvents()
                    self.assertEqual((window.width(), window.height()), (980, 590))
                    self.assertEqual(window.class_view.debtors, ("Сидорова Анна",))


if __name__ == "__main__":
    unittest.main()
