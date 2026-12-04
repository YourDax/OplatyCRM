import os
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PySide6.QtCore import QDate, QTimer
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit, QPlainTextEdit, QPushButton
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    raise unittest.SkipTest("Qt tests require PySide6-Essentials") from error

from appearance import Appearance, SCHEMES
from crm_browser import Card, CrmSnapshot, DraftResult, Note
from qt_preview import Preview
import test_payments
from reconciliation import load_mappings, load_school_aliases, mapping_key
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
        self.path = fixture.source([
            payment_row("qt-test", **{"школа": "Школа 1002", "класс": "1", "Класс_буква": "Б"})
        ])
        self.window = Preview()
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.shutdown)
        self.window.show()
        self.window.date.setDate(QDate(2026, 11, 30))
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

    def test_edit_export_restore_and_mark_progress(self):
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
        destination = self.path.with_name("report.xlsx")
        with patch("qt_preview.QFileDialog.getSaveFileName", return_value=(str(destination), "")):
            window.export_file()
        self.assertTrue(destination.is_file())

    def test_manual_roster_can_be_pasted_and_edited(self):
        window = self.window
        text = "1. Иванов Иван\n2. Сидорова Анна\nДолг:\n1. Иванов Иван\n2. Сидорова Анна"
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, (text,)))
        window.paste_lists.click()
        self.assertEqual(window.class_view.debtors, ("Сидорова Анна",))
        self.assertTrue(window.copy_debt.isEnabled())
        QTimer.singleShot(0, lambda: self.submit_editor(QPlainTextEdit, ("Смирнова Мария",)))
        window.edit_debt.click()
        self.assertEqual(window.class_view.debtors, ("Смирнова Мария",))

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
        self.assertEqual(load_mappings(window.mapping_path())[mapping_key(payment)], "2")
        with patch("qt_preview.QInputDialog.getItem", return_value=("Сидорова Анна", True)):
            QTimer.singleShot(0, lambda: press_and_close("Подтвердить имя…"))
            window.compare_button.click()
        self.assertEqual(window.comparison.rows[0].status, "Подтверждено менеджером")
        self.assertEqual(window.class_view.debtors, ("Иванов Иван",))

    def test_browser_actions_and_all_themes_keep_selected_class(self):
        window = self.window
        card = Card("1", "НГ 1б 1002", (Note("10", "Долг:\n1. Иванов Иван\n2. Сидорова Анна", 1),))
        with patch.object(window.browser, "open"), patch.object(window.browser, "search", return_value=CrmSnapshot((card,))):
            window.connect_crm()
            self.wait_for(window.crm_button)
        self.assertEqual(window.class_view.debtors, ("Сидорова Анна",))
        with patch.object(window.browser, "open_matching_card") as open_card:
            window.open_deal.click()
            self.wait_for(window.crm_button)
            open_card.assert_called_once_with("1", window.current_mode)
        with patch.object(window.browser, "prepare_debt", return_value=DraftResult(card, "Черновик подготовлен", True)) as draft:
            window.write_debt_button.click()
            self.wait_for(window.crm_button)
            draft.assert_called_once_with(card, "Долг:\n1. Сидорова Анна", mode=window.current_mode)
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
