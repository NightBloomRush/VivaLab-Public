"""Сводка по линиям (PLAN.md, «Что ещё понадобится», п. 8). Только чтение: её видят все роли.

Сейчас: сколько живых животных по линиям, полу и возрасту, на линии и в эксперименте; клетки, где самцы
сидят с самками. За период: помёты, сколько в них детёнышей, выбытие по причинам.

Помёт — записи с одной матерью, одним отцом и одной датой рождения (рассаженный помёт — несколько записей,
погибшие при родах — архивная запись с той же датой). Животных без родителей (покупных) помётами не считаем.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from .models import Animal, Species, Strain

# (значение в адресе, подпись, дней)
PERIODS = [("30", "30 дней", 30), ("90", "3 месяца", 91), ("365", "год", 365)]
DEFAULT_PERIOD = "30"

# Границы возрастных групп сводки заданы в днях.
AGE_BANDS = [(28, "до 4 нед."), (90, "1–3 мес."), (180, "3–6 мес."), (365, "6–12 мес."), (None, "больше года")]
NO_AGE = "дата рождения неизвестна"

NO_CAUSE = "причина не указана"


def age_band(birth_date, today):
    """Номер столбца возраста в AGE_BANDS или None, если дата рождения неизвестна."""
    if birth_date is None:
        return None
    days = (today - birth_date).days
    for i, (limit, _) in enumerate(AGE_BANDS):
        if limit is None or days < limit:
            return i
    return len(AGE_BANDS) - 1


@dataclass
class StrainNow:
    """Живые животные одной линии (или итог по виду, тогда strain = None)."""

    strain: Strain | None
    total: int = 0
    female: int = 0
    male: int = 0
    unsexed: int = 0
    on_line: int = 0
    in_experiment: int = 0
    ages: list = field(default_factory=lambda: [0] * len(AGE_BANDS))
    no_age: int = 0

    def add(self, a, today):
        self.total += a.count
        if a.sex == Animal.Sex.FEMALE:
            self.female += a.count
        elif a.sex == Animal.Sex.MALE:
            self.male += a.count
        else:
            self.unsexed += a.count
        if a.experiment_id:
            self.in_experiment += a.count
        else:
            self.on_line += a.count
        band = age_band(a.birth_date, today)
        if band is None:
            self.no_age += a.count
        else:
            self.ages[band] += a.count


@dataclass
class Pair:
    """Клетка, где живые самцы сидят с самками."""

    cage: object
    females: list
    males: list
    mating_date: date | None
    pregnant: bool


@dataclass
class StrainPeriod:
    strain: Strain | None
    litters: int = 0
    born: int = 0  # детёнышей в этих помётах, вместе с погибшими при родах
    left: int = 0  # выбыло за период
    causes: dict = field(default_factory=lambda: defaultdict(int))
    cause_counts: list = field(default_factory=list)  # числа по столбцам SpeciesSummary.causes

    @property
    def average(self):
        """Средний размер помёта, с одним знаком после запятой."""
        return round(self.born / self.litters, 1) if self.litters else None


@dataclass
class SpeciesSummary:
    species: str
    title: str
    now: list  # StrainNow по линиям, где есть живые
    now_total: StrainNow
    pairs: list
    period: list  # StrainPeriod по линиям, где за период были помёты или выбытие
    period_total: StrainPeriod
    causes: list  # причины выбытия за период: столбцы таблицы


def period_days(value):
    """Число дней по значению из адреса; неизвестное значение — период по умолчанию."""
    by_value = {v: days for v, _, days in PERIODS}
    return by_value.get(value, by_value[DEFAULT_PERIOD])


def find_pairs(alive):
    """Клетки, где живые самцы и самки сидят вместе (пары и группы для размножения)."""
    by_cage = defaultdict(list)
    for a in alive:
        if a.cage_id:
            by_cage[a.cage].append(a)
    pairs = []
    for cage, animals in by_cage.items():
        females = [a for a in animals if a.sex == Animal.Sex.FEMALE]
        males = [a for a in animals if a.sex == Animal.Sex.MALE]
        if females and males:
            dates = [a.mating_date for a in females + males if a.mating_date]
            pairs.append(Pair(cage, females, males, min(dates, default=None), any(a.pregnant for a in females)))
    pairs.sort(key=lambda p: p.cage.label)
    return pairs


def find_litters(start, today):
    """Помёты, родившиеся с start по today: список (линия, сколько детёнышей)."""
    groups = defaultdict(list)
    records = (
        Animal.objects.filter(birth_date__gte=start, birth_date__lte=today)
        .select_related("strain").order_by("pk")
    )
    by_pedigree = defaultdict(set)
    for a in records:
        if a.litter_id:
            by_pedigree[(a.mother_id, a.father_id, a.birth_date)].add(a.litter_id)
    for a in records:
        pedigree = (a.mother_id, a.father_id, a.birth_date)
        matches = by_pedigree.get(pedigree)
        key = a.litter_id or pedigree
        if not a.litter_id and (a.mother_id or a.father_id) and matches and len(matches) == 1:
            key = next(iter(matches))
        groups[key].append(a)
    litters = []
    for members in groups.values():
        if any(a.mother_id or a.father_id for a in members):
            litters.append((members[0].strain, sum(a.count for a in members)))
    return litters


def build_summary(period="30", today=None):
    """Сводка по видам: список SpeciesSummary и дата начала периода."""
    today = today or date.today()
    start = today - timedelta(days=period_days(period) - 1)

    alive = list(
        Animal.objects.filter(status=Animal.Status.ALIVE).select_related("strain", "cage").order_by("label")
    )
    now = defaultdict(dict)  # вид -> линия -> StrainNow
    for a in alive:
        row = now[a.strain.species].setdefault(a.strain, StrainNow(a.strain))
        row.add(a, today)

    per = defaultdict(dict)  # вид -> линия -> StrainPeriod

    def period_row(strain):
        return per[strain.species].setdefault(strain, StrainPeriod(strain))

    for strain, size in find_litters(start, today):
        row = period_row(strain)
        row.litters += 1
        row.born += size
    left = Animal.objects.filter(
        status=Animal.Status.ARCHIVED, death_date__gte=start, death_date__lte=today,
    ).select_related("strain")
    for a in left:
        row = period_row(a.strain)
        row.left += a.count
        row.causes[a.get_death_cause_display() if a.death_cause else NO_CAUSE] += a.count

    cause_order = [label for _, label in Animal.Cause.choices] + [NO_CAUSE]
    result = []
    for species, title in Species.choices:
        now_rows = sorted(now[species].values(), key=lambda r: r.strain.name)
        total = StrainNow(None)
        for a in alive:
            if a.strain.species == species:
                total.add(a, today)
        per_rows = sorted(per[species].values(), key=lambda r: r.strain.name)
        per_total = StrainPeriod(None)
        for r in per_rows:
            per_total.litters += r.litters
            per_total.born += r.born
            per_total.left += r.left
            for cause, n in r.causes.items():
                per_total.causes[cause] += n
        causes = [c for c in cause_order if per_total.causes.get(c)]
        for r in per_rows + [per_total]:
            r.cause_counts = [r.causes.get(c, 0) for c in causes]
        result.append(SpeciesSummary(
            species=species, title=title, now=now_rows, now_total=total,
            pairs=find_pairs(a for a in alive if a.strain.species == species),
            period=per_rows, period_total=per_total, causes=causes,
        ))
    return result, start
