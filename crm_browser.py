from __future__ import annotations

import re
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.parse import urlencode, urlsplit

from playwright._impl._driver import compute_driver_executable
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, expect, sync_playwright

from crm_order import DEBT_HEADING, roster_blocks, task_lines, task_roster_blocks
from payment_mode import PaymentMode
from reconciliation import (
    DEAL_BRANCH, DEBT, NO_ORDER_LIST, CrmFile, Deal, DealIssue, payment_class, deal_branch, deal_key, has_new_year_prefix,
    normalize, payment_school_code, pick_lists, roster_key, scoped_keys, select_deal,
)


AMO_URL = "https://fmaniaamo.amocrm.ru"
PIPELINE = "Воронка (ФМ)"
CARD_PATH = re.compile(r"/leads/detail/(\d+)/?")
NOTE_EDITOR = 'textarea:visible, [contenteditable="true"]:visible'
NOTE_MODE = re.compile(r"^\s*Примечание[ \t]*(?:[:：]|\r?\n|$)", re.I)
NOTE_COMPOSER = ".feed-compose, .notes-wrapper .feed-compose__inner"
NOTE_EXPAND = re.compile(r"^показать полностью$", re.I)
NOTE_BOXES = ":is(.feed-note, .feed-note-item, .feed-note-wrapper, .feed-item, .feed-event, [data-note-id])"
FEED_TASKS = ".feed-note-wrapper-task"
FEED_MESSAGES = (
    ".feed-note-wrapper-amojo .feed-note__body, .feed-note-wrapper-chat .feed-note__body, "
    ".feed-note-wrapper-message .feed-note__body"
)


class CrmError(RuntimeError):
    pass


class CrmRefreshCancelled(RuntimeError):
    pass


class CrmModeMismatch(CrmError):
    pass


class CrmHttpError(CrmError):
    def __init__(self, status):
        self.status = status
        message = {
            401: "Сессия amoCRM недоступна. Проверьте вход в браузере.",
            403: "amoCRM отказала в доступе. Проверьте права на карточку и примечание.",
            404: "Карточка или примечание недоступны.",
            429: "amoCRM ограничила частоту запросов. Подождите и обновите сверку.",
        }.get(status, f"amoCRM вернула ошибку {status}.")
        super().__init__(message)


@dataclass(frozen=True)
class Note:
    id: str
    text: str
    updated_at: int


@dataclass(frozen=True)
class Card:
    id: str
    title: str
    notes: tuple[Note, ...]
    read_error: str = ""
    other_lists: tuple[str, ...] = ()
    source_error: str = ""

    @property
    def debts(self):
        grade = deal_key(self.title)[1]
        notes = []
        for note in self.notes:
            lines = task_lines(note.text)
            if lines and DEBT_HEADING.match(lines[0]):
                blocks = roster_blocks(note.text, grade)
                if not blocks or (len(blocks) == 1 and DEBT.match(blocks[0])):
                    notes.append(note)
        return tuple(notes)

    def as_deal(self):
        return self._parsed_deal

    @cached_property
    def _parsed_deal(self):
        code, grade = deal_key(self.title)
        blocks = (*self.other_lists, *(block for note in self.notes for block in roster_blocks(note.text, grade)))
        orders = list(dict.fromkeys(block for block in blocks if not DEBT.match(block)))
        # A standalone debt note is where the updated debt is saved after reconciliation.
        debt_notes = self.debts
        other_debts = list(dict.fromkeys(block for block in blocks if DEBT.match(block)))
        if debt_notes:
            debts = [block for note in debt_notes
                     for block in (roster_blocks(note.text, grade) or ("Долг",))]
            if debts == ["Долг"] and other_debts:
                debts = other_debts
            raw_debts = tuple(note.text for note in debt_notes)
        else:
            debts = other_debts
            raw_debts = tuple(debts)
        source, people, issue, roster, roster_issue = pick_lists(orders + debts, grade)
        if len(debt_notes) > 1:
            issue = "В карточке несколько примечаний «Долг»"
        if not orders:
            roster_issue = self.source_error or NO_ORDER_LIST
        elif not roster:
            roster_issue = "В сделке найдены разные списки на заказ"
        if source != "Долг" and len(debt_notes) <= 1:
            issue = roster_issue or self.source_error
        elif self.source_error and not roster_issue:
            roster_issue = self.source_error
        issue = self.read_error or issue
        return Deal(self.id, self.title, code, grade, source, people, issue, roster,
                    roster_issue, raw_debts)


@dataclass(frozen=True)
class CrmSnapshot:
    cards: tuple[Card, ...]
    issues: tuple[DealIssue, ...] = ()
    cache_updates: tuple[tuple[str, str | None], ...] = ()

    def as_crm(self):
        return CrmFile(tuple(card.as_deal() for card in self.cards), self.issues)

    def with_card(self, card):
        return CrmSnapshot(tuple(old for old in self.cards if old.id != card.id) + (card,),
                           self.issues)


@dataclass(frozen=True)
class DraftResult:
    card: Card
    message: str
    prepared: bool


@dataclass(frozen=True)
class DebtUpdate:
    card: Card
    message: str
    saved: bool = False


def card_id(value: str, origin: str = AMO_URL) -> str:
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        return value
    parsed = urlsplit(value)
    match = CARD_PATH.fullmatch(parsed.path)
    if match and (parsed.scheme, parsed.netloc) == (urlsplit(origin).scheme, urlsplit(origin).netloc):
        return match[1]
    return ""


