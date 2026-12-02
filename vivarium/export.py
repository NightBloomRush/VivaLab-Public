"""Таблица по клеткам для просмотра с телефона: её выкладывают на Яндекс-диск.

Цвета как в ручном реестре и в программе: красная клетка — срочное оповещение (травма, болезнь,
просроченный срок), оранжевая — внимание (агрессия, нет помёта), розовая — беременная самка,
жёлтая — клетка для размножения, голубая — эксперимент.
"""

from collections import defaultdict
from datetime import date, datetime
from io import BytesIO

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .alerts import compute_alerts
from .models import Animal, Cage, Species

HEADERS = [
    "Клетка", "Номер", "Пол", "Кол-во", "Линия", "GFP", "Дата рождения", "Возраст",
    "Родители", "Ссаживание", "Эксперимент", "Отметки", "Оповещения", "Комментарий", "Заметки",
]
WIDTHS = [9, 9, 5, 7, 14, 10, 13, 22, 14, 12, 14, 18, 40, 30, 40]
NOTES_SHOWN = 3  # последних заметок в ячейке

FILL = {
    "danger": PatternFill("solid", fgColor="F4B6B4"),
    "warn": PatternFill("solid", fgColor="FBD9A0"),
    "pregnant": PatternFill("solid", fgColor="F9D5E7"),
    "breeding": PatternFill("solid", fgColor="FFF0B3"),
    "experiment": PatternFill("solid", fgColor="DCE6FA"),
}
HEADER_FILL = PatternFill("solid", fgColor="E1E9E9")


def cage_fill(cage, animals, alerts):
    if any(a.level == "danger" for a in alerts):
        return FILL["danger"]
    if any(a.level == "warn" for a in alerts):
        return FILL["warn"]
    if any(a.pregnant for a in animals):
        return FILL["pregnant"]
    if cage.is_breeding:
        return FILL["breeding"]
    if any(a.experiment_id for a in animals):
        return FILL["experiment"]
    return None


def parents(animal):
    m = animal.mother.label if animal.mother else ""
    f = animal.father.label if animal.father else ""
    return f"{m} + {f}" if m or f else animal.pedigree_raw


def health_marks_text(obj):
    return ", ".join(m.title.lower() + (f": {m.note}" if m.note else "") for m in obj.marks())


def marks(cage, animal):
    out = [text for text in (health_marks_text(cage), health_marks_text(animal)) if text]
    if animal.pregnant:
        out.append("беременная")
    for what, obj in (("клетка выделена", cage), ("выделено", animal)):
        if obj.highlight:
            out.append(what + (f": {obj.highlight_note}" if obj.highlight_note else ""))
    if animal.hat:
        out.append(f"шапочка – {animal.get_hat_display()}")
    return ", ".join(out)


def notes_text(notes, prefix=""):
    return "\n".join(f"{prefix}{timezone.localtime(n.created):%d.%m}: {n.text}" for n in list(notes)[:NOTES_SHOWN])


def _workbook_bytes(wb):
    for ws in wb:
        for row in ws:
            for cell in row:
                if cell.data_type in ("f", "e"):
                    cell.data_type = "s"  # В выгрузках только данные, включая текст со знаком равенства.
        ws.auto_filter.ref = f"A2:{get_column_letter(ws.max_column)}{ws.max_row}"
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def cage_table_xlsx(today=None):
    today = today or date.today()
    alerts_by_cage = defaultdict(list)
    for alert in compute_alerts(today):
        if alert.cage:
            alerts_by_cage[alert.cage.pk].append(alert)

    wb = Workbook()
    wb.remove(wb.active)
    for species, title in Species.choices:
        ws = wb.create_sheet(title)
        ws.append([f"VivaLab · {title} · на {today:%d.%m.%Y}. Таблица только для просмотра: изменения вносят в программе."])
        ws["A1"].font = Font(bold=True)
        ws.append(HEADERS)
        for col, width in enumerate(WIDTHS, start=1):
            ws.cell(row=2, column=col).font = Font(bold=True)
            ws.cell(row=2, column=col).fill = HEADER_FILL
            ws.column_dimensions[ws.cell(row=2, column=col).column_letter].width = width
        ws.freeze_panes = "B3"

        cages = Cage.objects.filter(species=species).prefetch_related("animals__strain", "animals__mother", "animals__father", "animals__experiment", "animals__notes", "notes")
        rows = []
        for cage in cages:
            animals = [a for a in cage.animals.all() if a.status == Animal.Status.ALIVE]
            if animals:
                rows.append((not cage.is_breeding, cage.label, cage, animals))
        for _, _, cage, animals in sorted(rows, key=lambda r: (r[0], r[1])):
            cage_alerts = alerts_by_cage.get(cage.pk, [])
            alert_text = "; ".join(a.text for a in cage_alerts if a.level in ("danger", "warn"))
            fill = cage_fill(cage, animals, cage_alerts)
            for i, a in enumerate(sorted(animals, key=lambda x: x.label)):
                ws.append([
                    cage.label,
                    a.label,
                    a.get_sex_display(),
                    a.count,
                    a.strain.name,
                    a.get_gfp_display() if a.gfp != Animal.Gfp.NA else "",
                    a.birth_date,
                    a.age_display(today),
                    parents(a),
                    a.mating_date,
                    a.experiment_display() + (f", метка: {a.ear_mark}" if a.ear_mark else ""),
                    marks(cage, a),
                    alert_text if i == 0 else "",
                    a.comment,
                    "\n".join(x for x in (notes_text(cage.notes.all(), "клетка, ") if i == 0 else "", notes_text(a.notes.all())) if x),
                ])
                row = ws.max_row
                for col in (7, 10):
                    ws.cell(row=row, column=col).number_format = "DD.MM.YYYY"
                for col in (13, 15):
                    ws.cell(row=row, column=col).alignment = Alignment(wrap_text=True, vertical="top")
                if fill:
                    ws.cell(row=row, column=1).fill = fill
                    if i == 0 and alert_text:
                        ws.cell(row=row, column=13).fill = fill

    return _workbook_bytes(wb)


