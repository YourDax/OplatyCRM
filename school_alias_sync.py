"""Synchronize school aliases through a shared or cloud-synced Windows folder."""
from __future__ import annotations

import json
import re
import string
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from uuid import uuid4

from alias_cloud_protocol import validate_batch
from alias_cloud_store import ALIAS_CLOUD_SOURCE, CloudSyncError
from github_alias_store import GITHUB_SOURCE, GitHubSyncError
from reconciliation import load_school_aliases, normalize, save_school_aliases


BATCH_NAME = re.compile(r"change-([0-9a-f]{32})\.json")
TEAM_FOLDER_LINK = "https://cloud.mail.ru/public/eMTp/b8SNxJ487"
TEAM_FOLDER_NAME = "Сокращения школ"
TEAM_MARKER = "oplati-team.json"
JOURNAL_FOLDER = "Oplati-School-Aliases"


def windows_drive_roots():
    if sys.platform != "win32":
        return ()
    from ctypes import windll

    drives = windll.kernel32.GetLogicalDrives()
    return tuple(f"{letter}:/" for index, letter in enumerate(string.ascii_uppercase) if drives & (1 << index))


@dataclass(frozen=True)
class AliasView:
    aliases: dict[str, str]
    names: dict[str, str]
    conflicts: dict[str, tuple[str | None, ...]]
    folder: str = ""
    offline: bool = False
    revisions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    error: str = ""


