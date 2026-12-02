"""Опознавательный запрос лаунчера к локальному экземпляру VivaLab."""

import hashlib
import os

INSTANCE_PATH = "/_vivalab/instance/"


def installation_id(root):
    path = os.path.normcase(str(root.resolve()))
    return hashlib.sha256(path.encode("utf-8")).hexdigest()
