import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from alias_cloud_store import ALIAS_CLOUD_SOURCE, CloudSyncError
from reconciliation import load_school_aliases, save_school_aliases
from school_alias_sync import SchoolAliasSync


class SharedJournal:
    def __init__(self):
        self.batches = {}
        self.writes = 0
        self.offline = False

    def exchange(self, pending):
        if self.offline:
            raise CloudSyncError("Offline")
        for key, changes in pending.items():
            if key not in self.batches:
                self.batches[key] = changes
                self.writes += 1
        return self.batches.copy()


class AutomaticAliasSyncTest(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.store = SharedJournal()

    def profile(self, name):
        return SchoolAliasSync(self.root / name / "school-aliases.json", cloud=self.store)

    def test_existing_profiles_start_automatically_and_only_send_differences(self):
        first = self.profile("first")
        second = self.profile("second")
        save_school_aliases(first.path, {"школа а": "А_01"}, {})
        save_school_aliases(second.path, {"школа а": "а_01", "школа б": "Б_02"}, {})
        first.refresh()
        self.assertEqual(ALIAS_CLOUD_SOURCE, first.read_state()["folder"])
        self.assertEqual(1, self.store.writes)
        second.refresh()
        for profile, local_code in ((first, "А_01"), (second, "а_01"), (self.profile("new-pc"), "А_01")):
            self.assertEqual({"школа а": local_code, "школа б": "Б_02"}, profile.refresh().aliases)
        self.assertEqual(2, self.store.writes)

    def test_offline_edit_survives_restart_and_is_sent_once(self):
        first = self.profile("first")
        first.refresh()
        self.store.offline = True
        self.assertTrue(first.update([("школа а", "Школа А", "А_01")]).offline)
        self.assertEqual({"школа а": "А_01"}, first.view().aliases)
        self.store.offline = False
        restarted = self.profile("first")
        self.assertFalse(restarted.refresh().offline)
        self.assertEqual({"школа а": "А_01"}, self.profile("second").refresh().aliases)
        restarted.refresh()
        self.assertEqual(1, self.store.writes)

    def test_migrates_both_old_journals_without_requiring_old_access(self):
        batches = {"f" * 32: [["школа а", "Школа А", "А_01", []]]}
        for index, source in enumerate(("https://github.com/example/schools", "Z:/Общая папка")):
            profile = self.profile(f"legacy-{index}")
            profile.write_json(profile.state_path, {"folder": source, "pending": [],
                               "batches": batches, "use_folder": True})
            profile.refresh()
            self.assertEqual(ALIAS_CLOUD_SOURCE, profile.read_state()["folder"])
            self.assertEqual({"школа а": "А_01"}, profile.refresh().aliases)
        self.assertEqual(1, self.store.writes)

    def test_concurrent_edit_keeps_conflict_until_resolved(self):
        first = self.profile("first")
        second = self.profile("second")
        opened_editor = first.refresh()
        second.refresh()
        second.update([("школа а", "Школа А", "А_01")])
        first.refresh()
        conflict = first.update([("школа а", "Школа А", "А_02")], based_on=opened_editor.revisions)
        self.assertEqual({"А_01", "А_02"}, set(conflict.conflicts["школа а"]))
        self.assertEqual({"школа а": "А_02"}, conflict.aliases)
        self.assertEqual({"школа а": "А_01"}, second.refresh().aliases)
        second.update([("школа а", "Школа А", "А_02")])
        self.assertEqual({"школа а": "А_02"}, first.refresh().aliases)
        first.update([("школа а", "Школа А", None)])
        deleted_remotely = second.refresh()
        self.assertEqual({"школа а": "А_02"}, deleted_remotely.aliases)
        self.assertEqual(("А_02", None), deleted_remotely.conflicts["школа а"])
        second.update([("школа а", "Школа А", None)], based_on=deleted_remotely.revisions)
        self.assertFalse(second.view().aliases)
        self.assertFalse(second.view().conflicts)

    def test_existing_local_code_wins_until_user_chooses(self):
        remote = self.profile("remote")
        remote.update([("школа а", "Школа А", "А_01")])
        target = self.profile("target")
        save_school_aliases(target.path, {"школа а": "А_02"}, {})
        initial = target.refresh()
        self.assertEqual(("А_02", "А_01"), initial.conflicts["школа а"])
        self.assertEqual({"школа а": "А_02"}, load_school_aliases(target.path)[0])
        self.assertEqual(1, self.store.writes)

        restarted = self.profile("target")
        self.assertEqual(initial.conflicts, restarted.refresh().conflicts)
        chosen = restarted.update([("школа а", "Школа А", "А_02")], based_on=initial.revisions)
        self.assertEqual({"школа а": "А_02"}, chosen.aliases)
        self.assertFalse(chosen.conflicts)
        self.assertEqual(2, self.store.writes)
        self.assertEqual({"школа а": "А_01"}, remote.refresh().aliases)
        self.assertEqual(("А_01", "А_02"), remote.view().conflicts["школа а"])

    def test_existing_journal_keeps_edits_when_migration_starts_offline(self):
        profile = self.profile("legacy")
        profile.write_json(profile.state_path, {"folder": "Z:/Общая папка", "pending": [],
                           "batches": {"f" * 32: [["школа а", "Школа А", "А_01", []]]}})
        self.store.offline = True
        self.assertTrue(profile.update([("школа а", "Школа А", "А_02")]).offline)
        self.assertEqual({"школа а": "А_02"}, load_school_aliases(profile.path)[0])
        self.store.offline = False
        profile.refresh()
        self.assertEqual({"школа а": "А_02"}, self.profile("second").refresh().aliases)
