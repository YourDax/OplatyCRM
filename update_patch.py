"""Rebuild a verified portable EXE from unchanged ranges and new bytes."""
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from updater import file_matches


def apply_patch(base, package, target, asset, check=lambda: None):
    pending = target.with_suffix(".assembling")
    try:
        with ZipFile(package) as archive, base.open("rb") as original:
            recipe = archive.getinfo("ranges.json")
            data = archive.getinfo("data.bin")
            if recipe.file_size > 1024 * 1024 or data.file_size > asset["size"]:
                raise ValueError("Update patch is too large")
            ranges = json.loads(archive.read(recipe))
            if not isinstance(ranges, list):
                raise ValueError("Invalid update ranges")
            base_size = Path(base).stat().st_size
            written = 0
            with archive.open(data) as new, pending.open("wb") as output:
                for offset, length in ranges:
                    check()
                    if type(length) is not int or length <= 0 or written + length > asset["size"]:
                        raise ValueError("Invalid update range length")
                    source = new
                    if offset is not None:
                        if type(offset) is not int or offset < 0 or offset + length > base_size:
                            raise ValueError("Invalid update range offset")
                        source = original
                        original.seek(offset)
                    remaining = length
                    while remaining:
                        check()
                        chunk = source.read(min(remaining, 1024 * 1024))
                        if not chunk:
                            raise ValueError("Incomplete update range")
                        output.write(chunk)
                        remaining -= len(chunk)
                    written += length
                if new.read(1):
                    raise ValueError("Unexpected update patch data")
        if not file_matches(pending, asset):
            raise ValueError("Patched EXE failed integrity verification")
        pending.replace(target)
    except (BadZipFile, KeyError, TypeError, NotImplementedError, ZlibError) as error:
        raise ValueError("Invalid update patch") from error
    finally:
        pending.unlink(missing_ok=True)
