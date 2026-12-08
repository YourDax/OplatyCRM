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
from threading import Event, Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

VERSION = Path(__file__).with_name("VERSION").read_text(encoding="utf-8-sig").strip()
APP_EXE = "Oplati.exe"
PORTABLE_EXE = "Oplati-portable.exe"
RELEASE_API = "https://api.github.com/repos/YourDax/OplatyCRM/releases/latest"
RELEASE_DOWNLOAD = "https://github.com/YourDax/OplatyCRM/releases/download"
RELEASES_PAGE = "https://github.com/YourDax/OplatyCRM/releases/latest"
LAUNCH_ENV = "OPLATI_UPDATE_LAUNCH"
REPLACE_ENV = "OPLATI_UPDATE_REPLACE"
MAX_DOWNLOAD = 250 * 1024 * 1024
START_LIMIT = 40
RETRY_START_AFTER = 300
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


class UpdateControl:
    def __init__(self):
        self.cancelled = Event()
        self._lock = Lock()
        self._starting = False

    def skip(self):
        with self._lock:
            if self._starting:
                return False
            self.cancelled.set()
            return True

    def claim_start(self):
        with self._lock:
            if self.cancelled.is_set():
                return False
            self._starting = True
            return True

    def check(self):
        if self.cancelled.is_set():
            raise UpdateSkipped()


class UpdateSkipped(Exception):
    pass


def version_parts(version):
    if isinstance(version, str) and re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", version):
        return tuple(map(int, version.split(".")))
    return ()


