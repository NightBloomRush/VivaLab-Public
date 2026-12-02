"""Обычное сохранение начинает местную правку, если её можно начать.

Синхронизация выключена (нет токена) — middleware ничего не делает, программа работает как раньше.
"""

from django.conf import settings
from django.db import connection, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.roles import can_edit, display_name
from labasoft.instance import INSTANCE_PATH

from .service import SyncError, get_service, local_writes

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


class FirstRunMiddleware:
    """Пока в базе нет ни одного пользователя, любая страница ведёт на первый запуск (firstrun.py)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path == INSTANCE_PATH:
            if request.method == "GET" and settings.VIVALAB_INSTANCE:
                return HttpResponse(settings.VIVALAB_INSTANCE, content_type="text/plain", headers={"Cache-Control": "no-store"})
            return HttpResponse(status=404)
        if not path.startswith(("/start/", "/static/")) and path != "/favicon.ico":
            from .firstrun import needs_first_run

            if needs_first_run():
                return redirect("first_run")
        return self.get_response(request)


class EditLockMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith("/start/"):
            return self.get_response(request)
        if request.method in SAFE_METHODS or self.exempt(request.path):
            service = get_service()
            if service is not None:
                service.ensure_started()
            return self.get_response(request)
        with local_writes:
            service = get_service()
            if service is None or not can_edit(request.user):
                return self.get_response(request)
            service.ensure_started()
            request.edit_service = service
            changed = False

            def committed():
                nonlocal changed
                if not changed:
                    service.mark_changed()
                    changed = True

            def track_writes(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                verb = sql.lstrip().split(None, 1)[0].upper()
                cursor = context["cursor"]
                if verb in ("INSERT", "UPDATE", "DELETE", "REPLACE") and (cursor.rowcount or cursor.description):
                    # Django отбросит обработчик при откате соответствующей точки сохранения.
                    transaction.on_commit(committed)
                return result

            try:
                with connection.execute_wrapper(track_writes):
                    return self.get_response(request)
            finally:
                if not changed and getattr(request, "started_empty_edit", False):
                    service.finish_empty_local_edit()

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Вызывается после проверки CSRF, пока __call__ держит local_writes.
        service = getattr(request, "edit_service", None)
        if service is not None and not service.can_save():
            try:
                was_editing = service.is_editing()
                started = service.begin_local_edit(user=display_name(request.user))
                request.started_empty_edit = started and not was_editing
            except SyncError as error:
                return render(request, "disksync/edit_blocked.html", {"reason": str(error)}, status=409)
        return None

    @staticmethod
    def exempt(path):
        # Кнопки синхронизации, вход и выход: сессия хранится в cookie, база при входе не меняется.
        return path.startswith((reverse("disksync:status"), "/start/")) or path in (
            reverse("login"), reverse("logout"), reverse("admin:login"), reverse("admin:logout"), reverse("quit"),
        )
