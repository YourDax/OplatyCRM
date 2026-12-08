"""Package unchanged PyInstaller archive members as copies from the previous EXE."""
import argparse
import hashlib
import json
import mmap
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from PyInstaller.archive.readers import CArchiveReader

from update_patch import apply_patch
from updater import version_parts


def archive_ranges(path):
    archive = CArchiveReader(str(path))
    return {name: (archive._start_offset + offset, length)
            for name, (offset, length, *_) in archive.toc.items() if length}


def create_patch(previous, current, version, output):
    old_entries, new_entries = archive_ranges(previous), archive_ranges(current)
    with previous.open("rb") as old_file, current.open("rb") as new_file:
        with mmap.mmap(old_file.fileno(), 0, access=mmap.ACCESS_READ) as old:
            with mmap.mmap(new_file.fileno(), 0, access=mmap.ACCESS_READ) as new:
                target = output / f"Oplati-from-v{version}-{hashlib.sha256(old).hexdigest()}.zip"
                asset = {"size": len(new), "digest": f"sha256:{hashlib.sha256(new).hexdigest()}"}
                ranges = []
                cursor = 0
                with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
                    with archive.open("data.bin", "w") as data:
                        for name, (offset, length) in sorted(new_entries.items(), key=lambda entry: entry[1]):
                            old_offset, old_length = old_entries.get(name, (0, 0))
                            if length != old_length or old[old_offset:old_offset + length] != new[offset:offset + length]:
                                continue
                            if cursor < offset:
                                ranges.append((None, offset - cursor))
                                data.write(new[cursor:offset])
                            ranges.append((old_offset, length))
                            cursor = offset + length
                        if cursor < len(new):
                            ranges.append((None, len(new) - cursor))
                            data.write(new[cursor:])
                    archive.writestr("ranges.json", json.dumps(ranges, separators=(",", ":")))
    if target.stat().st_size >= asset["size"]:
        target.unlink()
        return None
    reconstructed = output / "patch-verification.exe"
    try:
        apply_patch(previous, target, reconstructed, asset)
    finally:
        reconstructed.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("previous_version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not version_parts(args.previous_version):
        parser.error("Expected a numeric previous version")
    package = create_patch(args.previous, args.current, args.previous_version, args.output)
    if package:
        print(package)
