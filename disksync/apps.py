from django.apps import AppConfig


class DisksyncConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "disksync"
    verbose_name = "Синхронизация с Яндекс-диском"
