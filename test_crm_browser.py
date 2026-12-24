import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright

from crm_browser import AMO_URL, BrowserCrm, Card, CrmError, CrmHttpError, Note, card_id
from crm_order import roster_blocks
from payment_mode import PaymentMode
from payments import ClassPayments, DailyReport, Payment, SchoolPayments
from reconciliation import class_reconciliation, load_mappings, mapping_key, normalize, reconcile, save_mappings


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

    def pages(self, path, key, *, first_response=None, **params):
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
        item = self.leads.get(path.rsplit("/", 1)[-1])
        if item is None:
            raise CrmHttpError(404)
        return item

    def read_feed_lists(self, grade):
        messages = (self.feed,) if isinstance(self.feed, str) else self.feed
        return tuple(block for message in messages for block in roster_blocks(message, grade))

    def open_card(self, id_):
        self.navigate(f"/leads/detail/{id_}")
        return self

    def bring_to_front(self):
        pass

    def is_closed(self):
        return False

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

    def test_browser_recovers_with_separate_profile_and_reuses_it(self):
        crm = BrowserCrm(Path("profiles"))
        driver = Mock()
        context = Mock()
        page = Mock(url="about:blank")
        page.is_closed.return_value = False
        context.pages = [page]
        launch = driver.chromium.launch_persistent_context
        launch.side_effect = [
            BrowserError("profile is already in use"),
            BrowserError("Chromium distribution 'chrome' is not found"),
            context,
            context,
        ]

        with patch("crm_browser.sync_playwright") as playwright, patch("crm_browser.registered_browser", return_value=None):
            playwright.return_value.start.return_value = driver
            crm.open(dashboard=False)
            self.assertIs(crm.page, page)
            crm.close()
            crm.open(dashboard=False)
            crm.close()

        self.assertEqual(
            [Path(call.args[0]).name for call in launch.call_args_list],
            ["msedge", "chrome", "msedge-recovery", "msedge-recovery"],
        )

    def test_browser_uses_registered_chrome_when_channel_is_missing(self):
        crm = BrowserCrm(Path("profiles"))
        executable = Path("browser/chrome.exe")
        crm.driver = Mock()
        launch = crm.driver.chromium.launch_persistent_context
        launch.side_effect = [BrowserError("Chromium distribution 'chrome' is not found"), Mock()]
        with patch("crm_browser.registered_browser", return_value=executable) as registered:
            crm.start_browser_context("chrome", crm.profile / "chrome", None)
        registered.assert_called_once_with("chrome")
        self.assertEqual(launch.call_args.kwargs["executable_path"], executable)
        self.assertEqual(Path(launch.call_args.args[0]).name, "chrome")

    def test_browser_installs_fallback_when_edge_closes_and_chrome_is_missing(self):
        crm = BrowserCrm(Path("profiles"))
        driver = Mock()
        context = Mock()
        context.pages = [Mock(url="about:blank")]
        launch = driver.chromium.launch_persistent_context
        launch.side_effect = [
            BrowserError("Target page, context or browser has been closed"),
            BrowserError("Chromium distribution 'chrome' is not found"),
            BrowserError("Target page, context or browser has been closed"),
            context,
        ]
        driver.chromium.executable_path = "missing-chromium.exe"
        with (
            patch("crm_browser.sync_playwright") as playwright,
            patch("crm_browser.registered_browser", return_value=None),
            patch("crm_browser.Path.is_file", side_effect=[False, True]),
            patch.object(crm, "install_fallback_browser") as install,
        ):
            playwright.return_value.start.return_value = driver
            crm.open(dashboard=False)
            self.assertIs(crm.context, context)
            crm.close()

        install.assert_called_once_with(None)
        self.assertTrue(launch.call_args.kwargs["chromium_sandbox"])
        self.assertEqual(Path(launch.call_args.args[0]).name, "chromium")

    def test_exact_school_class_tag_and_pipeline(self):
        crm = FixtureCrm([self.target, lead(2, "НГ 2б 1101-сп1"), lead(3, "НГ 1б 11011-сп1"),
                          lead(4, "НГ 1б 1101-сп2", pipeline=8), lead(5, "НГ 1б 1101-сп3", tagged=False),
                          lead(6, "НГ 11б 1101-сп1"), lead(7, "1б 1101-сп1")])
        snapshot = crm.search(self.report, {})
        self.assertEqual(["1"], [card.id for card in snapshot.cards])
        self.assertEqual("/leads/detail/1", crm.navigated[-1])

    def test_vignette_search_checks_mode_and_pipeline_on_each_route(self):
        mode = PaymentMode.VIGNETTES
        report = replace(self.report, mode=mode)
        target = lead(2, "1б 1101-сп1", tagged=True)
        other_school = lead(3, "1б 1102-сп1", tagged=False)
        prefixed = lead(4, "НГ 1б 1101-сп1", tagged=False)
        wrong_pipeline = lead(5, "1б 1101-сп1", pipeline=8)
        crm = FixtureCrm((self.target, target, other_school, prefixed, wrong_pipeline))
        key = mapping_key(self.payment)
        snapshot = crm.search(report, {}, cached_deals={key: "1"})
        card, = snapshot.cards
        self.assertEqual(card.id, "2")
        self.assertEqual(snapshot.cache_updates, ((key, "2"),))
        self.assertEqual([card.id for card in crm.search(self.report, {}).cards], ["1"])
        for id_ in ("1", "4", "5"):
            with self.subTest(id=id_):
                with self.assertRaisesRegex(CrmError, "Виньетки"):
                    crm.read_card(id_, mode=mode)
        manual = crm.search(report, {key: "1"})
        self.assertEqual([card.id for card in manual.cards], ["2"])
        self.assertEqual([issue.deal_id for issue in manual.issues], ["1"])
        self.assertEqual(crm.read_card("3", mode=mode).id, "3")

        crm.leads["2"] = lead(2, "НГ 1б 1101-сп1")
        with self.assertRaisesRegex(CrmError, "Виньетки"):
            crm.prepare_debt(card, "Долг: нет", mode=mode)
        self.assertEqual(crm.drafts, [])

    def test_vignette_debt_reconciliation_credits_only_full_single_tariff(self):
        mode = PaymentMode.VIGNETTES
        card = Card("2", "Автосделка: 1б 1101", (Note("10", "1. Иванов Иван\n2. Сидорова Анна", 1),))
        first = replace(self.payment, amount=1290)
        second = replace(self.payment, name="Сидорова Анна", amount=1935, order_id="2")
        report = DailyReport(self.report.day, (SchoolPayments(first.school, (ClassPayments("1б", (first, second)),)),),
                             (), mode)
        crm = FixtureCrm((lead(2, "1б 1101", tagged=False),), notes=card.notes)
        snapshot = crm.search(report, {})
        comparison = reconcile(report, snapshot.as_crm())
        result = class_reconciliation(comparison.rows, mode=mode)
        self.assertEqual(result.credited, ("Иванов Иван",))
        self.assertEqual(result.debtors, ("Сидорова Анна",))
        self.assertTrue(crm.prepare_debt(snapshot.cards[0], result.clipboard_text, mode=mode).prepared)
        self.assertIn("Сидорова Анна", crm.drafts[0][1])

    def test_saved_id_skips_search_in_next_session_and_reads_current_notes(self):
        key = mapping_key(self.payment)
        first = FixtureCrm([self.target]).search(self.report, {})
        self.assertEqual(((key, "1"),), first.cache_updates)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "crm-deal-cache.json"
            save_mappings(path, dict(first.cache_updates))
            notes = [Note("10", "Список\n1. Иванов Иван", 1)]
            crm = FixtureCrm([self.target], notes)
            snapshot = crm.search(self.report, {}, cached_deals=load_mappings(path))
        self.assertEqual([], crm.school_queries)
        self.assertEqual(["/leads/detail/1"], crm.navigated)
        self.assertEqual((notes[0],), snapshot.cards[0].notes)
        self.assertEqual((), snapshot.cache_updates)

    def test_stale_id_falls_back_to_search(self):
        key = mapping_key(self.payment)
        for stale in (None, lead(1, "НГ 2б 1101-сп1"), lead(1, "НГ 1б 1101-сп1", tagged=False)):
            with self.subTest(stale=stale):
                replacement = lead(2, "НГ 1б 1101-сп2")
                crm = FixtureCrm([stale, replacement] if stale else [replacement])
                snapshot = crm.search(self.report, {}, cached_deals={key: "1"})
                self.assertEqual(["1101"], crm.school_queries)
                self.assertEqual(["2"], [card.id for card in snapshot.cards])
                self.assertEqual(((key, "2"),), snapshot.cache_updates)
                self.assertEqual((), snapshot.issues)

    def test_new_class_search_when_other_class_is_cached(self):
        payment = Payment(self.payment.school, "2", "б", "Петров Пётр", 1400, 1, "2")
        school = SchoolPayments(payment.school, (*self.report.schools[0].classes, ClassPayments("2б", (payment,))))
        report = DailyReport(self.report.day, (school,), ())
        crm = FixtureCrm([self.target, lead(2, "НГ 2б 1101-сп1"), lead(3, "НГ 1б 1101-сп2")],
                         [Note("10", "Долг\n1. Иванов Иван\n2. Петров Пётр", 1)])
        snapshot = crm.search(report, {}, cached_deals={mapping_key(self.payment): "1"})
        self.assertEqual(["1101"], crm.school_queries)
        self.assertEqual(["1", "2"], [card.id for card in snapshot.cards])
        self.assertEqual(((mapping_key(payment), "2"),), snapshot.cache_updates)

    def test_cached_branch_rechecked_for_each_payment_even_with_partial_search_results(self):
        class BranchCrm(FixtureCrm):
            def pages(self, path, key, **params):
                for item in super().pages(path, key, **params):
                    if key == "leads" and params.get("query") and item["id"] == 3:
                        continue
                    yield item

            def read_card(self, id_, **kwargs):
                names = {"1": "Иванов Иван\n2. Петров Сергей", "2": "Сидоров Олег",
                         "3": "Петров Миша\n2. Орлова Ксюша"}
                self.notes = [Note(id_, "Долг\n1. " + names[id_], 1)]
                return super().read_card(id_, **kwargs)

        school = "Гимназия"
        aliases = {normalize(school): "Под_Курс"}
        for names, expected in [(("Петров Михаил", "Орлова Ксения"), ["3", "3"]),
                                (("Иванов Иван", "Петров Михаил"), ["1", "3"])]:
            with self.subTest(names=names):
                payments = tuple(Payment(school, "1", "а", name, 1500, 1, str(i))
                                 for i, name in enumerate(names))
                group = ClassPayments("1 а", payments)
                report = replace(self.report, schools=(SchoolPayments(school, (group,)),))
                crm = BranchCrm([lead(i, f"НГ 1а Под_Курс-сп{i}") for i in range(1, 4)])
                key = mapping_key(payments[0])
                snapshot = crm.search(report, {}, aliases, cached_deals={key: "1"})
                self.assertEqual(["под_курс", None], crm.school_queries)
                self.assertEqual(((key, None),), snapshot.cache_updates)
                rows = reconcile(report, snapshot.as_crm(), school_aliases=aliases).rows
                self.assertEqual(expected, [row.deal.deal_id for row in rows])
                self.assertTrue(all(row.matched_name for row in rows))

    def test_refresh_discards_ambiguous_cache_and_manual_choice_takes_priority(self):
        key = mapping_key(self.payment)
        crm = FixtureCrm([self.target, lead(2, "НГ 1б 1101-сп2")])
        snapshot = crm.search(self.report, {}, cached_deals={key: "1"}, refresh=True)
        self.assertEqual(["1", "2"], [card.id for card in snapshot.cards])
        self.assertEqual(((key, None),), snapshot.cache_updates)
        crm.school_queries.clear()
        snapshot = crm.search(self.report, {key: "2"}, cached_deals={key: "1"}, refresh=True)
        self.assertEqual([], crm.school_queries)
        self.assertEqual(["2"], [card.id for card in snapshot.cards])
        self.assertEqual((), snapshot.cache_updates)

    def test_explicit_branch_in_payment_with_partial_school_search(self):
        class PartialCrm(FixtureCrm):
            def pages(self, path, key, **params):
                for item in super().pages(path, key, **params):
                    if key == "leads" and params.get("query") and item["id"] == 2:
                        continue
                    yield item

        school = "Школа Бородино"
        aliases = {normalize(school): "бородино"}
        groups = tuple(ClassPayments(f"3 {letter}", (
            Payment(school, "3", letter, "Иванов Иван", 1500, 1, letter),
        )) for letter in ("б", "б/2", "б/4"))
        report = replace(self.report, schools=(SchoolPayments(school, groups),))
        crm = PartialCrm([lead(i, f"НГ 3б Бородино-сп{i}") for i in (2, 3)],
                         [Note("10", "Долг: Иванов Иван", 1)])
        key = mapping_key(groups[1].payments[0])
        self.assertNotEqual(key, mapping_key(groups[0].payments[0]))
        snapshot = crm.search(report, {}, aliases, cached_deals={key: "3"})
        self.assertEqual(["бородино", None], crm.school_queries)
        rows = reconcile(report, snapshot.as_crm(), school_aliases=aliases).rows
        self.assertEqual([None, "2", None], [row.deal and row.deal.deal_id for row in rows])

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
        crm.school_queries.clear()
        snapshot = crm.search(self.report, {}, {self.payment.school.casefold(): "  "})
        self.assertEqual(["1101", None], crm.school_queries)
        self.assertEqual((), snapshot.cards)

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
        self.assertEqual(["щ_24"], parse_qs(urlsplit(crm.navigated[0]).query)["term"])
        self.assertEqual("1", reconcile(report, snapshot.as_crm(), school_aliases=aliases).rows[0].deal.deal_id)

    def test_scoped_mapping_preserves_other_branch_and_overrides_class(self):
        from reconciliation import scoped_keys
        other = replace(self.payment, order_id="other", name="Петров Пётр")
        repeat = replace(self.payment, order_id="repeat")
        group = ClassPayments("1б", (self.payment, repeat, other))
        report = replace(self.report, schools=(SchoolPayments(self.payment.school, (group,)),))
        order, person, entire = scoped_keys(self.payment)
        crm = FixtureCrm([self.target, lead(2, "НГ 1б 1101-сп2")])
        mappings = {order: "2", person: "1", entire: "2"}
        snapshot = crm.search(report, mappings).as_crm()
        result = reconcile(report, snapshot, mappings, require_saved_mapping=True)
        self.assertEqual([row.deal.deal_id for row in result.rows], ["2", "1", "2"])
        snapshot = crm.search(report, {order: "2"}, cached_deals={entire: "1"}).as_crm()
        self.assertEqual({deal.deal_id for deal in snapshot.deals}, {"1", "2"})
        result = reconcile(report, snapshot, {order: "2"}, require_saved_mapping=True)
        self.assertEqual(result.rows[0].deal.deal_id, "2")
        self.assertIsNone(result.rows[2].deal)

    def test_duplicates_require_choice_and_saved_mapping_does_not_fall_back(self):
        crm = FixtureCrm([self.target, lead(2, "НГ 1б 1101-сп2")])
        snapshot = crm.search(self.report, {}).as_crm()
        self.assertEqual("Несколько карточек класса", reconcile(self.report, snapshot).rows[0].status)
        mapping = {mapping_key(self.payment): "9"}
        self.assertEqual("Сохранённая карточка недоступна",
                         reconcile(self.report, snapshot, mapping, require_saved_mapping=True).rows[0].status)

    def test_missing_schools_use_one_paginated_pipeline_scan_with_retry(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        crm.pipeline_id = "7"
        alias_school = replace(self.report.schools[0], name="Новый учебный центр")
        report = replace(self.report, schools=(self.report.schools[0], alias_school))
        aliases = {normalize(alias_school.name): "Центр 10"}
        first = self.target
        second = lead(2, "НГ 1б центр 10-сп2")
        headers = []
        requests = []
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.context = browser.new_context()

            def serve(route):
                url = urlsplit(route.request.url)
                query = parse_qs(url.query)
                if url.path == "/api/v4/leads":
                    filters = query.get("filter[pipeline_id]", [])
                    term = query.get("query", [None])[0]
                    page = int(query["page"][0])
                    headers.append((term, page, filters))
                    requests.append(("lookup", term))
                    if term == "1101":
                        route.fulfill(json={"_embedded": {"leads": [first]}})
                    elif term:
                        route.fulfill(status=204)
                    elif page == 1:
                        route.fulfill(json={"_embedded": {"leads": [first, lead(3, "НГ 1б центр 10", pipeline=8)]},
                                            "_links": {"next": {"href": "/next"}}})
                    elif sum(term is None and page == 2 for term, page, _ in headers) == 1:
                        route.fulfill(status=503, headers={"Retry-After": "0"})
                    else:
                        route.fulfill(json={"_embedded": {"leads": [second, lead(4, "НГ 1б центр 10", tagged=False)]}})
                elif url.path in ("/api/v4/leads/1", "/api/v4/leads/2"):
                    requests.append(("read", url.path.rsplit("/", 1)[-1]))
                    route.fulfill(json=first if url.path.endswith("1") else second)
                elif url.path.startswith("/api/"):
                    route.fulfill(status=204)
                else:
                    route.fulfill(content_type="text/html",
                                  body='<main class="js-card-feed"><div class="feed-compose"></div></main>')

            crm.context.route("https://crm.test/**", serve)
            crm.page = crm.context.new_page()
            crm.navigate("/dashboard/")
            with crm.background_search(Event(), lambda: None):
                snapshot = crm.search(report, {}, aliases)

        self.assertEqual(["1", "2"], [card.id for card in snapshot.cards])
        self.assertEqual((), snapshot.issues)
        self.assertEqual([("1101", 1, ["7"]), ("центр 10", 1, ["7"]),
                          (None, 1, ["7"]), (None, 2, ["7"]), (None, 2, ["7"])], headers)
        self.assertEqual(requests[:3], [("lookup", "1101"), ("read", "1"), ("lookup", "центр 10")])
        self.assertEqual(requests.count(("read", "1")), 1)

    def test_existing_note_prefills_editor_without_saving(self):
        order = Note("10", "Список\n1. Иванов Иван\n2. Петров Пётр", 1)
        crm = FixtureCrm([self.target], [order, Note("20", "Долг:\n1. Иванов Иван\n2. Петров Пётр + ???\n3. ???", 1)])
        snapshot = crm.search(self.report, {})
        view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
        self.assertEqual(("Иванов Иван",), view.credited)
        with patch.object(crm, "bring_to_front", side_effect=BrowserError("Could not activate tab")) as focus:
            result = crm.prepare_debt(snapshot.cards[0], view.clipboard_text)
        focus.assert_called_once()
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

    def test_update_debt_saves_existing_note_or_creates_one_and_verifies_it(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        crm.pipeline_id = "7"
        notes_path = "/api/v4/leads/1/notes"
        order = "Список\n1. Иванов Иван"
        first_debt = "Долг:\n1. Иванов Иван"

        def note(id_, text):
            return {"id": id_, "entity_id": 1, "note_type": "common", "params": {"text": text}}

        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            for existing, ui_only, failure in (
                (False, False, None), (True, False, None), (False, True, None), (True, True, None),
                (False, False, "tasks"), (False, False, "confirmation"), (True, True, "confirmation"),
            ):
                with self.subTest(existing=existing, ui_only=ui_only, failure=failure), browser.new_context() as context:
                    notes = {10: note(10, order)}
                    if existing:
                        notes[20] = note(20, first_debt)
                    writes = []
                    task_failures = 0
                    confirmation_failures = 2 if failure == "confirmation" else 0
                    write_accepted = False

                    def respond(route):
                        nonlocal task_failures, confirmation_failures, write_accepted
                        request = route.request
                        path = urlsplit(request.url).path
                        if path == "/leads/detail/1":
                            route.fulfill(content_type="text/html; charset=utf-8", body="""
                                <main class="js-card-feed">
                                  <div class="feed-compose">Примечание:<br><textarea></textarea>
                                    <button onclick="saveNote(this, 0)">Добавить</button></div>
                                  <article class="feed-note" data-note-id="20">
                                    <span>Долг:<br>1. Иванов Иван</span>
                                    <button onclick="editNote(this)">Редактировать</button>
                                  </article>
                                </main>
                                <script>
                                  function editNote(button) {
                                    const textarea = document.createElement('textarea');
                                    textarea.value = button.previousElementSibling.innerText;
                                    button.replaceWith(textarea);
                                    textarea.previousElementSibling.remove();
                                    textarea.insertAdjacentHTML('afterend',
                                      '<button onclick="saveNote(this, 20)">Сохранить</button>');
                                  }
                                  async function saveNote(button, id) {
                                    const editor = button.previousElementSibling;
                                    await fetch('/fixture/save/' + id, {method: 'POST', body: editor.value});
                                    editor.remove();
                                  }
                                </script>
                            """)
                        elif path == "/api/v4/leads/1":
                            route.fulfill(json=lead(1, "НГ 1б 1101"))
                        elif path == "/api/v4/tasks":
                            if task_failures:
                                task_failures -= 1
                                route.fulfill(status=503)
                            else:
                                route.fulfill(json={"_embedded": {"tasks": []}})
                        elif request.method == "GET" and path == notes_path:
                            if write_accepted and confirmation_failures:
                                confirmation_failures -= 1
                                route.fulfill(status=503)
                            else:
                                route.fulfill(json={"_embedded": {"notes": list(notes.values())}})
                        elif path.startswith("/fixture/save/"):
                            writes.append(("UI", path))
                            id_ = int(path.rsplit("/", 1)[-1]) or 21
                            notes[id_] = note(id_, request.post_data)
                            write_accepted = True
                            route.fulfill(status=204)
                        else:
                            writes.append((request.method, path))
                            if ui_only:
                                route.fulfill(status=403)
                                return
                            payload = request.post_data_json
                            id_ = 21 if request.method == "POST" else int(path.rsplit("/", 1)[-1])
                            model = payload[0] if request.method == "POST" else payload
                            notes[id_] = {**model, "id": id_, "entity_id": 1}
                            write_accepted = True
                            route.fulfill(status=200, json={"_embedded": {"notes": [{"id": id_}]}})

                    context.route("https://crm.test/**", respond)
                    crm.page = context.new_page()
                    original = crm.read_card("1")
                    if failure == "tasks":
                        task_failures = 4
                        with self.assertRaisesRegex(CrmError, "Не удалось прочитать задачи сделки"):
                            crm.update_debt(original, "Долг: нет")
                        self.assertEqual([], writes)
                        task_failures = 2
                    result = crm.update_debt(original, "Долг: нет")
                    id_ = 20 if existing else 21
                    expected = [("PATCH", f"{notes_path}/20")] if existing else [("POST", notes_path)]
                    if ui_only:
                        expected.append(("UI", f"/fixture/save/{20 if existing else 0}"))
                    self.assertTrue(result.saved)
                    self.assertEqual(expected, writes)
                    self.assertEqual({10: note(10, order), id_: note(id_, "Долг: нет")}, notes)
                    self.assertEqual([(str(id_), "Долг: нет")], [(item.id, item.text) for item in result.card.debts])
                    self.assertTrue(crm.update_debt(result.card, "Долг: нет").saved)
                    self.assertEqual(expected, writes)
                    if not existing:
                        stale = crm.update_debt(original, first_debt)
                        self.assertFalse(stale.saved)
                        self.assertEqual(result.card, stale.card)
                        self.assertEqual(expected, writes)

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

    def test_open_card_accepts_committed_navigation_and_failed_focus(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.context = browser.new_context()
            crm.context.route("https://crm.test/leads/detail/1", lambda route: route.fulfill(
                content_type="text/html", body="<title>Карточка</title>",
            ))
            page = crm.context.new_page()
            crm.use_existing_page()
            with (
                patch.object(page, "goto", wraps=page.goto) as goto,
                patch.object(page, "bring_to_front", side_effect=BrowserError("Could not activate tab")) as focus,
            ):
                self.assertIs(crm.open_card("1", wait_until="commit"), page)
            goto.assert_called_once_with("https://crm.test/leads/detail/1", wait_until="commit")
            focus.assert_called_once()
            self.assertEqual("1", card_id(page.url, crm.origin))
            page.close()
            with self.assertRaises(BrowserError):
                crm.focus_tab(page)

    def test_background_read_uses_other_tab_and_known_deal_skips_api_validation(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.context = browser.new_context()
            crm.context.route("https://crm.test/**", lambda route: route.fulfill(
                content_type="text/html", body="<textarea data-oplati-draft></textarea>",
            ))
            viewer = crm.context.new_page()
            crm.use_existing_page()
            crm.navigate("/leads/detail/1")
            scanned = []
            with patch.object(crm, "matching_lead") as validate:
                with crm.background_search(Event(), lambda: scanned.append(crm.page)):
                    background = crm.page
                    self.assertIsNot(background, viewer)
                    self.assertIs(crm.show_known_card("2"), viewer)
                    self.assertIs(crm.page, background)
                    self.assertEqual(card_id(viewer.url, crm.origin), "2")
                    with patch.object(viewer, "goto", wraps=viewer.goto) as goto:
                        self.assertIs(crm.show_known_card("2"), viewer)
                        goto.assert_not_called()
                    viewer.locator("textarea").fill("Долг: нет")
                    crm.draft_pending = True
                    crm.navigate("/leads/detail/3")
                    with self.assertRaisesRegex(CrmError, "черновик"):
                        crm.show_known_card("4")
                    self.assertEqual(viewer.locator("textarea").input_value(), "Долг: нет")
                validate.assert_not_called()
            self.assertTrue(scanned)
            self.assertIs(crm.page, viewer)
            self.assertEqual(crm.context.pages, [viewer])

    def test_background_card_reads_lead_notes_and_tasks_in_parallel_and_paginates(self):
        crm = BrowserCrm(Path("unused"), origin="https://crm.test")
        crm.pipeline_id = "7"
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.context = browser.new_context()
            crm.context.route("https://crm.test/**", lambda route: route.fulfill(
                content_type="text/html", body='<main class="js-card-feed"><div class="feed-compose"></div></main>',
            ))
            crm.context.add_init_script("""
                window.requests = [];
                window.inFlight = window.peak = 0;
                window.fetch = async path => {
                    const url = new URL(path, location.origin);
                    requests.push(url.pathname + url.searchParams.get('page'));
                    const page = url.searchParams.get('page');
                    peak = Math.max(peak, ++inFlight);
                    await new Promise(resolve => setTimeout(resolve, 50));
                    --inFlight;
                    if (url.pathname === '/api/v4/leads/1')
                        return Response.json({id: 1, pipeline_id: 7, name: 'НГ 1б 1101',
                                              _embedded: {tags: [{name: 'НГ'}]}});
                    if (url.pathname.endsWith('/notes'))
                        return Response.json({_embedded: {notes: page === '1' ? [] : [
                            {id: 10, entity_id: 1, note_type: 'common', params: {text: 'Долг: нет'}}
                        ]}, _links: page === '1' ? {next: {href: '/next'}} : {}});
                    if (sessionStorage.getItem('failTasks')) throw new TypeError('connection lost');
                    return Response.json({_embedded: {tasks: []}});
                };
            """)
            crm.page = crm.context.new_page()
            baseline = crm.read_card("1")
            self.assertEqual(crm.page.evaluate("peak"), 1)
            with crm.background_search(Event(), lambda: None):
                optimized = crm.read_card("1")
                self.assertEqual(optimized, baseline)
                self.assertEqual(crm.page.evaluate("peak"), 3)
                self.assertCountEqual(crm.page.evaluate("requests"), [
                    "/api/v4/leads/1null", "/api/v4/leads/1/notes1", "/api/v4/tasks1", "/api/v4/leads/1/notes2",
                ])
                crm.page.evaluate("sessionStorage.setItem('failTasks', '1')")
                partial = crm.read_card("1")
                self.assertEqual(partial.notes, baseline.notes)
                self.assertIn("Не удалось прочитать задачи сделки", partial.source_error)

    def test_creates_separate_note_from_order_roster(self):
        order = "Сделать: Внести заказ в ФМ и добавить примечание со списком из ТГ в сделку.\n1. Иванов Иван"
        comment = Note("10", "Петров Пётр оплатил заказ", 1)
        tasks = (
            {"entity_id": 1, "entity_type": "leads", "is_completed": True, "text": order},
            {"entity_id": 2, "entity_type": "leads", "text": "Внести заказ\n1. Петров Пётр"},
            {"entity_id": 1, "entity_type": "leads", "text": "Позвонить Петрову"},
        )
        crm = FixtureCrm([self.target], [comment], tasks)
        snapshot = crm.search(self.report, {})
        view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
        self.assertEqual(("Иванов Иван",), view.order_people)
        result = crm.prepare_debt(snapshot.cards[0], view.clipboard_text)
        self.assertTrue(result.prepared)
        self.assertEqual([(None, "Долг: нет")], crm.drafts)
        self.assertEqual((), result.card.debts)
        self.assertEqual([comment], crm.notes)

    def test_reads_both_lists_for_every_pair_of_sources(self):
        order = "1. Иванов Иван\n2. Петров Пётр"
        debt = "ДОЛГ:\n1. Петров Пётр"
        sources = ("note", "task", "chat")
        for order_source in sources:
            for debt_source in sources:
                with self.subTest(order=order_source, debt=debt_source):
                    texts = {source: [] for source in sources}
                    texts[order_source].append(order)
                    texts[debt_source].append(debt)
                    notes = [Note(str(i), body, 1) for i, body in enumerate(texts["note"])]
                    tasks = [{"entity_id": 1, "entity_type": "leads", "result": {"text": body}}
                             for body in texts["task"]]
                    crm = FixtureCrm([self.target], notes, tasks, texts["chat"])
                    card = crm.read_card("1")
                    deal = card.as_deal()
                    self.assertEqual(("Иванов Иван", "Петров Пётр"), deal.order_people)
                    self.assertEqual(("Петров Пётр",), deal.people)
                    self.assertEqual("Долг", deal.source)
                    self.assertFalse(deal.list_issue or deal.order_issue)
                    self.assertTrue(crm.prepare_debt(card, "Долг: нет").prepared)
                    expected_id = card.debts[0].id if debt_source == "note" else None
                    self.assertEqual([(expected_id, "Долг: нет")], crm.drafts)

    def test_mixed_note_keeps_order_when_debt_draft_is_filled(self):
        text = "<ol><li>Иванов Иван</li><li>Петров Пётр</li></ol><b>Долг</b><ul><li>Петров Пётр</li></ul>"
        crm = FixtureCrm([self.target], [Note("10", text, 1)])
        card = crm.read_card("1")
        self.assertEqual(("Иванов Иван", "Петров Пётр"), card.as_deal().order_people)
        self.assertEqual(("Петров Пётр",), card.as_deal().people)
        self.assertTrue(crm.prepare_debt(card, "Долг: нет").prepared)
        self.assertEqual([(None, "Долг: нет")], crm.drafts)

    def test_updated_debt_note_supersedes_debt_in_chat(self):
        crm = FixtureCrm([self.target], [Note("10", "Долг: нет", 1)],
                         feed=("1. Иванов Иван", "Долг:\n1. Иванов Иван"))
        deal = crm.read_card("1").as_deal()
        self.assertEqual(("Иванов Иван",), deal.order_people)
        self.assertEqual((), deal.people)
        self.assertFalse(deal.list_issue)

    def test_reads_chat_paragraphs_and_older_messages_in_browser(self):
        crm = BrowserCrm(Path("unused"))
        with sync_playwright() as playwright, self.open_fixture_browser(playwright) as browser:
            crm.page = browser.new_page()
            crm.page.set_content("""
                <main class="js-card-feed">
                    <div class="feed-note-wrapper feed-note-wrapper-amojo">
                        <div class="feed-note__body">
                            <span class="feed-note__message_paragraph">Долг:</span>
                            <span class="feed-note__message_paragraph">1. Петров Пётр</span>
                        </div>
                    </div>
                    <div class="feed-note-wrapper feed-note-wrapper_system">
                        <div class="feed-note__body">1. Посторонний Текст</div>
                    </div>
                    <button class="js-feed-load-more" onclick="
                        this.insertAdjacentHTML('beforebegin', document.querySelector('template').innerHTML);
                        this.hidden = true;">
                        Загрузить ещё
                    </button>
                    <template>
                        <div class="feed-note-wrapper feed-note-wrapper-amojo">
                            <div class="feed-note__body">
                                <ol><li>Иванов Иван</li><li>Петров Пётр</li></ol>
                            </div>
                        </div>
                    </template>
                </main>
            """)
            blocks = crm.read_feed_lists("1б")
        self.assertEqual({"Долг\n1. Петров Пётр", "Список на заказ\n1. Иванов Иван\n2. Петров Пётр"}, blocks)

    def test_numbered_debt_in_task_result_inherits_heading(self):
        task = {"entity_id": 1, "entity_type": "leads", "text": "Долг:",
                "result": {"text": "1. Иванов Иван"}}
        crm = FixtureCrm([self.target], tasks=(task,), feed="1. Иванов Иван\n2. Петров Пётр")
        deal = crm.read_card("1").as_deal()
        self.assertEqual(("Иванов Иван",), deal.people)
        self.assertEqual(("Иванов Иван", "Петров Пётр"), deal.order_people)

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

    def test_payment_comment_does_not_conflict_with_class_roster(self):
        order = Note("10", "1б (3 чел)\n1.Иванов Иван (замазать синяк)\n"
                     "2.Петров Пётр\n3.Сидоров Антон + сестра", 1)
        comment = Note("11", "2.Петров Пётр - оплатил как 1б", 2)
        first_row_comment = Note("12", "1.Иванов Иван - оплата", 2)
        crm = FixtureCrm([self.target], [order, comment, first_row_comment])
        deal = crm.read_card("1").as_deal()
        self.assertEqual(("Иванов Иван (замазать синяк)", "Петров Пётр", "Сидоров Антон + сестра"),
                         deal.order_people)
        self.assertFalse(deal.order_issue)
        view = class_reconciliation(reconcile(self.report, crm.search(self.report, {}).as_crm()).rows)
        self.assertEqual(("Иванов Иван (замазать синяк)",), view.credited)
        self.assertEqual(("Петров Пётр", "Сидоров Антон + сестра"), view.debtors)

    def test_compact_first_number_keeps_student_in_task_roster(self):
        order = "1Сидорова Анна\n2.Иванов Иван\n3. Петров Пётр"
        task = {"entity_id": 1, "entity_type": "leads", "text": order}
        crm = FixtureCrm([self.target], tasks=(task,), feed=f"Внести заказ\n{order}")
        deal = crm.read_card("1").as_deal()
        self.assertEqual(("Сидорова Анна", "Иванов Иван", "Петров Пётр"), deal.order_people)
        view = class_reconciliation(reconcile(self.report, crm.search(self.report, {}).as_crm()).rows)
        self.assertEqual(("Иванов Иван",), view.credited)
        self.assertEqual(("Сидорова Анна", "Петров Пётр"), view.debtors)

    def test_mixed_numbering_in_order_task_is_used_when_no_debt_list_exists(self):
        order = ("Сделать: Внести заказ\n1 Б\n1 Иванов Иван\n2\tСидорова Анна\n"
                 "(3) Петров Пётр\n№4 — Смирнова Мария\n• 5) Васильев Антон\n"
                 "6:Кузнецова Ева\n7Котов Илья\n8 - Белов Фёдор")
        task = {"entity_id": 1, "entity_type": "leads", "text": order}
        crm = FixtureCrm([self.target], [Note("10", "Долг:", 1)], (task,))
        view = class_reconciliation(reconcile(self.report, crm.search(self.report, {}).as_crm()).rows)
        self.assertEqual(("Иванов Иван", "Сидорова Анна", "Петров Пётр", "Смирнова Мария",
                          "Васильев Антон", "Кузнецова Ева", "Котов Илья", "Белов Фёдор"), view.order_people)
        self.assertEqual(("Иванов Иван",), view.credited)
        self.assertEqual(view.order_people[1:], view.debtors)
        self.assertTrue(view.can_copy)

    def test_unpaid_first_student_is_kept_with_inline_heading_or_missing_number(self):
        for roster in (
            "1б (3) Сидорова Анна\nИванов Иван\nПетров Пётр",
            "1б (3)\nСидорова Анна\n2.Иванов Иван\n3. Петров Пётр",
            "1б (3) Сидорова Анна\n2.Иванов Иван\n3. Петров Пётр",
            "1б ( 3 ) Сидорова Анна 2) Иванов Иван 3) Петров Пётр",
        ):
            with self.subTest(roster=roster):
                crm = FixtureCrm([self.target], [Note("10", roster, 1)])
                snapshot = crm.search(self.report, {})
                view = class_reconciliation(reconcile(self.report, snapshot.as_crm()).rows)
                self.assertEqual(("Сидорова Анна", "Иванов Иван", "Петров Пётр"), view.order_people)
                self.assertEqual(("Иванов Иван",), view.credited)
                self.assertEqual(("Сидорова Анна", "Петров Пётр"), view.debtors)

    def test_class_roster_keeps_numbered_people_but_not_trailing_instruction(self):
        roster = ("1Б\n1.Иванов Иван\n2. Сидорова Анна + Сидорова Мария 3Д\n"
                  "3. Петров Пётр + учитель 4 класса (дедушка)\n"
                  "+ Фото учителя на сайт школы — убрать пятно")
        crm = FixtureCrm([self.target], [Note("10", roster, 1)],
                         tasks=({"entity_id": 1, "entity_type": "leads", "result": {"text": roster}},))
        deal = crm.read_card("1").as_deal()
        self.assertEqual(("Иванов Иван", "Сидорова Анна + Сидорова Мария 3Д",
                          "Петров Пётр + учитель 4 класса (дедушка)"), deal.order_people)
        self.assertIn("сохранено строк — 2", deal.order_issue)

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
