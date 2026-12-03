from django.urls import path

from . import views

app_name = "disksync"

urlpatterns = [
    path("", views.status, name="status"),
    path("download-database/", views.download_database, name="download_database"),
    path("connect/", views.connect, name="connect"),
    path("save-ready/", views.save_ready, name="save_ready"),
    path("<str:action>/", views.action, name="action"),
]
