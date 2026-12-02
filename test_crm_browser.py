import unittest
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright

from crm_browser import AMO_URL, BrowserCrm, Card, CrmError, Note, card_id
from crm_order import feed_order_blocks
from payments import ClassPayments, DailyReport, Payment, SchoolPayments
from reconciliation import class_reconciliation, mapping_key, normalize, reconcile


def lead(id_, title, pipeline=7, tagged=True):
    return {
        "id": id_,
        "name": f"Автосделка: {title}",
        "pipeline_id": pipeline,
        "_embedded": {"tags": [{"name": "НГ"}] if tagged else []},
    }


class FixtureCrm(BrowserCrm):
    def __init__(self, leads, notes=(), tasks=(), feed=""):
        super().__init__(Path("unused"))
        self.pipeline_id = "7"
        self.leads = {str(item["id"]): item for item in leads}
        self.notes = list(notes)
        self.tasks = tasks
        self.feed = feed
        self.drafts = []
        self.navigated = []
        self.school_queries = []
        self.page = self
        self.url = AMO_URL

    def navigate(self, path):
        self.navigated.append(path)
        self.url = AMO_URL + path

    def pages(self, path, key, **params):
        if key == "leads":
            self.school_queries.append(params.get("query"))
            yield from self.leads.values()
            return
        if key == "tasks":
            assert params["filter[entity_type]"] == "leads"
            assert params["filter[entity_id]"] in self.leads
            yield from self.tasks
            return
        id_ = int(path.split("/")[4])
        for item in self.notes:
            yield {"id": item.id, "entity_id": id_, "note_type": "common",
                   "params": {"text": item.text}, "updated_at": item.updated_at}

    def request(self, path):
        return self.leads[path.rsplit("/", 1)[-1]]

    def read_order_from_feed(self):
        return feed_order_blocks(self.feed)

    def open_card(self, id_):
        self.navigate(f"/leads/detail/{id_}")
        return self

    def bring_to_front(self):
        pass

    def edit_note(self, tab, note):
        return FixtureEditor(self.drafts, note.id)

    def new_note_editor(self, tab):
        return FixtureEditor(self.drafts, None)


class FixtureEditor:
    def __init__(self, drafts, original_id):
        self.drafts = drafts
        self.original_id = original_id

    def fill(self, text):
        self.drafts.append((self.original_id, text))

    def evaluate(self, _expression):
        return self.drafts[-1][1]


