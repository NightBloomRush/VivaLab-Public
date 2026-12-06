"""Роли пользователей вивария.

Администратор (заведующая) выдаёт и забирает доступ и вносит изменения, исследователь вносит
изменения, пользователь только смотрит. Роль хранится как группа Django с русским названием,
поэтому видна и в стандартном администрировании. Суперпользователь (createsuperuser) — администратор.
Пользователь без группы — только просмотр.
"""

from functools import wraps

from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied

ADMIN, EDITOR, VIEWER = "admin", "editor", "viewer"
ROLES = [
    (ADMIN, "Администратор"),
    (EDITOR, "Исследователь"),
    (VIEWER, "Пользователь"),
]
ROLE_LABELS = dict(ROLES)
ROLE_HINTS = {
    ADMIN: "выдаёт и забирает доступ, вносит изменения",
    EDITOR: "вносит изменения",
    VIEWER: "только просмотр",
}
GROUP_NAMES = {label for _, label in ROLES}


def assigned_role(user):
    """Назначенная роль, в том числе у пользователя с закрытым доступом."""
    if not hasattr(user, "_vivalab_role"):
        names = {group.name for group in user.groups.all()} if not user.is_superuser else {ROLE_LABELS[ADMIN]}
        user._vivalab_role = next((role for role, label in ROLES if label in names), VIEWER)
    return user._vivalab_role


def role_of(user):
    """Роль вошедшего пользователя с открытым доступом."""
    return assigned_role(user) if user.is_authenticated and user.is_active else None


def set_role(user, role):
    """Назначить роль: одна группа роли, у администратора — доступ к стандартному администрированию."""
    group, _ = Group.objects.get_or_create(name=ROLE_LABELS[role])
    user.groups.remove(*Group.objects.filter(name__in=GROUP_NAMES).exclude(pk=group.pk))
    user.groups.add(group)
    user.is_staff = user.is_superuser = role == ADMIN
    user.save(update_fields=["is_staff", "is_superuser"])
    if hasattr(user, "_vivalab_role"):
        del user._vivalab_role


def can_edit(user):
    return role_of(user) in (ADMIN, EDITOR)


def is_admin(user):
    return role_of(user) == ADMIN


def display_name(user):
    if not user.is_authenticated:
        return ""
    return user.get_full_name() or user.get_username()


def _require(check, message):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not check(request.user):
                raise PermissionDenied(message)
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


editor_required = _require(can_edit, "Вносить изменения могут исследователи и администратор. Обратитесь к администратору.")
admin_required = _require(is_admin, "Эта страница только для администратора.")
