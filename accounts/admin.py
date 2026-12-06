from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin, UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from django.contrib.auth.models import Group, User
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html

from .forms import validate_admin_access
from .roles import ADMIN, GROUP_NAMES, ROLE_LABELS, assigned_role, is_admin


class AccountAdminAccess:
    # Права на административные таблицы не дают доступ к выдаче прав другим пользователям.
    def has_module_permission(self, request):
        return is_admin(request.user)

    def has_view_permission(self, request, obj=None):
        return is_admin(request.user)

    def has_change_permission(self, request, obj=None):
        return is_admin(request.user)

    def has_add_permission(self, request):
        return is_admin(request.user)


class DetailedUserForm(UserChangeForm):
    editor = None

    def clean(self):
        data = super().clean()
        if not self.errors:
            admin_group = any(group.name == ROLE_LABELS[ADMIN] for group in data["groups"])
            validate_admin_access(
                self.instance, self.editor, is_active=data["is_active"],
                stays_admin=data["is_active"] and (data["is_superuser"] or admin_group),
            )
        return data


class DetailedPasswordForm(AdminPasswordChangeForm):
    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        self.fields.pop("usable_password", None)
        self.fields["password1"].required = self.fields["password2"].required = True


class AccessGroupForm(forms.ModelForm):
    class Meta:
        model = Group
        fields = ("name", "permissions")

    def clean_name(self):
        name = self.cleaned_data["name"]
        old = self.instance.name
        if self.instance.pk and name != old and (old in GROUP_NAMES or name in GROUP_NAMES):
            raise forms.ValidationError("Имя группы роли VivaLab закреплено. Для своих групп выберите другое название.")
        return name


admin.site.unregister([User, Group])


@admin.register(User)
class DetailedUserAdmin(AccountAdminAccess, DjangoUserAdmin):
    form = DetailedUserForm
    add_form = UserCreationForm
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("username", "password1", "password2")}),)
    change_password_form = DetailedPasswordForm
    change_user_password_template = "accounts/admin_set_password.html"
    list_display = (*DjangoUserAdmin.list_display, "vivalab_role", "is_active")

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("groups")

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if obj is not None:
            form.editor = request.user
        return form

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Роль VivaLab")
    def vivalab_role(self, user):
        return ROLE_LABELS[assigned_role(user)]


@admin.register(Group)
class AccessGroupAdmin(AccountAdminAccess, DjangoGroupAdmin):
    form = AccessGroupForm
    actions = None
    list_display = ["name", "members"]

    def has_delete_permission(self, request, obj=None):
        return is_admin(request.user) and (obj is None or obj.name not in GROUP_NAMES)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(member_count=Count("user"))

    @admin.display(ordering="member_count", description="Участники")
    def members(self, group):
        url = reverse("admin:auth_user_changelist", query={"groups__id__exact": group.pk})
        return format_html('<a href="{}">{}</a>', url, group.member_count)
