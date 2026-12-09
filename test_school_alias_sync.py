import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from reconciliation import load_school_aliases, save_school_aliases
from school_alias_sync import JOURNAL_FOLDER, TEAM_FOLDER_NAME, TEAM_MARKER, SchoolAliasSync


class SchoolAliasSyncTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.first = SchoolAliasSync(self.root / "pc-1" / "school-aliases.json")
        self.second = SchoolAliasSync(self.root / "pc-2" / "school-aliases.json")
        self.shared = self.root / "shared"
        self.shared.mkdir()

    def test_existing_lists_merge_without_overwriting_conflicting_codes(self):
        save_school_aliases(self.first.path, {"школа а": "А_01", "школа б": "Б_02"}, {"школа а": "Школа А"})
        save_school_aliases(self.second.path, {"школа а": "А_02", "школа в": "В_03"}, {"школа в": "Школа В"})
        self.first.connect(self.shared)
        merged = self.second.connect(self.shared)
        self.assertEqual({"школа б": "Б_02", "школа в": "В_03"}, merged.aliases)
        self.assertEqual({"А_01", "А_02"}, set(merged.conflicts["школа а"]))
        self.assertEqual(merged.conflicts, self.first.refresh().conflicts)
        self.assertNotIn("школа а", load_school_aliases(self.first.path)[0])

        self.first.update([("школа а", "Школа А", "А_02")])
        self.assertEqual("А_02", self.second.refresh().aliases["школа а"])
        self.assertFalse(self.second.view().conflicts)
        self.second.update([("школа б", "Школа Б", None)])
        self.assertNotIn("школа б", self.first.refresh().aliases)

    def test_offline_changes_are_persisted_and_sent_after_reconnect(self):
        self.first.connect(self.shared)
        self.second.connect(self.shared)
        moved = self.root / "temporarily-offline"
        self.shared.rename(moved)
        result = self.first.update([("школа а", "Школа А", "А_01")])
        self.assertTrue(result.offline)
        self.assertEqual({"школа а": "А_01"}, load_school_aliases(self.first.path)[0])
        moved.rename(self.shared)

        restarted = SchoolAliasSync(self.first.path)
        self.assertFalse(restarted.refresh().offline)
        self.assertEqual({"школа а": "А_01"}, self.second.refresh().aliases)

    def test_edit_started_before_sync_does_not_replace_unseen_changes(self):
        self.first.connect(self.shared)
        self.second.connect(self.shared)
        opened_editor = self.first.view()
        self.second.update([("школа а", "Школа А", "А_01")])
        self.first.refresh()
        result = self.first.update([("школа а", "Школа А", "А_02")], based_on=opened_editor.revisions)
        self.assertEqual({"А_01", "А_02"}, set(result.conflicts["школа а"]))

    def test_team_folder_autoconnects_and_only_writes_school_differences(self):
        team_folder = self.shared / TEAM_FOLDER_NAME
        team_folder.mkdir()
        save_school_aliases(self.first.path, {"школа а": "А_01"}, {"школа а": "Школа А"})
        save_school_aliases(self.second.path, {"школа а": "а_01", "школа б": "Б_02"}, {})
        self.first.connect(team_folder)
        journal = team_folder / JOURNAL_FOLDER
        self.assertTrue((journal / TEAM_MARKER).is_file())
        self.assertEqual(1, len(tuple(journal.glob("change-*.json"))))

        self.second.drive_roots = (self.shared,)
        joined = self.second.refresh()
        self.assertEqual(str(team_folder), joined.folder)
        self.assertEqual({"школа а": "А_01", "школа б": "Б_02"}, joined.aliases)
        files = {path.name: path.read_bytes() for path in journal.iterdir()}
        self.assertEqual(2, len(tuple(journal.glob("change-*.json"))))
        local_mtime = self.second.state_path.stat().st_mtime_ns
        self.second.refresh()
        self.second.update([("школа а", "Школа А", "а_01"), ("школа в", "Школа В", None)])
        self.assertEqual(local_mtime, self.second.state_path.stat().st_mtime_ns)
        self.assertEqual(files, {path.name: path.read_bytes() for path in journal.iterdir()})
        self.assertEqual("Б_02", self.first.refresh().aliases["школа б"])

    def test_unmarked_team_folder_is_not_used_automatically(self):
        (self.shared / TEAM_FOLDER_NAME).mkdir()
        self.first.drive_roots = (self.shared,)
        self.assertFalse(self.first.refresh().folder)
        self.assertFalse(self.first.state_path.exists())

    def test_separate_cloud_replicas_keep_simultaneous_edits(self):
        replica = self.root / "second-replica"
        replica.mkdir()
        self.first.connect(self.shared)
        self.second.connect(replica)
        first_dir = self.shared / "Oplati-School-Aliases"
        second_dir = replica / "Oplati-School-Aliases"

        def transfer():
            for source, target in ((first_dir, second_dir), (second_dir, first_dir)):
                for batch in source.glob("change-*.json"):
                    if not (target / batch.name).exists():
                        shutil.copyfile(batch, target / batch.name)

        self.first.update([("школа а", "Школа А", "А_01")])
        transfer()
        self.second.refresh()
        self.first.update([("школа а", "Школа А", "А_02")])
        self.second.update([("школа а", "Школа А", "А_03")])
        transfer()
        self.assertEqual({"А_02", "А_03"}, set(self.first.refresh().conflicts["школа а"]))
        self.assertEqual({"А_02", "А_03"}, set(self.second.refresh().conflicts["школа а"]))
        self.second.update([("школа а", "Школа А", None)])
        transfer()
        self.assertEqual({}, self.first.refresh().aliases)
        self.assertEqual({}, self.first.view().conflicts)