def registered_browser(channel):
    if sys.platform != "win32":
        return None

    import winreg

    filename = {"msedge": "msedge.exe", "chrome": "chrome.exe"}[channel]
    key_path = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{filename}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key_path, access=winreg.KEY_READ | view) as key:
                    value, kind = winreg.QueryValueEx(key, "")
                if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                    continue
                path = Path(winreg.ExpandEnvironmentStrings(value.strip().strip('"')))
                if path.is_absolute() and path.name.casefold() == filename and path.is_file():
                    return path
            except OSError:
                continue
    return None


class BrowserCrm:
    """Keep Playwright and its persistent profile on one worker thread."""

    def __init__(self, profile: Path, origin: str = AMO_URL, *, startup_status=None):
        self.profile = profile
        self.origin = origin
        self.stop = Event()
        self.driver = None
        self.context = None
        self.page = None
        self.pipeline_id = ""
        self.draft_pending = False
        self._scan_page = self._view_page = None
        self._scan_cancel = self._scan_checkpoint = None
        self._opened_view = None
        self._browser_profile = None
        self.startup_status = startup_status

    def close(self):
        try:
            if self.context is not None:
                self.context.close()
        except BrowserError:
            # The user may have closed the browser window before shutdown.
            pass
        finally:
            if self.driver is not None:
                self.driver.stop()
            self.page = self.context = self.driver = None
            self.pipeline_id = ""
            self.draft_pending = False
            self._opened_view = None

    def check_stop(self):
        if self.stop.is_set():
            raise CrmError("Операция amoCRM остановлена.")
        if self._scan_page is not None and self.page is self._scan_page:
            self._scan_checkpoint()
            if self._scan_cancel.is_set():
                raise CrmRefreshCancelled()

    @contextmanager
    def background_search(self, cancel, checkpoint):
        # Playwright pages share a session and stay on the same worker thread.
        if self.context is None:
            yield
            return
        self._view_page = self.page
        self._scan_cancel, self._scan_checkpoint = cancel, checkpoint
        try:
            self.page = self._scan_page = self.context.new_page()
            self.configure_page(self.page)
            if not self._view_page.is_closed():
                self.focus_tab(self._view_page)
            self.navigate("/dashboard/", wait_until="commit")
            yield
        finally:
            page = self._scan_page
            self.page, self._view_page, self._scan_page = self._view_page, None, None
            self._scan_cancel = self._scan_checkpoint = None
            if page is not None:
                try:
                    page.close()
                except BrowserError:
                    pass

    def show_known_card(self, id_):
        if self._scan_page is None:
            return self.show_card_in_view(id_)
        self.page = self._view_page
        try:
            if self.page is None or self.page.is_closed():
                self.page = self.context.new_page()
                self.configure_page(self.page)
                self.draft_pending = False
            return self.show_card_in_view(id_)
        finally:
            self._view_page, self.page = self.page, self._scan_page

    def show_card_in_view(self, id_):
        page = self.page
        if (self._opened_view == (page, id_) and not page.is_closed()
                and card_id(page.url, self.origin) == id_):
            self.focus_tab(page)
            return page
        self._opened_view = None
        page = self.open_card(id_, wait_until="commit")
        self._opened_view = page, id_
        return page

    def open(self, *, dashboard=True, keep_view=False, startup_cancel=None):
        self.check_stop()
        if self.context is not None and (self.page is None or self.page.is_closed()):
            try:
                self.use_existing_page()
            except BrowserError:
                self.close()
        if self.page is None or self.page.is_closed():
            self.close()
            self.launch_browser(startup_cancel)
        if not dashboard or (keep_view and self.page.url.startswith(self.origin + "/")):
            return
        try:
            self.navigate("/dashboard/", wait_until="commit" if keep_view else "domcontentloaded")
        except CrmHttpError as error:
            if error.status not in (401, 403):
                raise
            # amoCRM serves the sign-in form along with an unauthorized status.

    def launch_browser(self, cancel=None):
        channels = {"msedge": "Edge", "chrome": "Chrome"}
        profiles = [(channel, self.profile / channel) for channel in channels]
        profiles.extend((channel, self.profile / f"{channel}-recovery") for channel in channels)
        channels["chromium"] = "резервный браузер"
        profiles.append(("chromium", self.profile / "chromium"))
        if self._browser_profile in profiles:
            profiles.remove(self._browser_profile)
            profiles.insert(0, self._browser_profile)

        try:
            self.driver = sync_playwright().start()
        except (BrowserError, OSError) as error:
            raise CrmError("Не удалось запустить компонент браузера «Оплати». Переустановите приложение.") from error

        missing = set()
        failures = {}
        try:
            for channel, profile in profiles:
                self.check_stop()
                if cancel is not None and cancel.is_set():
                    raise CrmRefreshCancelled()
                if channel in missing:
                    continue
                try:
                    self.context = self.start_browser_context(channel, profile, cancel)
                    self.use_existing_page()
                except (BrowserError, OSError, subprocess.SubprocessError) as error:
                    if self.context is not None:
                        try:
                            self.context.close()
                        except BrowserError:
                            pass
                        self.context = self.page = None
                    message = str(error).casefold()
                    if channel == "chromium" and isinstance(error, subprocess.SubprocessError):
                        failures[channel] = "не удалось скачать"
                    elif self.browser_missing(error):
                        missing.add(channel)
                        failures[channel] = "не найден"
                    elif isinstance(error, BrowserTimeout):
                        failures[channel] = "превышено время запуска"
                    elif isinstance(error, PermissionError) or "access is denied" in message or "permission denied" in message:
                        failures[channel] = "нет доступа"
                    else:
                        failures[channel] = "закрылся или не ответил при запуске"
                    continue
                self._browser_profile = channel, profile
                return

            details = ", ".join(f"{name} — {failures[channel]}" for channel, name in channels.items())
            raise CrmError(f"Не удалось открыть браузер ({details}).")
        except Exception:
            self.close()
            raise

    def start_browser_context(self, channel, profile, cancel):
        launch = self.driver.chromium.launch_persistent_context
        options = dict(headless=False, no_viewport=True, timeout=15000)
        if channel == "chromium":
            executable = Path(self.driver.chromium.executable_path)
            if not executable.is_file():
                self.install_fallback_browser(cancel)
                if not executable.is_file():
                    raise BrowserError("Executable doesn't exist after installation")
            return launch(str(profile), chromium_sandbox=True, **options)
        try:
            return launch(str(profile), channel=channel, **options)
        except BrowserError as error:
            if not self.browser_missing(error):
                raise
            executable = registered_browser(channel)
            if executable is None:
                raise
            return launch(str(profile), channel=channel, executable_path=executable, **options)

    def install_fallback_browser(self, cancel):
        if self.startup_status is not None:
            self.startup_status("Скачиваем резервный браузер для amoCRM…")
        command = [*compute_driver_executable(), "install", "--no-shell", "chromium"]
        deadline = monotonic() + 180
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as installer:
            try:
                while True:
                    self.check_stop()
                    if cancel is not None and cancel.is_set():
                        raise CrmRefreshCancelled()
                    try:
                        status = installer.wait(timeout=min(0.25, max(0, deadline - monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if monotonic() >= deadline:
                            raise
                if status:
                    raise subprocess.CalledProcessError(status, command)
            finally:
                if installer.poll() is None:
                    installer.kill()

    @staticmethod
    def browser_missing(error):
        message = str(error).casefold()
        return "executable doesn't exist" in message or ("distribution" in message and "is not found" in message)

    def use_existing_page(self):
        pages = self.context.pages
        self.page = next((page for page in reversed(pages) if page.url.startswith(self.origin + "/")), None)
        if self.page is None:
            self.page = pages[-1] if pages else self.context.new_page()
        self.configure_page(self.page)

    @staticmethod
    def configure_page(page):
        page.set_default_timeout(8000)
        page.set_default_navigation_timeout(8000)

    def ensure_no_draft(self):
        if not self.draft_pending:
            return
        if self.page is None or self.page.is_closed():
            self.draft_pending = False
            return
        editor = self.page.locator("[data-oplati-draft]:visible")
        if editor.count() and editor.evaluate("(element) => (element.value ?? element.innerText).trim()"):
            self.focus_tab(self.page)
            raise CrmError("Сохраните или закройте открытый черновик «Долг» в amoCRM.")
        self.draft_pending = False

    def navigate(self, path, *, wait_until="domcontentloaded"):
        self.check_stop()
        if self.page is None or self.page.is_closed():
            raise CrmError("Окно amoCRM закрыто. Нажмите «Подключить amoCRM…».")
        if self.page is not self._scan_page:
            self.ensure_no_draft()
        response = self.page.goto(self.origin + path, wait_until=wait_until)
        if response and response.status >= 400:
            raise CrmHttpError(response.status)

    def request(self, path):
        return self.response_data(self.request_many((path,))[0])

    def request_many(self, paths):
        self.check_stop()
        if self.page is None or self.page.is_closed():
            raise CrmError("Окно amoCRM закрыто. Подключитесь снова.")
        page_url = urlsplit(self.page.url)
        origin_url = urlsplit(self.origin)
        if (page_url.scheme, page_url.netloc) != (origin_url.scheme, origin_url.netloc):
            raise CrmError("Войдите в рабочий аккаунт amoCRM в открытом браузере.")

        def fetch(batch):
            self.check_stop()
            return self.page.evaluate("""async (paths) => {
            const headers = {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'};
            return Promise.all(paths.map(async path => {
                try {
                    const response = await fetch(path, {headers, credentials: 'same-origin', cache: 'no-store',
                        signal: AbortSignal.timeout(12000)});
                    if (response.status === 204) return [204, null];
                    const contentType = response.headers.get('Content-Type') || '';
                    const retryAfter = response.headers.get('Retry-After');
                    const seconds = retryAfter && (/^[0-9]+$/.test(retryAfter)
                        ? Number(retryAfter) : Math.max(0, (Date.parse(retryAfter) - Date.now()) / 1000));
                    const data = response.ok && contentType.includes('json') ? await response.json() : null;
                    return [response.status, data, seconds];
                } catch {
                    return [null, null];
                }
            }));
        }""", batch)

        results = fetch(paths)
        delays = {}
        for index, (status, _, *retry_after) in enumerate(results):
            delay = retry_after[0] if retry_after and retry_after[0] is not None else 0
            if status in (None, 408, 429, 500, 502, 503, 504) and 0 <= delay <= 2:
                delays[index] = delay
        if delays:
            cancel = self._scan_cancel if self._scan_page is self.page else self.stop
            cancel.wait(max(0.75, *delays.values()))
            for index, result in zip(delays, fetch([paths[index] for index in delays])):
                results[index] = result
        return [result[:2] for result in results]

    @staticmethod
    def response_data(result):
        status, data = result
        if status is None:
            raise CrmError("Не удалось получить ответ amoCRM. Повторите обновление.")
        if status >= 400:
            raise CrmHttpError(status)
        if status != 204 and not isinstance(data, dict):
            raise CrmError("Нет доступа к данным через браузерную сессию. Проверьте вход в amoCRM.")
        return data

    @staticmethod
    def page_path(path, page_number, params):
        query = urlencode({**params, "page": page_number, "limit": 250})
        return f"{path}?{query}"

    def pages(self, path, key, *, first_response=None, **params):
        page_number = 1
        while True:
            if page_number == 1 and first_response is not None:
                self.check_stop()
                data = self.response_data(first_response)
            else:
                data = self.request(self.page_path(path, page_number, params))
            if data is None:
                return
            embedded = data.get("_embedded", {}).get(key)
            if not isinstance(embedded, list):
                raise CrmError("amoCRM вернула неполный список. Обновите сверку.")
            yield from embedded
            if not data.get("_links", {}).get("next"):
                return
            page_number += 1

    def ensure_pipeline(self):
        if not self.pipeline_id:
            result = self.request("/api/v4/leads/pipelines")
            pipelines = (result or {}).get("_embedded", {}).get("pipelines", ())
            matches = [str(pipe["id"]) for pipe in pipelines if normalize(pipe["name"]) == normalize(PIPELINE)]
            if len(matches) != 1:
                raise CrmError(f"В аккаунте не удалось однозначно найти «{PIPELINE}».")
            self.pipeline_id = matches[0]

    def open_pipeline(self):
        self.ensure_pipeline()
        self.navigate(f"/leads/list/pipeline/{self.pipeline_id}")

    def allowed(self, lead, mode=PaymentMode.NEW_YEAR):
        if not lead or str(lead.get("pipeline_id")) != self.pipeline_id:
            return False
        title = lead.get("name")
        if not isinstance(title, str) or not normalize(title):
            return False
        prefix = has_new_year_prefix(title)
        if mode is PaymentMode.VIGNETTES:
            return not prefix
        tags = (lead.get("_embedded") or {}).get("tags") or ()
        return prefix and any(normalize(tag.get("name")) == "нг" for tag in tags)

    def matching_lead(self, id_, mode):
        lead = self.request(f"/api/v4/leads/{id_}")
        return self.validate_lead(lead, id_, mode)

    def validate_lead(self, lead, id_, mode):
        if self.allowed(lead, mode) and str(lead.get("id")) == id_:
            return lead
        rule = ("без префикса «НГ»" if mode is PaymentMode.VIGNETTES else "с префиксом и тегом «НГ»")
        raise CrmModeMismatch(f"Для режима «{mode.label}» нужна сделка в Воронке (ФМ) {rule}.")

    def read_card(self, id_, *, opened=False, mode=PaymentMode.NEW_YEAR):
        scanning = self._scan_page is not None and self.page is self._scan_page
        if not self.pipeline_id:
            self.open_pipeline()
            opened = False
        if not opened:
            if scanning:
                self.navigate(f"/leads/detail/{id_}", wait_until="commit")
            else:
                self.navigate(f"/leads/detail/{id_}")
        if card_id(self.page.url, self.origin) != id_:
            raise CrmError("amoCRM не открыла выбранную карточку.")
        notes_path = f"/api/v4/leads/{id_}/notes"
        tasks_path = "/api/v4/tasks"
        task_filters = {"filter[entity_type]": "leads", "filter[entity_id]": id_}
        notes_page = task_page = None
        if scanning:
            lead_response, notes_page, task_page = self.request_many((
                f"/api/v4/leads/{id_}",
                self.page_path(notes_path, 1, {}),
                self.page_path(tasks_path, 1, task_filters),
            ))
            lead = self.validate_lead(self.response_data(lead_response), id_, mode)
        else:
            lead = self.matching_lead(id_, mode)
        notes = self.read_notes(id_, first_response=notes_page)
        grade = deal_key(lead["name"])[1]
        tasks = self.pages(tasks_path, "tasks", first_response=task_page, **task_filters)
        lists, source_error = self.read_other_lists(id_, grade, tasks)
        return Card(id_, lead["name"], notes, other_lists=lists, source_error=source_error)

    def read_notes(self, id_, *, first_response=None):
        notes_path = f"/api/v4/leads/{id_}/notes"
        notes = {}
        for data in self.pages(notes_path, "notes", first_response=first_response):
            if str(data.get("entity_id")) != id_:
                raise CrmError("amoCRM вернула примечание другой карточки.")
            if data.get("note_type") == "common":
                text = (data.get("params") or {}).get("text")
                if not isinstance(text, str) or data.get("id") is None:
                    raise CrmError("Не удалось полностью прочитать текстовое примечание.")
                note = Note(str(data["id"]), text.replace("\r\n", "\n"), data.get("updated_at", 0))
                if note.id in notes and notes[note.id] != note:
                    raise CrmError("Лента карточки изменилась во время чтения. Обновите сверку.")
                notes[note.id] = note
        return tuple(sorted(notes.values(), key=lambda note: note.id))

    def read_other_lists(self, id_, grade, tasks):
        lists = set()
        errors = []
        try:
            for task in tasks:
                if str(task.get("entity_id")) != id_ or task.get("entity_type") != "leads":
                    continue
                result = task.get("result")
                result_text = result.get("text") if isinstance(result, dict) else ""
                lists.update(task_roster_blocks(task.get("text"), result_text, grade))
        except CrmError as error:
            errors.append(f"Не удалось прочитать задачи сделки. {error}")
        try:
            lists.update(self.read_feed_lists(grade))
        except (BrowserError, CrmError):
            errors.append("Не удалось полностью прочитать историю сделки.")
        return tuple(sorted(lists)), " ".join(errors)

    def read_feed_lists(self, grade):
        feed = self.page.locator(".js-card-feed, .card-holder__feed").first
        feed.locator(".feed-compose, .feed-note-wrapper").first.wait_for(state="attached", timeout=5000)
        lists = set()
        seen_tasks = set()
        seen_messages = set()
        load_more = feed.locator(".js-feed-load-more:visible").first
        while True:
            self.check_stop()
            tasks, messages, count = feed.evaluate("""(feed, [taskSelector, messageSelector]) => {
                const tasks = Array.from(feed.querySelectorAll(taskSelector), task => {
                    const description = task.querySelector('.feed-note__task-text');
                    const result = task.querySelector('.feed-note__task-result');
                    return description || result
                        ? [description?.innerHTML || '', result?.innerHTML || '']
                        : [task.querySelector('.feed-note__body')?.innerHTML || '', ''];
                });
                const messages = [...feed.querySelectorAll(messageSelector)]
                    .filter(element => element.getClientRects().length)
                    .map(element => {
                        const paragraphs = [...element.querySelectorAll('.feed-note__message_paragraph')];
                        return paragraphs.length ? paragraphs.map(p => p.innerHTML).join('<br>') : element.innerHTML;
                    });
                return [tasks, messages, feed.querySelectorAll('.feed-note-wrapper').length];
            }""", (FEED_TASKS, FEED_MESSAGES))
            for description, result in map(tuple, tasks):
                if (description, result) not in seen_tasks:
                    seen_tasks.add((description, result))
                    lists.update(task_roster_blocks(description, result, grade))
            for message in messages:
                if message not in seen_messages:
                    seen_messages.add(message)
                    lists.update(roster_blocks(message, grade))
            if not load_more.count():
                return lists
            load_more.click(timeout=5000)
            self.page.wait_for_function("""count => {
                const feed = document.querySelector('.js-card-feed, .card-holder__feed');
                return feed.querySelectorAll('.feed-note-wrapper').length > count ||
                    ![...feed.querySelectorAll('.js-feed-load-more, .js-feed-loader')]
                        .some(element => element.getClientRects().length);
            }""", arg=count, timeout=5000)

    def search(self, report, mappings, school_aliases=None, *, cached_deals=None, refresh=False, progress=None):
        self.ensure_pipeline()
        mode = report.mode
        cached_deals = cached_deals or {}
        headers = {}
        cards = {}
        read_cards = {}
        errors = {}
        invalid_cards = set()
        manual_ids = set()
        cache_updates = {}
        searches = []
        missing_schools = set()

        def read(id_):
            if id_ not in read_cards and id_ not in errors:
                self.check_stop()
                if progress is not None:
                    progress(f"Читаем карточку amoCRM № {len(read_cards) + len(errors) + 1}…")
                try:
                    read_cards[id_] = self.read_card(id_, mode=mode)
                except (CrmError, BrowserError) as error:
                    if self.page is None or self.page.is_closed():
                        raise
                    errors[id_] = (str(error) if isinstance(error, CrmError)
                                   else "Не удалось загрузить сделку. Повторите обновление amoCRM.")
                    if isinstance(error, CrmModeMismatch):
                        invalid_cards.add(id_)
            return read_cards.get(id_)

        for index, school in enumerate(report.schools, start=1):
            self.check_stop()
            school_code = payment_school_code(school.name, school_aliases)
            pending = {}
            recheck = {}
            for group in school.classes:
                grade, branch = payment_class(group.label)
                key = roster_key(school.name, group.label)
                scoped = {mappings[k] for payment in group.payments
                          for k in scoped_keys(payment)[:2] if k in mappings} if mappings else set()
                for id_ in sorted(scoped):
                    manual_ids.add(id_)
                    if card := read(id_):
                        cards[card.id] = card
                manual_id = mappings.get(key)
                if manual_id:
                    manual_ids.add(manual_id)
                    if card := read(manual_id):
                        cards[card.id] = card
                        continue
                if not school_code or not grade:
                    continue
                if not scoped and not manual_id and not refresh and (id_ := cached_deals.get(key)):
                    card = read(id_) if re.fullmatch(r"[0-9]+", id_) else None
                    if (card and deal_key(card.title, school_code) == (school_code, grade)
                            and (not branch or deal_branch(card.title) == branch)):
                        # The class key is shared by all branches. A surname alone
                        # cannot rule out a better match in another building.
                        deal = card.as_deal()
                        if all(select_deal(p, (deal,), allow_surname=False) for p in group.payments):
                            cards[card.id] = card
                            continue
                        recheck[grade] = card.id
                pending.setdefault(grade, []).append((key, manual_id, branch))
            if not pending:
                continue
            if progress is not None:
                progress(f"Ищем сделки · школа {index} из {len(report.schools)}…")
            if self._scan_page is None:
                query = urlencode({"skip_filter": "Y", "term": school_code})
                self.navigate(f"/leads/list/pipeline/{self.pipeline_id}?{query}")
            grades = set(pending)
            found = self.find_school_leads(school_code, grades, school_code, headers, mode)
            # The CRM search can tokenize a short code at the separator.
            if grades - found.keys() and (number := re.fullmatch(r"[^\W\d_]+[_-](\d+)", school_code)):
                for grade, ids in self.find_school_leads(school_code, grades, number[1], headers, mode).items():
                    found.setdefault(grade, set()).update(ids)
            # Keep the verified title even if the CRM text index omits this branch.
            for grade, id_ in recheck.items():
                found.setdefault(grade, set()).add(id_)
            searches.append((school_code, pending, found))
            if grades - found.keys():
                missing_schools.add(school_code)
            # Start reading the matches now. The fallback can still add candidates
            # before we decide whether a class has a unique match.
            for id_ in sorted(set().union(*found.values())):
                read(id_)
            # The index may return only some branches, even on a manual refresh.
            for group in school.classes:
                grade, branch = payment_class(group.label)
                if grade not in pending:
                    continue
                ids = found.get(grade, ())
                if branch:
                    if not any(i in read_cards and deal_branch(read_cards[i].title) == branch for i in ids):
                        missing_schools.add(school_code)
                    continue
                deals = tuple(read_cards[i].as_deal() for i in ids if i in read_cards)
                if grade not in recheck and not any(
                    (d.people or d.order_people) and DEAL_BRANCH.search(d.title) for d in deals
                ):
                    continue
                if any(not select_deal(p, deals, allow_surname=False) for p in group.payments):
                    missing_schools.add(school_code)
                    break

        if missing_schools and progress is not None:
            progress("Ищем оставшиеся сделки по всей воронке…")
        fallback = self.pipeline_school_leads(missing_schools, mode) if missing_schools else {}
        for school_code, pending, found in searches:
            self.check_stop()
            for grade, groups in pending.items():
                candidates = fallback.get((school_code, grade), {})
                headers.update(candidates)
                ids = found.get(grade, set()) | candidates.keys()
                for id_ in sorted(ids):
                    card = read(id_)
                    if id_ not in invalid_cards:
                        cards[id_] = card if card else Card(id_, headers[id_], (), errors[id_])
                unique = read_cards.get(next(iter(ids))) if len(ids) == 1 else None
                if unique and deal_key(unique.title, school_code) != (school_code, grade):
                    unique = None
                for key, manual_id, branch in groups:
                    match = unique if unique and (not branch or deal_branch(unique.title) == branch) else None
                    if not manual_id and (match or key in cached_deals):
                        cache_updates[key] = match.id if match else None

        issues = tuple(DealIssue(id_, headers.get(id_, ""), errors[id_])
                       for id_ in sorted((headers.keys() | manual_ids) & errors.keys()))
        return CrmSnapshot(tuple(cards[id_] for id_ in sorted(cards)), issues, tuple(cache_updates.items()))

    def pipeline_school_leads(self, school_codes, mode):
        # Multiword aliases share the same last token as the deal title.
        by_suffix = {}
        for code in school_codes:
            by_suffix.setdefault(code.split()[-1], []).append(code)
        found = {}
        filters = {"filter[pipeline_id]": self.pipeline_id, "order[id]": "asc"}
        for lead in self.pages("/api/v4/leads", "leads", **filters):
            if not self.allowed(lead, mode):
                continue
            title = lead["name"]
            suffix, _ = deal_key(title)
            for code in by_suffix.get(suffix, ()):
                _, grade = deal_key(title, code)
                if grade:
                    found.setdefault((code, grade), {})[str(lead["id"])] = title
        return found

    def find_school_leads(self, school_code, grades, query, headers, mode):
        found = {}
        for lead in self.pages("/api/v4/leads", "leads", query=query, **{"filter[pipeline_id]": self.pipeline_id}):
            if not self.allowed(lead, mode):
                continue
            code, grade = deal_key(lead["name"], school_code)
            if code == school_code and grade in grades:
                id_ = str(lead["id"])
                headers[id_] = lead["name"]
                found.setdefault(grade, set()).add(id_)
        return found

    @staticmethod
    def focus_tab(tab):
        try:
            tab.bring_to_front()
        except BrowserError:
            # Bringing a live tab forward is optional once the requested action succeeded.
            if tab.is_closed():
                raise

    def open_card(self, id_, *, wait_until="domcontentloaded"):
        self.check_stop()
        if not re.fullmatch(r"[0-9]+", id_):
            raise CrmError("Некорректный ID сделки.")
        if self.page is None or self.page.is_closed():
            self.open(dashboard=False)
        if not self.draft_pending or card_id(self.page.url, self.origin) != id_:
            self.navigate(f"/leads/detail/{id_}", wait_until=wait_until)
        if card_id(self.page.url, self.origin) != id_:
            raise CrmError("amoCRM не открыла выбранную карточку.")
        self.focus_tab(self.page)
        return self.page

    def prepare_debt(self, original, text, *, mode=PaymentMode.NEW_YEAR, tab=None):
        if tab is None:
            tab = self.open_card(original.id)
        self.ensure_no_draft()
        current = self.read_card_for_debt(original, mode)
        if current != original:
            return DraftResult(current, "Карточка изменилась. Проверьте новый список перед заполнением.", False)
        if len(current.debts) > 1:
            raise CrmError("В карточке несколько примечаний «Долг». Выберите нужное в браузере.")
        self.fill_debt_editor(tab, current, text)
        self.focus_tab(tab)
        return DraftResult(current, "Черновик заполнен. Проверьте его и сохраните в браузере.", True)

    def fill_debt_editor(self, tab, current, text):
        editor = self.edit_note(tab, current.debts[0]) if current.debts else self.new_note_editor(tab)
        self.check_stop()
        if card_id(tab.url, self.origin) != current.id:
            raise CrmError("Открыта другая карточка. Черновик не заполнен.")
        editor.fill(text)
        self.draft_pending = True
        actual = editor.evaluate("""(element) => {
            element.setAttribute('data-oplati-draft', '');
            return element.value ?? element.innerText;
        }""")
        if actual.replace("\r\n", "\n").strip() != text.strip():
            raise CrmError("Проверьте текст в открытом редакторе amoCRM перед сохранением.")

    def update_debt(self, original, text, *, mode=PaymentMode.NEW_YEAR):
        tab = self.open_card(original.id)
        self.ensure_no_draft()
        current = self.read_card_for_debt(original, mode)
        if current.debts != original.debts or current.as_deal() != original.as_deal():
            return DebtUpdate(current, "Данные сделки изменились. Обновите amoCRM и проверьте список должников.")
        if len(current.debts) > 1:
            raise CrmError("В сделке несколько примечаний «Долг». Выберите нужное в браузере.")
        note = next(iter(current.debts), None)
        if note and note.text.strip() == text.strip():
            return DebtUpdate(current, "Примечание «Долг» уже содержит этот список.", saved=True)

        status = self.send_debt_note(tab, current.id, note, text)
        if status == 0:
            raise CrmError("Открыта другая карточка. Вернитесь к выбранной сделке и повторите обновление.")
        if status in (401, 403, 405):
            # Some browser sessions allow writes only through the card interface.
            draft = self.prepare_debt(current, text, mode=mode, tab=tab)
            if not draft.prepared:
                return DebtUpdate(draft.card, "Примечания изменились. Обновите amoCRM и проверьте список должников.")
            self.save_debt_in_browser(tab, current, text)
        elif status is not None and 400 <= status < 500:
            raise CrmHttpError(status)
        result = self.confirm_debt_update(tab, current, note, text)
        if status not in (401, 403, 405) and card_id(tab.url, self.origin) == current.id:
            try:
                # The open card may still display the value loaded before the API write.
                tab.reload(wait_until="commit")
            except BrowserError:
                pass
        return result

    def read_card_for_debt(self, original, mode):
        current = self.read_card(original.id, opened=True, mode=mode)
        if current.source_error and current != original:
            current = self.read_card(original.id, opened=True, mode=mode)
            if current.source_error and current != original:
                raise CrmError(f"{current.source_error} Повторите обновление долга.")
        return current

    def send_debt_note(self, tab, deal_id, note, text):
        self.check_stop()
        path = f"/api/v4/leads/{deal_id}/notes"
        payload = {"note_type": "common", "params": {"text": text}}
        if note:
            if not re.fullmatch(r"[0-9]+", note.id):
                raise CrmError("Некорректный ID примечания.")
            path = f"{path}/{note.id}"
        try:
            return tab.evaluate("""async ({origin, dealPath, path, method, payload}) => {
                if (location.origin !== origin || location.pathname.replace(/\\/$/, '') !== dealPath)
                    return 0;
                try {
                    const response = await fetch(path, {
                        method, body: JSON.stringify(payload), credentials: 'same-origin',
                        headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
                        redirect: 'manual', signal: AbortSignal.timeout(12000),
                    });
                    return response.status || null;
                } catch {
                    return null;
                }
            }""", {"origin": self.origin, "dealPath": f"/leads/detail/{deal_id}", "path": path,
                   "method": "PATCH" if note else "POST", "payload": payload if note else [payload]})
        except BrowserError:
            return None

    def save_debt_in_browser(self, tab, current, text):
        note = next(iter(current.debts), None)
        container = (tab.locator(f'[data-oplati-edit-note="{note.id}"]') if note
                     else tab.locator(NOTE_COMPOSER).filter(has=tab.locator("[data-oplati-draft]")).last)
        action = re.compile(r"^Сохранить$" if note else r"^(?:Добавить(?: примечание)?|Сохранить)$", re.I)
        save = container.get_by_role("button", name=action).or_(container.get_by_text(action, exact=True))
        try:
            if card_id(tab.url, self.origin) != current.id:
                raise CrmError("Открыта другая карточка. Примечание не сохранено.")
            editor = container.locator("[data-oplati-draft]:visible")
            actual = editor.evaluate("(element) => element.value ?? element.innerText", timeout=3000)
            if actual.replace("\r\n", "\n").strip() != text.strip():
                raise CrmError("Текст изменился. Проверьте открытое примечание в amoCRM.")
            save.locator("visible=true").click(timeout=3000)
        except BrowserError as error:
            raise CrmError("Не удалось нажать кнопку сохранения. Проверьте открытое примечание в amoCRM.") from error

    def confirm_debt_update(self, tab, current, note, text):
        original_ids = {item.id for item in current.notes}
        for attempt in range(3):
            try:
                if attempt:
                    tab.wait_for_timeout(500 * attempt)
                notes = self.read_notes(current.id)
            except (BrowserError, CrmError):
                if tab.is_closed():
                    break
                continue
            matches = [item for item in notes if item.text.strip() == text.strip()
                       and (item.id == note.id if note else item.id not in original_ids)]
            if len(matches) == 1:
                self.draft_pending = False
                return DebtUpdate(
                    replace(current, notes=notes),
                    "Примечание «Долг» обновлено." if note else "Примечание «Долг» создано.",
                    saved=True,
                )
        raise CrmError("amoCRM не подтвердила сохранение. Проверьте примечание в сделке перед повторной попыткой.")

    @staticmethod
    def new_note_editor(tab):
        composer = tab.locator(NOTE_COMPOSER).locator("visible=true").first
        composer.wait_for()
        if not NOTE_MODE.match(composer.inner_text()):
            switcher = composer.locator('.feed-compose-switcher, [class*="switcher"]').locator("visible=true").first
            if not switcher.count():
                raise CrmError("Не удалось открыть режим «Примечание» в карточке.")
            switcher.click()
            option = tab.get_by_text("Примечание", exact=True).locator("visible=true")
            if option.count() != 1:
                raise CrmError("Выберите режим «Примечание» в открытой карточке.")
            option.click()
        if not NOTE_MODE.match(composer.inner_text()):
            raise CrmError("Поле ввода должно быть в режиме «Примечание».")
        editor = composer.locator(NOTE_EDITOR)
        if editor.count() != 1:
            raise CrmError("Не удалось однозначно определить поле нового примечания.")
        return editor

    @staticmethod
    def reveal_debt_note(note_box, note):
        if normalize(note.text) in normalize(note_box.inner_text()):
            return True
        expand = note_box.get_by_text(NOTE_EXPAND).locator("visible=true")
        if expand.count() == 1:
            expand.click()
            try:
                # innerText also preserves line breaks rendered as <br>.
                expect(note_box).to_contain_text(note.text, use_inner_text=True, timeout=2500)
            except AssertionError:
                pass
        return normalize(note.text) in normalize(note_box.inner_text())

    @staticmethod
    def find_debt_note(tab, note):
        # Match the saved note ID to avoid opening the action menu of another note.
        if not re.fullmatch(r"[0-9]+", note.id):
            raise CrmError("Некорректный ID примечания.")
        note_box = tab.locator(
            f'[data-note-id="{note.id}"], [data-id="{note.id}"][class*="note"], '
            f'#note_{note.id}, #note-{note.id}'
        ).locator("visible=true")
        try:
            note_box.first.wait_for(timeout=3000)
        except BrowserError:
            boxes = tab.locator(f'{NOTE_BOXES}:not(:has({NOTE_BOXES})):visible:has-text("долг")')
            candidates = [
                box for box in boxes.all()
                if any(DEBT_HEADING.match(line) for line in box.inner_text().splitlines())
                and BrowserCrm.reveal_debt_note(box, note)
            ]
            if not candidates:
                raise CrmError("Примечание «Долг» не найдено в видимой ленте. Карточка открыта для ручной правки.")
            if len(candidates) != 1:
                raise CrmError("Не удалось однозначно найти исходное примечание в ленте карточки.")
            note_box = candidates[0]
        if note_box.count() != 1:
            raise CrmError("Не удалось однозначно найти исходное примечание в ленте карточки.")
        if not BrowserCrm.reveal_debt_note(note_box, note):
            raise CrmError("Текст примечания в ленте отличается от исходного. Карточка открыта для ручной правки.")
        # Entering edit mode can replace the matching text with a textarea.
        note_box.evaluate("(element, id) => element.setAttribute('data-oplati-edit-note', id)", note.id)
        return tab.locator(f'[data-oplati-edit-note="{note.id}"]')

    @staticmethod
    def edit_note(tab, note):
        note_box = BrowserCrm.find_debt_note(tab, note)
        edit_name = re.compile(r"^Редактировать(?: примечание)?$", re.I)
        note_box.hover()
        edit = note_box.get_by_text(edit_name).locator("visible=true")
        if not edit.count():
            edit = note_box.get_by_role("button", name=edit_name).or_(note_box.get_by_title(edit_name))
        if not edit.count():
            menu = note_box.locator(
                'button[aria-label*="Действия"], button[aria-label*="Ещё"], '
                '[title="Действия"], [title="Ещё"], '
                '[class*="note__menu"], [class*="note__actions"], [class*="note__controls"], '
                '[class*="note-item__actions"], [class*="note-more"]'
            ).locator("visible=true")
            if menu.count() != 1:
                raise CrmError("Не удалось открыть меню этого примечания. Проверьте право на редактирование.")
            menu.click()
            edit = tab.get_by_text(edit_name).locator("visible=true")
        if edit.count() != 1:
            raise CrmError("Команда редактирования этого примечания недоступна.")
        edit.click()
        editor = note_box.locator(NOTE_EDITOR)
        try:
            editor.first.wait_for(timeout=3000)
        except BrowserError as error:
            raise CrmError("Редактор «Долг» не открылся. Карточка открыта для ручной правки.") from error
        if editor.count() != 1:
            raise CrmError("Не удалось однозначно определить редактор примечания.")
        actual = editor.evaluate("(element) => element.value ?? element.innerText")
        if normalize(actual) != normalize(note.text):
            raise CrmError("Открытый редактор содержит другой текст. Черновик не заполнен.")
        return editor
