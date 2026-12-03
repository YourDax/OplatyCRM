import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updater


VERSION = "99.10.0"
PAYLOAD = b"example executable"


def release():
    return {
        "tag_name": f"v{VERSION}",
        "assets": [{
            "name": updater.APP_EXE,
            "state": "uploaded",
            "browser_download_url": f"{updater.RELEASE_DOWNLOAD}/v{VERSION}/{updater.APP_EXE}",
            "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(),
            "size": len(PAYLOAD),
        }],
    }


class UpdateTests(unittest.TestCase):
    def test_selects_only_newer_stable_release_from_own_repository(self):
        data = release()
        self.assertEqual(updater.select_asset(data, "99.9.9")[0], VERSION)
        self.assertIsNone(updater.select_asset(data, VERSION))
        self.assertIsNone(updater.select_asset(data, "99.11.0"))
        self.assertIsNone(updater.select_asset({**data, "assets": None}, "1.0.0"))
        for flag in ("draft", "prerelease"):
            self.assertIsNone(updater.select_asset({**data, flag: True}, "1.0.0"))
        data["assets"][0]["browser_download_url"] = "https://example.com/Oplati.exe"
        self.assertIsNone(updater.select_asset(data, "1.0.0"))

    def test_stages_verified_executable_and_rejects_bad_hash(self):
        for payload in (PAYLOAD, b"x" * len(PAYLOAD)):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                responses = [io.BytesIO(json.dumps(release()).encode()), io.BytesIO(payload)]
                with patch.object(updater, "fetch", side_effect=responses):
                    if payload == PAYLOAD:
                        build = updater.stage_release(root, "1.0.0", lambda _: None)
                        self.assertEqual((build / updater.APP_EXE).read_bytes(), PAYLOAD)
                    else:
                        with self.assertRaisesRegex(OSError, "integrity"):
                            updater.stage_release(root, "1.0.0", lambda _: None)
                        self.assertEqual(list((root / VERSION).iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows startup lock")
    def test_failed_upgrade_falls_back_to_working_cache_and_offline_uses_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            known = root / "99.9.9"
            known.mkdir()
            (known / updater.APP_EXE).touch()
            (known / "verified-start").touch()
            candidate = root / VERSION
            candidate.mkdir()
            (candidate / updater.APP_EXE).touch()
            args = ["выгрузка.xlsx"]
            with (patch.object(updater, "stage_release", side_effect=[candidate, OSError("offline")]),
                  patch.object(updater, "start_build", side_effect=[False, True, True]) as start):
                self.assertTrue(updater.select_version(root, args, lambda _: None))
                self.assertTrue(updater.select_version(root, args, lambda _: None))
                self.assertEqual([call.args for call in start.call_args_list],
                                 [(candidate, args, None), (known, args, None), (known, args, None)])
            self.assertTrue((candidate / "failed").is_file())
            self.assertFalse((candidate / updater.APP_EXE).exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows startup lock")
    def test_replaces_portable_file_only_if_the_launched_copy_is_still_there(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / updater.APP_EXE
            build = root / "updates" / VERSION
            build.mkdir(parents=True)
            source = build / updater.APP_EXE
            source.write_bytes(PAYLOAD)
            target.write_bytes(b"old")
            request = json.dumps([str(target), updater.file_identity(target)])
            updater.replace_launcher(source, request)
            self.assertEqual(target.read_bytes(), PAYLOAD)
            source.write_bytes(b"stale copy")
            updater.replace_launcher(source, request)
            self.assertEqual(target.read_bytes(), PAYLOAD)


if __name__ == "__main__":
    unittest.main()
