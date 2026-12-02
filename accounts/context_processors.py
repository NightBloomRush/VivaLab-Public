from .roles import ROLE_LABELS, can_edit, display_name, is_admin, role_of


def roles(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"can_edit": False, "is_admin": False}
    return {
        "can_edit": can_edit(user),
        "is_admin": is_admin(user),
        "user_display": display_name(user),
        "user_role_label": ROLE_LABELS.get(role_of(user), ""),
    }
