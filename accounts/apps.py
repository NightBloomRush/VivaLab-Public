from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"
    verbose_name = "Пользователи и роли"

    def ready(self):
        # Вход не должен менять базу: в варианте «а» правка базы идёт только под блокировкой
        # Яндекс-диска (disksync). Поэтому время последнего входа не пишем, а сессии храним
        # в подписанной cookie (SESSION_ENGINE в settings.py).
        from django.contrib.auth.models import update_last_login
        from django.contrib.auth.signals import user_logged_in

        user_logged_in.disconnect(update_last_login, dispatch_uid="update_last_login")
