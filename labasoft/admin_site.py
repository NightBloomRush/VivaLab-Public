from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig
from django.template.response import TemplateResponse
from django.urls import reverse


class VivaLabAdminConfig(AdminConfig):
    default_site = "labasoft.admin_site.VivaLabAdminSite"


class VivaLabAdminSite(AdminSite):
    site_header = "VivaLab – администрирование"
    site_title = "VivaLab"
    index_title = "Администрирование"
    index_template = "vivarium/administration.html"

    def has_permission(self, request):
        from accounts.roles import is_admin

        user = request.user
        return user.is_active and (user.is_staff or is_admin(user))

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
        for app in apps:
            for model in app["models"]:
                model_admin = self.get_model_admin(model["model"])
                if getattr(model_admin, "section_title", ""):
                    model["name"] = model_admin.section_title
            app["models"].sort(key=lambda model: model["name"])
        return apps

    def index(self, request, extra_context=None):
        from accounts.roles import is_admin
        from vivarium.alerts import WITHOUT_CAGE_CATEGORY, compute_alerts
        from vivarium.models import Animal
        from vivarium.views import nav_context

        if not is_admin(request.user):
            request.current_app = self.name
            context = self.each_context(request)
            context.update(title=self.index_title, app_list=context["available_apps"])
            context.update(extra_context or {})
            return TemplateResponse(request, "admin/index.html", context)

        alerts = compute_alerts()
        context = {
            **nav_context(alerts),
            "urgent_count": sum(alert.level == "danger" for alert in alerts),
            "without_cage_count": sum(alert.animal.count for alert in alerts if alert.category == WITHOUT_CAGE_CATEGORY),
            "without_cage_url": reverse(
                "admin:vivarium_animal_changelist", query={"status__exact": Animal.Status.ALIVE, "cage__isempty": 1},
            ),
            **(extra_context or {}),
        }
        return super().index(request, extra_context=context)