# --- весь реестр в Excel -------------------------------------------------------------
#
# Живые, архив, предки, клетки, заметки и история — чтобы данные читались и без программы
# (отчёты заведующей; запасной путь, если программа сломается). У каждой записи свой ID: метки
# повторяются (R1, H2 в разное время — разные животные), а по ID мать и отец находятся однозначно.

REGISTRY_TABLE = "Реестр.xlsx"
HISTORY_ROWS = 5000  # последних событий в листе «История»


def highlight_text(obj):
    """«синий: для опыта» — ручное выделение клетки или животного."""
    if not obj.highlight:
        return ""
    return obj.get_highlight_display() + (f": {obj.highlight_note}" if obj.highlight_note else "")


def registry_filename(today=None):
    return f"VivaLab_реестр_{(today or date.today()):%Y-%m-%d}.xlsx"


def _animal_ref(a):
    return str(a) if a else ""


def _local(dt):
    return timezone.localtime(dt).replace(tzinfo=None)


ANIMAL_COLUMNS = [
    ("ID", 6, lambda a, t: a.pk),
    ("Вид", 7, lambda a, t: a.strain.get_species_display()),
    ("Номер", 10, lambda a, t: a.label),
    ("Пол", 5, lambda a, t: a.get_sex_display()),
    ("Кол-во", 7, lambda a, t: a.count),
    ("Линия", 13, lambda a, t: a.strain.name),
    ("GFP", 10, lambda a, t: a.get_gfp_display() if a.gfp != Animal.Gfp.NA else ""),
    ("Дата рождения", 13, lambda a, t: a.birth_date),
    ("Мать", 20, lambda a, t: _animal_ref(a.mother)),
    ("ID матери", 9, lambda a, t: a.mother_id),
    ("Отец", 20, lambda a, t: _animal_ref(a.father)),
    ("ID отца", 8, lambda a, t: a.father_id),
    ("Происхождение", 16, lambda a, t: a.origin),
]
ALIVE_COLUMNS = ANIMAL_COLUMNS[:3] + [("Клетка", 9, lambda a, t: a.cage.label if a.cage else "")] + ANIMAL_COLUMNS[3:] + [
    ("Возраст", 22, lambda a, t: a.age_display(t)),
    ("Эксперимент", 14, lambda a, t: a.experiment.name if a.experiment else ""),
    ("Группа", 14, lambda a, t: a.exp_group),
    ("Ушная метка", 14, lambda a, t: a.ear_mark),
    ("В эксперименте с", 12, lambda a, t: a.experiment_date),
    ("Вывести по плану", 12, lambda a, t: a.cull_date),
    ("Ссаживание", 12, lambda a, t: a.mating_date),
    ("Беременная", 10, lambda a, t: "да" if a.pregnant else ""),
    ("Отметки состояния", 35, lambda a, t: health_marks_text(a)),
    ("Выделено", 20, lambda a, t: highlight_text(a)),
    ("Комментарий", 30, lambda a, t: a.comment),
    ("Шапочка", 21, lambda a, t: a.get_hat_display() if a.hat else ""),
]
ARCHIVE_COLUMNS = ANIMAL_COLUMNS + [
    ("Последняя клетка", 10, lambda a, t: a.cage.label if a.cage else ""),
    ("Дата выбытия", 12, lambda a, t: a.death_date),
    ("Причина", 22, lambda a, t: a.get_death_cause_display() if a.death_cause else ""),
    ("Подробности", 30, lambda a, t: a.death_note),
    ("Эксперимент", 14, lambda a, t: a.experiment.name if a.experiment else ""),
    ("Группа", 14, lambda a, t: a.exp_group),
    ("Ушная метка", 14, lambda a, t: a.ear_mark),
    ("Отметки состояния", 35, lambda a, t: health_marks_text(a)),
    ("Комментарий", 30, lambda a, t: a.comment),
    ("Возраст при выбытии", 22, lambda a, t: a.age_display(t)),
    ("Шапочка", 21, lambda a, t: a.get_hat_display() if a.hat else ""),
]
ANCESTOR_COLUMNS = ANIMAL_COLUMNS + [
    ("Сведения о предках", 30, lambda a, t: a.pedigree_raw),
    ("Комментарий", 30, lambda a, t: a.comment),
]


