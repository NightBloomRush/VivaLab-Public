from django.conf import settings


RECENT_VIEWS = {
    "cage_list", "cage_detail", "animal_list", "animal_detail", "overview", "alert_list",
    "pair_check", "animal_pick", "experiment_list", "experiment_detail", "summary", "event_list",
    "archive", "search", "import_database", "import_issues", "dictionaries", "notification_settings", "user_list", "help",
    "disksync:status", "admin:index",
}


def panel_context(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    match = request.resolver_match
    return {
        "recent_pages_key": f"vivalab-recent:{settings.SESSION_COOKIE_NAME}:{user.pk}",
        "remember_recent_page": request.method == "GET" and match is not None and match.view_name in RECENT_VIEWS,
    }
