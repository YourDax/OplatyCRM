import os
import tkinter as tk
import unittest
from contextlib import suppress
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk
from unittest.mock import patch

from openpyxl import load_workbook

from app import PaymentsApp
from appearance import Appearance, SCHEMES, load_appearance
from crm_browser import Card, CrmSnapshot, Note
from payments import ClassPayments, DailyReport, Payment, SchoolPayments


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}))
        self.enterContext(patch("app.BrowserCrm"))
        self.app = self.open_app()

    def open_app(self):
        root = tk.Tk()
        app = PaymentsApp(root)

        def close():
            with suppress(tk.TclError):
                if root.winfo_exists():
                    app.close()

        self.addCleanup(close)
        root.update()
        return app

    def test_bad_preferences_and_reopening_the_app(self):
        app = self.app
        path = app.appearance_path
        self.assertEqual(Appearance(), app.theme.appearance)
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in (b"\xff", b"{bad", b"[]", b'{"design": {}, "scheme": []}'):
            with self.subTest(content=content):
                path.write_bytes(content)
                self.assertEqual(Appearance(), load_appearance(path))
        app.apply_appearance(Appearance("classic", "sage"))
        app.root.update()
        app.close()
        reopened = self.open_app()
        self.assertEqual(Appearance("classic", "sage"), reopened.theme.appearance)
        self.assertTrue(reopened.subtitle.winfo_ismapped())

    def test_settings_preview_cancel_and_save_error_leave_the_main_window_unchanged(self):
        app = self.app
        root = app.root
        states = []

        def choose(*, cancel):
            dialog = next(widget for widget in root.winfo_children() if isinstance(widget, tk.Toplevel))
            content = next(widget for widget in dialog.winfo_children() if isinstance(widget, tk.Frame))
            content, = content.winfo_children()
            radio = next(widget for frame in content.winfo_children() for widget in frame.winfo_children()
                         if isinstance(widget, ttk.Radiobutton) and widget.cget("value") == "pickme")
            radio.invoke()
            states.append((dialog.sample.cget("bg"), root.cget("bg"), app.appearance_path.exists()))
            if not cancel:
                buttons = next(widget for widget in dialog.winfo_children() if isinstance(widget, ttk.Frame))
                next(button for button in buttons.winfo_children() if button.cget("text") == "Применить").invoke()
                states.append(dialog.winfo_exists())
            dialog.cancel()

        root.after(100, lambda: choose(cancel=True))
        app.show_settings()
        with patch("app.save_appearance", side_effect=PermissionError), patch("appearance.messagebox.showerror") as error:
            root.after(100, lambda: choose(cancel=False))
            app.show_settings()
            error.assert_called_once()
        expected = (SCHEMES["pickme"][1].surface, SCHEMES["teal"][1].canvas, False)
        self.assertEqual([expected, expected, 1], states)
        self.assertEqual(Appearance(), app.theme.appearance)

    def test_switching_all_designs_keeps_reconciliation_and_exports(self):
        app = self.app
        root = app.root
        school = "Школа 1002"
        payment = Payment(school, "1", "б", "Иванов Иван", 1400, 1, "1002")
        report = DailyReport(date(2026, 12, 1), (
            SchoolPayments(school, (ClassPayments("1б", (payment,)),)),
        ), ())
        app.base_report = report
        app.render(report, sync=False)
        app.accept_snapshot(CrmSnapshot((
            Card("1", "НГ 1б 1002", (Note("10", "1. Иванов Иван\n2. Сидорова Анна", 1),)),
        )), report)
        root.update()
        app.names.selection_set(payment.order_id)
        root.update()
        with patch("app.PaymentDialog") as editor:
            editor.return_value.result = ("Иванов Иван", 2800, 2)
            app.edit_payment()
        with patch("app.ListDialog") as editor:
            editor.return_value.result = (True, "Сидорова Анна\nПетров Пётр")
            app.edit_list("result")
        app.tabs.select(2)
        root.update()
        selected, = app.schools.selection()
        parent = app.schools.parent(selected)
        initial_view = app.class_view
        initial_report = app.report
        initial_tab = app.tabs.select()
        self.assertTrue(app.payment_edits and app.list_edits and initial_view.can_copy)

        for design in ("classic", "modern"):
            for scheme, (_, palette) in SCHEMES.items():
                with self.subTest(design=design, scheme=scheme):
                    appearance = Appearance(design, scheme)
                    app.crm_busy = True
                    app.apply_appearance(appearance)
                    root.update()
                    self.assertTrue(app.crm_busy)
                    self.assertEqual(palette.canvas, root.cget("bg"))
                    self.assertEqual(palette.surface, app.crm_debt_text.cget("bg"))
                    self.assertEqual(palette.done, str(app.schools.tag_configure("processed_class", "background")))
                    self.assertEqual(appearance, load_appearance(app.appearance_path))
                    self.assertEqual((selected,), app.schools.selection())
                    self.assertTrue(app.schools.item(parent, "open"))
                    self.assertEqual(initial_tab, app.tabs.select())
                    self.assertIs(initial_report, app.report)
                    self.assertIs(initial_view, app.class_view)
        app.crm_busy = False
        with patch.object(root, "clipboard_clear"), patch.object(root, "clipboard_append") as clipboard:
            app.copy_debtors()
            clipboard.assert_called_once_with(initial_view.clipboard_text)

        output = self.profile / "export.xlsx"
        with patch("app.filedialog.asksaveasfilename", return_value=str(output)):
            app.export()
        workbook = load_workbook(output, read_only=True)
        self.addCleanup(workbook.close)
        self.assertIn("Сверка с должниками", workbook.sheetnames)
        values = tuple(value for sheet in workbook for row in sheet.values for value in row)
        self.assertIn("Иванов Иван", values)
        self.assertIn(2800, values)
