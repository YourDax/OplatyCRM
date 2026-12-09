import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from alias_cloud_store import ALIAS_CLOUD_SOURCE, CloudSyncError
from github_alias_store import GITHUB_SOURCE
from reconciliation import save_school_aliases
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
        self.assertEqual(ALIAS_CLOUD_SOURCE, first.refresh().folder)
        self.assertEqual(1, self.store.writes)
        second.refresh()
        for profile in (first, second, self.profile("new-pc")):
            self.assertEqual({"школа а": "А_01", "школа б": "Б_02"}, profile.refresh().aliases)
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

    def test_migrates_existing_journal_without_requiring_old_access(self):
        first = self.profile("first")
        first.write_json(first.state_path, {"folder": GITHUB_SOURCE, "pending": [],
                         "batches": {"f" * 32: [["школа а", "Школа А", "А_01", []]]}})
        self.assertEqual(ALIAS_CLOUD_SOURCE, first.refresh().folder)
        self.assertEqual({"школа а": "А_01"}, self.profile("second").refresh().aliases)
        first.refresh()
        self.assertEqual(1, self.store.writes)

    def test_folder_chosen_in_new_version_is_still_supported(self):
        profile = self.profile("first")
        folder = self.root / "folder"
        folder.mkdir()
        profile.connect(folder)
        profile.update([("школа а", "Школа А", "А_01")])
        self.assertEqual(str(folder), profile.refresh().folder)
        self.assertEqual(0, self.store.writes)
