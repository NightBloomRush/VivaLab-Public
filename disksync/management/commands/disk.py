import argparse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from disksync import updater
from disksync.service import SyncError, as_datetime, get_service
from disksync.updater import UpdateError
from disksync.yadisk import DiskError

HELP = """Синхронизация базы с Яндекс-диском.

  status            что в облаке, кто правит, есть ли неотправленные изменения
  init [--replace]  первая выгрузка: положить базу этого ПК в облако
  pull              взять из облака последнюю версию (на новом ПК — до первого запуска)
  begin / finish    начать и закончить правку из консоли
  unlock            снять блокировку правки (если ПК завис)
  backups           список резервных копий
  verify            проверить последние копии (в облаке и на ПК): открываются ли, на месте ли данные
  restore ИМЯ       восстановить базу из резервной копии
  resolve cloud|local  выйти из конфликта версий
  release           выложить новую версию программы (последний коммит): ПК обновятся при следующем запуске
"""


def fmt(ts):
    dt = as_datetime(ts)
    return dt.astimezone().strftime("%d.%m.%Y %H:%M") if dt else "–"


class Command(BaseCommand):
    help = HELP

    def create_parser(self, *args, **kwargs):
        parser = super().create_parser(*args, **kwargs)
        parser.formatter_class = argparse.RawDescriptionHelpFormatter
        return parser

    def add_arguments(self, parser):
        parser.add_argument(
            "action",
            choices=["status", "init", "pull", "begin", "finish", "unlock", "backups", "verify", "restore", "resolve", "release"],
        )
        parser.add_argument("name", nargs="?", help="имя копии для restore; cloud или local для resolve")
        parser.add_argument("--replace", action="store_true", help="init: заменить базу, которая уже есть в облаке")

    def handle(self, *args, action, name=None, replace=False, **opts):
        service = get_service()
        if service is None:
            raise CommandError("Синхронизация выключена: нет vivalab.ini с токеном (пример – vivalab.example.ini).")
        out = self.stdout.write
        ok = lambda text: out(self.style.SUCCESS(text))  # noqa: E731
        try:
            if action == "status":
                self.status(service)
            elif action == "init":
                service.init_remote(replace_existing=replace)
                ok(f"База выложена в облако: {service.rpath('vivalab.sqlite3')}")
            elif action == "pull":
                ok("Загружена новая версия базы." if service.pull() else "На этом ПК уже последняя версия.")
            elif action == "begin":
                service.begin_edit()
                if service.state().offline_edit:
                    out(self.style.WARNING(
                        "Нет связи с облаком: правка начата на этом ПК, изменения уйдут в облако, когда связь вернётся."
                    ))
                    for risk in service.offline_risks():
                        out(self.style.WARNING(risk))
                ok("Правка начата. Когда закончите: manage.py disk finish")
            elif action == "finish":
                # Записи отдельных команд Django проходят мимо веб-прослойки.
                if service.can_save():
                    service.mark_changed()
                if service.finish_edit():
                    ok("Изменения отправлены, правка закончена.")
                else:
                    out("Правка на этом ПК не была начата.")
            elif action == "unlock":
                lock = service.break_lock()
                ok(f"Блокировка снята (была у {lock.label})." if lock else "Блокировки не было.")
            elif action == "backups":
                out("В облаке:")
                for item in service.cloud_backups():
                    out(f"  {item['name']}  {item.get('size', 0) // 1024} КБ")
                out("На этом ПК:")
                for path in service.local_backups():
                    out(f"  {path.name}")
            elif action == "verify":
                results = service.verify_backups()
                for where, title in (("cloud", "В облаке"), ("local", "На этом ПК")):
                    r = results[where]
                    line = f"{title}: {r['name'] or '–'} – {r['text']}"
                    out(self.style.ERROR(line) if r["ok"] is False else line)
                if any(r["ok"] is False for r in results.values()):
                    raise CommandError("Резервная копия не прошла проверку.")
                if any(r["ok"] is None for r in results.values()):
                    raise CommandError("Проверены не все резервные копии.")
                ok("Копии в порядке.")
            elif action == "restore":
                if not name:
                    raise CommandError("Укажите имя копии: manage.py disk backups")
                service.restore(name)
                ok(f"База восстановлена из {name} и отправлена в облако.")
            elif action == "resolve":
                if name not in ("cloud", "local"):
                    raise CommandError("Укажите, какую версию оставить: cloud или local")
                service.resolve_conflict(name)
                ok("Конфликт разрешён.")
            elif action == "release":
                self.release(service)
        except (SyncError, DiskError, UpdateError) as e:
            raise CommandError(str(e)) from e

    def release(self, service):
        version, data = updater.build_release(settings.BASE_DIR)
        copy = service.local_dir / "releases" / f"vivalab-{version}.zip"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(data)
        meta = updater.publish(service.disk, service.config.remote_dir, version, data)
        self.stdout.write(self.style.SUCCESS(
            f"Версия {version} выложена: {updater.rpath(service.config.remote_dir, meta['file'])}. "
            "Остальные ПК обновятся при следующем запуске программы."
        ))
        self.stdout.write(f"Копия программы (только app/; для нового ПК нужен VivaLab.zip из tools/build_bundle.py): {copy}")

    def status(self, service):
        out = self.stdout.write
        remote = service.refresh()
        s = service.state()
        out(f"Папка на диске:  {service.config.remote_dir}")
        out(f"База на ПК:      {service.db_path}")
        out(f"Этот ПК:         {service.who}")
        if remote.online:
            out(f"Облако:          на связи; база {'есть' if remote.exists else 'не выложена (manage.py disk init)'}")
        else:
            out(self.style.WARNING(f"Облако:          нет связи – {remote.error}"))
        if s.editing:
            offline = " (без связи, блокировка ещё не взята)" if s.offline_edit else ""
            out(f"Правка:          на этом ПК с {fmt(s.lock_since)}{offline}")
        elif remote.lock:
            out(f"Правка:          {remote.lock.label} с {fmt(remote.lock.since)}")
        else:
            out("Правка:          никто не правит")
        out(f"Неотправленные изменения: {'есть' if s.dirty else 'нет'}{' – ' + s.push_error if s.push_error else ''}")
        if s.conflict:
            out(self.style.ERROR(f"Конфликт: {s.conflict}\nРешить: manage.py disk resolve cloud|local"))
