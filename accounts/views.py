from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render

from vivarium.views import nav_context

from .forms import UserCreateForm, UserEditForm
from .roles import ROLE_HINTS, ROLE_LABELS, admin_required, assigned_role, display_name, editor_required, set_role


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    redirect_authenticated_user = True


@admin_required
def user_list(request):
    users = User.objects.prefetch_related("groups").order_by("-is_active", "last_name", "first_name", "username")
    rows = [{"user": u, "role": ROLE_LABELS[assigned_role(u)]} for u in users]
    return render(request, "accounts/users.html", {"rows": rows, "hints": [(ROLE_LABELS[r], h) for r, h in ROLE_HINTS.items()], **nav_context()})


@admin_required
def user_create(request):
    form = UserCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        set_role(user, form.cleaned_data["role"])
        messages.success(request, f"Пользователь {display_name(user)} добавлен. Сообщите ему логин и пароль.")
        return redirect("user_list")
    return render(request, "accounts/user_form.html", {"form": form, **nav_context()})


@admin_required
def user_edit(request, pk):
    target = get_object_or_404(User, pk=pk)
    form = UserEditForm(request.POST if request.POST.get("action") == "save" else None, instance=target, editor=request.user)
    password_form = SetPasswordForm(target, request.POST if request.POST.get("action") == "password" else None)
    if request.method == "POST":
        if form.is_bound and form.is_valid():
            user = form.save()
            if "role" in form.changed_data:
                set_role(user, form.cleaned_data["role"])
            messages.success(request, f"Изменения для {display_name(user)} сохранены.")
            return redirect("user_list")
        if password_form.is_bound and password_form.is_valid():
            password_form.save()
            if target.pk == request.user.pk:
                update_session_auth_hash(request, target)
            messages.success(request, f"Новый пароль для {display_name(target)} задан. Сообщите его пользователю.")
            return redirect("user_list")
    return render(request, "accounts/user_edit.html", {"target": target, "form": form, "password_form": password_form, **nav_context()})


@editor_required
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        update_session_auth_hash(request, form.user)
        messages.success(request, "Пароль изменён.")
        return redirect("cage_list")
    return render(request, "accounts/password_change.html", {"form": form, **nav_context()})
