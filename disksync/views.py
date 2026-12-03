import os
import sqlite3
import threading
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from accounts.roles import admin_required, display_name, editor_required, is_admin
from vivarium.views import nav_context

from .config import authorize_url, client_id, extract_token
from .service import (
    BACKUP_DIR, SyncError, backup_name, connect_local_base, get_service, local_database_path, local_writes, sqlite_copy,
)
from .yadisk import DiskError


def _next_url(request, default):
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}):
        return url
    return default


@never_cache
def status(request):
    service = get_service()
    cloud = request.GET.get("cloud")
    fragment = cloud in ("details", "banner")
    context = {"next": _next_url(request, ""), "cloud_banner_only": cloud == "banner"}
    if not fragment:
        context.update(nav_context())
        path = local_database_path() if is_admin(request.user) else None
        context["can_download_database"] = path is not None and path.is_file()
        if context["can_download_database"] and service is not None:
            root, _, folder = service.config.remote_dir.partition(":/")
            app_folder = "Приложения/VivaLab" if root == "app" else ""
            context["manual_backup_folder"] = "/".join(filter(None, (app_folder, folder.strip("/"), BACKUP_DIR)))
    if cloud != "banner" and (service is None or service.remote.auth_failed):
        context["yandex_url"] = authorize_url(client_id(settings.VIVALAB_CONFIG_FILE))
        context["reconnect"] = service is not None
    if service is not None:
        if fragment or cloud == "full":
            sync = context["sync"] = service.ui_status()
            context["cloud_pending"] = not (
                sync["conflict"] or sync["connection_timed_out"] or service.remote.auth_failed
            ) and (
                sync["offline_edit"] or sync["finish_pending"] or sync["dirty"]
                or sync["online"] is not True or sync["other"]
            )
            if cloud != "banner":
                context["local_backups"] = service.local_backups()[:10]
                context["cloud_backups"] = service.cached_cloud_backups
                context["db_path"] = service.db_path
                context["local_dir"] = service.local_dir
        else:
            context["load_cloud_details"] = True
    template = "disksync/_status_fragment.html" if fragment else "disksync/status.html"
    return render(request, template, context)


@never_cache
@require_safe
@admin_required
def download_database(request):
    path = local_database_path()
    if path is None or not path.is_file():
        messages.error(request, "На этом ПК нет файла базы для скачивания.")
        return redirect("disksync:status")
    filename = backup_name(datetime.now(), f"manual-{uuid4().hex[:8]}")
    try:
        with TemporaryDirectory() as directory:
            snapshot = Path(directory) / filename
            with local_writes:
                sqlite_copy(path, snapshot)
            data = snapshot.read_bytes()
    except (OSError, sqlite3.Error):
        messages.error(request, "Не удалось создать копию базы на этом ПК.")
        return redirect("disksync:status")
    return FileResponse(BytesIO(data), as_attachment=True, filename=filename, content_type="application/octet-stream")


@require_POST
@admin_required
def connect(request):
    token = extract_token(request.POST.get("token"))
    if not token:
        messages.error(request, "Вставьте строку, которую показал Яндекс после «Разрешить».")
    else:
        try:
            connect_local_base(token, display_name(request.user))
        except SyncError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, "Подключаем Яндекс-диск. Пока можно продолжать работу на этом ПК.")
    return redirect("disksync:status")


@require_POST
@editor_required
def save_ready(request):
    service = get_service()
    if service is not None:
        try:
            service.check_local_edit()
        except SyncError as error:
            return JsonResponse({"message": str(error)}, status=409)
    return HttpResponse(status=204)


@require_POST
def action(request, action):
    service = get_service()
    back = redirect("disksync:status")
    if service is None:
        messages.error(request, "Синхронизация с Яндекс-диском выключена.")
        return back
    try:
        if action == "begin":
            service.begin_local_edit(user=display_name(request.user))
            messages.success(request, "Можно править.")
            return redirect(_next_url(request, "disksync:status"))
        if action == "finish":
            if service.request_finish():
                messages.success(request, "Правка закончена на этом ПК.")
        elif action == "push":
            queued = service.request_push()
            messages.success(request, "Программа отправит правки, как только будет доступ к облаку."
                             if queued else "Сейчас нет правок, которые можно отправить.")
        elif action == "retry":
            service.request_retry()
            messages.success(request, "Проверяем связь с облаком.")
        elif action == "pull":
            if service.connection_timed_out() and not service.is_editing():
                service.request_retry()
                messages.success(request, "Проверяем связь с облаком.")
            else:
                got = service.pull()
                messages.success(request, "Загружена новая версия базы." if got else "На этом ПК уже последняя версия базы.")
        elif action == "verify":
            results = service.verify_backups()
            if any(r["ok"] is False for r in results.values()):
                messages.error(request, "Резервная копия не прошла проверку. Подробности – в разделе «Резервные копии».")
            else:
                messages.success(request, "Резервные копии проверены. Подробности – в разделе «Резервные копии».")
        elif action == "break":
            lock = service.break_lock()
            who = lock.label if lock else "никого"
            messages.success(request, f"Блокировка снята (была у {who}). Теперь можно начать правку.")
        elif action == "keep-cloud":
            service.resolve_conflict("cloud")
            messages.success(request, "Взята версия из облака. Прежняя база этого ПК сохранена в local/backups.")
        elif action == "keep-local":
            if request.POST.get("confirm") != "1":
                messages.error(request, "Отметьте, что понимаете: версия в облаке будет заменена.")
                return back
            service.resolve_conflict("local")
            messages.success(request, "В облако записана версия этого ПК. Прежняя облачная версия – в резервных копиях.")
        else:
            messages.error(request, "Неизвестное действие.")
        return redirect(_next_url(request, "disksync:status")) if action == "finish" else back
    except (SyncError, DiskError) as e:
        messages.error(request, str(e))
    return back


@require_POST
def quit_app(request):
    """«Выключить программу»: закончить правку, если она идёт, показать прощальную страницу и выйти.

    Выходит только программа, запущенная ярлыком (vivalab.py ставит VIVALAB_LAUNCHER); runserver
    разработчика и тесты остаются работать.
    """
    service = get_service()
    note = ""
    if service is not None and service.is_editing():
        if service.connection_timed_out():
            service.request_finish()
            note = "Изменения сохранены на этом компьютере. При следующем запуске можно повторить подключение."
        else:
            try:
                service.finish_edit()
            except (SyncError, DiskError):
                note = "Изменения ещё не ушли в облако. Программа отправит их, когда её снова запустят."
    if os.environ.get("VIVALAB_LAUNCHER"):
        threading.Timer(1.0, os._exit, args=(0,)).start()
    return render(request, "disksync/quit.html", {"note": note})
