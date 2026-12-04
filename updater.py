"""Start a verified GitHub release from the local Windows profile."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

VERSION = Path(__file__).with_name("VERSION").read_text(encoding="utf-8-sig").strip()
APP_EXE = "Oplati.exe"
RELEASE_API = "https://api.github.com/repos/YourDax/OplatyCRM/releases/latest"
RELEASE_DOWNLOAD = "https://github.com/YourDax/OplatyCRM/releases/download"
RELEASES_PAGE = "https://github.com/YourDax/OplatyCRM/releases/latest"
LAUNCH_ENV = "OPLATI_UPDATE_LAUNCH"
REPLACE_ENV = "OPLATI_UPDATE_REPLACE"
MAX_DOWNLOAD = 250 * 1024 * 1024
START_LIMIT = 40
RETRY_START_AFTER = 300


def version_parts(version):
    if isinstance(version, str) and re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version):
        return tuple(map(int, version.split(".")))
    return ()


def select_asset(release, current):
    if not isinstance(release, dict):
        return None
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        return None
    version = tag[1:]
    if version_parts(version) <= version_parts(current) or release.get("draft") or release.get("prerelease"):
        return None
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("name") != APP_EXE or asset.get("state") != "uploaded":
            continue
        if asset.get("browser_download_url") != f"{RELEASE_DOWNLOAD}/{tag}/{APP_EXE}":
            continue
        digest, size = asset.get("digest"), asset.get("size")
        if isinstance(digest, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            if type(size) is int and 0 < size <= MAX_DOWNLOAD:
                return version, asset
    return None


def fetch(url, timeout=8):
    headers = {"User-Agent": f"Oplati/{VERSION}", "Cache-Control": "no-cache"}
    return urlopen(Request(url, headers=headers), timeout=timeout)


def latest_release(current):
    with fetch(RELEASE_API) as response:
        release = json.loads(response.read(1024 * 1024))
    selected = select_asset(release, current)
    if selected is None and isinstance(release, dict):
        tag = release.get("tag_name", "")
        if (isinstance(tag, str) and tag.startswith("v")
                and version_parts(tag[1:]) > version_parts(current)
                and not (release.get("draft") or release.get("prerelease"))):
            raise OSError("The latest release has no verified Windows executable")
    return selected


def retry_network(operation):
    try:
        return operation()
    except HTTPError as error:
        if error.code not in (408, 500, 502, 503, 504):
            raise
    except (URLError, TimeoutError, ConnectionError, HTTPException):
        pass
    time.sleep(0.5)
    return operation()


def recently_failed(build):
    try:
        return time.time() - (build / "failed").stat().st_mtime < RETRY_START_AFTER
    except FileNotFoundError:
        return False


def stage_release(root, current, progress):
    progress("Проверяю обновления…")
    selected = retry_network(lambda: latest_release(current))
    if selected is None:
        return None

    version, asset = selected
    build = root / version
    if recently_failed(build):
        raise OSError("The latest release failed to start recently")
    build.mkdir(exist_ok=True)
    retry_network(lambda: download_release(build, asset, progress))
    return build


def download_release(build, asset, progress):
    version = build.name
    partial = build / "Oplati.download"
    size = asset["size"]
    digest = hashlib.sha256()
    received, percent = 0, 0
    deadline = time.monotonic() + 120
    progress(f"Скачиваю версию {version}… 0%")
    try:
        with fetch(asset["browser_download_url"], timeout=15) as response, partial.open("wb") as output:
            while chunk := response.read1(1024 * 1024):
                received += len(chunk)
                if received > size or time.monotonic() > deadline:
                    raise OSError("Update exceeded its size or time limit")
                digest.update(chunk)
                output.write(chunk)
                downloaded = received * 100 // size
                if downloaded != percent:
                    percent = downloaded
                    progress(f"Скачиваю версию {version}… {percent}%")
        if received != size:
            raise ConnectionError("Update download was incomplete")
        if f"sha256:{digest.hexdigest()}" != asset["digest"]:
            raise OSError("Update failed integrity verification")
        partial.replace(build / APP_EXE)
    finally:
        partial.unlink(missing_ok=True)


def file_identity(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def replace_launcher(source, request, wait_seconds=15):
    """Replace the old EXE once Windows releases it. Runs once in the new instance."""
    import msvcrt

    pending = None
    try:
        filename, expected = json.loads(request)
        target = Path(filename)
        if not target.is_absolute() or target == source or file_identity(target) != expected:
            return False
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".oplati-", suffix=".tmp",
                                         delete=False) as output:
            pending = Path(output.name)
            with source.open("rb") as original:
                shutil.copyfileobj(original, output)

        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                # Serialize concurrent replacements and recheck the original under the lock.
                with (source.parent.parent / "startup.lock").open("a+b") as lock:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    if file_identity(target) != expected:
                        return False
                    pending.replace(target)
                return True
            except PermissionError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.2)
    except (OSError, ValueError, TypeError):
        return False
    finally:
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass


def start_build(build, args, replacement=None):
    # The new process stays hidden until its window is ready and the launcher accepts it.
    launch = Path(tempfile.mkdtemp(prefix="launch-", dir=build.parent))
    accepted = False
    try:
        environment = {**os.environ, LAUNCH_ENV: str(launch), "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        if replacement:
            environment[REPLACE_ENV] = replacement
        process = subprocess.Popen([str(build / APP_EXE), *args], env=environment)
        deadline = time.monotonic() + START_LIMIT
        while process.poll() is None and time.monotonic() < deadline:
            if (launch / "ready").is_file():
                (launch / "accepted").touch()
                accepted = True
                return True
            time.sleep(0.1)
    except OSError:
        pass
    finally:
        if not accepted:
            try:
                (launch / "ready").unlink(missing_ok=True)
                launch.rmdir()
            except OSError:
                pass
    return False


def confirm_start(launch):
    try:
        (launch / "ready").touch()
        deadline = time.monotonic() + START_LIMIT
        while launch.is_dir() and time.monotonic() < deadline:
            if (launch / "accepted").is_file():
                (launch / "accepted").unlink()
                (launch / "ready").unlink()
                launch.rmdir()
                return True
            time.sleep(0.1)
    except OSError:
        pass
    return False


def select_version(root, args, progress, launcher=None, *, report_error=lambda _: None):
    """Return whether a newer process took over. Only one launcher stages files at a time."""
    import msvcrt

    root.mkdir(parents=True, exist_ok=True)
    with (root / "startup.lock").open("a+b") as lock:
        deadline = time.monotonic() + 180
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    report_error("Проверка обновлений занята другим запуском программы.")
                    return False
                time.sleep(0.25)
        cached = sorted(
            (build for build in root.iterdir()
             if version_parts(build.name) > version_parts(VERSION)
             and (build / "verified-start").is_file()
             and not (build / "failed").exists()
             and (build / APP_EXE).is_file()),
            key=lambda build: version_parts(build.name),
            reverse=True,
        )
        try:
            candidate = stage_release(root, cached[0].name if cached else VERSION, progress)
        except (OSError, ValueError, HTTPException):
            report_error("Не удалось получить обновление. Нажмите номер версии, чтобы проверить ещё раз.")
            candidate = None

        replacement = None
        if launcher is not None and not launcher.is_relative_to(root):
            try:
                replacement = json.dumps([str(launcher), file_identity(launcher)])
            except OSError:
                pass
        for build in ([candidate] if candidate else []) + cached:
            progress(f"Запускаю версию {build.name}…")
            if start_build(build, args, replacement):
                try:
                    (build / "failed").unlink(missing_ok=True)
                    (build / "verified-start").touch()
                    # Keep this release and the previous working one for offline fallback.
                    keep = {build, *cached[:1]}
                    for old in cached:
                        if old not in keep:
                            (old / APP_EXE).unlink(missing_ok=True)
                            (old / "verified-start").unlink(missing_ok=True)
                            old.rmdir()
                except OSError:
                    pass
                return True
            try:
                (build / "failed").touch()
                (build / "verified-start").unlink(missing_ok=True)
                (build / APP_EXE).unlink(missing_ok=True)
            except OSError:
                pass
            report_error(f"Версия v{build.name} не запустилась. Попытка повторится при следующем запуске через 5 минут.")
            progress("Запускаю предыдущую версию…")
    return False
