import os

from django.conf import settings

from .service import get_service


def disksync(request):
    service = get_service()
    # Кнопка «Выключить программу» — только когда программу запустил ярлык (vivalab.py), а не runserver.
    return {
        "sync": service.ui_status() if service else None,
        "can_quit": bool(os.environ.get("VIVALAB_LAUNCHER")),
        "vivalab_version": settings.VIVALAB_VERSION,
    }
