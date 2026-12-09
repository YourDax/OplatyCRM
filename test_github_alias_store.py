import base64
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from github_alias_store import GITHUB_SOURCE, GitHubAliasStore, GitHubSyncError, protect_token
from reconciliation import save_school_aliases
from school_alias_sync import SchoolAliasSync


def response(batches, sha="a" * 40):
    contents = json.dumps({"version": 1, "batches": batches}).encode()
    return 200, {"type": "file", "encoding": "base64", "size": len(contents), "sha": sha,
                 "content": base64.b64encode(contents).decode()}, '"test-etag"'


class MemoryStore(GitHubAliasStore):
    def __init__(self):
        super().__init__(Path("unused"))
        self.batches = {}
        self.writes = 0
        self.saved_token = ""
        self.offline = False

    def token(self):
        return self.saved_token

    def save_token(self, token):
        self.saved_token = token

    def request(self, token, *, payload=None, etag=None):
        if self.offline:
            raise GitHubSyncError("GitHub недоступен.")
        if payload is None:
            return response(self.batches)
        self.writes += 1
        self.batches = json.loads(base64.b64decode(payload["content"]))["batches"]
        return 200, {}, None


class GitHubAliasStoreTest(unittest.TestCase):
    def test_conflict_retry_keeps_both_writes_and_retry_does_not_duplicate(self):
        store = GitHubAliasStore(Path("unused"))
        local = {"1" * 32: [["школа а", "Школа А", "А_01", []]]}
        concurrent = {"2" * 32: [["школа б", "Школа Б", "Б_02", []]]}
        with patch.object(store, "request", side_effect=[
            response({}), (409, None, None), response(concurrent, "b" * 40), (200, {}, None),
            response({**concurrent, **local}, "c" * 40),
        ]) as request:
            self.assertEqual({**concurrent, **local}, store.exchange("token", local, lambda _: None))
            self.assertEqual({**concurrent, **local}, store.exchange("token", local, lambda _: None))
        attempted = [call.kwargs["payload"] for call in request.call_args_list if "payload" in call.kwargs]
        self.assertEqual(["a" * 40, "b" * 40], [data["sha"] for data in attempted])

    def test_unchanged_response_reuses_cached_but_authenticated_state(self):
        store = GitHubAliasStore(Path("unused"))
        with patch.object(store, "request", side_effect=[response({}), (304, None, None)]) as request:
            store.exchange("token", {}, lambda _: None)
            store.exchange("token", {}, lambda _: None)
        self.assertEqual('"test-etag"', request.call_args.kwargs["etag"])
        self.assertTrue(all("payload" not in call.kwargs for call in request.call_args_list))

    def test_shared_profiles_skip_identical_records_and_retry_offline_write(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = MemoryStore()
            first = SchoolAliasSync(root / "first" / "school-aliases.json", github=store)
            second = SchoolAliasSync(root / "second" / "school-aliases.json", github=store)
            save_school_aliases(first.path, {"школа а": "А_01"}, {})
            save_school_aliases(second.path, {"школа а": "а_01"}, {})
            self.assertEqual(GITHUB_SOURCE, first.connect_github("github_pat_test").folder)
            self.assertEqual({"школа а": "А_01"}, second.connect_github("github_pat_test").aliases)
            self.assertEqual(1, store.writes)
            store.offline = True
            self.assertTrue(second.update([("школа б", "Школа Б", "Б_02")]).offline)
            self.assertEqual("Б_02", second.view().aliases["школа б"])
            store.offline = False
            second.refresh()
            self.assertEqual("Б_02", first.refresh().aliases["школа б"])
            self.assertEqual(2, store.writes)
            second.update([("школа б", "Школа Б", "б_02")])
            self.assertEqual(2, store.writes)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_windows_protects_token_at_rest(self):
        secret = b"github_pat_synthetic"
        encrypted = protect_token(secret, encrypt=True)
        self.assertNotIn(secret, encrypted)
        self.assertEqual(secret, protect_token(encrypted, encrypt=False))
