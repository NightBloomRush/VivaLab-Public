"""Оповещения о животных и клетках. Считаются при открытии страницы."""

from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q

from .kinship import HIGH_INBREEDING_THRESHOLD, Kinship, format_percentage, kinship
from .models import Animal, Cage, CustomAlert, Experiment
from .rules import parent_map

WEANING_DAYS = 28
WEANING_SOON_DAYS = 24
SEPARATE_PREGNANT_DAYS = 20
NO_LITTER_DAYS = 60
CULL_SOON_DAYS = 3  # за сколько дней напоминать о плановом выведении из эксперимента
INBREEDING_CATEGORY = "Высокий инбридинг"


@dataclass
class Alert:
    level: str  # danger | warn | info
    category: str
    text: str
    cage: Cage | None = None
    animal: Animal | None = None
    experiment: Experiment | None = None
    relationship: Kinship | None = None
    custom_alert: CustomAlert | None = None

    @property
    def color_class(self):
        return self.custom_alert.color_class(self.level) if self.custom_alert else ""

    @property
    def display_category(self):
        if self.custom_alert:
            phase = "Срочно" if self.level == "danger" else "Предупреждение"
            return f"{self.category} · {phase}"
        return self.category


def inbreeding_alerts(animals, parents=None):
    with_parents = [a for a in animals if a.mother_id and a.father_id and a.mother_id != a.father_id]
    if not with_parents:
        return []
    parents = parents if parents is not None else parent_map()
    results = {}
    alerts = []
    for animal in with_parents:
        pair = (animal.mother_id, animal.father_id)
        if pair not in results:
            results[pair] = kinship(*pair, parents, sexes=(animal.mother.sex, animal.father.sex))
        relationship = results[pair]
        coefficient = relationship.inbreeding_of_offspring
        if coefficient >= HIGH_INBREEDING_THRESHOLD:
            text = (
                f"{animal.label} – инбридинг по известной родословной {format_percentage(coefficient)}. "
                f"Родители – {relationship.relation}."
            )
            alerts.append(Alert("warn", INBREEDING_CATEGORY, text, animal.cage, animal, relationship=relationship))
    return alerts


def compute_alerts(today=None, *, parents=None):
    today = today or date.today()
    alerts = []
    alive = list(
        Animal.objects.filter(status=Animal.Status.ALIVE).select_related("cage", "strain", "mother", "father", "experiment")
    )
    by_cage = {}
    for a in alive:
        by_cage.setdefault(a.cage_id, []).append(a)

    for reminder in CustomAlert.objects.filter(warning_on__lte=today).select_related("cage", "animal__cage"):
        animal = reminder.animal
        cage = animal.cage if animal and animal.status == Animal.Status.ALIVE else reminder.cage
        alerts.append(Alert(
            reminder.level(today), "Своё оповещение", reminder.text, cage=cage, animal=animal, custom_alert=reminder,
        ))

    marked = Q(injury=True) | Q(disease=True) | Q(aggression=True)
    for cage in Cage.objects.filter(marked):
        for mark in cage.marks():
            note = f": {mark.note}" if mark.note else ""
            alerts.append(Alert(mark.level, mark.title, f"Клетка {cage.label} – {mark.title.lower()}{note}.", cage=cage))

    for animal in alive:
        for mark in animal.marks():
            note = f": {mark.note}" if mark.note else ""
            alerts.append(Alert(mark.level, mark.title, f"{animal.label} – {mark.title.lower()}{note}.",
                                cage=animal.cage, animal=animal))

    # Отсадка детёнышей и запись пола
    for a in alive:
        age = a.age_days(today)
        if age is None or not WEANING_SOON_DAYS <= age <= 120:
            continue
        with_mother = a.is_with_mother
        if not with_mother and a.sex != Animal.Sex.UNKNOWN:
            continue
        label = f"Помёт {a.label}" + (f" в клетке {a.cage.label}" if a.cage else "")
        level = "danger" if age >= WEANING_DAYS else "info"
        if not with_mother:
            category, text = "Пол не указан", f"{label} – укажите пол детёнышей."
        elif level == "danger":
            category, text = "Отсадка", f"{label}: {age} дн. – пора рассадить по полу (срок 4 недели)."
        else:
            category, text = "Отсадка", f"{label}: через {WEANING_DAYS - age} дн. рассаживать."
        alerts.append(Alert(level, category, text, a.cage, a))

    # Отсадка самки и проверка пары
    for f in alive:
        if f.sex != Animal.Sex.FEMALE or not f.mating_date:
            continue
        days = (today - f.mating_date).days
        litter_after = f.children_as_mother.filter(birth_date__gte=f.mating_date).exists()
        if litter_after:
            continue
        where = f" (клетка {f.cage.label})" if f.cage else ""
        if days >= NO_LITTER_DAYS:
            alerts.append(
                Alert(
                    "warn",
                    "Нет помёта",
                    f"{f.label}{where}: {days} дн. со ссаживания ({f.mating_date:%d.%m.%Y}), помёта нет. Проверить пару.",
                    f.cage,
                    f,
                )
            )
        elif f.cage_id and days >= SEPARATE_PREGNANT_DAYS - 3 and any(
            mate.sex == Animal.Sex.MALE for mate in by_cage[f.cage_id]
        ):
            due = f.mating_date + timedelta(days=SEPARATE_PREGNANT_DAYS)
            reason = (
                f"{f.label}{where} – {days}-й день после ссаживания ({f.mating_date:%d.%m.%Y}). "
                "Самка ещё в одной клетке с самцом."
            )
            if days >= SEPARATE_PREGNANT_DAYS:
                level, timing = "danger", "Пора отсадить до возможных родов."
            else:
                level, timing = "info", f"Отсадите её {due:%d.%m}, до возможных родов."
            alerts.append(Alert(level, "Отсадить самку", f"{reason} {timing}", f.cage, f))

    # Плановое выведение из эксперимента: одно оповещение на клетку и группу
    planned = {}
    for a in alive:
        if a.experiment_id and a.cull_date and (a.cull_date - today).days <= CULL_SOON_DAYS:
            planned.setdefault((a.cage_id, a.experiment_id, a.exp_group, a.cull_date), []).append(a)
    for (_, _, group, due), members in sorted(planned.items(), key=lambda kv: kv[0][3]):
        first = members[0]
        who = f"{first.experiment}" + (f", группа «{group}»" if group else "")
        where = f" (клетка {first.cage.label})" if first.cage else ""
        count = sum(m.count for m in members)
        if due <= today:
            late = f", срок прошёл {(today - due).days} дн. назад" if due < today else ""
            text = f"{who}{where}: вывести {count} по плану {due:%d.%m.%Y}{late}."
            alerts.append(Alert("danger", "Выведение", text, first.cage, first, first.experiment))
        else:
            alerts.append(Alert(
                "info", "Выведение", f"{who}{where}: вывести {count} {due:%d.%m}.",
                first.cage, first, first.experiment,
            ))

    alerts.extend(inbreeding_alerts(alive, parents))

    order = {"danger": 0, "warn": 1, "info": 2}
    alerts.sort(key=lambda x: order[x.level])
    return alerts