class SchoolAliasSync:
    def __init__(self, path: Path, drive_roots=(), *, github=None, cloud=None):
        self.path = path
        self.state_path = path.with_name("school-alias-sync.json")
        self.lock = RLock()
        self.drive_roots = drive_roots
        self.github = github
        self.cloud = cloud

    def read_state(self):
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    @staticmethod
    def write_json(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def current_entries(batches):
        revisions = defaultdict(dict)
        replaced = set()
        for batch, changes in batches.items():
            for index, (key, name, alias, parents) in enumerate(changes):
                revisions[key][f"{batch}:{index}"] = name, alias
                replaced.update((key, parent) for parent in parents)
        return {key: {rev: entry for rev, entry in changes.items() if (key, rev) not in replaced}
                for key, changes in revisions.items()}

    @staticmethod
    def read_batch(path):
        return SchoolAliasSync.validate_batch(json.loads(path.read_text(encoding="utf-8")))

    validate_batch = staticmethod(validate_batch)

    def render(self, state, *, offline=False, error=""):
        if state is None:
            aliases, names = load_school_aliases(self.path)
            return AliasView(aliases, names, {}, offline=offline, error=error)
        aliases, names, conflicts = {}, {}, {}
        current = self.current_entries(state["batches"])
        for key, entries in current.items():
            options = {}
            for name, alias in sorted(entries.values(), key=lambda entry: (entry[0], entry[1] or "")):
                options.setdefault(normalize(alias) if alias else None, (name, alias))
            if options:
                names[key] = next(iter(options.values()))[0]
            if len(options) > 1:
                conflicts[key] = tuple(alias for _, alias in options.values())
            elif options and (alias := next(iter(options.values()))[1]) is not None:
                aliases[key] = alias
        return AliasView(aliases, names, conflicts, state["folder"], offline,
                         {key: tuple(entries) for key, entries in current.items()}, error)

    def save_view(self, state, *, offline=False, error=""):
        view = self.render(state, offline=offline, error=error)
        names = {key: view.names[key] for key in view.aliases}
        if (view.aliases, names) != load_school_aliases(self.path):
            save_school_aliases(self.path, view.aliases, names)
        return view

    def view(self):
        return self.render(self.read_state())

    @staticmethod
    def validate_github_batches(batches):
        for batch, rows in batches.items():
            if not re.fullmatch(r"[a-f0-9]{32}", batch):
                raise GitHubSyncError("В справочнике GitHub есть неверный идентификатор изменения.")
            SchoolAliasSync.validate_batch(rows)

    def connect_github(self, token):
        if not re.fullmatch(r"github_pat_[A-Za-z0-9_]+", token):
            raise GitHubSyncError("Нужен fine-grained токен GitHub для репозитория сокращений.")
        with self.lock:
            _, remote = self.github.read(token, use_cache=False)
            self.validate_github_batches(remote)
            current = self.read_state()
            if current is None:
                state = {"folder": GITHUB_SOURCE, "batches": remote, "pending": []}
                self.import_local(state)
            else:
                state = current
                if state["folder"] != GITHUB_SOURCE:
                    local = state["batches"]
                    state = {"folder": GITHUB_SOURCE, "batches": {**remote, **local},
                             "pending": [batch for batch in local if batch not in remote]}
            self.github.save_token(token)
            self.write_json(self.state_path, state)
            return self.exchange(state)

    def import_local(self, state):
        aliases, names = load_school_aliases(self.path)
        current_codes = self.current_entries(state["batches"])
        self.add_batch(state, (
            (normalize(key), names.get(key, key), alias) for key, alias in aliases.items()
            if not any(normalize(alias) == normalize(other)
                       for _, other in current_codes.get(normalize(key), {}).values())
        ), based_on={})

    def connect(self, folder):
        with self.lock:
            folder = Path(folder).absolute()
            current = self.read_state()
            if not folder.is_dir():
                raise OSError("Общая папка недоступна.")
            shared = folder / JOURNAL_FOLDER
            shared.mkdir(exist_ok=True)
            if folder.name.casefold() == TEAM_FOLDER_NAME.casefold():
                marker = shared / TEAM_MARKER
                if not marker.exists():
                    self.write_json(marker, {"folder": TEAM_FOLDER_LINK})
            if current is not None:
                before = current.copy()
                if Path(current["folder"]) != folder:
                    current["folder"] = str(folder)
                    current["pending"] = list(current["batches"])
                if self.cloud is not None:
                    current["use_folder"] = True
                if current != before:
                    self.write_json(self.state_path, current)
                return self.exchange(current)
            batches = self.read_shared(shared, {})
            state = {"folder": str(folder), "batches": batches, "pending": []}
            if self.cloud is not None:
                state["use_folder"] = True
            self.import_local(state)
            self.write_json(self.state_path, state)
            return self.exchange(state)

    @staticmethod
    def add_batch(state, updates, based_on=None):
        current = SchoolAliasSync.current_entries(state["batches"])
        entries = current if based_on is None else based_on
        rows = []
        for key, name, alias in updates:
            if not key or normalize(key) != key:
                continue
            active = current.get(key, {})
            values = {normalize(value) if value is not None else None for _, value in active.values()}
            if values == {normalize(alias) if alias is not None else None} or (not values and alias is None):
                continue
            rows.append([key, name if normalize(name) == key else key, alias, list(entries.get(key, ()))])
        if rows:
            batch = uuid4().hex
            state["batches"][batch] = rows
            state["pending"].append(batch)

    def read_shared(self, shared, known):
        batches = known.copy()
        for item in shared.iterdir():
            match = BATCH_NAME.fullmatch(item.name)
            if match and (batch := match[1]) not in batches:
                batches[batch] = self.read_batch(item)
        return batches

    def exchange(self, state):
        if self.cloud is not None and not state.get("use_folder"):
            return self.exchange_cloud(state)
        if state["folder"] == ALIAS_CLOUD_SOURCE:
            return self.save_view(state, offline=True, error="Общий справочник временно отключён.")
        if state["folder"] == GITHUB_SOURCE:
            return self.exchange_github(state)
        shared = Path(state["folder"]) / JOURNAL_FOLDER
        offline = False
        batches_before = state["batches"]
        pending_before = bool(state["pending"])
        try:
            if not shared.parent.is_dir():
                raise OSError("Общая папка недоступна.")
            shared.mkdir(exist_ok=True)
            state["batches"] = self.read_shared(shared, batches_before)
            for batch in state["pending"]:
                path = shared / f"change-{batch}.json"
                if not path.exists():
                    self.write_json(path, state["batches"][batch])
            state["pending"].clear()
        except (OSError, ValueError):
            offline = True
        if state["batches"] != batches_before or (pending_before and not state["pending"]):
            self.write_json(self.state_path, state)
        return self.save_view(state, offline=offline)

    def exchange_cloud(self, state):
        if state is None:
            try:
                remote = self.cloud.exchange({})
            except CloudSyncError as error:
                return self.render(None, offline=True, error=str(error))
            state = {"folder": ALIAS_CLOUD_SOURCE, "batches": remote.copy(), "pending": []}
            self.import_local(state)
            self.write_json(self.state_path, state)
            if not state["pending"]:
                return self.save_view(state)
        elif state["folder"] != ALIAS_CLOUD_SOURCE:
            state = {"folder": ALIAS_CLOUD_SOURCE, "batches": state["batches"],
                     "pending": list(state["batches"])}
            self.write_json(self.state_path, state)

        previous = state["batches"]
        pending = {batch: previous[batch] for batch in state["pending"]}
        try:
            remote = self.cloud.exchange(pending)
            if any(batch in previous and previous[batch] != rows for batch, rows in remote.items()):
                raise CloudSyncError("В общем справочнике изменилась сохранённая запись.")
            if any(batch not in remote for batch in pending):
                raise CloudSyncError("Общий справочник не подтвердил запись изменений.")
        except CloudSyncError as error:
            return self.save_view(state, offline=True, error=str(error))
        state["batches"] = {**previous, **remote}
        if pending or state["batches"] != previous:
            state["pending"].clear()
            self.write_json(self.state_path, state)
        return self.save_view(state)

    def exchange_github(self, state):
        previous = state["batches"]
        pending = {batch: previous[batch] for batch in state["pending"]}
        try:
            token = self.github.token() if self.github is not None else ""
            if not token:
                raise GitHubSyncError("Для синхронизации нужен токен GitHub.")
            remote = self.github.exchange(token, pending, self.validate_github_batches)
        except GitHubSyncError as error:
            return self.save_view(state, offline=True, error=str(error))
        except ValueError:
            return self.save_view(state, offline=True, error="Справочник GitHub содержит неверные записи.")
        state["batches"] = {**previous, **remote}
        if state["batches"] != previous or pending:
            state["pending"].clear()
            self.write_json(self.state_path, state)
        return self.save_view(state)

    def find_team_folder(self):
        roots = self.drive_roots() if callable(self.drive_roots) else self.drive_roots
        matches = set()
        for root in roots:
            for folder in (Path(root), Path(root) / TEAM_FOLDER_NAME):
                marker = folder / JOURNAL_FOLDER / TEAM_MARKER
                try:
                    if json.loads(marker.read_text(encoding="utf-8")) == {"folder": TEAM_FOLDER_LINK}:
                        matches.add(folder)
                except (OSError, ValueError):
                    continue
        return next(iter(matches)) if len(matches) == 1 else None

    def refresh(self):
        with self.lock:
            state = self.read_state()
            if state is not None:
                return self.exchange(state)
            if self.cloud is not None:
                return self.exchange_cloud(None)
            folder = self.find_team_folder()
            return self.connect(folder) if folder is not None else self.render(None)

    def update(self, updates, *, based_on=None):
        with self.lock:
            state = self.read_state()
            if state is None:
                aliases, names = load_school_aliases(self.path)
                for key, name, alias in updates:
                    if alias is None:
                        aliases.pop(key, None)
                        names.pop(key, None)
                    else:
                        aliases[key] = alias
                        names[key] = name
                save_school_aliases(self.path, aliases, names)
                if self.cloud is not None:
                    return self.exchange_cloud(None)
                return AliasView(aliases, names, {})
            # Parents are the operations already visible to this editor. An edit arriving
            # from a second computer during this save remains a conflict to resolve.
            previous = len(state["batches"])
            self.add_batch(state, updates, based_on)
            if len(state["batches"]) != previous:
                self.write_json(self.state_path, state)
            return self.exchange(state)
