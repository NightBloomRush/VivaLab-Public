"""Оповещения о животных и клетках. Считаются при открытии страницы."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q

from .kinship import Kinship, format_percentage
from .models import Animal, Cage, CustomAlert, Experiment
from .notification_parameters import NotificationThresholds, Parameter
from .rules import housed_pair_warnings, parent_map, preload_breeding_lines, record_kinship

INBREEDING_CATEGORY = "Высокий инбридинг"
AGE_ALERT_CATEGORY = "Возраст"
HOUSED_PAIR_CATEGORY = "Пара в клетке"
MATING_DATE_CATEGORY = "Дата ссаживания"
WITHOUT_CAGE_CATEGORY = "Без клетки"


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


def inbreeding_alerts(animals, parents=None, *, thresholds=None):
    with_parents = [a for a in animals if a.mother_id and a.father_id and a.mother_id != a.father_id]
    if not with_parents:
        return []
    parents = parents if parents is not None else parent_map()
    thresholds = thresholds if thresholds is not None else NotificationThresholds()
    results = {}
    alerts = []
    for animal in with_parents:
        pair = (animal.mother_id, animal.father_id)
        if pair not in results:
            results[pair] = record_kinship(animal.mother, animal.father, parents)
        relationship = results[pair]
        coefficient = relationship.inbreeding_of_offspring
        if coefficient >= thresholds.for_strain(Parameter.INBREEDING, animal.strain) / 10000:
            text = (
                f"{animal.label} – инбридинг по известной родословной {format_percentage(coefficient)}. "
                f"Родители – {relationship.relation}."
            )
            alerts.append(Alert("warn", INBREEDING_CATEGORY, text, animal.cage, animal, relationship=relationship))
    return alerts


def age_alerts(animals, today, thresholds):
    last_day = monthrange(today.year, today.month)[1]
    for animal in animals:
        born = animal.birth_date
        if born is None:
            continue
        threshold = thresholds.for_strain(Parameter.AGE, animal.strain)
        elapsed = (today.year - born.year) * 12 + today.month - born.month
        if today.day < min(born.day, last_day):
            elapsed -= 1
        if elapsed >= threshold:
            text = f"{animal.label} – возраст {animal.age_display(today)}, порог оповещения {threshold} мес."
            yield Alert("warn", AGE_ALERT_CATEGORY, text, animal.cage, animal)


def compute_alerts(today=None, *, parents=None):
    today = today or date.today()
    alerts = []
    thresholds = NotificationThresholds()
    alive = list(
        Animal.objects.filter(status=Animal.Status.ALIVE).select_related("cage", "strain__trait_1", "strain__trait_2", "mother", "father", "experiment")
    )
    preload_breeding_lines(alive)
    by_cage = {}
    for a in alive:
        by_cage.setdefault(a.cage_id, []).append(a)
        if a.cage_id is None:
            alerts.append(Alert("danger", WITHOUT_CAGE_CATEGORY, f"Поместите {a} в клетку.", animal=a))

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
        if age is None or age < 0:
            continue
        due = thresholds.for_strain(Parameter.WEANING_DAY, a.strain)
        notice = thresholds.for_strain(Parameter.WEANING_NOTICE, a.strain)
        after = thresholds.for_strain(Parameter.WEANING_AFTER, a.strain)
        if not due - notice <= age <= due + after:
            continue
        with_mother = a.is_with_mother
        if not with_mother and a.sex != Animal.Sex.UNKNOWN:
            continue
        label = f"Помёт {a.label}" + (f" в клетке {a.cage.label}" if a.cage else "")
        level = "danger" if age >= due else "info"
        if not with_mother:
            category, text = "Пол не указан", f"{label} – укажите пол детёнышей."
        elif level == "danger":
            category, text = "Отсадка", f"{label}: {age} дн. – пора рассадить по полу (срок {due} дн.)."
        else:
            category, text = "Отсадка", f"{label}: через {due - age} дн. рассаживать."
        alerts.append(Alert(level, category, text, a.cage, a))

    # Отсадка самки и проверка пары
    for f in alive:
        if f.sex != Animal.Sex.FEMALE or not f.mating_date:
            continue
        days = (today - f.mating_date).days
        if days < 0:
            continue
        litter_after = f.children_as_mother.filter(birth_date__gte=f.mating_date).exists()
        if litter_after:
            continue
        where = f" (клетка {f.cage.label})" if f.cage else ""
        separation_day = thresholds.for_strain(Parameter.SEPARATION_DAY, f.strain)
        separation_notice = thresholds.for_strain(Parameter.SEPARATION_NOTICE, f.strain)
        if days >= thresholds.for_strain(Parameter.NO_LITTER_DAY, f.strain):
            alerts.append(
                Alert(
                    "warn",
                    "Нет помёта",
                    f"{f.label}{where}: {days} дн. со ссаживания ({f.mating_date:%d.%m.%Y}), помёта нет. Проверить пару.",
                    f.cage,
                    f,
                )
            )
        elif f.cage_id and days >= separation_day - separation_notice and any(
            mate.sex == Animal.Sex.MALE and mate.species == f.species for mate in by_cage[f.cage_id]
        ):
            reason = (
                f"{f.label}{where} – {days}-й день после ссаживания ({f.mating_date:%d.%m.%Y}). "
                "Самка ещё в одной клетке с самцом."
            )
            if days >= separation_day:
                level, timing = "danger", "Пора отсадить до возможных родов."
            else:
                due = f.mating_date + timedelta(days=separation_day)
                level, timing = "info", f"Отсадите её {due:%d.%m}, до возможных родов."
            alerts.append(Alert(level, "Отсадить самку", f"{reason} {timing}", f.cage, f))

    # Плановое выведение из эксперимента: одно оповещение на клетку и группу
    planned = {}
    for a in alive:
        if a.experiment_id and a.cull_date:
            planned.setdefault((a.cage_id, a.experiment_id, a.exp_group, a.cull_date), []).append(a)
    for (_, _, group, due), members in sorted(planned.items(), key=lambda kv: kv[0][3]):
        notice = max(thresholds.for_strain(Parameter.CULL_NOTICE, animal.strain) for animal in members)
        if (due - today).days > notice:
            continue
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

    parents = parents if parents is not None else parent_map()
    for cage_id, occupants in by_cage.items():
        if cage_id is None:
            continue
        females = [a for a in occupants if a.sex == Animal.Sex.FEMALE]
        males = [a for a in occupants if a.sex == Animal.Sex.MALE]
        for warning in housed_pair_warnings(occupants, parents):
            alerts.append(Alert("warn", HOUSED_PAIR_CATEGORY, f"Вместе сидят {warning}", cage=occupants[0].cage))
        if males and occupants[0].cage.is_breeding:
            male_species = {male.species for male in males}
            for female in females:
                if female.species not in male_species:
                    continue
                if not female.mating_date:
                    text = f"Укажите дату ссаживания для самки {female.label}."
                elif female.mating_date_review_at:
                    text = (
                        f"У самки {female.label} стоит дата ссаживания {female.mating_date:%d.%m.%Y}. "
                        "Проверьте, подходит ли эта дата для текущей пары."
                    )
                else:
                    continue
                alerts.append(Alert("warn", MATING_DATE_CATEGORY, text, female.cage, female))

    alerts.extend(inbreeding_alerts(alive, parents, thresholds=thresholds))
    alerts.extend(age_alerts(alive, today, thresholds))

    order = {"danger": 0, "warn": 1, "info": 2}
    alerts.sort(key=lambda x: order[x.level])
    return alerts
