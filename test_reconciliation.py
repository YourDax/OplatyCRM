import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook, load_workbook

from crm_browser import Card, CrmSnapshot, Note
from excel_report import save_report
from payment_mode import PaymentMode
from payments import ClassPayments, DailyReport, Payment, SchoolPayments, read_payments
from reconciliation import (
    DealIssue, class_reconciliation, load_mappings, load_school_aliases, mapping_key, normalize,
    payment_school_code, reconcile, save_mappings, save_school_aliases,
)


DAY = date(2026, 11, 30)
SCHOOL = "г. Москва, Школа № 1101"


def report_for(payment):
    group = ClassPayments(f"{payment.grade} {payment.letter}", (payment,))
    return DailyReport(DAY, (SchoolPayments(payment.school, (group,)),), ())


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.payment = Payment(SCHOOL, "3", "Г", "Иванов Иван", 1500, 1, "pay-1")

    def crm(self, *rows, issues=()):
        cards = tuple(
            Card(str(deal_id), title, tuple(Note(str(index), text, 1)
                                            for index, text in enumerate(notes, 1)))
            for deal_id, title, *notes in rows
        )
        return CrmSnapshot(cards, issues).as_crm()

    def test_school_aliases_keep_existing_entries_and_original_names(self):
        path = self.folder / "school-aliases.json"
        school = "г.о. Щёлково, Монино СОШ № 24"
        key = normalize(school)
        save_mappings(path, {"школа 101": "М_101"})
        aliases, names = load_school_aliases(path)
        self.assertEqual(({"школа 101": "М_101"}, {}), (aliases, names))

        aliases[key] = "Щ_24"
        names[key] = school
        save_school_aliases(path, aliases, names)
        self.assertEqual((aliases, names), load_school_aliases(path))
        self.assertEqual(aliases, load_mappings(path))
        self.assertEqual("щ_24", payment_school_code(school, aliases))

    def test_branch_by_surname_uses_order_but_only_credits_verified_debt(self):
        crm = self.crm(
            (100, "НГ 2а Щ_04-сп1", "2а\n1. Петров Иван"),
            (200, "НГ 2а Щ_04-сп2", "2а\n1. Семёнов Пётр\n2. Иванов Иван", "Долг: Семёнов Пётр"),
        )
        def find(name):
            payment = Payment(SCHOOL, "2", "А", name, 1400, 1, "pay-2")
            return reconcile(report_for(payment), crm, school_aliases={normalize(SCHOOL): "Щ_04"}).rows[0]

        for name in ("Семенов", "Иван Семенов", "Иванов Иван"):
            row = find(name)
            self.assertEqual(row.deal.deal_id, "200")
            self.assertFalse(class_reconciliation((row,)).credited)
        self.assertIsNone(find("Иван").deal)
        self.assertIsNone(find("Сидоров Иван").deal)
        self.assertIsNone(find("Семенов Пётр и Петров Иван").deal)

    def test_branch_namesakes_and_unreadable_roster(self):
        for other, expected in (("Иванов Пётр", "200"), ("Иванов Иван", None), ("", None)):
            with self.subTest(other=other):
                crm = self.crm((100, "НГ 3г 1101-сп1", f"3г\n1. {other}"),
                               (200, "НГ 3г 1101-сп2", "3г\n1. Иванов Иван"))
                report = report_for(self.payment)
                row = reconcile(report, crm).rows[0]
                self.assertEqual(row.deal and row.deal.deal_id, expected)
                manual = reconcile(report, crm, {mapping_key(self.payment): "100"}).rows[0]
                self.assertEqual(manual.deal.deal_id, "100")

    def test_empty_branch_allows_only_full_match_and_failed_read_stays_ambiguous(self):
        target = Card("2", "НГ 3г 1101-сп2", (Note("1", "Долг: Иванов Иван", 1),))
        for error, name, expected in (("", "Иванов Иван", "2"), ("", "Иванов", None),
                                      ("Ошибка чтения", "Иванов Иван", None)):
            other = Card("1", "НГ 3г 1101-сп1", (), read_error=error)
            payment = Payment(SCHOOL, "3", "Г", name, 1500, 1, "pay-1")
            for cards in ((other, target), (target, other)):
                row, = reconcile(report_for(payment), CrmSnapshot(cards).as_crm()).rows
                self.assertEqual(row.deal and row.deal.deal_id, expected)

    def test_short_name_and_trailing_marks_in_debt_and_payment(self):
        for payer, debtor in (("Войнова Софья", "Войнова соня"),
                              ("Войнова соня++", "Войнова София +"),
                              ("Войнова Софья - +", "Войнова Соня+ ✓")):
            with self.subTest(payer=payer, debtor=debtor):
                crm = self.crm((100, "НГ 3г 1101", "3г\n1. Войнова София\n2. Ким Анна",
                                f"Долг:\n1. {debtor}\n2. Ким Анна +"))
                payment = Payment(SCHOOL, "3", "Г", payer, 1500, 1, "pay-1")
                view = class_reconciliation(reconcile(report_for(payment), crm).rows)
                self.assertEqual(view.credited, (debtor,))
                self.assertEqual(view.debtors, ("Ким Анна +",))
                self.assertFalse(view.warnings)

    def test_debt_takes_precedence_over_the_order_list(self):
        crm = self.crm(
            (100, "Автосделка: НГ 3г 1101-сп2", "работа, нг", "3г\n1. Иванов Иван\n2. Сидоров Сидор", "Долг:\n1. Сидоров Сидор"),
        )
        item = reconcile(report_for(self.payment), crm).rows[0]
        self.assertEqual(item.deal.source, "Долг")
        self.assertEqual(item.status, "Человек отсутствует в списке")

    def test_order_roster_is_used_in_absence_of_debt(self):
        crm = self.crm(
            (100, "Автосделка: НГ 3г 1101-сп2", "3г (2 человека)\n1. Иванов Иван\n2. Сидоров Сидор",
             "Оплатила заказ"),
        )
        comparison = reconcile(report_for(self.payment), crm)
        self.assertEqual(comparison.rows[0].deal.source, "Список на заказ")
        self.assertEqual(comparison.rows[0].status, "Совпали имя и фамилия")
        self.assertEqual(comparison.rows[0].matched_name, "Иванов Иван")

        one = self.crm((100, "Автосделка: НГ 3г 1101-сп2", "3г\n1) Иванов"))
        self.assertEqual(reconcile(report_for(self.payment), one).rows[0].status, "Однозначная фамилия в списке")

    def test_no_list_and_unreadable_or_conflicting_debt(self):
        title = "Автосделка: НГ 3г 1101-сп2"
        for notes, status in (
            ((), "В сделке не найден список на заказ"),
            (("Оплатила заказ",), "В сделке не найден список на заказ"),
            (("Долг: Иванов Иван", "Долг: Иванов Пётр"), "В карточке несколько примечаний «Долг»"),
        ):
            with self.subTest(notes=notes):
                crm = self.crm((100, title, *notes))
                self.assertEqual(reconcile(report_for(self.payment), crm).rows[0].status, status)

    def test_group_order_and_manual_school_mapping(self):
        crm = self.crm(
            (100, "Автосделка: НГ 3г 1101-сп2", "Долг: Иванов Иван"),
            (200, "Автосделка: НГ 3г 1101-сп1", "Долг: Иванов Иван"),
        )
        self.assertEqual(reconcile(report_for(self.payment), crm).rows[0].status, "Несколько карточек класса")
        group = Payment("Школа Панорама", "3", "Г", "Иванов Иван", 3000, 2, "pay-2")
        path = self.folder / "prefs" / "crm-mappings.json"
        save_mappings(path, {mapping_key(group): "200"})
        item = reconcile(report_for(group), crm, load_mappings(path)).rows[0]
        self.assertEqual(item.deal.deal_id, "200")
        self.assertEqual(item.status, "Групповой заказ — проверить")
        self.assertIn("2 поз.", item.detail)

    def test_class_lists_and_clipboard_are_distinct(self):
        crm = self.crm(
            (100, "Автосделка: НГ 3г 1101-сп2", "НГ",
             "3г\n1. Иванов Иван\n2. Сидоров Сидор\n3. Петров Пётр\n4. Орлов Олег",
             "Долг:\n1. Иванов Иван\n2. Сидоров Сидор\n3. Петров Пётр"),
        )
        payments = (
            self.payment,
            Payment(SCHOOL, "3", "Г", "Сидоров Сидор", 750, 1, "pay-2"),
            Payment(SCHOOL, "3", "Г", "Петров Пётр", 3000, 2, "pay-3"),
        )
        group = ClassPayments("3 Г", payments)
        report = DailyReport(DAY, (SchoolPayments(SCHOOL, (group,)),), ())
        view = class_reconciliation(reconcile(report, crm).rows)
        self.assertEqual(len(view.order_people), 4)
        self.assertEqual(view.deal.debt_notes, ("Долг:\n1. Иванов Иван\n2. Сидоров Сидор\n3. Петров Пётр",))
        self.assertEqual(view.credited, ("Иванов Иван", "Сидоров Сидор"))
        self.assertEqual(view.debtors, ("Петров Пётр",))
        self.assertEqual(view.clipboard_text, "Долг:\n1. Петров Пётр")
        self.assertEqual(dict(view.payment_reviews)["pay-2"], "Оплачена половина тарифа")
        self.assertEqual(len(view.warnings), 2)

    def test_half_tariff_with_fractional_quantity_and_custom_tariffs(self):
        crm = self.crm((100, "НГ 3г 1101-сп2", "3г\nИванов Иван", "Долг: Иванов Иван"))
        for mode, tariffs, amount in ((PaymentMode.NEW_YEAR, None, 700),
                                      (PaymentMode.VIGNETTES, None, 645),
                                      (PaymentMode.NEW_YEAR, (1700,), 850)):
            with self.subTest(mode=mode, tariffs=tariffs):
                payment = Payment(SCHOOL, "3", "Г", "Иванов Иван", amount, Decimal("0.5"), "pay-half")
                rows = reconcile(report_for(payment), crm).rows
                view = class_reconciliation(rows, mode=mode, tariffs=tariffs)
                self.assertEqual(view.clipboard_text, "Долг: нет")
                self.assertEqual(dict(view.payment_reviews), {"pay-half": "Оплачена половина тарифа"})

    def test_explicit_empty_and_partially_read_debt(self):
        title = "Автосделка: НГ 3г 1101-сп2"
        crm = self.crm((100, title, "3г\n1. Иванов Иван", "Долг: нет"))
        view = class_reconciliation((), crm.deals[0])
        self.assertTrue(view.can_copy)
        self.assertEqual(view.clipboard_text, "Долг: нет")

        crm = self.crm((100, title, "Долг:\n1. Иванов Иван\n2. Иванов Иван + Анна\n4. ???\n5."))
        view = class_reconciliation(reconcile(report_for(self.payment), crm).rows)
        self.assertTrue(view.can_copy)
        self.assertEqual(view.clipboard_text, "Долг:\n1. Иванов Иван + Анна\n2. ???\n3. [Имя не указано]")
        self.assertIn("2. Иванов Иван + Анна", view.deal.debt_notes[0])
        self.assertTrue(any("Не распознано полностью" in warning for warning in view.warnings))
        self.assertTrue(any("В сделке не найден список на заказ" in warning for warning in view.warnings))

        grouped = self.crm((100, title, "Долг:\n1. Иванов Иван + Анна"))
        view = class_reconciliation(reconcile(report_for(self.payment), grouped).rows)
        self.assertEqual(view.debtors, ("Иванов Иван + Анна",))
        self.assertFalse(view.deal.list_issue)

    def test_short_payment_export_credits_unique_full_and_half_tariffs(self):
        roster = ("1. Иванов Иван\n2. Сидоров Сидор\n3. Петров Пётр\n"
                  "4. Орлов Олег\n5. Волков Антон\n6. Волков Павел")
        crm = self.crm((100, "НГ 3г 1101-сп2", f"3г\n{roster}", f"Долг:\n{roster}"))
        path = self.folder / "payments.xlsx"
        book = Workbook()
        book.active.append(("школа", "класс", "класс_буква", "Name", "Сумма заказа", "Дата оплаты"))
        for name, amount in (
            ("Иванов Иван", 1400), ("Сидор Сидоров", 1400), ("Петров Пётр", 700),
            ("Орлов Олег", 2800), ("Антон Волков", 1400), ("Волков Антон", 1400),
            ("Волков", 1400),
        ):
            book.active.append((SCHOOL, "3", "Г", name, amount, DAY))
        book.save(path)
        book.close()

        rows = reconcile(read_payments(path).report(DAY), crm).rows
        view = class_reconciliation(rows)
        self.assertEqual(view.credited, ("Иванов Иван", "Сидоров Сидор", "Петров Пётр"))
        self.assertEqual(view.debtors, ("Орлов Олег", "Волков Антон", "Волков Павел"))
        self.assertEqual(len(view.warnings), 4)
        self.assertTrue(any("несколько строк списка или оплат" in warning for warning in view.warnings))
        reviewed_ids = dict(view.payment_reviews)
        self.assertEqual({row.payment.name for row in rows if row.payment.order_id in reviewed_ids},
                         {"Петров Пётр", "Орлов Олег", "Антон Волков", "Волков Антон", "Волков"})
        self.assertIsNone(rows[0].payment.quantity)

        legacy = Payment(SCHOOL, "3", "Г", "Иванов Иван", 1400, None, "legacy-unknown")
        self.assertFalse(class_reconciliation(reconcile(report_for(legacy), crm).rows).credited)

    def test_reconciliation_export_includes_crm_issues(self):
        crm = self.crm(
            (100, "НГ 3г 1101-сп2", "Долг: Иванов Иван"),
            issues=(DealIssue("200", "НГ 3а 1101-сп2", "Указан только префикс НГ"),),
        )
        report = report_for(self.payment)
        path = self.folder / "report.xlsx"
        save_report(report, path, reconcile(report, crm))
        book = load_workbook(path)
        self.addCleanup(book.close)
        sheet = book["Сверка с должниками"]
        self.assertEqual(sheet["F6"].value, "100")
        self.assertEqual(sheet["G6"].value, "Долг")
        self.assertEqual(sheet["D6"].value, 1500)
        self.assertEqual(sheet.auto_filter.ref, "A5:J6")
        self.assertEqual(book["Проверить сделки"]["C4"].value, "Указан только префикс НГ")

if __name__ == "__main__":
    unittest.main()
