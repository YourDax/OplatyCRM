import os
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from time import monotonic, sleep
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook

from app import PaymentsApp
from appearance import Appearance
from payment_mode import PaymentMode
from reconciliation import load_mappings, roster_key, save_mappings
from crm_browser import Card, CrmError, CrmSnapshot, Note
from payments import ClassPayments, DailyReport, Payment, SchoolPayments, read_payments


class PaymentsAppTest(unittest.TestCase):
    def test_highlights_non_tariff_amounts_in_school_and_class_without_crm(self):
        directory = self.enterContext(TemporaryDirectory())
        with patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            app = PaymentsApp(tk.Tk())
            self.addCleanup(app.close)
            for mode, amounts in (
                (PaymentMode.NEW_YEAR, (1300, 1400, 1500, 1600, 650, 3200, 1290)),
                (PaymentMode.VIGNETTES, (1290, 1390, 1490, 1890, 645, 2580, 1935, 1300)),
            ):
                with self.subTest(mode=mode):
                    app.switch_mode(mode)
                    payments = tuple(Payment("Школа 1001", "1", "б", "Иванов Иван", amount, None, str(amount))
                                     for amount in amounts)
                    school = SchoolPayments("Школа 1001", (ClassPayments("1б", payments),))
                    app.render(DailyReport(date(2026, 12, 1), (school,), (), mode), sync=False)
                    school_node, = app.schools.get_children()
                    class_node, = app.schools.get_children(school_node)
                    for node in (school_node, class_node):
                        app.schools.selection_set(node)
                        app.show_selection()
                        highlighted = {amount for amount in amounts if "review" in app.names.item(str(amount), "tags")}
                        self.assertEqual(highlighted, set(amounts[4:]))
            app.root.update_idletasks()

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

    def test_switch_uses_same_workbook_and_isolates_mode_data(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        with patch.dict(os.environ, {"LOCALAPPDATA": str(directory)}):
            root = tk.Tk()
            app = PaymentsApp(root)
            try:
                mode = PaymentMode.VIGNETTES
                app.source = directory / "mixed.xlsx"
                book = Workbook()
                book.active.append(("Name", "Сумма заказа", "класс", "Класс_буква", "школа", "Дата оплаты"))
                for amount in (1400, 1290, 1935):
                    book.active.append(("Иванов Иван", amount, 1, "б", "Школа 1001", date(2026, 12, 1)))
                book.save(app.source)
                book.close()
                app.data = read_payments(app.source)
                app.day.set("01.12.2026")
                self.assertEqual(app.report.total, 1400)
                class_id = roster_key("Школа 1001", "1б")
                save_mappings(app.mapping_path, {class_id: "1"})
                save_mappings(app.deal_cache_path, {class_id: "1"})
                app.toggle_class_progress(app.schools.get_children()[0])
                app.payment_edits[app.payment_key()] = ()
                app.list_edits[((app.report.day, "deal", "1"), "raw")] = "Долг: нет"
                app.confirmed[("xlsx-payment-1-2", "1")] = "Иванов Иван"
                first_path = app.mapping_path
                cache_path = app.deal_cache_path
                with patch("app.read_payments") as reopen:
                    app.mode_buttons[mode].invoke()
                    reopen.assert_not_called()
                self.assertEqual((app.report.day, app.report.total), (date(2026, 12, 1), 3225))
                self.assertFalse(app.marked_classes)
                self.assertFalse(app.mappings)
                self.assertFalse(app.payment_edits)
                self.assertFalse(app.list_edits)
                self.assertEqual(load_mappings(app.deal_cache_path), {})
                self.assertEqual(load_mappings(cache_path), {class_id: "1"})
                self.assertNotEqual(app.mapping_path, first_path)
                self.assertIn("Виньетки", root.title())
                self.assertEqual(len(app.class_progress.recent_reports()), 1)
                app.mode_buttons[PaymentMode.NEW_YEAR].invoke()
                self.assertEqual(app.report.total, 0)
                self.assertTrue(app.marked_classes)
                self.assertTrue(app.list_edits)
                self.assertTrue(app.confirmed)
                self.assertEqual(app.mappings, {class_id: "1"})

                def finish_crm_job():
                    deadline = monotonic() + 3
                    while app.crm_busy and monotonic() < deadline:
                        root.update()
                        sleep(0.01)
                    self.assertFalse(app.crm_busy)

                app.crm_connected = True
                with (patch.object(app.browser_crm, "ensure_no_draft", side_effect=CrmError("Открыт черновик")),
                      patch("app.messagebox.showerror") as warning):
                    app.mode_buttons[mode].invoke()
                    self.assertTrue(app.mode_buttons[mode].instate(["disabled"]))
                    finish_crm_job()
                    warning.assert_called_once()
                self.assertIs(app.mode, PaymentMode.NEW_YEAR)
                with (patch.object(app.browser_crm, "search", return_value=CrmSnapshot(())) as search,
                      patch("app.save_payment_mode", side_effect=OSError), patch("app.messagebox.showerror")):
                    app.mode_buttons[mode].invoke()
                    finish_crm_job()
                    self.assertIs(app.mode, PaymentMode.NEW_YEAR)
                    search.assert_not_called()
                with patch.object(app.browser_crm, "search", return_value=CrmSnapshot(())) as search:
                    app.mode_buttons[mode].invoke()
                    finish_crm_job()
                    self.assertIs(search.call_args.args[0].mode, mode)

                for scaling in (96 / 72, 120 / 72):
                    root.tk.call("tk", "scaling", scaling)
                    for design in ("modern", "classic"):
                        with self.subTest(scaling=scaling, design=design):
                            root.geometry("980x590")
                            app.apply_appearance(Appearance(design))
                            root.update()
                            for widget in (app.title_label, app.mode_caption, *app.mode_buttons.values()):
                                self.assertTrue(widget.winfo_ismapped())
                                self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                            self.assertGreaterEqual(app.names.winfo_height(), 40)
            finally:
                app.close()

            root = tk.Tk()
            app = PaymentsApp(root)
            try:
                root.update()
                self.assertIs(app.mode, PaymentMode.VIGNETTES)
                self.assertEqual(len(app.class_progress.recent_reports()), 1)
            finally:
                app.close()