def select_asset(release, current, *, allow_legacy=True):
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
    verified = {}
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("state") != "uploaded":
            continue
        name = asset.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            continue
        if asset.get("browser_download_url") != f"{RELEASE_DOWNLOAD}/{tag}/{name}":
            continue
        digest, size = asset.get("digest"), asset.get("size")
        if isinstance(digest, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            if type(size) is int and 0 < size <= MAX_DOWNLOAD:
                verified[name] = asset
    portable = verified.get(PORTABLE_EXE)
    if portable:
        patches = {name: asset for name, asset in verified.items()
                   if re.fullmatch(r"Oplati-from-v[0-9.]+-[a-f0-9]{64}\.zip", name)
                   and asset["size"] < portable["size"]}
        return version, {**portable, "patches": patches}
    # A release that advertises a full asset must never run its bridge as the app.
    if allow_legacy and not any(isinstance(asset, dict) and asset.get("name") == PORTABLE_EXE for asset in assets):
        if APP_EXE in verified:
            return version, verified[APP_EXE]
    return None


def fetch(url, timeout=8, *, offset=0):
    headers = {"User-Agent": f"Oplati/{VERSION}", "Cache-Control": "no-cache"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    return urlopen(Request(url, headers=headers), timeout=timeout)


def latest_release(current, *, allow_legacy=True):
    with fetch(RELEASE_API) as response:
        release = json.loads(response.read(1024 * 1024))
    selected = select_asset(release, current, allow_legacy=allow_legacy)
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


def stage_release(root, current, progress, *, control=None, base=None, allow_legacy=True):
    control = control or UpdateControl()
    progress("Проверяю обновления…")

    def check_latest():
        control.check()
        return latest_release(current, allow_legacy=allow_legacy)

    selected = retry_network(check_latest)
    control.check()
    if selected is None:
        return None

    version, asset = selected
    build = root / version
    if recently_failed(build):
        raise OSError("The latest release failed to start recently")
    build.mkdir(exist_ok=True)
    executable = build / APP_EXE
    if file_matches(executable, asset):
        return build
    patches = asset.get("patches", {})
    patch = None
    if base and any(name.startswith(f"Oplati-from-v{VERSION}-") for name in patches):
        try:
            with base.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            patch = patches.get(f"Oplati-from-v{VERSION}-{digest}.zip")
        except OSError:
            pass
    if patch:
        from update_patch import apply_patch

        try:
            archive = retry_network(lambda: download_asset(build, patch, progress, control))
            try:
                progress(f"Применяю обновление v{version}…")
                apply_patch(base, archive, executable, asset, control.check)
                return build
            finally:
                archive.unlink(missing_ok=True)
        except (OSError, ValueError):
            control.check()
            progress(f"Скачиваю полную версию v{version}…")
    retry_network(lambda: download_asset(build, asset, progress, control)).replace(executable)
    return build


def file_matches(path, asset):
    try:
        if path.stat().st_size != asset["size"]:
            return False
        with path.open("rb") as file:
            return f"sha256:{hashlib.file_digest(file, 'sha256').hexdigest()}" == asset["digest"]
    except FileNotFoundError:
        return False


def download_asset(build, asset, progress, control):
    control.check()
    partial = build / f"{asset['digest'][7:]}.download"
    size = asset["size"]
    offset = partial.stat().st_size if partial.exists() else 0
    if offset >= size:
        if file_matches(partial, asset):
            return partial
        partial.unlink()
        offset = 0

    def show(received):
        progress(f"Скачиваю v{build.name}… {received / 1e6:.1f} / {size / 1e6:.1f} МБ "
                 f"({received * 100 // size}%)")

    show(offset)
    try:
        response = fetch(asset["browser_download_url"], timeout=8, offset=offset)
    except HTTPError as error:
        if not offset or error.code != 416:
            raise
        error.close()
        partial.unlink(missing_ok=True)
        offset = 0
        response = fetch(asset["browser_download_url"], timeout=8)
    with response:
        status = getattr(response, "status", 200)
        if status == 206:
            content_range = CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", ""))
            if not offset or not content_range or tuple(map(int, content_range.groups())) != (offset, size - 1, size):
                partial.unlink(missing_ok=True)
                raise ConnectionError("Unexpected update Content-Range")
        elif status == 200:
            offset = 0
        else:
            raise OSError("Unexpected update HTTP status")
        control.check()
        received = offset
        percent = received * 100 // size
        with partial.open("ab" if offset else "wb") as output:
            while chunk := response.read1(1024 * 1024):
                control.check()
                received += len(chunk)
                if received > size:
                    break
                output.write(chunk)
                downloaded = received * 100 // size
                if downloaded != percent:
                    percent = downloaded
                    show(received)
    if received < size:
        raise ConnectionError("Update download was incomplete")
    if not file_matches(partial, asset) or received > size:
        partial.unlink(missing_ok=True)
        if offset:
            raise ConnectionError("Resumed update failed integrity verification")
        raise OSError("Update failed integrity verification")
    return partial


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
    return start_executable(build / APP_EXE, build.parent, args, replacement)


def start_executable(executable, root, args, replacement=None):
    # The new process stays hidden until its window is ready and the launcher accepts it.
    launch = Path(tempfile.mkdtemp(prefix="launch-", dir=root))
    accepted = False
    try:
        environment = {**os.environ, LAUNCH_ENV: str(launch), "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        environment.pop(REPLACE_ENV, None)
        if replacement:
            environment[REPLACE_ENV] = replacement
        process = subprocess.Popen([str(executable), *args], env=environment)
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


def select_version(root, args, progress, launcher=None, *, report_error=lambda _: None,
                   control=None, bridge=False, replacement=None):
    """Return whether a newer process took over. Only one launcher stages files at a time."""
    import msvcrt

    control = control or UpdateControl()
    current = "0.0.0" if bridge else VERSION
    root.mkdir(parents=True, exist_ok=True)
    with (root / "startup.lock").open("a+b") as lock:
        deadline = time.monotonic() + 180
        while not control.cancelled.is_set():
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    report_error("Проверка обновлений занята другим запуском программы.")
                    return False
                time.sleep(0.25)
        else:
            return False
        cached = sorted(
            (build for build in root.iterdir()
             if version_parts(build.name) > version_parts(current)
             and (build / "verified-start").is_file()
             and not (build / "failed").exists()
             and (build / APP_EXE).is_file()),
            key=lambda build: version_parts(build.name),
            reverse=True,
        )
        try:
            # A bridge always checks Latest so a cached fallback cannot hide an incomplete install.
            current = cached[0].name if cached and not bridge else current
            candidate = stage_release(root, current, progress, control=control,
                                      base=None if bridge else launcher, allow_legacy=not bridge)
        except UpdateSkipped:
            return False
        except (OSError, ValueError, HTTPException):
            report_error("Не удалось получить обновление. Нажмите номер версии, чтобы проверить ещё раз.")
            candidate = None

        if launcher is not None and not launcher.is_relative_to(root):
            try:
                replacement = json.dumps([str(launcher), file_identity(launcher)])
            except OSError:
                pass
        for build in dict.fromkeys(([candidate] if candidate else []) + cached):
            if not control.claim_start():
                return False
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
