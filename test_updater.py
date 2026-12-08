import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from zipfile import ZipFile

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


def asset(name, payload):
    return {
        "name": name, "state": "uploaded",
        "browser_download_url": f"{updater.RELEASE_DOWNLOAD}/v{VERSION}/{name}",
        "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
    }


def partial_response(start, data, size, *, range_start=None):
    response = io.BytesIO(data)
    response.status = 206
    response.headers = {"Content-Range": f"bytes {start if range_start is None else range_start}-{size - 1}/{size}"}
    return response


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

    def test_retries_metadata_and_interrupted_download(self):
        size = len(PAYLOAD)
        with tempfile.TemporaryDirectory() as directory:
            responses = [URLError("temporary"), io.BytesIO(json.dumps(release()).encode()),
                         io.BytesIO(PAYLOAD[:4]), partial_response(4, PAYLOAD[4:], size)]
            with (patch.object(updater, "fetch", side_effect=responses) as fetch,
                  patch.object(updater.time, "sleep")):
                build = updater.stage_release(Path(directory), "1.0.0", lambda _: None)
            self.assertEqual((build / updater.APP_EXE).read_bytes(), PAYLOAD)
            self.assertFalse((build / "Oplati.download").exists())
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual(fetch.call_args.kwargs["offset"], 4)

    def test_selects_portable_asset_and_keeps_legacy_download_compatible(self):
        data = release()
        legacy = data["assets"][0]
        self.assertIsNone(updater.select_asset(data, "2.0.0", allow_legacy=False))
        portable = asset(updater.PORTABLE_EXE, PAYLOAD * 2)
        data["assets"].append(portable)
        version, selected = updater.select_asset(data, "2.0.0")
        self.assertEqual(version, VERSION)
        self.assertEqual(selected["digest"], portable["digest"])
        self.assertEqual(legacy["name"], "Oplati.exe")
        portable["digest"] = "missing"
        self.assertIsNone(updater.select_asset(data, "2.0.0"))

    def test_cancellation_keeps_partial_for_the_next_start(self):
        control = updater.UpdateControl()
        payload = b"first chunk" + b"second chunk"
        target = asset(updater.PORTABLE_EXE, payload)

        class CancelledResponse(io.BytesIO):
            def read1(self, _):
                position = self.tell()
                if position:
                    control.skip()
                return self.read(len(b"first chunk"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(updater, "fetch", return_value=CancelledResponse(payload)):
                with self.assertRaises(updater.UpdateSkipped):
                    updater.download_asset(root, target, lambda _: None, control)
            partial, = root.glob("*.download")
            self.assertEqual(partial.read_bytes(), b"first chunk")
            with patch.object(updater, "fetch", return_value=io.BytesIO(payload)) as fetch:
                # HTTP 200 instead of 206 must restart cleanly.
                updater.download_asset(root, target, lambda _: None, updater.UpdateControl())
                self.assertEqual(fetch.call_args.kwargs["offset"], len(b"first chunk"))
            self.assertEqual(partial.read_bytes(), payload)

    def test_wrong_content_range_discards_partial_and_restarts(self):
        target = asset(updater.PORTABLE_EXE, PAYLOAD)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / f"{target['digest'][7:]}.download").write_bytes(PAYLOAD[:4])
            with (patch.object(updater, "fetch", side_effect=[
                      partial_response(4, PAYLOAD[4:], len(PAYLOAD), range_start=3), io.BytesIO(PAYLOAD)
                  ]) as fetch, patch.object(updater.time, "sleep")):
                staged = updater.retry_network(
                    lambda: updater.download_asset(root, target, lambda _: None, updater.UpdateControl()))
            self.assertEqual(staged.read_bytes(), PAYLOAD)
            self.assertEqual([call.kwargs["offset"] for call in fetch.call_args_list], [4, 0])

    def test_patch_matches_exact_base_and_falls_back_to_latest_complete_exe(self):
        original, output = b"a" * 2048, b"a" * 2048 + b"updated"
        name = f"Oplati-from-v{updater.VERSION}-{hashlib.sha256(original).hexdigest()}.zip"
        patch_archive = io.BytesIO()
        with ZipFile(patch_archive, "w") as archive:
            archive.writestr("ranges.json", json.dumps([[0, len(original)], [None, len(b"updated")]]))
            archive.writestr("data.bin", b"updated")
        for scenario in ("valid", "corrupt", "different base"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                base = root / updater.APP_EXE
                base.write_bytes(original if scenario != "different base" else b"other release")
                payload = patch_archive.getvalue() if scenario != "corrupt" else b"bad zip"
                portable = asset(updater.PORTABLE_EXE, output)
                delta = asset(name, payload)
                data = release()
                data["assets"].extend((portable, delta))
                responses = {updater.RELEASE_API: json.dumps(data).encode(),
                             portable["browser_download_url"]: output, delta["browser_download_url"]: payload}
                with patch.object(updater, "fetch", side_effect=lambda url, **_: io.BytesIO(responses[url])) as fetch:
                    build = updater.stage_release(root, updater.VERSION, lambda _: None, base=base)
                self.assertEqual((build / updater.APP_EXE).read_bytes(), output)
                urls = [call.args[0] for call in fetch.call_args_list]
                self.assertEqual(delta["browser_download_url"] in urls, scenario != "different base")
                self.assertEqual(portable["browser_download_url"] in urls, scenario != "valid")

    @unittest.skipUnless(sys.platform == "win32", "Windows startup lock")
    def test_retries_previously_failed_release_after_cooldown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = root / VERSION
            build.mkdir()
            failed = build / "failed"
            failed.touch()
            responses = [io.BytesIO(json.dumps(release()).encode()) for _ in range(2)]
            responses.append(io.BytesIO(PAYLOAD))
            with (patch.object(updater, "fetch", side_effect=responses) as fetch,
                  patch.object(updater, "start_build", return_value=True) as start):
                self.assertFalse(updater.select_version(root, [], lambda _: None))
                start.assert_not_called()
                old = time.time() - updater.RETRY_START_AFTER - 1
                os.utime(failed, (old, old))
                self.assertTrue(updater.select_version(root, [], lambda _: None))
                start.assert_called_once_with(build, [], None)
                self.assertEqual(fetch.call_count, 3)
            self.assertFalse(failed.exists())
            self.assertTrue((build / "verified-start").exists())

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
