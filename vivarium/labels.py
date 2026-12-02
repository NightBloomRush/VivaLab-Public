"""Нормализация номеров клеток и животных."""

import re

# Кириллические двойники заменяем латинскими. «Б» остаётся префиксом клеток для размножения.
LOOKALIKES = str.maketrans("АВСЕНКМОРТХаеосрхк", "ABCEHKMOPTXaeocpxk")
LABEL_RE = re.compile(r"^[A-ZБГДЖЗИЛПФЦЧШЭЮЯ]{1,3}\d{0,3}\*{0,2}$")


def normalize_label(value):
    return str(value if value is not None else "").strip().replace(" ", "").translate(LOOKALIKES).upper()


def is_label(token):
    return bool(token) and token not in {"GFP", "G"} and bool(LABEL_RE.fullmatch(token))
