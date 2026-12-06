"""Первый запуск: получить общую базу в фоне или сразу начать работу на этом ПК."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.roles import ADMIN, set_role

from .config import authorize_url, client_id, extract_token, write_config
from .service import CONNECT_TIMEOUT_MESSAGE, SyncError, get_service, local_writes, reset_service
from .yadisk import DiskError


def needs_first_run():
    return not User.objects.exists()


def config_file():
    return settings.VIVALAB_CONFIG_FILE


class FirstAdminForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("first_name", "username")
        labels = {"first_name": "Ваше имя", "username": "Логин"}
        help_texts = {
            "first_name": "Это имя будет видно рядом с вашими записями.",
            "username": "Имя для входа без пробелов.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["password2"].label = "Пароль ещё раз"


def page(request, template, **context):
    return render(request, f"disksync/{template}", context)


def cloud_page(request, **context):
    return page(request, "start_cloud.html", yandex_url=authorize_url(client_id(config_file())), **context)


@login_not_required
def start(request):
    if not needs_first_run():
        return redirect("login")
    service = get_service()
    if request.GET.get("local") == "1" or service is None and config_file().exists():
        return page(request, "start_admin.html", form=FirstAdminForm())
    if service is None:
        return cloud_page(request)
    service.ensure_started()
    remote = service.remote
    if remote.auth_failed:
        return cloud_page(request, error=remote.error)
    if service.connection_timed_out():
        return cloud_page(request, error=CONNECT_TIMEOUT_MESSAGE, retry=True)
    if remote.error:
        return cloud_page(request, error=remote.error, retry=True, polling=True)
    if remote.online and (not remote.exists or service.state().last_pull):
        return page(request, "start_admin.html", form=FirstAdminForm())
    return cloud_page(request, connecting=True, polling=True)


@login_not_required
@require_POST
def start_cloud(request):
    if request.POST.get("retry") == "1":
        with local_writes:
            if needs_first_run() and (service := get_service()) is not None:
                service.request_retry()
        return redirect("first_run")
    token = extract_token(request.POST.get("token"))
    if not token:
        return cloud_page(request, error="Вставьте строку, которую показал Яндекс после «Разрешить».")
    with local_writes:
        if not needs_first_run():
            return redirect("login")
        write_config(config_file(), token)
        reset_service()
        if (service := get_service()) is not None:
            service.request_retry()
    return redirect("first_run")


@login_not_required
@require_POST
def start_local(request):
    with local_writes:
        if not needs_first_run():
            return redirect("login")
        if get_service() is None:
            write_config(config_file(), "")
            return redirect("first_run")
    return redirect(f"{reverse('first_run')}?local=1")


@login_not_required
@require_POST
def start_admin(request):
    if not needs_first_run():
        return redirect("login")
    form = FirstAdminForm(request.POST)
    if not form.is_valid():
        return page(request, "start_admin.html", form=form)
    try:
        service = get_service()
        if service is not None:
            service.recover_before_first_run()
        with local_writes, transaction.atomic():
            if not needs_first_run():
                return redirect("login")
            service = get_service()
            if service is not None:
                service.begin_local_edit(form.cleaned_data["first_name"], include_local_base=True)
            user = form.save()
            set_role(user, ADMIN)
    except (SyncError, DiskError) as e:
        return page(request, "start_admin.html", form=form, error=str(e))
    if service is not None:
        service.ensure_started()
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    messages.success(request, "Администратор создан. Управлять доступом можно на странице «Пользователи».")
    return redirect("cage_list")
