"""Загрузка реестра из SQLite-базы текущей версии VivaLab."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone as datetime_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.color import no_style
from django.db import DatabaseError, connection, models, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from disksync.service import backup_name, sqlite_copy

from .models import (
    Animal, AnimalSource, BreedingCagePrefix, Cage, CustomAlert, Event, Experiment, HousingRiskPermission, ImportIssue, LEGACY_SPREADSHEET_SOURCES,
    Note, NotificationParameter, RegistrySnapshot, Strain, Trait, TransferPlan,
)

REGISTRY_MODELS = (
    Trait, Strain, Strain.breeding_lines.through, NotificationParameter, HousingRiskPermission, BreedingCagePrefix, AnimalSource, Cage, Experiment, Animal,
    TransferPlan, CustomAlert, Note, RegistrySnapshot, ImportIssue, Event,
)
REGISTRY_TABLES = tuple(model for model in REGISTRY_MODELS if model is not RegistrySnapshot) + (
    Event.animals.through, Event.cages.through, Event.experiments.through,
)
CHOICE_ONLY_MIGRATIONS = {"0024_santa_hat"}


class RegistryImportError(Exception):
    pass


def field_value(field, value):
    if isinstance(field, models.JSONField):
        return field.from_db_value(value, None, connection)
    if isinstance(field, models.DateTimeField) and value is not None:
        timestamp = field.to_python(value)
        if settings.USE_TZ and timezone.is_naive(timestamp):
            return timestamp.replace(tzinfo=datetime_timezone.utc)
        return timestamp
    return value


def registry_tables(source):
    if sqlite3.sqlite_version_info >= (3, 37, 0):
        return {name for schema, name, kind, *_ in source.execute("PRAGMA table_list") if schema == "main" and kind == "table"}
    # В старых выпусках Python 3.10 SQLite ещё не поддерживал PRAGMA table_list.
    return {name for (name,) in source.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"
    )}


def read_registry_database(path):
    """Прочитать только таблицы вивария. Учётные записи в файл импорта могут входить, но здесь не читаются."""
    current = {name for app, name in MigrationRecorder(connection).applied_migrations() if app == "vivarium"}
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as source:
            source.execute("PRAGMA trusted_schema=OFF")
            tables = registry_tables(source)
            if "django_migrations" not in tables:
                raise RegistryImportError("Выберите файл базы VivaLab (.sqlite3).")
            applied = {name for (name,) in source.execute("SELECT name FROM django_migrations WHERE app = 'vivarium'")}
            if applied.symmetric_difference(current) - CHOICE_ONLY_MIGRATIONS:
                raise RegistryImportError("Эта база создана другой версией VivaLab. Выберите файл для текущей версии.")
            if source.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or source.execute("PRAGMA foreign_key_check").fetchone():
                raise RegistryImportError("Файл базы повреждён.")
            data = {}
            for model in REGISTRY_TABLES:
                table = model._meta.db_table
                fields = model._meta.local_concrete_fields
                columns = {field.column for field in fields}
                if table not in tables or columns != {col[1] for col in source.execute(f'PRAGMA table_info("{table}")')}:
                    raise RegistryImportError("Структура файла отличается от базы VivaLab текущей версии.")
                select = ", ".join(f'"{field.column}"' for field in fields)
                data[model] = [
                    model(**{field.attname: field_value(field, value) for field, value in zip(fields, row, strict=True)})
                    for row in source.execute(f'SELECT {select} FROM "{table}"')
                ]
            data[ImportIssue] = [
                issue for issue in data[ImportIssue]
                if all(marker not in issue.source.lower() for marker in LEGACY_SPREADSHEET_SOURCES)
            ]
            species = {strain.pk: strain.species for strain in data[Strain]}
            for link in data[Strain.breeding_lines.through]:
                first, second = link.from_strain_id, link.to_strain_id
                if first == second or first not in species or second not in species or species[first] != species[second]:
                    raise RegistryImportError("В файле есть неверные настройки скрещивания линий.")
            trait_keys = {trait.field_name for trait in data[Trait] if not trait.legacy_gfp}
            trait_statuses = {Animal.Gfp.POSITIVE, Animal.Gfp.NEGATIVE, Animal.Gfp.UNKNOWN, Animal.Gfp.MIXED}
            for animal in data[Animal]:
                values = animal.trait_values
                if not isinstance(values, dict) or any(key not in trait_keys or not isinstance(value, str) or value not in trait_statuses for key, value in values.items()):
                    raise RegistryImportError("В файле есть неверные значения признаков животных.")
    except (sqlite3.DatabaseError, TypeError, ValueError, ValidationError) as exc:
        raise RegistryImportError("Не удалось прочитать файл базы VivaLab.") from exc
    return data


def backup_before_import():
    if connection.vendor != "sqlite":
        return
    path = Path(connection.settings_dict["NAME"])
    if not path.is_file():
        return  # база в памяти
    folder = Path(settings.VIVALAB_LOCAL_DIR) / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    backup = folder / backup_name(datetime.now(), f"before-import-{uuid4().hex[:8]}")
    try:
        sqlite_copy(path, backup)
    except (OSError, sqlite3.Error):
        backup.unlink(missing_ok=True)
        raise


def import_registry_database(upload, author):
    try:
        with TemporaryDirectory(prefix="vivalab-import-") as directory:
            file = Path(directory) / "import.sqlite3"
            with file.open("wb") as out:
                for chunk in upload.chunks():
                    out.write(chunk)
            data = read_registry_database(file)
        backup_before_import()
    except (OSError, sqlite3.Error) as exc:
        raise RegistryImportError("Не удалось подготовить импорт. Проверьте, есть ли свободное место на диске.") from exc

    count = sum(animal.status == Animal.Status.ALIVE for animal in data[Animal])
    try:
        with transaction.atomic():
            for model in reversed(REGISTRY_MODELS):
                model.objects.all().delete()
            for model, records in data.items():
                model.objects.bulk_create(records, batch_size=250)
            connection.check_constraints([model._meta.db_table for model in REGISTRY_TABLES])
            with connection.cursor() as cursor:
                for sql in connection.ops.sequence_reset_sql(no_style(), REGISTRY_TABLES):
                    cursor.execute(sql)
            Event.objects.create(
                author=author, action="Импорт",
                text=f"Загружена база VivaLab ({upload.name}). Живых записей: {count}.",
            )
    except (DatabaseError, TypeError, ValueError, ValidationError) as exc:
        raise RegistryImportError("Не удалось записать файл как реестр VivaLab.") from exc
    return count
