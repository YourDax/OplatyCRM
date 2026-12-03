import os
import tkinter as tk
import unittest
from datetime import date
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app import PaymentsApp
from crm_browser import Card, CrmSnapshot, Note
from payments import ClassPayments, DailyReport, Payment, SchoolPayments


class PaymentsAppTest(unittest.TestCase):
    def test_editing_debtors_keeps_the_selected_class_and_school_expansion(self):
        directory = self.enterContext(TemporaryDirectory())
        with patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            root = tk.Tk()
            app = PaymentsApp(root)
            self.addCleanup(app.close)
            schools = tuple(
                SchoolPayments(f"Школа {code}", (ClassPayments("1б", (
                    Payment(f"Школа {code}", "1", "б", "Иванов Иван", 1400, 1, code),
                )),))
                for code in ("1001", "1002")
            )
            report = DailyReport(date(2026, 12, 1), schools, ())
            app.render(report, sync=False)
            app.accept_snapshot(CrmSnapshot((
                Card("1", "НГ 1б 1002", (Note("10", "1. Иванов Иван\n2. Сидорова Анна", 1),)),
                Card("2", "НГ 1б 1003", (Note("20", "1. Сидорова Анна\n2. Петров Пётр", 1),)),
            )), report)
            tree = app.schools
            first, second, unlinked = tree.get_children()
            app.toggle_class_progress(first)
            tree.item(first, open=False)
            tree.item(second, open=True)
            tree.item(unlinked, open=True)
            unlinked_school, = tree.get_children(unlinked)
            tree.item(unlinked_school, open=True)
            cases = (
                (lambda: tree.get_children(tree.get_children()[1])[0], ("Сидорова Анна",)),
                (lambda: next(iter(app.crm_classes)), ("Сидорова Анна", "Петров Пётр")),
            )
            for find_class, debtors in cases:
                with self.subTest(debtors=debtors):
                    selected = find_class()
                    tree.selection_set(selected)
                    root.update()
                    key = app.current_key
                    self.assertEqual(debtors, app.class_view.debtors)
                    text = "\n".join((*debtors, "Кузнецова Мария"))
                    with patch("app.ListDialog") as dialog:
                        dialog.return_value.result = True, text
                        app.list_buttons["result"].invoke()
                    root.update()
                    self.assertEqual(key, app.current_key)
                    self.assertEqual((find_class(),), tree.selection())
                    self.assertEqual((*debtors, "Кузнецова Мария"), app.class_view.debtors)
                    first, second, unlinked = tree.get_children()
                    self.assertFalse(tree.item(first, "open"))
                    self.assertTrue(tree.item(second, "open"))
                    self.assertTrue(tree.item(unlinked, "open"))
                    self.assertTrue(tree.item(tree.get_children(unlinked)[0], "open"))
                    self.assertTrue(app.marked_classes)
