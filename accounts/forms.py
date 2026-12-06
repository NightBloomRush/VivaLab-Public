from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User

from .roles import ADMIN, ROLE_HINTS, ROLES, assigned_role, role_of

ROLE_CHOICES = [(r, f"{label} – {ROLE_HINTS[r]}") for r, label in ROLES]


def active_admins():
    users = User.objects.filter(is_active=True).prefetch_related("groups")
    return [user for user in users if user.has_usable_password() and role_of(user) == ADMIN]


def validate_admin_access(user, editor, *, is_active, stays_admin):
    if user.pk == editor.pk and not is_active:
        raise forms.ValidationError("Нельзя закрыть доступ самому себе.")
    if not stays_admin and [admin.pk for admin in active_admins()] == [user.pk]:
        raise forms.ValidationError("Это единственный администратор. Сначала назначьте администратором другого человека.")


class UserCreateForm(UserCreationForm):
    role = forms.ChoiceField(label="Роль", choices=ROLE_CHOICES, initial="viewer")

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name")
        labels = {"username": "Логин", "first_name": "Имя", "last_name": "Фамилия"}
        help_texts = {"username": "Латиницей или кириллицей, без пробелов. Им входят в программу."}


class UserEditForm(forms.ModelForm):
    """Имя, роль и доступ. Нельзя оставить программу без администратора и закрыть доступ самому себе."""

    role = forms.ChoiceField(label="Роль", choices=ROLE_CHOICES)
    is_active = forms.BooleanField(
        label="Доступ открыт", required=False,
        help_text="Снимите отметку, чтобы закрыть доступ. Заметки и история изменений сохранятся.",
    )

    class Meta:
        model = User
        fields = ("first_name", "last_name", "is_active")
        labels = {"first_name": "Имя", "last_name": "Фамилия"}

    def __init__(self, *args, editor, **kwargs):
        super().__init__(*args, **kwargs)
        self.editor = editor
        self.fields["role"].initial = assigned_role(self.instance)

    def clean(self):
        data = super().clean()
        user = self.instance
        stays_admin = data.get("role") == ADMIN and data.get("is_active")
        validate_admin_access(user, self.editor, is_active=data.get("is_active"), stays_admin=stays_admin)
        return data
