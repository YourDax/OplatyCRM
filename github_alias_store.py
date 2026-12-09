"""Read and update the private school-alias journal through GitHub Contents."""
from __future__ import annotations

import base64
import ctypes
import json
import re
from ctypes import wintypes
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


GITHUB_REPOSITORY = "YourDax/oplati-school-aliases"
GITHUB_SOURCE = f"https://github.com/{GITHUB_REPOSITORY}"
TOKEN_URL = ("https://github.com/settings/personal-access-tokens/new"
             "?name=Oplati+school+aliases&target_name=YourDax&contents=write")
FILE_LIMIT = 900_000


class GitHubSyncError(OSError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DataBlob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect_token(data: bytes, *, encrypt: bool) -> bytes:
    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    given, result = DataBlob(len(data), source), DataBlob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not operation(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.length)
    finally:
        kernel.LocalFree(result.data)


class GitHubAliasStore:
    def __init__(self, token_path: Path, *, ref="main"):
        self.token_path = token_path
        self.endpoint = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/school-aliases.json"
        self.ref = ref
        self.opener = build_opener(NoRedirect())
        self.cached = None

    def token(self):
        try:
            return protect_token(self.token_path.read_bytes(), encrypt=False).decode("ascii")
        except FileNotFoundError:
            return ""
        except (OSError, ValueError):
            raise GitHubSyncError("Не удалось прочитать токен GitHub. Подключите GitHub заново.") from None

    def save_token(self, token):
        encrypted = protect_token(token.encode("ascii"), encrypt=True)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.token_path.with_suffix(".tmp")
        try:
            temporary.write_bytes(encrypted)
            temporary.replace(self.token_path)
        finally:
            temporary.unlink(missing_ok=True)

    def request(self, token, *, payload=None, etag=None):
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Oplati-School-Aliases"}
        if etag:
            headers["If-None-Match"] = etag
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.endpoint + f"?ref={self.ref}" if payload is None else self.endpoint,
                          method="GET" if payload is None else "PUT", headers=headers,
                          data=None if payload is None else json.dumps(payload).encode("utf-8"))
        try:
            with self.opener.open(request, timeout=7) as response:
                raw = response.read(2 * FILE_LIMIT + 1)
                return response.status, json.loads(raw), response.headers.get("ETag")
        except HTTPError as error:
            status = error.code
            error.close()
            if status in (304, 409, 422):
                return status, None, None
            if status in (401, 403, 404):
                raise GitHubSyncError("GitHub отказал в доступе. Проверьте токен и права Contents.") from None
            raise GitHubSyncError(f"GitHub вернул ошибку HTTP {status}.") from None
        except (URLError, TimeoutError, ValueError) as error:
            raise GitHubSyncError("GitHub недоступен. Изменения сохранены на компьютере.") from error

    def read(self, token, *, use_cache=True):
        cached = self.cached if use_cache else None
        status, response, etag = self.request(token, etag=cached[0] if cached else None)
        if status == 304 and cached:
            return cached[1], cached[2]
        try:
            if status != 200 or response["type"] != "file" or response["encoding"] != "base64":
                raise ValueError()
            if response["size"] > FILE_LIMIT or not re.fullmatch(r"[a-f0-9]{40}", response["sha"]):
                raise ValueError()
            data = json.loads(base64.b64decode(response["content"]))
            if data["version"] != 1 or not isinstance(data["batches"], dict):
                raise ValueError()
            batches = data["batches"]
        except (KeyError, TypeError, ValueError):
            raise GitHubSyncError("Неверный формат общего справочника GitHub.") from None
        self.cached = etag, response["sha"], batches
        return response["sha"], batches

    def exchange(self, token, pending, validate):
        for attempt in range(3):
            sha, accepted = self.read(token, use_cache=attempt == 0)
            validate(accepted)
            if any(batch in accepted and accepted[batch] != rows for batch, rows in pending.items()):
                raise GitHubSyncError("GitHub вернул другую версию сохранённого изменения.")
            changes = {batch: rows for batch, rows in pending.items() if batch not in accepted}
            if not changes:
                return accepted
            merged = {**accepted, **changes}
            data = json.dumps({"version": 1, "batches": merged}, ensure_ascii=False,
                              sort_keys=True, separators=(",", ":")).encode("utf-8")
            if len(data) > FILE_LIMIT:
                raise GitHubSyncError("Общий справочник достиг максимального размера.")
            status, _, _ = self.request(token, payload={"message": "Update school aliases",
                "content": base64.b64encode(data).decode("ascii"), "sha": sha, "branch": self.ref})
            if status in (200, 201):
                self.cached = None
                return merged
        raise GitHubSyncError("Справочник изменился во время записи. Повторите синхронизацию.")
