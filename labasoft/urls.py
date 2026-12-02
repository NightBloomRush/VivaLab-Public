from django.contrib import admin
from django.urls import include, path

from disksync import firstrun
from disksync import views as sync_views

admin.site.site_header = "SoftLab – администрирование"
admin.site.site_title = "SoftLab"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("sync/", include("disksync.urls")),
    path("start/", firstrun.start, name="first_run"),
    path("start/cloud/", firstrun.start_cloud, name="first_run_cloud"),
    path("start/local/", firstrun.start_local, name="first_run_local"),
    path("start/admin/", firstrun.start_admin, name="first_run_admin"),
    path("quit/", sync_views.quit_app, name="quit"),
    path("", include("accounts.urls")),
    path("", include("vivarium.urls")),
]