class BrowserCrmTest(unittest.TestCase):
    def setUp(self):
        self.payment = Payment("Школа 1101", "1", "б", "Иванов Иван", 1400, 1, "1")
        self.report = DailyReport(date(2026, 11, 30),
                                  (SchoolPayments(self.payment.school, (ClassPayments("1б", (self.payment,)),)),), ())
        self.target = lead(1, "НГ 1б 1101-сп1")

    def open_fixture_browser(self, playwright):
        try:
            return playwright.chromium.launch(channel="msedge")
        except BrowserError as error:
            if "Executable doesn't exist" in str(error) or "distribution" in str(error):
                self.skipTest("Microsoft Edge is required for the browser fixture")
            raise

    def test_exact_school_class_tag_and_pipeline(self):
        crm = FixtureCrm([self.target, lead(2, "НГ 2б 1101-сп1"), lead(3, "НГ 1б 11011-сп1"),
                          lead(4, "НГ 1б 1101-сп2", pipeline=8), lead(5, "НГ 1б 1101-сп3", tagged=False),
                          lead(6, "НГ 11б 1101-сп1"), lead(7, "1б 1101-сп1")])
        snapshot = crm.search(self.report, {})
        self.assertEqual(["1"], [card.id for card in snapshot.cards])
        self.assertEqual("/leads/detail/1", crm.navigated[-1])

    def test_school_alias_drives_search_and_reconciliation(self):
        school = "Ногинск центр образования"
        payment = Payment(school, "1", "б", "Иванов Иван", 1400, 1, "1")
        report = DailyReport(self.report.day, (SchoolPayments(school, (ClassPayments("1б", (payment,)),)),), ())
        crm = FixtureCrm([lead(1, "НГ 1б н_10-сп2"), lead(2, "НГ 1б н_100-сп2"),
                          lead(3, "НГ 2б н_10-сп2"), lead(4, "НГ 1б центр 10-сп2")])
        for alias, expected in (("Н_10", "1"), ("Центр 10", "4")):
            with self.subTest(alias=alias):
                aliases = {school.casefold(): alias}
                snapshot = crm.search(report, {}, aliases)
                self.assertEqual([expected], [card.id for card in snapshot.cards])
                self.assertEqual(alias.casefold(), crm.school_queries[-1])
                comparison = reconcile(report, snapshot.as_crm(), school_aliases=aliases)
                self.assertEqual(expected, comparison.rows[0].deal.deal_id)
        crm.search(self.report, {}, {self.payment.school.casefold(): "  "})
        self.assertEqual("1101", crm.school_queries[-1])

    def test_numeric_query_finds_exact_multipletter_class_alias(self):
        class TokenizingCrm(FixtureCrm):
            def pages(self, path, key, **params):
                if key == "leads" and params["query"] == "щ_24":
                    self.school_queries.append(params["query"])
                    return
                yield from super().pages(path, key, **params)

        school = "г.о. Щёлково, пгт. Монино СОШ №24"
        payment = Payment(school, "1", "МК", "Иванов Иван", 1400, 1, "1")
        report = DailyReport(self.report.day, (SchoolPayments(school, (ClassPayments("1 МК", (payment,)),)),), ())
        crm = TokenizingCrm([lead(1, "НГ 1мк Щ_24-сп2"), lead(2, "НГ 1м Щ_24-сп2"),
                             lead(3, "НГ 1мк Щ_240-сп2"), lead(4, "НГ 1мк М_24-сп2")])
        aliases = {normalize(school): "Щ_24"}
        snapshot = crm.search(report, {}, aliases)
        self.assertEqual(["щ_24", "24"], crm.school_queries)
        self.assertEqual(["1"], [card.id for card in snapshot.cards])
        self.assertEqual(["щ_24"], parse_qs(urlsplit(crm.navigated[1]).query)["term"])
        self.assertEqual("1", reconcile(report, snapshot.as_crm(), school_aliases=aliases).rows[0].deal.deal_id)

    def test_duplicates_require_choice_and_saved_mapping_does_not_fall_back(self):
        crm = FixtureCrm([self.target, lead(2, "НГ 1б 1101-сп2")])
        snapshot = crm.search(self.report, {}).as_crm()
        self.assertEqual("Несколько карточек класса", reconcile(self.report, snapshot).rows[0].status)
        mapping = {mapping_key(self.payment): "9"}
        self.assertEqual("Сохранённая карточка недоступна",
                         reconcile(self.report, snapshot, mapping, require_saved_mapping=True).rows[0].status)

    def test_existing_note_prefills_editor_without_saving(self):
        order = Note("10", "Список\n1. Иванов Иван\n2. Петров Пётр", 1)
        crm = FixtureCrm([self.target], [order, Note("20", "Долг:\n1. Иванов Иван\n2. Петров Пётр + ???\n3. ???", 1)])
        snapshot = crm.search(self.report, {})
        view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
        self.assertEqual(("Иванов Иван",), view.credited)
        result = crm.prepare_debt(snapshot.cards[0], view.clipboard_text)
        self.assertTrue(result.prepared)
        self.assertEqual([("20", "Долг:\n1. Петров Пётр + ???\n2. ???")], crm.drafts)
        self.assertEqual(snapshot.cards[0], result.card)
        self.assertEqual(list(result.card.notes), crm.notes)

    def test_edit_collapsed_debt_note_in_browser(self):
        body = "долг\n1. Иванов Иван\n2. Петров Пётр"
        with sync_playwright() as playwright:
            with self.open_fixture_browser(playwright) as browser:
                page = browser.new_page()
                for attributes in ('data-note-id="20"', ""):
                    with self.subTest(attributes=attributes):
                        page.set_content(f"""
                            <article class="feed-note">Заказ<br>Иванов Иван</article>
                            <article class="feed-item"><article class="feed-note" {attributes}>
                              <div class="preview">долг<br>1. Иванов…</div>
                              <button onclick="this.hidden = true; this.previousElementSibling.innerHTML =
                                'долг<br>1. Иванов Иван<br>2. Петров Пётр'">показать полностью</button>
                              <button title="Редактировать" onclick="
                                const editor = document.createElement('textarea');
                                const preview = this.parentElement.querySelector('.preview');
                                editor.value = preview.innerText; preview.replaceWith(editor);">✎</button>
                            </article></article>
                            <textarea aria-label="Новое примечание"></textarea>
                        """)
                        editor = BrowserCrm.edit_note(page, Note("20", body, 1))
                        editor.fill("Долг: нет")
                        self.assertEqual("Долг: нет", editor.input_value())
                        self.assertEqual("", page.get_by_label("Новое примечание").input_value())

    def test_open_card_reuses_browser_tab_and_preserves_pending_draft(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.context = browser.new_context()
            crm.context.route("https://crm.test/**", lambda route: route.fulfill(
                status=404 if route.request.url.endswith("/3") else 200,
                content_type="text/html", body="<textarea data-oplati-draft></textarea>",
            ))
            page = crm.context.new_page()
            self.assertIs(crm.open_card("1"), page)
            page.locator("textarea").fill("Долг: нет")
            crm.draft_pending = True
            self.assertIs(crm.open_card("1"), page)
            with self.assertRaisesRegex(CrmError, "черновик"):
                crm.open_card("2")
            self.assertEqual(page.locator("textarea").input_value(), "Долг: нет")
            page.locator("textarea").fill("")
            self.assertIs(crm.open_card("2"), page)
            self.assertEqual(card_id(page.url, crm.origin), "2")
            with self.assertRaises(CrmError):
                crm.open_card("3")
            with self.assertRaises(CrmError):
                crm.open_card("3")
            self.assertEqual(crm.context.pages, [page])

    def test_creates_separate_note_from_order_roster(self):
        order = "Сделать: Внести заказ в ФМ и добавить примечание со списком из ТГ в сделку.\n1. Иванов Иван"
        stale = Note("10", "Список\n1. Петров Пётр", 1)
        tasks = (
            {"entity_id": 1, "entity_type": "leads", "is_completed": True, "text": order},
            {"entity_id": 2, "entity_type": "leads", "text": "Внести заказ\n1. Петров Пётр"},
            {"entity_id": 1, "entity_type": "leads", "text": "Позвонить\n1. Петров Пётр"},
        )
        crm = FixtureCrm([self.target], [stale], tasks)
        snapshot = crm.search(self.report, {})
        view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
        self.assertEqual(("Иванов Иван",), view.order_people)
        result = crm.prepare_debt(snapshot.cards[0], view.clipboard_text)
        self.assertTrue(result.prepared)
        self.assertEqual([(None, "Долг: нет")], crm.drafts)
        self.assertEqual((), result.card.debts)
        self.assertEqual([stale], crm.notes)

    def test_task_roster_guards_against_namesakes_in_existing_debt(self):
        task = {"entity_id": 1, "entity_type": "leads", "text": "<div>Внести заказ</div>"
                "<div>1. Иванов Иван</div><div>2. Иванов Пётр</div>"}
        crm = FixtureCrm([self.target], [Note("10", "Долг:\n1. Иванов", 1)], (task,))
        snapshot = crm.search(self.report, {})
        view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
        self.assertEqual(("Иванов Иван", "Иванов Пётр"), view.order_people)
        self.assertFalse(view.credited)

    def test_differing_tasks_block_copy_if_no_existing_debt(self):
        task = {"entity_id": 1, "entity_type": "leads", "text": "Внести заказ\n1. Иванов Иван"}
        crm = FixtureCrm([self.target], tasks=(task, dict(task, text="Внести заказ\n1. Петров Пётр")))
        view = class_reconciliation(reconcile(self.report, crm.search(self.report, {}).as_crm()).rows)
        self.assertFalse(view.can_copy)

    def test_completed_task_result_is_read_with_header_only_in_description(self):
        task = {"entity_id": 1, "entity_type": "leads", "is_completed": True,
                "text": "Внести заказ в ФМ и добавить примечание", "result": {
                    "text": "<ol><li>Иванов Иван</li><li>Петров Пётр</li></ol>"}}
        crm = FixtureCrm([self.target], tasks=(task,))
        deal = crm.search(self.report, {}).as_crm().deals[0]
        self.assertEqual(("Иванов Иван", "Петров Пётр"), deal.order_people)
        self.assertFalse(deal.order_issue)

    def test_rendered_18_rows_are_read_when_task_response_has_only_heading(self):
        heading = "Сделать: Внести заказ в ФМ и добавить примечание со списком из ТГ в сделку."
        people = ("Иванов Иван", "Петров Пётр", "Сидоров Антон") * 6
        feed = "\n".join(("Робот: сделка создана", heading,
                          *(f"{i}.{name}" for i, name in enumerate(people, 1)),
                          "Менеджер: изменён этап", "Сделать — Сформировать отчёт оплат 1"))
        task = {"entity_id": 1, "entity_type": "leads", "is_completed": True, "text": heading}
        crm = FixtureCrm([self.target], tasks=(task,), feed=feed)
        deal = crm.search(self.report, {}).as_crm().deals[0]
        self.assertEqual(people, deal.order_people)
        self.assertFalse(deal.order_issue)

    def test_rendered_task_keeps_grouped_and_unrecognized_rows_across_numbering_gap(self):
        feed = "Сделать: Внести заказ\n1.Иванов Иван + Анна\n3. ???\n4.Петров Пётр\nНовый этап"
        crm = FixtureCrm([self.target], feed=feed)
        deal = crm.search(self.report, {}).as_crm().deals[0]
        self.assertEqual(("Иванов Иван + Анна", "???", "Петров Пётр"), deal.order_people)
        self.assertIn("сохранено строк — 1", deal.order_issue)

    def test_concurrent_edit_refreshes_without_writing(self):
        crm = FixtureCrm([self.target], [Note("20", "Долг:\n1. Иванов Иван", 1)])
        snapshot = crm.search(self.report, {})
        crm.notes[:] = [Note("20", "Долг:\n1. Иванов Иван\n2. Петров Пётр", 2)]
        result = crm.prepare_debt(snapshot.cards[0], "Долг: нет")
        self.assertFalse(result.prepared)
        self.assertEqual(tuple(crm.notes), result.card.notes)
        self.assertEqual([], crm.drafts)

    def test_multiple_debt_notes_block_writing_even_with_identical_text(self):
        card = Card("1", self.target["name"], (Note("10", "Долг: нет", 1), Note("20", "Долг: нет", 1)))
        self.assertIn("несколько примечаний", card.as_deal().list_issue)

    def test_card_id_must_match_account(self):
        self.assertEqual("123", card_id(f"{AMO_URL}/leads/detail/123?foo=bar"))
        self.assertEqual("123", card_id("123"))
        self.assertEqual("", card_id("https://another.amocrm.ru/leads/detail/123"))

    def test_ambiguous_notes_do_not_open_an_editor(self):
        crm = FixtureCrm([self.target], [Note("10", "Долг: нет", 1), Note("20", "Долг: нет", 1)])
        card = crm.search(self.report, {}).cards[0]
        with self.assertRaises(CrmError):
            crm.prepare_debt(card, "Долг: нет")
        self.assertEqual([], crm.drafts)
