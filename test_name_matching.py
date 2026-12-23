import unittest

from name_matching import match_names, one_typo
from reconciliation import CONFIRMED_MATCHES


class NameMatchingTests(unittest.TestCase):
    def test_confident_matches(self):
        examples = (
            ("Федотова Аделина", ("Федотова",), "Федотова"),
            ("Светлана Горшкова", ("Горшкова",), "Горшкова"),
            ("Горшкова, Светлана", ("Горшкова",), "Горшкова"),
            ("Иван Иванов", ("Иванов Иван", "Иванов Павел"), "Иванов Иван"),
            ("Петровна Анна Сидорова", ("Сидорова Анна Петровна",), "Сидорова Анна Петровна"),
            ("  ФЁДОРОВА\u00a0 АННА  ", ("Анна Федорова",), "Анна Федорова"),
            ("Пeтров Антон", ("Петров Антон",), "Петров Антон"),
            ("Анна Салтыкова‑Щедрина", ("Салтыкова-Щедрина Анна",), "Салтыкова-Щедрина Анна"),
            ("Фамилия: Тихонов; Имя: Иван; +7 (999) 123-45-67", ("Тихонов Иван",), "Тихонов Иван"),
            ("Плательщик: Орлова Елена; ФИО ребёнка: Орлов Иван", ("Орлов Иван", "Орлова Елена"), "Орлов Иван"),
            ("Ким Ли", ("Ли Ким",), "Ли Ким"),
            ("Патрушева Варя", ("Патрушева Варвара",), "Патрушева Варвара"),
        )
        for payment, roster, expected in examples:
            with self.subTest(payment=payment):
                result = match_names(payment, roster)
                self.assertIn(result.status, CONFIRMED_MATCHES)
                self.assertEqual(result.person, expected)

    def test_name_forms_in_both_directions(self):
        for full, short in (("София", "Соня"), ("Софья", "Соня"), ("София", "Софья"),
                            ("Анна", "Аня"), ("Роберт", "Боб"), ("Айгуль", "Гуля"),
                            ("Рустам", "Рустик"), ("Алексей", "Лёша")):
            for first, second in ((full, short), (short, full)):
                with self.subTest(first=first, second=second):
                    target = f"Ким {second}"
                    result = match_names(f"{first} Ким ++ ✓", (target,), (target,))
                    self.assertIn(result.status, CONFIRMED_MATCHES)
                    self.assertEqual(result.person, target)

    def test_alias_conflicts_require_review(self):
        for payment, people, order in (
            ("Ким Саша", ("Ким Александр", "Ким Александра"), ()),
            ("Ким Саша", ("Ким Саша", "Ким Александр"), ()),
            ("Ким Александр", ("Ким Саша",), ("Ким Александра",)),
            ("Ким Саша", ("Ким Александр",), ("Ким Александр", "Ким Александра")),
            ("Ким Александр", ("Ким Саша",), ("Ким Александр", "Ким Александра")),
            ("Ким Александр", ("Ким Александра",), ()),
            ("Ким София + Анна", ("Ким Соня",), ()),
            ("Ким София Ивановна", ("Ким Соня Петровна",), ()),
            ("Войнова Соня", ("Воинова Софья",), ()),
            ("Соня Анна", ("Софья Анна",), ()),
        ):
            with self.subTest(payment=payment, people=people):
                self.assertNotIn(match_names(payment, people, order).status, CONFIRMED_MATCHES)

    def test_uncertain_payments_require_review(self):
        examples = (
            ("Иванов И. И.", ("Иванов Иван Иванович",), "Иванов Иван Иванович"),
            ("Швецова", ("Швецова Мария",), "Швецова Мария"),
            ("Иванов Пётр", ("Иванов Иван",), "Иванов Иван"),
            ("Иванов Иван Петрович", ("Иванов Иван Иванович",), "Иванов Иван Иванович"),
            ("Горшквоа Светлана", ("Горшкова Светлана",), "Горшкова Светлана"),
            ("Gorshkova Svetlana", ("Горшкова Светлана",), "Горшкова Светлана"),
            ("Сидорова Анна / Петров Илья", ("Сидорова Анна", "Петров Илья"), ""),
            ("Иванова Анна Петрова", ("Иванова Анна", "Петрова"), ""),
            ("Ивановы", ("Иванова",), "Иванова"),
            ("Орловой Светланы", ("Орлова",), "Орлова"),
        )
        for payment, roster, expected in examples:
            with self.subTest(payment=payment):
                result = match_names(payment, roster)
                self.assertNotIn(result.status, CONFIRMED_MATCHES)
                self.assertEqual(result.person, expected)
                self.assertTrue(result.reason)

    def test_namesakes_from_debt_or_full_order_prevent_automatic_credit(self):
        payment = "Анна Иванова"
        self.assertNotIn(match_names(payment, ("Иванова", "Иванова")).status, CONFIRMED_MATCHES)
        self.assertNotIn(
            match_names(payment, ("Иванова",), ("Иванова Анна", "Иванова Мария")).status,
            CONFIRMED_MATCHES,
        )

    def test_non_name_data_and_unrelated_names(self):
        self.assertEqual(match_names("12345 / test@example.test", ("Петров Иван",)).status,
                         "ФИО в оплате не распознано")
        self.assertEqual(match_names("Алексеева Дарья", ("Петров Иван",)).status,
                         "Человек отсутствует в списке")
        self.assertTrue(one_typo("горшква", "горшкова"))
        self.assertTrue(one_typo("ивнаов", "иванов"))
