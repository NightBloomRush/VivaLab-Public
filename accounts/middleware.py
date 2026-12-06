"""Продление сессии и проверка прав на изменение данных.

Страницы с формами правки закрыты ещё и декоратором editor_required, а кнопки правки скрыты
в шаблонах (переменная can_edit). Этот middleware — страховка на случай, если что-то пропустили.
Проверка выполняется в том же запросе, что и сохранение, под защитой от замены локальной базы.
"""

from django.core.exceptions import PermissionDenied
from django.urls import reverse

from .roles import can_edit

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


class SessionActivityMiddleware:
    """Продлевает вход при работе в программе, исключая фоновый опрос облака."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        cloud_poll = request.GET.get("cloud") in ("details", "banner") and request.path == reverse("disksync:status")
        if not cloud_poll and response.status_code < 400 and request.user.is_authenticated:
            request.session.modified = True
        return response


def viewer_allowed(path):
    # Вход, выход, «Выключить программу» и «Проверить обновления» (скачать свежую базу) — не изменение данных.
    return path in (
        reverse("login"), reverse("logout"), reverse("admin:logout"), reverse("quit"), reverse("disksync:action", args=["pull"]),
    )


class RoleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.method not in SAFE_METHODS
            and request.user.is_authenticated
            and not can_edit(request.user)
            and not viewer_allowed(request.path)
        ):
            raise PermissionDenied("У вас доступ только для просмотра. Изменения вносят исследователи и администратор.")
        return self.get_response(request)
