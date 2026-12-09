"""HTTPS client for automatic school-alias synchronization."""

from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from alias_cloud_protocol import MAX_JOURNAL_BYTES, decode_journal, encode_journal


ALIAS_CLOUD_SOURCE = "oplati:school-alias-cloud"
DEFAULT_ALIAS_ENDPOINT = (
    "https://oplati-school-aliases-tikhonenkov2004-jm37.onreza.app/v1/school-aliases"
)


class CloudSyncError(OSError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CloudAliasStore:
    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.opener = build_opener(NoRedirect())
        self.cached = None

    def exchange(self, pending):
        if pending:
            data = encode_journal(pending)
            if len(data) > MAX_JOURNAL_BYTES:
                raise CloudSyncError("Очередь сокращений превысила допустимый размер.")
            return self.request(data)
        return self.request(None)

    def request(self, data):
        headers = {"Accept": "application/json", "User-Agent": "Oplati-School-Aliases"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        elif self.cached and self.cached[0]:
            headers["If-None-Match"] = self.cached[0]
        request = Request(self.endpoint, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(MAX_JOURNAL_BYTES + 1)
                etag = response.headers.get("ETag")
            if len(raw) > MAX_JOURNAL_BYTES:
                raise ValueError()
            batches = decode_journal(raw)
            self.cached = etag, batches
            return batches
        except HTTPError as error:
            status = error.code
            error.close()
            if status == 304 and data is None and self.cached:
                return self.cached[1]
            raise CloudSyncError(f"Общий справочник вернул ошибку HTTP {status}.") from None
        except OSError:
            raise CloudSyncError("Общий справочник недоступен. Изменения сохранены на компьютере.") from None
        except (ValueError, RecursionError):
            raise CloudSyncError("Общий справочник вернул некорректные данные.") from None