def _sheet(wb, title, intro, headers, widths):
    ws = wb.create_sheet(title)
    ws.append([intro])
    ws["A1"].font = Font(bold=True)
    ws.append(headers)
    for col, width in enumerate(widths, start=1):
        cell = ws.cell(row=2, column=col)
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
        ws.column_dimensions[cell.column_letter].width = width
    ws.freeze_panes = "A3"
    return ws


def _formats(ws):
    """Даты — в формате ДД.ММ.ГГГГ, длинный текст — с переносом."""
    for row in ws.iter_rows(min_row=3):
        for cell in row:
            if isinstance(cell.value, datetime):
                cell.number_format = "DD.MM.YYYY HH:MM"
            elif isinstance(cell.value, date):
                cell.number_format = "DD.MM.YYYY"
            elif isinstance(cell.value, str) and len(cell.value) > 40:
                cell.alignment = Alignment(wrap_text=True, vertical="top")


def _animal_sheet(wb, title, intro, columns, animals, today):
    ws = _sheet(wb, title, intro, [c[0] for c in columns], [c[1] for c in columns])
    for a in animals:
        ws.append([get(a, today) for _, _, get in columns])
    _formats(ws)


def registry_xlsx(today=None):
    from .models import Event, Experiment, Note

    today = today or date.today()
    animals = Animal.objects.select_related("strain", "cage", "mother", "father", "experiment")
    stamp = f"на {today:%d.%m.%Y}"
    wb = Workbook()
    wb.remove(wb.active)

    alive = animals.filter(status=Animal.Status.ALIVE).order_by("strain__species", "cage__label", "label")
    _animal_sheet(wb, "Животные", f"VivaLab · животные в виварии {stamp}. ID – номер записи: по нему находятся мать и отец.",
                  ALIVE_COLUMNS, alive, today)
    archived = animals.filter(status=Animal.Status.ARCHIVED).order_by("-death_date", "label")
    _animal_sheet(wb, "Архив", f"VivaLab · выбывшие животные {stamp}.", ARCHIVE_COLUMNS, archived, today)
    ancestors = animals.filter(status=Animal.Status.ANCESTOR).order_by("strain__species", "label")
    _animal_sheet(wb, "Предки", f"VivaLab · предки, известные только по родословной, {stamp}.",
                  ANCESTOR_COLUMNS, ancestors, today)

    ws = _sheet(wb, "Клетки", f"VivaLab · клетки {stamp}.",
                ["Клетка", "Вид", "Для размножения", "Отметки", "Выделено", "Животных"], [10, 8, 15, 40, 20, 9])
    for cage in Cage.objects.prefetch_related("animals"):
        count = sum(a.count for a in cage.animals.all() if a.status == Animal.Status.ALIVE)
        marks_text = health_marks_text(cage)
        breeding = ("да" if cage.is_breeding else "нет") + (" (вручную)" if cage.breeding != Cage.Breeding.AUTO else "")
        ws.append([cage.label, cage.get_species_display(), breeding if cage.is_breeding or cage.breeding != Cage.Breeding.AUTO else "",
                   marks_text, highlight_text(cage), count])

    ws = _sheet(wb, "Эксперименты", f"VivaLab · эксперименты {stamp}.",
                ["Эксперимент", "Ответственный", "Начало", "Окончание", "Что изучаем", "Сейчас животных", "Выведено"],
                [16, 18, 12, 12, 40, 10, 10])
    for e in Experiment.objects.prefetch_related("animals"):
        alive = sum(a.count for a in e.animals.all() if a.status == Animal.Status.ALIVE)
        gone = sum(a.count for a in e.animals.all() if a.status == Animal.Status.ARCHIVED)
        ws.append([e.name, e.leader, e.start_date, e.end_date, e.description, alive, gone])
    _formats(ws)

    ws = _sheet(wb, "Заметки", f"VivaLab · заметки {stamp}.", ["Когда", "Автор", "К чему", "ID", "Заметка"], [16, 18, 22, 6, 60])
    for n in Note.objects.select_related("cage", "animal", "experiment"):
        what = f"клетка {n.cage}" if n.cage else f"эксперимент {n.experiment}" if n.experiment else str(n.animal)
        ws.append([_local(n.created), n.author, what, n.animal_id or "", n.text])
    _formats(ws)

    ws = _sheet(wb, "История", f"VivaLab · история изменений {stamp}, последние {HISTORY_ROWS}.",
                ["Когда", "Кто", "Действие", "Что изменилось"], [16, 18, 18, 90])
    for e in Event.objects.all()[:HISTORY_ROWS]:
        ws.append([_local(e.created), e.author, e.action, e.display_text()])
    _formats(ws)

    return _workbook_bytes(wb)
