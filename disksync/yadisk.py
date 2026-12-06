"""Клиент REST API Яндекс-диска на стандартной библиотеке (urllib), без сторонних пакетов.

Документация API: https://yandex.ru/dev/disk-api/doc/ru/
Для доступа к Диску используется OAuth-токен.
Пути вида "app:/файл" (папка приложения) или "disk:/Папка/файл".
"""

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://cloud-api.yandex.net/v1/disk"
INFO_FIELDS = "name,path,type,size,sha256,md5,created,modified"


class DiskError(Exception):
    """Ошибка Яндекс-диска. Текст сообщения можно показывать пользователю."""

    def __init__(self, message, status=None, code=""):
        super().__init__(message)
        self.status = status
        self.code = code


class DiskUnavailable(DiskError):
    """Нет связи, тайм-аут или временный сбой на стороне Яндекса: можно повторить позже."""


class DiskAuthError(DiskError):
    """Токен не подходит или истёк."""


class DiskNotFound(DiskError):
    pass


class DiskConflict(DiskError):
    """Ресурс уже существует (или конфликт пути)."""


class YandexDisk:
    def __init__(self, token, timeout=20, opener=None):
        self.token = token
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen

    # --- низкий уровень -------------------------------------------------

    def _call(self, method, url, data=None, headers=None, auth=True):
        req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
        if auth:
            req.add_header("Authorization", f"OAuth {self.token}")
        req.add_header("Accept", "application/json")
        try:
            with self._open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            raise _error(e.code, e.read()) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            reason = getattr(e, "reason", None) or e
            raise DiskUnavailable(f"Нет связи с Яндекс-диском ({reason}).") from e

    def _api(self, method, endpoint, **params):
        url = f"{API}{endpoint}?{urllib.parse.urlencode(params)}"
        status, body = self._call(method, url)
        return status, (json.loads(body) if body else {})

    def _wait(self, status, link, what):
        """Копирование и удаление могут выполняться асинхронно (202): ждём окончания операции."""
        if status != 202 or not link.get("href"):
            return
        for _ in range(30):
            _, body = self._call("GET", link["href"])
            op = json.loads(body) if body else {}
            if op.get("status") == "success":
                return
            if op.get("status") == "failed":
                raise DiskError(f"Яндекс-диск не смог выполнить операцию: {what}.")
            time.sleep(1)
        raise DiskUnavailable(f"Яндекс-диск слишком долго выполняет операцию: {what}.")

    # --- операции ---------------------------------------------------------

    def info(self, path):
        """Метаданные файла или папки; None, если их нет."""
        try:
            return self._api("GET", "/resources", path=path, fields=INFO_FIELDS)[1]
        except DiskNotFound:
            return None

    def mkdir(self, path):
        """Создать папку. True — создана, False — уже была."""
        try:
            self._api("PUT", "/resources", path=path)
            return True
        except DiskConflict:
            return False

    def upload(self, path, data, overwrite=True):
        _, link = self._api("GET", "/resources/upload", path=path, overwrite=str(overwrite).lower())
        self._call(
            link.get("method", "PUT"),
            link["href"],
            data=data,
            headers={"Content-Type": "application/octet-stream"},
            auth=False,
        )

    def download(self, path):
        _, link = self._api("GET", "/resources/download", path=path)
        return self._call("GET", link["href"], auth=False)[1]

    def copy(self, src, dst, overwrite=False):
        params = {"from": src, "path": dst, "overwrite": str(overwrite).lower()}
        status, link = self._api("POST", "/resources/copy", **params)
        self._wait(status, link, f"копирование {src}")

    def move(self, src, dst, *, overwrite=False):
        """Переместить ресурс по полному пути назначения."""
        status, link = self._api("POST", "/resources/move", **{"from": src, "path": dst, "overwrite": str(overwrite).lower()})
        self._wait(status, link, f"перемещение {src}")

    def delete(self, path, permanently=True):
        """Удалить файл или папку. False, если удалять было нечего."""
        try:
            status, link = self._api("DELETE", "/resources", path=path, permanently=str(permanently).lower())
        except DiskNotFound:
            return False
        self._wait(status, link, f"удаление {path}")
        return True

    def listdir(self, path, limit=1000):
        """Содержимое папки: список словарей с name, type, size, created, modified. Нет папки — пустой список."""
        try:
            _, body = self._api("GET", "/resources", path=path, limit=limit, sort="name")
        except DiskNotFound:
            return []
        return body.get("_embedded", {}).get("items", [])


def _error(status, body):
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        payload = {}
    code = payload.get("error", "")
    detail = payload.get("description") or payload.get("message") or ""
    suffix = f" ({detail})" if detail else ""
    if status in (401, 403):
        return DiskAuthError(
            "Доступ к Яндекс-диску не подтверждён. Повторите подключение.",
            status,
            code,
        )
    # 409 DiskPathDoesntExistsError — нет родительской папки, это не «уже существует».
    if status == 404 or code == "DiskPathDoesntExistsError":
        return DiskNotFound(f"На Яндекс-диске нет такого файла или папки{suffix}.", status, code)
    if status == 409:
        return DiskConflict(f"На Яндекс-диске такой ресурс уже есть{suffix}.", status, code)
    if status == 507:
        return DiskError("На Яндекс-диске закончилось место.", status, code)
    if status == 429 or status >= 500:
        return DiskUnavailable(f"Яндекс-диск временно недоступен (код {status}){suffix}.", status, code)
    return DiskError(f"Ошибка Яндекс-диска (код {status}){suffix}.", status, code)
