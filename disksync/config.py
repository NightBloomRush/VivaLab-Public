"""Настройки синхронизации: файл vivalab.ini в корне проекта и переменные окружения.

Файл vivalab.ini хранит настройки подключения и токен.
Если токена нет, синхронизация выключена и программа работает только с локальной базой.
"""

import configparser
import getpass
import os
import socket
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SyncConfig:
    token: str
    remote_dir: str
    db_path: Path
    local_dir: Path
    user_name: str
    machine: str

    @property
    def enabled(self):
        return bool(self.token)


def _default_user():
    try:
        return getpass.getuser()
    except Exception:  # getuser падает, если имя пользователя нельзя определить
        return "пользователь"


def load_config(config_file, db_path, local_dir, environ=None):
    environ = os.environ if environ is None else environ
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_file, encoding="utf-8")

    def value(env, section, key, default=""):
        return (environ.get(env) or parser.get(section, key, fallback="") or default).strip()

    return SyncConfig(
        token=value("VIVALAB_YADISK_TOKEN", "yadisk", "token"),
        remote_dir=value("VIVALAB_YADISK_FOLDER", "yadisk", "folder", "app:/"),
        db_path=Path(db_path),
        local_dir=Path(value("VIVALAB_LOCAL_DIR", "local", "folder") or local_dir),
        user_name=value("VIVALAB_USER", "local", "user_name") or _default_user(),
        machine=socket.gethostname() or "ПК",
    )


# --- первый запуск: подключение из программы (disksync/firstrun.py) -----------------

# ClientID приложения VivaLab в Яндекс OAuth с доступом к папке приложения на Диске.
YANDEX_CLIENT_ID = "d3d0b93b951b43499e51cd27362be880"


def client_id(config_file, environ=None):
    environ = os.environ if environ is None else environ
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_file, encoding="utf-8")
    return (environ.get("VIVALAB_YADISK_CLIENT_ID") or parser.get("yadisk", "client_id", fallback="")
            or YANDEX_CLIENT_ID).strip()


def authorize_url(client):
    return f"https://oauth.yandex.ru/authorize?response_type=token&client_id={client}" if client else ""


def extract_token(text):
    """Токен из того, что вставили: сам токен или весь адрес страницы Яндекса с #access_token=…"""
    text = (text or "").strip()
    if "access_token=" in text:
        text = text.split("access_token=", 1)[1].split("&", 1)[0]
    token = text.strip().strip("'\"")
    return "" if any(ch.isspace() for ch in token) else token


def write_config(config_file, token):
    """Записать vivalab.ini. Пустой токен — работа без облака. Остальные настройки не трогаем."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_file, encoding="utf-8")
    for section in ("yadisk", "local"):
        if not parser.has_section(section):
            parser.add_section(section)
    parser.set("yadisk", "token", token)
    if not parser.has_option("yadisk", "folder"):
        parser.set("yadisk", "folder", "app:/")
    path = Path(config_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as f:
        f.write("; Настройки VivaLab на этом ПК. В token – доступ к Яндекс-диску лаборатории: не пересылайте.\n")
        parser.write(f)
    temp.replace(path)
