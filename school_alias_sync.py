"""Keep the local school aliases in sync with the shared cloud journal."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from uuid import uuid4

from alias_cloud_store import ALIAS_CLOUD_SOURCE, CloudSyncError
from reconciliation import load_school_aliases, normalize, save_school_aliases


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
    def __init__(self, path: Path, *, cloud=None):
        self.path = path
        self.state_path = path.with_name("school-alias-sync.json")
        self.lock = RLock()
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

    def render(self, state, *, offline=False, error=""):
        aliases, names = self.local_entries()
        if state is None:
            return AliasView(aliases, names, {}, offline=offline, error=error)
        conflicts = {}
        current = self.current_entries(state["batches"])
        for key, entries in current.items():
            options = {}
            local = aliases.get(key)
            if local is not None:
                options[normalize(local)] = names[key], local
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

    def local_entries(self):
        stored, names = load_school_aliases(self.path)
        return ({normalize(key): code for key, code in stored.items()},
                {normalize(key): names.get(key, key) for key in stored})

    def save_view(self, state, *, offline=False, error=""):
        view = self.render(state, offline=offline, error=error)
        if state is None:
            return view
        names = {key: view.names[key] for key in view.aliases}
        if (view.aliases, names) != load_school_aliases(self.path):
            save_school_aliases(self.path, view.aliases, names)
        return view

    def view(self):
        return self.render(self.read_state())

    def import_local(self, state):
        aliases, names = self.local_entries()
        current_codes = self.current_entries(state["batches"])
        self.add_batch(state, (
            (key, names[key], alias) for key, alias in aliases.items()
            if not current_codes.get(key)
        ), based_on={})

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

    def exchange_cloud(self, state):
        if state is None or state["folder"] != ALIAS_CLOUD_SOURCE:
            try:
                remote = self.cloud.exchange({})
            except CloudSyncError as error:
                return self.save_view(state, offline=True, error=str(error))
            local = {} if state is None else state["batches"]
            if any(batch in remote and rows != remote[batch] for batch, rows in local.items()):
                return self.save_view(state, offline=True, error="В общем справочнике изменилась сохранённая запись.")
            migrated = {"folder": ALIAS_CLOUD_SOURCE, "batches": {**remote, **local},
                        "pending": [batch for batch in local if batch not in remote]}
            if state is None:
                self.import_local(migrated)
            state = migrated
            self.write_json(self.state_path, state)
            if not state["pending"]:
                return self.save_view(state)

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

    def refresh(self):
        with self.lock:
            state = self.read_state()
            return self.exchange_cloud(state) if self.cloud is not None else self.render(state)

    def update(self, updates, *, based_on=None):
        with self.lock:
            state = self.read_state()
            aliases, names = self.local_entries()
            updates = [(key, name if normalize(name) == key else key, alias)
                       for key, name, alias in updates if key and normalize(key) == key]
            for key, name, alias in updates:
                if alias is None:
                    aliases.pop(key, None)
                    names.pop(key, None)
                else:
                    aliases[key] = alias
                    names[key] = name
            if (aliases, names) != load_school_aliases(self.path):
                save_school_aliases(self.path, aliases, names)
            if state is None:
                if self.cloud is not None:
                    return self.exchange_cloud(None)
                return AliasView(aliases, names, {})
            # Parents are the operations already visible to this editor. An edit arriving
            # from a second computer during this save remains a conflict to resolve.
            previous = len(state["batches"])
            self.add_batch(state, updates, based_on)
            if len(state["batches"]) != previous:
                self.write_json(self.state_path, state)
            return self.exchange_cloud(state) if self.cloud is not None else self.save_view(state)
