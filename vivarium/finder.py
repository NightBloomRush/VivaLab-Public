"""Поиск по реестру, подбор партнёров и животных для эксперимента.

Все функции только читают базу: их можно открыть и в режиме просмотра.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from .kinship import Kinship, format_percentage, has_incomplete_pedigree
from .labels import LOOKALIKES
from .models import Animal, Cage, Note
from .rules import assess_pair, has_blocks, parent_map

SEARCH_LIMIT = 100  # больше совпадений не показываем: значит, запрос слишком общий


def search_key(text):
    """Номер для сравнения: без пробелов и регистра, русские буквы-двойники как латинские.

    «к3», «K3» и «К 3» — один и тот же номер.
    """
    return str(text or "").upper().replace(" ", "").translate(LOOKALIKES).upper()


@dataclass
class SearchResult:
    query: str
    animals: list = field(default_factory=list)  # точное совпадение номера, потом частичное
    cages: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def empty(self):
        return not (self.animals or self.cages or self.notes)


def _rank(key, label):
    """0 — номер совпал, 1 — номер начинается с запроса, 2 — содержит его, None — не подходит."""
    other = search_key(label)
    if other == key:
        return 0
    if other.startswith(key):
        return 1
    if key in other:
        return 2
    return None


def search(query):
    """Поиск по номеру, заметкам, комментариям, причине и подробностям выбытия.

    Метки повторяются, поэтому показываем все совпадения: отличить их помогают дата рождения и статус.
    """
    query = (query or "").strip()
    result = SearchResult(query=query)
    key = search_key(query)
    if not key:
        return result
    status_order = {Animal.Status.ALIVE: 0, Animal.Status.ARCHIVED: 1, Animal.Status.ANCESTOR: 2}
    found = []
    text_matches = []
    words = query.casefold()
    for a in Animal.objects.select_related("cage", "strain", "mother", "father"):
        rank = _rank(key, a.label)
        if rank is not None:
            found.append((rank, status_order.get(a.status, 3), -(a.birth_date or date.min).toordinal(), a.pk, a))
        elif len(words) >= 3 and len(text_matches) < SEARCH_LIMIT:
            texts = [a.comment]
            if a.status == Animal.Status.ARCHIVED:
                texts.extend((a.get_death_cause_display(), a.death_note))
            if any(words in value.casefold() for value in texts):
                text_matches.append(a)
    result.animals = ([row[-1] for row in sorted(found)[:SEARCH_LIMIT]] + text_matches)[:SEARCH_LIMIT]

    cages = []
    for c in Cage.objects.all():
        rank = _rank(key, c.label)
        if rank is not None:
            cages.append((rank, c.species, c.label, c))
    result.cages = [row[-1] for row in sorted(cages)[:SEARCH_LIMIT]]

    if len(words) >= 3:  # по одной-двум буквам текст искать бессмысленно
        notes = Note.objects.select_related("cage", "animal")
        result.notes = [n for n in notes if words in n.text.casefold()][:SEARCH_LIMIT]
    return result


def available_animals():
    return Animal.objects.filter(
        status=Animal.Status.ALIVE, experiment__isnull=True, pregnant=False, cage__isnull=False,
    ).select_related("cage", "strain")


def paired_cages():
    sexes = defaultdict(set)
    occupants = Animal.objects.filter(status=Animal.Status.ALIVE, cage__isnull=False).order_by()
    for cage_id, sex in occupants.values_list("cage_id", "sex"):
        sexes[cage_id].add(sex)
    return {cage_id for cage_id, present in sexes.items() if {Animal.Sex.FEMALE, Animal.Sex.MALE} <= present}


def breeding_unavailability(animal, paired):
    """Причина, по которой животное сейчас недоступно для подбора пары."""
    if animal.status != Animal.Status.ALIVE or animal.sex not in (Animal.Sex.FEMALE, Animal.Sex.MALE):
        return "подбор доступен только для живых самцов и самок"
    if animal.experiment_id:
        return "в эксперименте"
    if animal.pregnant:
        return "отмечена как беременная"
    if not animal.cage_id:
        return "без клетки"
    if animal.sex == Animal.Sex.MALE and animal.count > 1:
        return "несколько самцов в записи"
    if animal.cage.is_breeding:
        return "в клетке для размножения"
    if animal.cage_id in paired:
        return "в клетке с животными другого пола"
    return ""


@dataclass
class PartnerCandidate:
    animal: Animal
    relationship: Kinship
    incomplete: bool
    warnings: list[str]

    @property
    def relatedness_percent(self):
        return format_percentage(self.relationship.r)

    def sort_key(self):
        unknown = self.incomplete and self.relationship.r == 0
        return bool(self.warnings), unknown, self.relationship.r, self.incomplete, self.animal.label, self.animal.pk


@dataclass
class PartnerSuggestions:
    source: Animal
    candidates: list[PartnerCandidate] = field(default_factory=list)
    unavailable: str = ""


def suggest_partners(animal, *, paired=None):
    paired = paired if paired is not None else paired_cages()
    reason = breeding_unavailability(animal, paired)
    if reason:
        return PartnerSuggestions(animal, unavailable=f"Автоподбор недоступен – {reason}.")

    sex = Animal.Sex.MALE if animal.sex == Animal.Sex.FEMALE else Animal.Sex.FEMALE
    candidates = available_animals().filter(strain__species=animal.species, sex=sex).exclude(cage_id__in=paired)
    parents = parent_map()
    source_incomplete = has_incomplete_pedigree(animal.pk, parents)
    result = PartnerSuggestions(animal)
    for other in candidates:
        if breeding_unavailability(other, paired):
            continue
        female, male = (animal, other) if animal.sex == Animal.Sex.FEMALE else (other, animal)
        verdicts, relationship = assess_pair(female, male, parents, name_ancestors=False)
        if has_blocks(verdicts):
            continue
        result.candidates.append(PartnerCandidate(
            other, relationship, source_incomplete or has_incomplete_pedigree(other.pk, parents),
            [v.text for v in verdicts if v.level == "warn"],
        ))
    result.candidates.sort(key=PartnerCandidate.sort_key)
    return result


# --- подбор животных для эксперимента -------------------------------------------


@dataclass
class CagePick:
    cage: Cage
    animals: list
    total: int


@dataclass
class PickResult:
    cages: list  # CagePick, где подходящих больше — выше
    total: int
    unsexed: int  # детёныши без определённого пола, которые подошли бы по остальному
    need: int | None

    @property
    def missing(self):
        return max(0, (self.need or 0) - self.total)


def pick_animals(strain=None, sex="", gfp="", age_from=None, age_to=None, need=None, today=None):
    """Свободные животные: живые, сидят в клетке, не в эксперименте, не в размножении, не беременные.

    В размножении — клетка «Б…» или клетка, где самцы сидят с самками (старые пары крыс вида G1+E1).

    age_from и age_to — в неделях, включительно. GFP− включает и животных линий без GFP.
    Смешанная по GFP группа подходит, только если GFP неважен.
    """
    today = today or date.today()
    qs = available_animals().order_by("birth_date", "label")
    if strain is not None:
        qs = qs.filter(strain=strain)
    if gfp == Animal.Gfp.POSITIVE:
        qs = qs.filter(gfp=Animal.Gfp.POSITIVE)
    elif gfp == Animal.Gfp.NEGATIVE:
        qs = qs.filter(gfp__in=[Animal.Gfp.NEGATIVE, Animal.Gfp.NA])
    if age_from is not None or age_to is not None:
        qs = qs.exclude(birth_date__isnull=True)
        if age_from is not None:
            qs = qs.filter(birth_date__lte=today - timedelta(weeks=age_from))
        if age_to is not None:  # «до 10 недель» — пока не исполнилось 11
            qs = qs.filter(birth_date__gt=today - timedelta(weeks=age_to + 1))

    paired = paired_cages()
    by_cage = defaultdict(list)
    unsexed = 0
    for a in qs:
        if a.cage.is_breeding or a.cage_id in paired:
            continue
        if sex and a.sex != sex:
            if a.sex == Animal.Sex.UNKNOWN:
                unsexed += a.count
            continue
        by_cage[a.cage].append(a)
    cages = [CagePick(cage, animals, sum(a.count for a in animals)) for cage, animals in by_cage.items()]
    cages.sort(key=lambda c: (-c.total, c.cage.species, c.cage.label))
    return PickResult(cages=cages, total=sum(c.total for c in cages), unsexed=unsexed, need=need)
