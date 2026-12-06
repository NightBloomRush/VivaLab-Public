"""Синхронизация базы SQLite с Яндекс-диском (вариант «а» из PLAN.md).

Как это устроено:

- Программа всегда работает с локальной базой (DATABASES['default']['NAME']). Если облако
  недоступно, данные всё равно можно смотреть.
- В облаке лежит копия базы `vivalab.sqlite3`. Когда никто на этом ПК не правит, программа
  сама берёт из облака более новую версию. Перед заменой локальная база копируется в
  `local/backups/`.
- Править можно, только взяв блокировку: папку `lock/` в облаке. Создание папки атомарно,
  поэтому блокировку получает только один ПК; в `lock/owner.json` записано, кто это.
  Если блокировка уже взята, связь пропала, правку можно продолжать: изменения копятся на ПК
  и отправляются, когда связь вернётся.
- Если связи нет с самого начала, правку всё равно можно начать (решение 17.11, PLAN.md п. 13):
  изменения пишутся в локальную базу, а блокировку программа берёт, как только связь вернётся.
  Если за это время базу в облаке изменили с другого ПК, облако не перезаписывается: это
  конфликт, как и ниже.
- Правки в интерфейсе отправляются в фоне после завершения сессии. До этого их можно отменить.
  Перед отправкой проверяем, что блокировка ещё наша и в облаке та версия, от которой мы
  начинали. Иначе облако не перезаписываем: состояние становится «конфликт», наша копия
  сохраняется отдельно, а решает человек (страница «Облако»).
- Когда правка закончена, в облаке делается резервная копия (`backups/`) и выкладываются
  таблица по клеткам для просмотра с телефона (`Клетки.xlsx`) и весь реестр (`Реестр.xlsx`):
  его можно открыть и без программы.

Состояние синхронизации этого ПК лежит в `local/sync_state.json`.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from .yadisk import DiskAuthError, DiskConflict, DiskError, DiskNotFound, DiskUnavailable, YandexDisk

log = logging.getLogger(__name__)
local_writes = threading.RLock()  # сохранение в интерфейсе и замена базы не должны пересекаться


@contextmanager
def timed_cloud_step(label):
    started = time.monotonic()
    try:
        yield
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= 5:
            log.warning("Облако, %s: %.1f с", label, elapsed)

REMOTE_DB = "vivalab.sqlite3"
LOCK_DIR = "lock"
LOCK_FILE = "lock/owner.json"
EXPIRED_LOCKS_DIR = "expired-locks"
BACKUP_DIR = "backups"
CONFLICT_DIR = "conflicts"
PHONE_TABLE = "Клетки.xlsx"
REGISTRY_TABLE = "Реестр.xlsx"

PUSH_DELAY = 5  # с после последнего изменения до отправки
RETRY_DELAYS = (15, 30, 60, 120, 300)  # повторы отправки, когда нет связи
HEARTBEAT_EVERY = 5 * 60  # как часто правящий ПК подтверждает блокировку
LOCK_STALE_AFTER = 15 * 60  # блокировка без подтверждений истекает
CONNECT_TIMEOUT = 15 * 60  # после этого продолжить попытки можно кнопкой
IDLE_RELEASE_AFTER = 2 * 60 * 60  # правку без изменений заканчиваем сами
REFRESH_EVERY = 2 * 60  # как часто смотрим, не появилась ли новая версия
LOCAL_BACKUPS = (14, 5)  # хранить: все за N дней, но не меньше M последних
CLOUD_BACKUPS = (30, 10)
BACKUP_CHECK_EVERY = 7 * 24 * 60 * 60  # раз в неделю проверяем, что последние копии открываются
BACKUP_CHECK_RETRY = 6 * 60 * 60  # не было связи с облаком — попробуем снова через 6 ч

BACKUP_RE = re.compile(r"^vivalab_(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})")
BACKUP_TIME = "%Y-%m-%d_%H-%M-%S"

CONFLICT_OFFLINE = (
    "Пока на этом ПК правили без связи, базу в облаке изменили с другого ПК. Облако не перезаписано, "
    "копия базы этого ПК сохранена. Выберите, какую версию оставить."
)
NEVER_SYNCED = (
    "Нет связи с облаком, а этот ПК ещё ни разу не получал из него базу. "
    "Начать правку можно, когда появится связь."
)

CONFLICT_LOCAL_CHANGES = (
    "На этом ПК есть изменения, которые не попали в облако, а в облаке уже другая версия базы. "
    "Объединить их программа не может: выберите, какую версию оставить."
)


CONNECT_TIMEOUT_MESSAGE = "За 15 минут подключиться к облаку не удалось. Попытки остановлены."


class SyncError(Exception):
    """Ошибка синхронизации. Текст можно показывать пользователю."""


class LockedByOther(SyncError):
    def __init__(self, lock):
        self.lock = lock
        since = f" с {_fmt(lock.since)}" if lock.since else ""
        super().__init__(f"Сейчас изменения вносит {lock.label}{since}. Дождитесь окончания правки.")


class LockLost(SyncError):
    pass


class ConflictError(SyncError):
    pass


class IncompatibleVersion(SyncError):
    pass


class BadDownload(SyncError):
    pass


@dataclass
class LockInfo:
    user: str = "?"
    machine: str = "?"
    session: str = ""
    since: float = 0
    heartbeat: float = 0

    @property
    def identity(self):
        return sha256(f"{self.session}:{self.since}".encode("utf-8"))

    @property
    def label(self):
        return f"{self.user} ({self.machine})"

    @property
    def expires_at(self):
        last_signal = self.heartbeat or self.since
        return last_signal + LOCK_STALE_AFTER if last_signal else 0

    def is_stale(self, now):
        return bool(self.expires_at and now >= self.expires_at)

    @classmethod
    def from_dict(cls, data):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class State:
    base_sha256: str = ""  # версия в облаке, от которой происходит локальная база
    base_modified: str = ""
    base_migrations: list = field(default_factory=list)
    pending_sha256: str = ""  # отправили, но облако ещё не подтвердило
    change_seq: int = 0  # растёт при каждом изменении
    pushed_seq: int = 0  # до какого изменения всё отправлено
    last_change: float = 0
    lock_session: str = ""  # непусто, пока этот ПК держит блокировку
    lock_since: float = 0
    lock_user: str = ""  # кто правит: вошедший пользователь, если пусто — user_name из vivalab.ini
    offline_edit: bool = False  # правку начали без связи, блокировки в облаке пока нет
    finish_pending: bool = False  # «Закончить правку» нажали без связи: закончим, когда связь вернётся
    push_requested: bool = False
    last_heartbeat: float = 0
    session_pushed: bool = False
    edit_token: str = ""  # локальная сессия, для которой есть снимок до правок
    edit_start_seq: int = 0
    cancel_pending: bool = False
    lock_to_release: str = ""  # отменённая сессия уже закрыта на ПК, блокировка ещё в облаке
    last_pull: float = 0
    last_push: float = 0
    push_failures: int = 0
    next_push_at: float = 0
    connect_since: float = 0  # начало серии попыток подключения
    push_error: str = ""
    tables_error: str = ""
    tables_retry_at: float = 0
    conflict: str = ""
    conflict_id: str = ""
    backup_check_due: float = 0  # когда проверить облачную копию в следующий раз
    local_backup_check_due: float = 0
    backup_check: dict = field(default_factory=dict)  # {"cloud"|"local": {name, ok, text, at}}

    @property
    def dirty(self):
        return self.change_seq > self.pushed_seq

    @property
    def holds_lock(self):
        return bool(self.lock_session)

    @property
    def editing(self):
        return self.holds_lock or self.offline_edit

    @property
    def can_cancel(self):
        return bool(self.edit_token and (self.editing or self.conflict) and not self.finish_pending)


@dataclass
class RemoteStatus:
    checked_at: float = 0
    online: bool | None = None
    error: str = ""
    exists: bool = False
    sha256: str = ""
    modified: str = ""
    lock: LockInfo | None = None
    auth_failed: bool = False


# --- чистые функции ---------------------------------------------------------


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def api_time(value):
    try:
        return datetime.fromisoformat(value).timestamp() if value else 0
    except ValueError:
        return 0


def as_datetime(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None


def _fmt(ts):
    return datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "–"


def safe_tag(text):
    return re.sub(r"[^\w-]+", "-", text).strip("-")[:40] or "pc"


def backup_name(moment, tag):
    return f"vivalab_{moment.strftime(BACKUP_TIME)}_{tag}.sqlite3"


def backup_time(name):
    m = BACKUP_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), BACKUP_TIME)
    except ValueError:
        return None


def backups_to_delete(names, now, keep_days, keep_min):
    """Какие копии удалить: хранятся все за keep_days дней и не меньше keep_min последних.

    Файлы с непонятным именем не трогаем.
    """
    dated = sorted(((t, n) for n in names if (t := backup_time(n))), reverse=True)
    keep = {n for _, n in dated[:keep_min]}
    cutoff = now - timedelta(days=keep_days)
    return [n for t, n in dated if n not in keep and t < cutoff]


def _connect_ro(path):
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)


def sqlite_copy(src, dst):
    """Согласованная копия базы через backup API SQLite: работает и при открытых соединениях."""
    source = _connect_ro(src)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def sqlite_ok(path):
    try:
        conn = _connect_ro(path)
    except sqlite3.Error:
        return False
    try:
        return (conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                and conn.execute("PRAGMA foreign_key_check").fetchone() is None)
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()


def applied_migrations(path):
    """Миграции Django, применённые к файлу базы, как 'app.name'."""
    if not Path(path).exists():
        return []
    conn = _connect_ro(path)
    try:
        rows = conn.execute("SELECT app, name FROM django_migrations").fetchall()
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()
    return sorted(f"{app}.{name}" for app, name in rows)


def empty_backup_error(counts, current):
    main = next(iter(counts), None)
    if main and current and current.get(main) and not counts.get(main):
        return "В копии пусто, а в рабочей базе данные есть."
    return ""


def check_backup_file(path, known_migrations, summarize, current=None):
    """Проверить копию, развёрнутую во временный файл: (годится ли, что в ней).

    Копия годится, если файл цел, это база программы, её версия не новее этой программы, данные читаются
    и в ней что-то есть, когда в рабочей базе что-то есть. current — то же для рабочей базы.
    """
    if not sqlite_ok(path):
        return False, "файл повреждён: база не открывается"
    migrations = applied_migrations(path)
    if not migrations:
        return False, "в файле нет базы программы"
    if set(migrations) - set(known_migrations):
        return False, "копия сделана более новой версией программы: обновите программу на этом ПК"
    try:
        counts = summarize(path)
    except sqlite3.Error as e:
        return False, f"данные не читаются ({e})"
    text = ", ".join(f"{k}: {v}" for k, v in counts.items())
    error = empty_backup_error(counts, current)
    if error:
        return False, error
    return True, text


# --- связь с Django (в тестах подменяются) ---------------------------------------


def django_known_migrations():
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    return {f"{app}.{name}" for app, name in loader.disk_migrations}


def django_migrate():
    """Применить новые миграции к локальной базе. True, если что-то применено."""
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    if not executor.migration_plan(executor.loader.graph.leaf_nodes()):
        return False
    call_command("migrate", interactive=False, verbosity=0)
    return True


@lru_cache(maxsize=8)
def expected_schema(migrations):
    """Таблицы и столбцы именно той версии, которую объявляет резервная копия."""
    from django.db.migrations.loader import MigrationLoader

    graph = MigrationLoader(None).graph
    if ("vivarium", "0001_initial") not in migrations or not migrations.issubset(graph.nodes):
        raise sqlite3.DatabaseError("неизвестная версия схемы VivaLab")
    leaves = []
    for key in migrations:
        node = graph.node_map[key]
        if any(parent.key not in migrations for parent in node.parents):
            raise sqlite3.DatabaseError("нарушен порядок миграций базы")
        if not any(child.key in migrations for child in node.children):
            leaves.append(key)
    apps = graph.make_state(nodes=sorted(leaves)).apps
    return {
        model._meta.db_table: {field.column for field in model._meta.local_concrete_fields}
        for model in apps.get_models(include_auto_created=True)
        if model._meta.managed and not model._meta.proxy and not model._meta.swapped
    }


def django_summary(path):
    """Сколько записей в файле базы: по этому видно, что данные на месте."""
    conn = _connect_ro(path)
    try:
        migrations = frozenset(conn.execute("SELECT app, name FROM django_migrations"))
        tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, required in expected_schema(migrations).items():
            if table not in tables:
                raise sqlite3.DatabaseError(f"нет таблицы {table}")
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            if required - columns:
                raise sqlite3.DatabaseError(f"неполная структура таблицы {table}")
        count = lambda table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: E731
        return {
            "записей о животных": count("vivarium_animal"),
            "клеток": count("vivarium_cage"),
            "пользователей": count("auth_user"),
        }
    finally:
        conn.close()


def django_tables():
    """Таблицы, которые выкладываются на диск после правки: {имя файла: содержимое}."""
    from vivarium.export import cage_table_xlsx, registry_xlsx

    return {PHONE_TABLE: cage_table_xlsx(), REGISTRY_TABLE: registry_xlsx()}


# --- служба -----------------------------------------------------------------


class SyncService:
    def __init__(self, config, disk=None, known_migrations=None, migrate=None, tables=None, summarize=None,
                 clock=time.time, sleep=time.sleep):
        self.config = config
        self.disk = disk if disk is not None else YandexDisk(config.token)
        self.known_migrations = known_migrations or django_known_migrations
        self.migrate = migrate or django_migrate
        self.tables = tables or django_tables
        self.summarize = summarize or django_summary
        self.clock = clock
        self.sleep = sleep
        self.db_path = Path(config.db_path)
        self.local_dir = Path(config.local_dir)
        self.state_file = self.local_dir / "sync_state.json"
        self.edit_snapshot = self.local_dir / "edit-start.sqlite3"
        self.remote = RemoteStatus()
        self.cached_cloud_backups = None
        self._cloud_backups_checked_at = None
        self._state_lock = threading.Lock()
        self._op_lock = threading.RLock()
        self._backup_check_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._started = False
        self._wake = threading.Event()
        self._stopped = threading.Event()

    @property
    def who(self):
        return f"{self.config.user_name} ({self.config.machine})"

    def rpath(self, name):
        return f"{self.config.remote_dir.rstrip('/')}/{name}"

    # --- локальное состояние ---

    def state(self):
        try:
            data = json.loads(self.state_file.read_text("utf-8"))
            if not isinstance(data, dict) or not {"change_seq", "pushed_seq", "base_sha256"} <= data.keys():
                raise ValueError("Неполное состояние")
            for item in fields(State):
                if item.name in data:
                    kind = type(data[item.name])
                    if kind is not item.type and not (item.type is float and kind is int):
                        raise ValueError("Неверное значение состояния")
            for entry in data.get("backup_check", {}).values():
                if (not isinstance(entry, dict) or not {"at", "name", "ok"} <= entry.keys()
                        or type(entry["at"]) not in (int, float)):
                    raise ValueError("Неверное состояние резервных копий")
            if not 0 <= data["pushed_seq"] <= data["change_seq"]:
                raise ValueError("Неверный номер правки")
        except FileNotFoundError:
            return State()
        except (OSError, ValueError):
            return State(change_seq=1, conflict="Не удалось прочитать состояние синхронизации этого ПК. "
                         "Местная база сохранена. Сверьте данные и выберите версию для продолжения.")
        if "connect_since" not in data and data.get("offline_edit"):
            data["connect_since"] = data.get("lock_since", 0)
        if "local_backup_check_due" not in data:
            last_local_check = data.get("backup_check", {}).get("local", {}).get("at", 0)
            if last_local_check:
                data["local_backup_check_due"] = last_local_check + BACKUP_CHECK_EVERY
        names = {f.name for f in fields(State)}
        state = State(**{k: v for k, v in data.items() if k in names})
        # Старые версии могли оставить подтверждение отмены у уже закрытой пустой сессии.
        if not (state.editing or state.conflict or state.cancel_pending):
            state.edit_token = ""
            state.edit_start_seq = 0
        return state

    def _modify(self, fn):
        with self._state_lock:
            s = self.state()
            fn(s)
            self.local_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(s), ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, self.state_file)
            return s

    def _set(self, **changes):
        if "conflict" in changes:
            changes["conflict_id"] = uuid.uuid4().hex if changes["conflict"] else ""
        return self._modify(lambda s: s.__dict__.update(changes))

    def _tmp(self, name):
        self.local_dir.mkdir(parents=True, exist_ok=True)
        path = self.local_dir / name
        path.unlink(missing_ok=True)
        return path

    def is_editing(self):
        return self.state().editing

    def can_save(self):
        s = self.state()
        return s.editing and not (s.conflict or s.finish_pending or s.cancel_pending)

    def connection_timed_out(self, state=None):
        s = state if state is not None else self.state()
        return bool(s.connect_since and self.clock() >= s.connect_since + CONNECT_TIMEOUT)

    def request_retry(self):
        self._set(connect_since=self.clock(), next_push_at=0, push_failures=0, push_error="")
        self.remote = replace(self.remote, checked_at=0, error="")
        self._cloud_backups_checked_at = None
        self._wake.set()

    def _start_connection(self):
        def start(s):
            s.connect_since = s.connect_since or self.clock()

        self._modify(start)

    def mark_changed(self):
        """Отметить сохранённые изменения в рабочей базе."""

        def bump(s):
            s.change_seq += 1
            s.last_change = self.clock()

        self._modify(bump)
        self._wake.set()

    # --- облако: чтение ---

    def _remote_db(self):
        return self.disk.info(self.rpath(REMOTE_DB))

    def _read_lock_record(self, path):
        try:
            data = json.loads(self.disk.download(self.rpath(path)))
            if isinstance(data, dict):
                lock = LockInfo.from_dict(data)
                if isinstance(lock.session, str) and lock.session and all(
                    isinstance(at, (float, int)) for at in (lock.since, lock.heartbeat)
                ):
                    return lock
        except (DiskNotFound, ValueError):
            pass

    def read_lock(self, *, verify_session=None):
        """Кто держит блокировку; None — никто."""
        lock = self._read_lock_record(LOCK_FILE)
        if lock is not None:
            # Свежая запись владельца уже подтверждает право этой сессии на запись.
            if lock.session == verify_session and not lock.is_stale(self.clock()):
                return lock
            signal = self._read_lock_record(self._heartbeat_path(lock.session))
            if signal is not None and signal.session == lock.session:
                lock.heartbeat = max(lock.heartbeat, signal.heartbeat)
            return lock
        info = self.disk.info(self.rpath(LOCK_DIR))
        if info is None:
            return None
        # Папка есть, а владельца не записали: блокировку берут прямо сейчас или ПК сбойнул.
        return LockInfo(since=api_time(info.get("created")))

    def refresh(self, *, include_lock=True, recover_stale=False):
        """Обновить сведения об облаке. Ошибку связи не бросает, а запоминает."""
        try:
            info = self._remote_db()
            lock = self.read_lock() if include_lock else None
            if recover_stale and lock and lock.is_stale(self.clock()):
                lock = self._retire_expired_lock(lock)
        except DiskError as e:
            self._offline(e)
            return self.remote
        self.remote = RemoteStatus(
            checked_at=self.clock(),
            online=True,
            exists=info is not None,
            sha256=(info or {}).get("sha256", ""),
            modified=(info or {}).get("modified", ""),
            lock=lock,
        )
        return self.remote

    def _offline(self, error):
        self.remote = replace(self.remote, checked_at=self.clock(), online=False, error=str(error),
                              auth_failed=isinstance(error, DiskAuthError))
        if not self.state().connect_since:
            self._start_connection()

    # --- получение базы из облака ---

    def _check_file(self, path):
        if not sqlite_ok(path):
            raise BadDownload("Файл базы из облака повреждён. Локальная база не изменена.")
        migrations = set(applied_migrations(path))
        if "vivarium.0001_initial" not in migrations:
            raise BadDownload("В файле нет базы VivaLab. Рабочая база сохранена.")
        unknown = migrations - set(self.known_migrations())
        if unknown:
            raise IncompatibleVersion(
                "База в облаке сохранена более новой версией программы. Выключите VivaLab "
                "через меню и запустите её ярлыком, чтобы установить обновление. "
                "Пока можно смотреть локальную копию."
            )
        try:
            return self.summarize(path)
        except sqlite3.Error as exc:
            raise BadDownload("В базе не читаются основные таблицы VivaLab.") from exc

    @contextmanager
    def _preserve_damaged_database(self):
        # Команда восстановления выполняется при закрытой программе. Повреждённый
        # файл и журналы сохраняем рядом с базой, на той же файловой системе.
        from django.db import connections

        connections.close_all()
        folder = self.db_path.with_name(f"{self.db_path.name}.damaged-{uuid.uuid4().hex}")
        folder.mkdir()
        files = [Path(str(self.db_path) + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
        moved = []
        try:
            for original in files:
                if original.exists():
                    original.replace(folder / original.name)
                    moved.append(original)
        except BaseException:
            for original in reversed(moved):
                (folder / original.name).replace(original)
            raise
        try:
            yield
        except BaseException:
            connections.close_all()
            for original in files:
                original.unlink(missing_ok=True)
            for original in moved:
                (folder / original.name).replace(original)
            raise

    def _install_database(self, path, backup_tag, *, update_edit_snapshot=False, recover_damaged=False):
        with local_writes:
            damaged = recover_damaged and self.db_path.exists() and not sqlite_ok(self.db_path)
            with self._preserve_damaged_database() if damaged else nullcontext():
                backup = self.backup_local(backup_tag)
                try:
                    sqlite_copy(path, self.db_path)
                    self.migrate()
                    if update_edit_snapshot and self.state().edit_token:
                        self._save_edit_snapshot()
                except Exception as error:
                    if backup:
                        sqlite_copy(backup, self.db_path)
                    raise BadDownload(f"Не удалось установить полученную базу: {error}") from error

    def _download_and_apply(self, info, backup_tag="before-pull", can_apply=lambda: True, *, update_edit_snapshot=False,
                            recover_damaged=False):
        data = self.disk.download(self.rpath(REMOTE_DB))
        digest = sha256(data)
        if info.get("sha256") and digest != info["sha256"]:
            raise BadDownload("База скачалась с ошибкой (не совпала контрольная сумма). Попробуйте ещё раз.")
        tmp = self._tmp(f"download-{uuid.uuid4().hex}.sqlite3")
        tmp.write_bytes(data)
        try:
            self._check_file(tmp)
            migrations = applied_migrations(tmp)
            with local_writes:
                if self._stopped.is_set() or not can_apply():
                    return False
                self._install_database(tmp, backup_tag, update_edit_snapshot=update_edit_snapshot, recover_damaged=recover_damaged)
                self._set(
                    base_sha256=digest, base_modified=info.get("modified", ""), base_migrations=migrations,
                    pending_sha256="", pushed_seq=self.state().change_seq, last_pull=self.clock(),
                )
        finally:
            tmp.unlink(missing_ok=True)
        return True

    def recover_before_first_run(self):
        """На настроенном ПК получить утраченную базу до миграций и создания администратора."""
        with self._op_lock, local_writes:
            s = self.state()
            if not (s.base_sha256 or s.dirty or s.editing or s.conflict):
                return
            if self.db_path.is_file() and self.db_path.stat().st_size:
                with closing(_connect_ro(self.db_path)) as db:
                    users = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_user'").fetchone()
                    if users and db.execute("SELECT 1 FROM auth_user LIMIT 1").fetchone():
                        return
            if s.dirty or s.editing or s.conflict:
                raise SyncError("На настроенном ПК отсутствует база с пользователями и сохранилась незавершённая правка. "
                                "Восстановите местную базу из резервной копии.")
            info = self._remote_db()
            if info is None:
                raise SyncError("Не найдена общая база этого ПК. Проверьте подключение к Диску или восстановите резервную копию.")
            self._download_and_apply(info, backup_tag="before-recovery")

    def pull(self):
        """Взять из облака более новую версию базы. True — локальная база обновлена."""
        with self._op_lock:
            s = self.state()
            if s.conflict:
                raise ConflictError(s.conflict)
            if s.editing:
                return False
            info = self._remote_db()
            if info is None:
                return False
            if info.get("sha256") in (s.base_sha256, s.pending_sha256) and self.db_path.exists():
                return False
            if s.dirty:
                self._set(conflict=CONFLICT_LOCAL_CHANGES)
                raise ConflictError(CONFLICT_LOCAL_CHANGES)
            return self._download_and_apply(info, can_apply=lambda: not (self.state().editing or self.state().dirty))

    # --- блокировка ---

    def _heartbeat_path(self, session):
        return f"{LOCK_DIR}/heartbeat-{sha256(session.encode('utf-8'))}.json"

    def _write_lock_record(self, path, session, since, heartbeat):
        owner = {
            "user": self.state().lock_user or self.config.user_name,
            "machine": self.config.machine,
            "session": session,
            "since": since,
            "heartbeat": heartbeat,
        }
        self.disk.upload(self.rpath(path), json.dumps(owner, ensure_ascii=False).encode("utf-8"))

    def _acquire_lock(self, since=None, *, for_tables=False):
        lock = self.read_lock()
        if lock and lock.is_stale(self.clock()):
            lock = self._retire_expired_lock(lock)
        if lock:
            raise LockedByOther(lock)
        session = uuid.uuid4().hex
        now = self.clock()
        since = since or now
        staged = f"{LOCK_DIR}-{session}"
        # Корни app:/ и disk:/ существуют. Вложенные папки создаём от корня вниз.
        root, _, folders = self.config.remote_dir.rstrip("/").partition(":/")
        parent = root + ":"
        for folder in filter(None, folders.split("/")):
            parent += "/" + folder
            self.disk.mkdir(parent)
        # Публикуем папку вместе с владельцем одной операцией без замены.
        try:
            self.disk.mkdir(self.rpath(staged))
            self._write_lock_record(f"{staged}/owner.json", session, since, now)
            self.disk.move(self.rpath(staged), self.rpath(LOCK_DIR))
        except BaseException as error:
            try:
                self.disk.delete(self.rpath(staged))
            except DiskError:
                log.warning("Не удалось убрать временную папку блокировки", exc_info=True)
            if isinstance(error, DiskConflict):
                raise LockedByOther(self.read_lock() or LockInfo()) from None
            self._release_quietly(session)
            raise
        if not for_tables:
            self._set(lock_session=session, lock_since=since, last_heartbeat=now, session_pushed=False)
        return session

    def _lock_release_path(self, lock):
        # Все способы освобождения используют одно имя, чтобы запоздалый запрос не снял следующую блокировку.
        key = lock.identity
        self.disk.mkdir(self.rpath(EXPIRED_LOCKS_DIR))
        return self.rpath(f"{EXPIRED_LOCKS_DIR}/{key}")

    def _move_released_lock(self, destination):
        try:
            self.disk.move(self.rpath(LOCK_DIR), destination)
            return True
        except (DiskConflict, DiskNotFound):
            return False

    def _staged_path(self, folder, session, extension):
        return f"{folder}/snapshot-{sha256(session.encode('utf-8'))}.{extension}"

    def _discard_staged_snapshot(self, folder, session):
        for extension in ("sqlite3", "xlsx"):
            try:
                self.disk.delete(self._staged_path(folder, session, extension))
            except DiskError:
                log.warning("Не удалось удалить временный файл облачной сессии", exc_info=True)

    def _retire_expired_lock(self, observed):
        destination = self._lock_release_path(observed)
        current = self.read_lock()
        if current == observed and current.is_stale(self.clock()):
            if self._move_released_lock(destination):
                self._discard_staged_snapshot(destination, observed.session)
            return self.read_lock()
        return current

    def _release_quietly(self, session=None):
        try:
            session = session or self.state().lock_session
            lock = self.read_lock()
            if lock and session and lock.session == session and not lock.is_stale(self.clock()):
                self._move_released_lock(self._lock_release_path(lock))
        except DiskError:
            log.warning("Не удалось снять блокировку в облаке", exc_info=True)

    def _ensure_lock_is_ours(self):
        s = self.state()
        lock = self.read_lock(verify_session=s.lock_session)
        if lock is not None and lock.session == s.lock_session:
            if not lock.is_stale(self.clock()):
                return lock
            lock = self._retire_expired_lock(lock)
            if lock is not None and lock.session == s.lock_session and not lock.is_stale(self.clock()):
                return lock
            if lock is None and s.dirty:
                self._set(lock_session="", offline_edit=True, next_push_at=0)
                raise LockLost("Срок правки в облаке истёк. Изменения на этом ПК, программа подключится снова.")
        who = lock.label if lock else "никто"
        with local_writes:
            if self.state().dirty:
                self._save_conflict_copy()
                msg = (
                    f"Блокировку правки сняли с другого ПК (сейчас её держит {who}). Последние изменения "
                    "с этого ПК не попали в облако; они сохранены отдельной копией."
                )
                self._set(lock_session="", offline_edit=False, finish_pending=False, conflict=msg)
            else:
                msg = f"Блокировку правки сняли с другого ПК (сейчас её держит {who}). Правка на этом ПК закончена."
                self._set(lock_session="", offline_edit=False, finish_pending=False, connect_since=0,
                          edit_token="", edit_start_seq=0)
                self._discard_edit_snapshot()
        raise LockLost(msg)

    def _abandon_acquired_lock(self):
        session = self.state().lock_session
        if session:
            self._set(lock_session="", lock_since=0, lock_to_release=session)
            try:
                self._release_cancelled_lock()
            except DiskError:
                log.warning("Освобождение облачной блокировки отложено до подключения.")

    def begin_edit(self, user="", *, for_restore=False):
        """Взять блокировку и подтянуть свежую базу. Дальше этот ПК может вносить изменения.

        user — кто правит (имя вошедшего пользователя); его видят другие ПК.
        """
        with self._op_lock:
            self._release_cancelled_lock()
            s = self.state()
            if s.conflict:
                raise ConflictError(s.conflict)
            if s.offline_edit:
                try:
                    self._go_online(for_restore=for_restore)
                except DiskUnavailable as e:
                    self._offline(e)
                    if for_restore:
                        raise
                return False  # правка без связи уже идёт
            try:
                info = self._remote_db()
            except DiskUnavailable as e:
                self._offline(e)
                if for_restore:
                    raise
                if s.editing:
                    return False  # правка уже идёт, связь пропала позже
                self._begin_offline(user)
                return True
            if info is None:
                raise SyncError("В облаке пока нет базы. Администратор может подключить Диск на компьютере, где уже ведётся реестр.")
            if s.editing:
                lock = self.read_lock()
                if lock is not None and lock.session == s.lock_session and not lock.is_stale(self.clock()):
                    return False  # уже правим, например после перезапуска программы
                self._set(lock_session="")
            self._set(lock_user=user)
            self._acquire_lock()
            try:
                info = self._remote_db()
                if info is None:
                    raise SyncError("Общая база исчезла во время подключения. Попробуйте ещё раз.")
                if info.get("sha256") not in (s.base_sha256, s.pending_sha256) or not self.db_path.exists():
                    if s.dirty:
                        self._set(conflict=CONFLICT_LOCAL_CHANGES)
                        raise ConflictError(CONFLICT_LOCAL_CHANGES)
                    self._download_and_apply(info, recover_damaged=for_restore)
                if not for_restore:
                    self.migrate()
                    if applied_migrations(self.db_path) != self.state().base_migrations:
                        self.mark_changed()
            except BaseException:
                self._abandon_acquired_lock()
                raise
            self._set(finish_pending=False, connect_since=0)
            self.refresh()
            return True

    def _begin_offline(self, user):
        """Связи нет: правим локальную базу, блокировку возьмём, когда связь вернётся."""
        s = self.state()
        if not s.base_sha256 or not self.db_path.exists():
            raise SyncError(NEVER_SYNCED)
        self.begin_local_edit(user, cancellable=False)

    def check_local_edit(self, *, include_local_base=False):
        """Проверить, доступна ли правка. Вернуть True, если она уже идёт."""
        s = self.state()
        if s.cancel_pending:
            raise SyncError("Сначала дождитесь окончания отмены правки.")
        if s.conflict:
            raise ConflictError(s.conflict)
        if s.finish_pending and not self.connection_timed_out(s):
            raise SyncError("Программа заканчивает предыдущую правку. Дождитесь отправки и снова нажмите «Сохранить».")
        if s.editing:
            return not s.finish_pending
        remote = self.remote
        if (not include_local_base and remote.online and remote.lock and remote.lock.session != s.lock_to_release
                and not remote.lock.is_stale(self.clock())
                and self.clock() - remote.checked_at < REFRESH_EVERY):
            self._wake.set()
            raise LockedByOther(remote.lock)
        return False

    def begin_local_edit(self, user="", *, include_local_base=False, cancellable=True):
        """Начать правку на ПК, а блокировку запросить в фоне."""
        with local_writes:
            if self.check_local_edit(include_local_base=include_local_base):
                return False
            s = self.state()
            if s.finish_pending:  # после тайм-аута можно вернуться к правке на этом ПК
                self._set(finish_pending=False)
                return True
            edit_token = ""
            if cancellable and not include_local_base:
                self._save_edit_snapshot()
                edit_token = uuid.uuid4().hex
            now = self.clock()
            self._set(
                offline_edit=True, lock_user=user, lock_since=now, last_heartbeat=now, session_pushed=False,
                finish_pending=False, push_requested=False, push_failures=0, next_push_at=0, push_error="",
                connect_since=s.connect_since or now,
                change_seq=s.change_seq + int(include_local_base),
                last_change=now if include_local_base else s.last_change,
                edit_token=edit_token, edit_start_seq=s.change_seq if edit_token else 0,
            )
        self._wake.set()
        return True

    def finish_empty_local_edit(self):
        """Завершить начатую локально сессию, пока в ней нет правок и блокировки."""
        with local_writes:
            s = self.state()
            if not (s.offline_edit and not s.holds_lock and not s.dirty):
                return False
            self._set(offline_edit=False, lock_since=0, session_pushed=False, finish_pending=False,
                      connect_since=0, edit_token="", edit_start_seq=0)
            if s.edit_token:
                self._discard_edit_snapshot()
            return True

    def _save_edit_snapshot(self):
        try:
            tmp = self._tmp("edit-start.tmp.sqlite3")
            try:
                sqlite_copy(self.db_path, tmp)
                os.replace(tmp, self.edit_snapshot)
            finally:
                tmp.unlink(missing_ok=True)
        except (OSError, sqlite3.Error) as error:
            raise SyncError("Не удалось сохранить исходное состояние базы для отмены правки.") from error

    def _discard_edit_snapshot(self):
        try:
            self.edit_snapshot.unlink(missing_ok=True)
        except OSError:
            log.warning("Не удалось удалить снимок до начала правки", exc_info=True)

    def cancel_edit(self, edit_token):
        with self._op_lock, local_writes:
            s = self.state()
            if not s.can_cancel or edit_token != s.edit_token:
                raise SyncError("Эта сессия правок уже закончилась. Откройте текущую правку.")
            if not s.cancel_pending:
                if not sqlite_ok(self.edit_snapshot):
                    raise SyncError("Не удалось открыть исходную копию базы. Правки сохранены на этом ПК.")
                s = self._set(cancel_pending=True)
            self._restore_cancelled_edit(s)

    def _restore_cancelled_edit(self, s):
        """Закончить откат на ПК, включая повтор после прерывания программы."""
        try:
            self._install_database(self.edit_snapshot, "before-cancel")
            self._set(
                change_seq=s.edit_start_seq, last_change=0, lock_session="", lock_since=0, lock_user="",
                offline_edit=False, finish_pending=False, session_pushed=False, push_requested=False,
                push_failures=0, next_push_at=0, push_error="", connect_since=0, conflict="",
                edit_token="", edit_start_seq=0, cancel_pending=False,
                lock_to_release=s.lock_session or s.lock_to_release,
            )
        except (OSError, sqlite3.Error) as error:
            raise SyncError("Не удалось отменить правку на этом ПК. Программа повторит попытку.") from error
        self._discard_edit_snapshot()
        self.remote = replace(self.remote, checked_at=0)
        self._wake.set()

    def _release_cancelled_lock(self):
        session = self.state().lock_to_release
        if not session:
            return
        lock = self.read_lock()
        if lock and lock.session == session:
            if not self._move_released_lock(self._lock_release_path(lock)):
                current = self.read_lock()
                if current and current.session == session:
                    raise DiskUnavailable("Не удалось освободить отменённую правку в облаке.")
        self._set(lock_to_release="", next_push_at=0, push_failures=0, push_error="", connect_since=0)
        self.remote = replace(self.remote, checked_at=0, lock=None)

    def request_push(self):
        s = self.state()
        if s.editing and s.dirty and not (s.conflict or s.edit_token):
            changes = {"connect_since": self.clock()} if self.connection_timed_out(s) else {}
            self._set(push_requested=True, next_push_at=0, **changes)
            self._wake.set()
            return True
        return False

    def request_finish(self):
        with local_writes:
            s = self.state()
            if s.editing and not (s.conflict or s.cancel_pending):
                self._set(finish_pending=True, next_push_at=0)
                self._wake.set()
                return True
        return False

    @timed_cloud_step("получение блокировки и сверка базы")
    def _go_online(self, *, for_restore=False):
        """Взять блокировку и сверить облачную базу с исходной версией этого ПК."""
        self._release_cancelled_lock()
        with local_writes:
            s = self.state()
        if not s.offline_edit:
            return
        self._acquire_lock(since=s.lock_since)
        try:
            # Другой ПК мог обновить базу между первой проверкой и созданием блокировки.
            info = self._remote_db()
            digest = (info or {}).get("sha256", "")
            if info is None and s.base_sha256:
                raise DiskUnavailable("В облаке не найдена исходная база этого ПК. Проверьте папку на Яндекс-диске.")
            if info and digest not in (s.base_sha256, s.pending_sha256):
                if self.state().dirty or not self._download_and_apply(
                    info, can_apply=lambda: not self.state().dirty, update_edit_snapshot=True, recover_damaged=for_restore,
                ):
                    conflict = CONFLICT_OFFLINE if s.base_sha256 else CONFLICT_LOCAL_CHANGES
                    with local_writes:
                        self._set(conflict=conflict, offline_edit=False)
                    self._save_conflict_copy()
                    raise ConflictError(conflict)
            if not for_restore and (info is None or applied_migrations(self.db_path) != self.state().base_migrations):
                self.mark_changed()
            self._set(offline_edit=False, connect_since=0, push_failures=0, next_push_at=0, push_error="")
            self.remote = RemoteStatus(self.clock(), True, exists=info is not None, sha256=digest,
                                       modified=(info or {}).get("modified", ""))
        except BaseException:
            self._release_quietly()
            self._set(lock_session="")
            raise

    def offline_risks(self):
        """Что было известно при последней связи и грозит конфликтом при правке без связи."""
        s = self.state()
        r = self.remote
        risks = []
        if r.lock is not None and r.lock.session != s.lock_session:
            risks.append(f"Когда связь была в последний раз, изменения вносил {r.lock.label}.")
        if r.sha256 and r.sha256 not in (s.base_sha256, s.pending_sha256):
            risks.append("В облаке уже была более новая версия базы, которую этот ПК не успел получить.")
        return risks

    def heartbeat(self):
        """Подтвердить блокировку: по времени подтверждения другие ПК видят, что этот ПК на связи."""
        with self._op_lock:
            s = self.state()
            if not s.holds_lock:
                return
            self._ensure_lock_is_ours()
            moment = self.clock()
            try:
                self._write_lock_record(self._heartbeat_path(s.lock_session), s.lock_session, s.lock_since, moment)
            except (DiskNotFound, DiskConflict):
                self._ensure_lock_is_ours()
                raise
            self._ensure_lock_is_ours()
            self._set(last_heartbeat=moment, connect_since=s.connect_since if s.dirty or s.finish_pending else 0)
            self.remote = replace(self.remote, online=True, error="", auth_failed=False, lock=None)

    def break_lock(self, expected=None):
        """Снять чужую блокировку (ПК завис или о правке забыли). Возвращает, чья она была."""
        with self._op_lock:
            lock = self.read_lock()
            if expected is not None and (not lock or expected != lock.identity):
                raise SyncError("Правка уже сменилась. Проверьте, кто сейчас работает.")
            if lock is not None:
                destination = self._lock_release_path(lock)
                if not self._move_released_lock(destination):
                    raise SyncError("Правка уже закончилась. Обновите сведения об облаке.")
                self._discard_staged_snapshot(destination, lock.session)
            s = self.state()
            if s.holds_lock and (lock is None or lock.session == s.lock_session):
                self._set(lock_session="")
            self.refresh()
            return lock

    # --- отправка в облако ---

    def _snapshot(self):
        tmp = self._tmp("upload.sqlite3")
        try:
            sqlite_copy(self.db_path, tmp)
            return tmp.read_bytes(), applied_migrations(tmp)
        finally:
            tmp.unlink(missing_ok=True)

    def _confirmed_upload(self, digest):
        for attempt in range(5):
            info = self._remote_db()
            if info and info.get("sha256") == digest:
                return info
            self.sleep(1 + attempt)
        raise DiskUnavailable("Яндекс-диск не подтвердил, что база загружена. Программа повторит отправку.")

    @timed_cloud_step("подготовка и отправка базы с подтверждением")
    def _push(self):
        s = self.state()
        if s.cancel_pending or (s.edit_token and not s.finish_pending):
            raise SyncError("Чтобы отправить изменения, закончите правку.")
        if not s.holds_lock:
            raise SyncError("Правка не начата: отправлять нечего.")
        self._ensure_lock_is_ours()
        info = self._remote_db()
        remote_sha = (info or {}).get("sha256", "")
        if remote_sha != s.base_sha256 and not (s.pending_sha256 and remote_sha == s.pending_sha256):
            self._save_conflict_copy()
            msg = (
                "Пока на этом ПК шла правка, база в облаке изменилась с другого ПК. Облако не перезаписано, "
                "копия базы этого ПК сохранена. Выберите, какую версию оставить."
            )
            self._set(conflict=msg)
            raise ConflictError(msg)
        seq = s.change_seq
        data, migrations = self._snapshot()
        digest = sha256(data)
        if self.clock() - s.last_heartbeat >= HEARTBEAT_EVERY:
            self.heartbeat()
        else:
            self._ensure_lock_is_ours()
        self._set(pending_sha256=digest, edit_token="", edit_start_seq=0)
        if s.edit_token:
            self._discard_edit_snapshot()
        with timed_cloud_step("загрузка файла базы"):
            # Снятие блокировки переносит папку вместе с подготовленным снимком.
            # После смены владельца прежний путь больше не может опубликовать файл.
            staged = self._staged_path(self.rpath(LOCK_DIR), s.lock_session, "sqlite3")
            try:
                self.disk.upload(staged, data)
                try:
                    self._ensure_lock_is_ours()
                except LockLost:
                    self._discard_staged_snapshot(self.rpath(LOCK_DIR), s.lock_session)
                    raise
                self.disk.move(staged, self.rpath(REMOTE_DB), overwrite=info is not None)
            except (DiskNotFound, DiskConflict):
                self._ensure_lock_is_ours()
                raise
        with timed_cloud_step("подтверждение контрольной суммы"):
            uploaded = self._confirmed_upload(digest)

        def pushed(st):
            st.base_sha256 = digest
            st.base_modified = uploaded.get("modified", "")
            st.base_migrations = migrations
            st.pending_sha256 = ""
            st.pushed_seq = max(st.pushed_seq, seq)
            st.last_push = self.clock()
            st.connect_since = 0
            st.push_failures = 0
            st.next_push_at = 0
            st.push_error = ""
            st.push_requested = False
            st.session_pushed = True

        self._modify(pushed)
        self.remote = replace(self.remote, sha256=digest, modified=uploaded.get("modified", ""), exists=True)
        return True

    def push_now(self):
        with self._op_lock:
            s = self.state()
            if s.edit_token or s.cancel_pending:
                return False
            if s.offline_edit:
                self._go_online()
            if not self.state().dirty:
                return False
            return self._push()

    def _push_failed(self, error, text=None):
        def failed(s):
            now = self.clock()
            s.connect_since = s.connect_since or now
            s.push_failures += 1
            delay = RETRY_DELAYS[min(s.push_failures, len(RETRY_DELAYS)) - 1]
            s.next_push_at = min(now + delay, s.connect_since + CONNECT_TIMEOUT)
            if isinstance(error, LockedByOther):
                expires = error.lock.expires_at
                if expires > now:
                    s.next_push_at = min(s.next_push_at, expires)
            s.push_error = text or str(error)
            log.warning("Облако, попытка %d: %s. Повтор через %.0f с",
                        s.push_failures, type(error).__name__, max(0, s.next_push_at - now))

        self._modify(failed)
        if isinstance(error, (DiskUnavailable, DiskAuthError)):
            self._offline(error)
        if isinstance(error, LockedByOther):
            self.remote = replace(self.remote, checked_at=self.clock(), online=True, lock=error.lock,
                                  error="", auth_failed=False)

    def finish_edit(self, *, scheduled=False):
        """Отправить всё, сделать резервную копию в облаке, выложить таблицы и снять блокировку."""
        with self._op_lock:
            with local_writes:
                s = self.state()
                if not s.editing or s.cancel_pending or (scheduled and not self._finish_due(s)):
                    return False
                if self.finish_empty_local_edit():
                    return True
                self._set(finish_pending=True)
            if s.offline_edit:
                self._go_online()
            if self.state().dirty:
                self._push()
            else:
                self._ensure_lock_is_ours()
            if self.state().session_pushed:
                self.cloud_backup()
            self.upload_tables(self.state().lock_session)
            lock = self._ensure_lock_is_ours()
            if not self._move_released_lock(self._lock_release_path(lock)):
                self._ensure_lock_is_ours()
                raise SyncError("Не удалось освободить правку в облаке. Программа повторит попытку.")
            with local_writes:
                self._set(lock_session="", lock_since=0, session_pushed=False, finish_pending=False,
                          push_requested=False, push_error="", connect_since=0, edit_token="", edit_start_seq=0)
                if s.edit_token:
                    self._discard_edit_snapshot()
            self.refresh()
            return True

    # --- конфликт ---

    def _save_conflict_copy(self):
        if not self.db_path.exists():
            return None
        moment = datetime.fromtimestamp(self.clock())
        name = backup_name(moment, f"{safe_tag(self.config.machine)}-conflict")
        folder = self.local_dir / "conflicts"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        sqlite_copy(self.db_path, path)
        if self.state().edit_token:
            return path
        try:
            self.disk.mkdir(self.rpath(CONFLICT_DIR))
            self.disk.upload(self.rpath(f"{CONFLICT_DIR}/{name}"), path.read_bytes(), overwrite=True)
        except DiskError:
            log.warning("Конфликтная копия не загружена в облако, она есть на этом ПК: %s", path, exc_info=True)
        return path

    def conflict_version(self, remote_sha):
        with local_writes:
            state = self.state()
            if not state.conflict:
                return ""
            local_sha = ""
            if self.db_path.is_file():
                tmp = self._tmp(f"conflict-version-{uuid.uuid4().hex}.sqlite3")
                try:
                    sqlite_copy(self.db_path, tmp)
                    local_sha = sha256(tmp.read_bytes())
                finally:
                    tmp.unlink(missing_ok=True)
        values = [state.conflict_id, state.conflict, state.change_seq, state.base_sha256, local_sha, remote_sha]
        return sha256(json.dumps(values).encode("utf-8"))

    def resolve_conflict(self, keep, expected=None):
        """keep='cloud' — взять версию из облака; keep='local' — записать в облако версию этого ПК.

        Проигравшая версия не теряется: локальная остаётся в local/backups и local/conflicts,
        облачная — в backups/ на диске.
        """
        with self._op_lock, local_writes:
            s = self.state()
            if not s.conflict:
                raise SyncError("Этот конфликт уже разрешён. Обновите сведения об облаке.")
            if s.cancel_pending:
                raise SyncError("Сначала дождитесь окончания отмены правки.")
            info = self._remote_db()
            remote_sha = (info or {}).get("sha256", "")
            if expected is not None and expected != self.conflict_version(remote_sha):
                self.remote = replace(self.remote, exists=info is not None, sha256=remote_sha,
                                      modified=(info or {}).get("modified", ""))
                raise SyncError("Версии изменились. Сверьте их и повторите выбор.")
            if keep == "cloud":
                if info is None:
                    raise SyncError("В облаке нет базы, брать нечего.")
                if s.holds_lock:
                    self._release_quietly()
                if not self._download_and_apply(info, backup_tag="conflict-local"):
                    raise SyncError("Загрузка прервана. Повторите выбор версии.")
                self._set(lock_session="", offline_edit=False, finish_pending=False, conflict="",
                          edit_token="", edit_start_seq=0)
                if s.edit_token:
                    self._discard_edit_snapshot()
                return
            if keep != "local":
                raise ValueError(keep)
            if not self.db_path.is_file():
                raise SyncError("На этом ПК нет файла базы для отправки.")
            lock = self.read_lock() if s.holds_lock else None
            if lock is None or lock.session != s.lock_session:
                self._set(lock_session="")
                self._acquire_lock()
                try:
                    if (self._remote_db() or {}).get("sha256", "") != remote_sha:
                        raise SyncError("Облачная база изменилась. Сверьте версии ещё раз.")
                except Exception:
                    self._release_quietly()
                    self._set(lock_session="")
                    raise
            self._set(offline_edit=False)
            if info is not None:
                self.cloud_backup("-replaced")
            self._set(conflict="", base_sha256=(info or {}).get("sha256", ""), pending_sha256="",
                      finish_pending=s.finish_pending or bool(s.edit_token))
            self.mark_changed()
            self._push()

    # --- резервные копии ---

    def backup_local(self, tag):
        if not self.db_path.exists():
            return None
        folder = self.local_dir / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        moment = datetime.fromtimestamp(self.clock())
        path = folder / backup_name(moment, tag)
        sqlite_copy(self.db_path, path)
        for name in backups_to_delete([p.name for p in folder.iterdir()], moment, *LOCAL_BACKUPS):
            (folder / name).unlink(missing_ok=True)
        return path

    def daily_backup(self):
        folder = self.local_dir / "backups"
        today = datetime.fromtimestamp(self.clock()).strftime("vivalab_%Y-%m-%d")
        if folder.exists() and any(p.name.startswith(today) for p in folder.iterdir()):
            return None
        return self.backup_local("daily")

    def local_backups(self):
        folder = self.local_dir / "backups"
        if not folder.exists():
            return []
        return sorted((p for p in folder.iterdir() if backup_time(p.name)), key=lambda p: p.name, reverse=True)

    @timed_cloud_step("создание облачной резервной копии")
    def cloud_backup(self, tag=""):
        self.disk.mkdir(self.rpath(BACKUP_DIR))
        moment = datetime.fromtimestamp(self.clock())
        name = backup_name(moment, safe_tag(self.config.machine) + tag)
        self.disk.copy(self.rpath(REMOTE_DB), self.rpath(f"{BACKUP_DIR}/{name}"), overwrite=True)
        names = [i["name"] for i in self.cloud_backups() if i.get("type", "file") == "file"]
        for old in backups_to_delete(names, moment, *CLOUD_BACKUPS):
            self.disk.delete(self.rpath(f"{BACKUP_DIR}/{old}"))
        return name

    def cloud_backups(self):
        self._cloud_backups_checked_at = self.clock()
        items = [i for i in self.disk.listdir(self.rpath(BACKUP_DIR)) if backup_time(i.get("name", ""))]
        backups = sorted(items, key=lambda i: i["name"], reverse=True)
        self.cached_cloud_backups = backups[:10]
        return backups

    def _check_restore_counts(self, counts, *, under_lock=False):
        if not next(iter(counts.values()), 0):
            try:
                current = self.summarize(self.db_path) if self.db_path.exists() else {}
            except sqlite3.Error:
                current = {}
            error = empty_backup_error(counts, current)
            if error:
                raise BadDownload(error)
            if under_lock:
                remote = self._tmp("restore-current.sqlite3")
                try:
                    remote.write_bytes(self.disk.download(self.rpath(REMOTE_DB)))
                    error = empty_backup_error(counts, self._check_file(remote))
                    if error:
                        raise BadDownload(error)
                finally:
                    remote.unlink(missing_ok=True)

    def restore(self, name):
        """Восстановить базу из резервной копии (имя файла в local/backups или в backups/ на диске).

        Нужна блокировка: восстановленная база сразу уходит в облако как новая версия.
        """
        with self._op_lock:
            if self.state().cancel_pending:
                raise SyncError("Дождитесь завершения отмены правки перед восстановлением копии.")
            self._remote_db()  # восстановленная база сразу уходит в облако: без связи не начинаем
            local = self.local_dir / "backups" / name
            tmp = self._tmp("restore.sqlite3")
            try:
                if local.exists():
                    # Создание следующей резервной копии может удалить старую по сроку хранения.
                    shutil.copyfile(local, tmp)
                else:
                    remote = self.rpath(f"{BACKUP_DIR}/{name}")
                    if self.disk.info(remote) is None:
                        raise SyncError(f"Копия {name} не найдена ни на этом ПК, ни в облаке.")
                    tmp.write_bytes(self.disk.download(remote))
                counts = self._check_file(tmp)
                self._check_restore_counts(counts)
                started = self.begin_edit(for_restore=True)
                try:
                    with local_writes:
                        self._ensure_lock_is_ours()
                        # За время получения блокировки могла прийти свежая база с другого ПК.
                        self._check_restore_counts(counts, under_lock=True)
                        self._install_database(tmp, "before-restore", recover_damaged=True)
                        self.mark_changed()
                except Exception:
                    if started:
                        self._abandon_acquired_lock()
                    raise
            finally:
                tmp.unlink(missing_ok=True)
            self.finish_edit()

    # --- проверка резервных копий ---

    def _check_copy(self, fill, tmp_name, current):
        """Развернуть копию во временный файл (fill(путь)) и проверить её. Файл потом удаляется."""
        tmp = self._tmp(tmp_name)
        try:
            fill(tmp)
            return check_backup_file(tmp, self.known_migrations(), self.summarize, current)
        except (sqlite3.Error, OSError) as e:
            return False, f"копию не удалось развернуть ({e})"
        finally:
            tmp.unlink(missing_ok=True)

    def verify_backups(self, *, check_cloud=True, check_local=True):
        """Проверить последнюю копию в облаке и последнюю на этом ПК: открываются ли и на месте ли данные.

        Программа делает это сама раз в неделю (tick), можно и кнопкой на странице «Облако».
        Рабочую базу не трогает. Без связи облачную копию проверит позже, прежний результат сохраняется.
        """
        with self._backup_check_lock:
            now = self.clock()
            results = self.state().backup_check
            unavailable = None
            try:
                current = self.summarize(self.db_path) if self.db_path.exists() else None
            except sqlite3.Error:
                current = None
            changes = {}
            if check_local:
                local = self.local_backups()
                if local:
                    path = local[0]
                    ok, message = self._check_copy(lambda p: sqlite_copy(path, p), "verify-local.sqlite3", current)
                    results["local"] = {"name": path.name, "ok": ok, "text": message, "at": now}
                else:
                    results["local"] = {"name": "", "ok": None, "text": "копий пока нет", "at": now}
                changes["local_backup_check_due"] = now + BACKUP_CHECK_EVERY
            if check_cloud:
                try:
                    items = self.cloud_backups()
                    if items:
                        name = items[0]["name"]
                        data = self.disk.download(self.rpath(f"{BACKUP_DIR}/{name}"))
                        ok, message = self._check_copy(lambda p: p.write_bytes(data), "verify-cloud.sqlite3", current)
                        results["cloud"] = {"name": name, "ok": ok, "text": message, "at": now}
                    else:
                        results["cloud"] = {"name": "", "ok": None, "text": "копий пока нет", "at": now}
                    changes["backup_check_due"] = now + BACKUP_CHECK_EVERY
                except DiskError as e:
                    unavailable = {
                        "name": "", "ok": None, "text": f"не проверена: нет связи с облаком ({e})", "at": now,
                    }
                    results.setdefault("cloud", unavailable)
                    changes["backup_check_due"] = now + BACKUP_CHECK_RETRY
            for where, result in results.items():
                if result["ok"] is False and result["at"] == now:
                    log.error("Резервная копия (%s) %s не прошла проверку: %s", where, result["name"], result["text"])
            self._set(backup_check=results, **changes)
            return {**results, "cloud": unavailable} if unavailable else results

    def backup_check_failed(self):
        return any(r.get("ok") is False for r in self.state().backup_check.values())

    # --- таблицы для телефона и для чтения без программы ---

    @timed_cloud_step("выгрузка таблиц Excel")
    def upload_tables(self, session, *, retry=False):
        try:
            with local_writes:
                state = self.state()
                if retry and (state.editing or state.dirty or state.conflict):
                    return
                tables = self.tables()
            for name, data in tables.items():
                if data:
                    staged = self._staged_path(self.rpath(LOCK_DIR), session, "xlsx")
                    self.disk.upload(staged, data)
                    try:
                        lock = self.read_lock(verify_session=session)
                        if not lock or lock.session != session or lock.is_stale(self.clock()):
                            raise LockLost("Блокировка для выгрузки таблиц уже сменилась.")
                        self.disk.move(staged, self.rpath(name), overwrite=True)
                    except Exception:
                        # Задержавшаяся загрузка могла попасть в папку следующего владельца.
                        self.disk.delete(staged)
                        raise
        except Exception:
            log.warning("Не удалось обновить таблицы Excel", exc_info=True)
            self._set(tables_error="Таблицы Excel на Диске могут быть устаревшими. Программа повторит выгрузку.",
                      tables_retry_at=self.clock() + REFRESH_EVERY)
        else:
            self._set(tables_error="", tables_retry_at=0)

    def _retry_tables(self):
        with self._op_lock:
            state = self.state()
            if not state.tables_error or state.editing or state.conflict or state.dirty:
                return
            self._set(tables_retry_at=self.clock() + REFRESH_EVERY)
            try:
                session = self._acquire_lock(for_tables=True)
            except LockedByOther:
                return
            try:
                info = self._remote_db()
                if info and info.get("sha256") == state.base_sha256:
                    self.upload_tables(session, retry=True)
            finally:
                self._release_quietly(session)

    # --- первая выгрузка ---

    def init_remote(self, replace_existing=False):
        """Положить локальную базу в облако (первый запуск у администратора)."""
        with self._op_lock:
            if not self.db_path.exists():
                raise SyncError("На этом компьютере пока нет базы. Сначала запустите VivaLab и завершите настройку.")
            try:
                self.disk.mkdir(self.config.remote_dir)
            except DiskError:
                pass  # корень папки приложения создаётся Яндексом сам
            info = self._remote_db()
            if info is not None and not replace_existing:
                raise SyncError("В облаке уже есть база. Чтобы заменить её локальной, добавьте --replace.")
            self._acquire_lock()
            try:
                if info is not None:
                    self.cloud_backup("-replaced")
                self._set(base_sha256=(info or {}).get("sha256", ""), pending_sha256="", conflict="")
                self.mark_changed()
                self._push()
            except BaseException:
                self._release_quietly()
                self._set(lock_session="")
                raise
            self.finish_edit()

    # --- фоновая работа ---

    def _refresh_and_pull(self):
        self.refresh(recover_stale=True)
        s = self.state()
        if self.remote.online and not (self._stopped.is_set() or s.editing):
            if not s.conflict:
                self.pull()
            if s.connect_since:
                self._set(connect_since=0)

    def startup(self):
        """При запуске программы: проверить облако и взять более новую базу."""
        s = self.state()
        if self._stopped.is_set() or s.editing or s.cancel_pending or s.lock_to_release or self.connection_timed_out(s):
            return
        self._start_connection()
        try:
            self._refresh_and_pull()
        except SyncError as e:
            self.remote = replace(self.remote, error=str(e))
        except DiskError as e:
            self._offline(e)
        self.daily_backup()

    def _maintain_backups(self, now):
        try:
            self.daily_backup()
        except (OSError, sqlite3.Error):
            log.exception("Не удалось сделать ежедневную копию")
        s = self.state()
        cloud_allowed = not (s.offline_edit or s.dirty or s.finish_pending or self.connection_timed_out(s))
        check_cloud = cloud_allowed and now >= s.backup_check_due
        check_local = now >= s.local_backup_check_due
        if check_cloud or check_local:
            try:
                self.verify_backups(check_cloud=check_cloud, check_local=check_local)
            except Exception:  # проверка копий не должна мешать синхронизации
                log.exception("Не удалось проверить резервные копии")
        checked_at = self._cloud_backups_checked_at
        if cloud_allowed and self.remote.online is not False and (checked_at is None or now - checked_at >= REFRESH_EVERY):
            try:
                self.cloud_backups()
            except DiskError:
                pass  # список обновится при следующей проверке связи

    def _finish_due(self, s):
        now = self.clock()
        if s.finish_pending:
            return (s.holds_lock and now >= s.next_push_at) or (s.offline_edit and not s.dirty)
        idle = now - max(s.last_change, s.lock_since) >= IDLE_RELEASE_AFTER
        return idle and (not s.dirty or bool(s.edit_token and s.holds_lock and now >= s.next_push_at))

    def tick(self):
        now = self.clock()
        try:
            s = self.state()
            if s.cancel_pending:
                with self._op_lock, local_writes:
                    s = self.state()
                    if s.cancel_pending:
                        self._restore_cancelled_edit(s)
                        s = self.state()
            if s.lock_to_release and now >= s.next_push_at and not self.connection_timed_out(s):
                with self._op_lock:
                    try:
                        self._release_cancelled_lock()
                    except DiskError as e:
                        self._push_failed(e)
                s = self.state()
            stale_lock = self.remote.online and self.remote.lock and self.remote.lock.is_stale(now)
            if self.connection_timed_out(s):
                if s.finish_pending and s.offline_edit and not s.holds_lock and not s.dirty:
                    self.finish_edit(scheduled=True)
                elif stale_lock:
                    self.refresh(recover_stale=True)
                return
            if s.editing and not s.conflict:
                if s.finish_pending and s.offline_edit and not s.holds_lock and not s.dirty:
                    self.finish_edit(scheduled=True)
                    return
                if s.offline_edit and now >= s.next_push_at:
                    try:
                        with self._op_lock:
                            self._go_online()
                    except LockedByOther as e:
                        self._push_failed(e, text=(
                            f"Пока не было связи, правку начал {e.lock.label}. Подключение продолжится, "
                            "когда он закончит. Если он что-то изменит, придётся выбрать одну из версий."
                        ))
                    except DiskError as e:
                        self._push_failed(e)
                s = self.state()
                now = self.clock()  # подключение к Диску могло занять дольше задержки отправки
                upload_due = s.push_requested or now - s.last_change >= PUSH_DELAY
                if s.holds_lock and s.dirty and upload_due and not (s.finish_pending or s.edit_token) and now >= s.next_push_at:
                    try:
                        self.push_now()
                    except DiskError as e:
                        self._push_failed(e)
                s = self.state()
                if s.holds_lock and now - s.last_heartbeat >= HEARTBEAT_EVERY:
                    self.heartbeat()
                s = self.state()
                if s.editing and self._finish_due(s):
                    try:
                        self.finish_edit(scheduled=True)
                    except DiskError as e:
                        self._push_failed(e)
            elif not s.editing and not s.lock_to_release:
                if stale_lock or now - self.remote.checked_at >= REFRESH_EVERY:
                    self._refresh_and_pull()
                if s.tables_error and now >= s.tables_retry_at:
                    self._retry_tables()
        except SyncError as e:
            self.remote = replace(self.remote, error=str(e))
        except DiskError as e:
            self._offline(e)
        finally:
            self._maintain_backups(now)

    def next_delay(self):
        s = self.state()
        pending = s.cancel_pending or s.lock_to_release or (
            s.editing and (s.offline_edit or (s.dirty and not s.edit_token) or s.finish_pending)
        )
        delay = 2 if pending and not self.connection_timed_out(s) else 20
        if self.remote.online and self.remote.lock:
            remaining = self.remote.lock.expires_at - self.clock()
            if remaining > 0:
                delay = min(delay, remaining)
        return delay

    def _worker(self):
        from django.db import connections

        try:
            self.startup()
        except Exception:
            log.exception("Ошибка синхронизации при запуске")
        finally:
            connections.close_all()
        while not self._stopped.is_set():
            self._wake.clear()
            try:
                self.tick()
            except Exception:
                log.exception("Ошибка фоновой синхронизации")
            finally:
                connections.close_all()
            self._wake.wait(self.next_delay())

    def ensure_started(self):
        """Первый запрос запускает проверку облака в фоне."""
        if self._started:
            return
        with self._start_lock:
            if self._started:
                return
            self._started = True
            threading.Thread(target=self._worker, name="vivalab-disksync", daemon=True).start()

    def stop(self):
        self._stopped.set()
        self._wake.set()

    def replace_token(self, token, config_file):
        from .config import write_config

        if not self._op_lock.acquire(blocking=False):
            raise SyncError("Яндекс-диск уже проверяется. Попробуйте ещё раз чуть позже.")
        try:
            write_config(config_file, token)
            self.config = replace(self.config, token=token)
            self.disk = YandexDisk(token)
            self.remote = RemoteStatus()
            self.cached_cloud_backups = None
            self.request_retry()
        finally:
            self._op_lock.release()
        self._wake.set()

    # --- для интерфейса (без обращения к сети) ---

    def ui_status(self):
        s = self.state()
        r = self.remote
        now = self.clock()
        other = r.lock if r.lock is not None and r.lock.session not in (s.lock_session, s.lock_to_release) else None
        return {
            "enabled": True,
            "who": self.who,
            "editing": s.editing,
            "offline_edit": s.offline_edit,
            "offline_risks": self.offline_risks() if s.offline_edit else [],
            "finish_pending": s.finish_pending,
            "edit_token": s.edit_token if s.can_cancel else "",
            "cancel_pending": s.cancel_pending,
            "lock_to_release": bool(s.lock_to_release),
            "connection_timed_out": self.connection_timed_out(s),
            "connection_timeout_message": CONNECT_TIMEOUT_MESSAGE,
            "since": as_datetime(s.lock_since),
            "dirty": s.dirty,
            "push_error": s.push_error,
            "tables_error": s.tables_error,
            "last_push": as_datetime(s.last_push),
            "last_pull": as_datetime(s.last_pull),
            "conflict": s.conflict,
            "online": r.online,
            "error": r.error,
            "checked_at": as_datetime(r.checked_at),
            "remote_exists": r.exists,
            "remote_modified": as_datetime(api_time(r.modified)),
            "remote_newer": bool(r.sha256) and r.sha256 not in (s.base_sha256, s.pending_sha256) and not s.editing,
            "other": other,
            "other_since": as_datetime(other.since) if other else None,
            "other_heartbeat": as_datetime(other.heartbeat) if other else None,
            "other_stale": other.is_stale(now) if other else False,
            "remote_dir": self.config.remote_dir,
            "phone_table": self.rpath(PHONE_TABLE),
            "registry_table": self.rpath(REGISTRY_TABLE),
            "backup_checks": [
                {**r, "title": title, "at": as_datetime(r.get("at"))}
                for key, title in (("cloud", "В облаке"), ("local", "На этом ПК"))
                if (r := s.backup_check.get(key))
            ],
            "backup_check_failed": any(r.get("ok") is False for r in s.backup_check.values()),
            "backup_check_next": as_datetime(
                s.local_backup_check_due if self.connection_timed_out(s) else min(s.local_backup_check_due, s.backup_check_due)
            ),
        }


# --- одна служба на процесс ---------------------------------------------------

_service = None
_service_lock = threading.Lock()


def get_service():
    """Служба синхронизации или None, если она выключена (нет токена или база в памяти, как в тестах)."""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = _build_service() or False
    return _service or None


def reset_service():
    """Забыть службу: после того как на странице первого запуска записали vivalab.ini."""
    global _service
    with _service_lock:
        if _service:
            _service.stop()
        _service = None


def connect_local_base(token, user):
    """Подключить облако, сохранив отметку о местных данных до записи токена."""
    from django.conf import settings

    from .config import write_config

    global _service
    with local_writes, _service_lock:
        config = _service_config()
        if config is None:
            raise SyncError("На этом ПК нет локальной базы VivaLab для подключения к Яндекс-диску.")
        if _service and _service.remote.auth_failed:
            _service.replace_token(token, settings.VIVALAB_CONFIG_FILE)
            return
        if _service or config.enabled:
            raise SyncError("Яндекс-диск уже настроен на этом ПК.")
        service = SyncService(replace(config, token=token))
        if not service.begin_local_edit(user, include_local_base=True):
            service.mark_changed()
        write_config(settings.VIVALAB_CONFIG_FILE, token)
        _service = service
    service.ensure_started()


def local_database_path():
    """Путь к файлу рабочей базы SQLite, в том числе при выключенной синхронизации."""
    from django.db import connection

    name = connection.settings_dict["NAME"]
    if connection.vendor != "sqlite" or connection.creation.is_in_memory_db(name):
        return None
    return Path(name)


def _service_config():
    from django.conf import settings

    from .config import load_config

    path = local_database_path()
    if path is None:
        return None
    return load_config(settings.VIVALAB_CONFIG_FILE, path, settings.VIVALAB_LOCAL_DIR)


def _build_service():
    config = _service_config()
    return SyncService(config) if config and config.enabled else None
